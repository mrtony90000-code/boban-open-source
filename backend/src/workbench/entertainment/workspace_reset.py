"""Workspace fencing and owned resource tracking. No provider calls or global reset bypass."""

from __future__ import annotations

import asyncio
import contextvars
import fcntl
import inspect
import os
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

OWNER_TABLES = (
    "documents",
    "revisions",
    "calls",
    "live_sessions",
    "live_events",
    "live_transcripts",
    "live_audio_assets",
    "live_advice_state",
    "live_advice_rounds",
    "live_operator_actions",
    "live_reviews",
    "review_applications",
    "platform_connections",
    "speaker_voiceprints",
)


class WorkspaceResetError(ValueError):
    def __init__(self, code, message="这台设备上的资料暂时无法完成这次操作。", status=409):
        self.code, self.message, self.status = code, message, status
        super().__init__(code)


class RuntimeLock:
    """Acquire before constructing Store: DDL, recovery, and runtime metadata come later."""

    def __init__(self, root):
        self.root = Path(root)
        self.fd = None
        self.claimed = False
        if (
            not self.root.is_absolute()
            or self.root != self.root.resolve()
            or any(path.is_symlink() for path in (self.root, *self.root.parents))
        ):
            raise WorkspaceResetError("workspace_runtime_root_invalid")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        parent = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(
                ".workspace-runtime.lock",
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
                dir_fd=parent,
            )
        finally:
            os.close(parent)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise WorkspaceResetError("workspace_runtime_already_running") from None
        self.fd = fd

    def close(self):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None


def acquire_runtime_lock(root):
    return RuntimeLock(root)


@dataclass(frozen=True)
class OwnerLease:
    owner: str
    epoch: int


@dataclass(frozen=True)
class _ResetScope:
    owner: str
    epoch: int
    reset_id: str


_scope: contextvars.ContextVar[OwnerLease | _ResetScope | None] = contextvars.ContextVar(
    "entertainment_workspace_lease", default=None
)


def current_lease():
    scope = _scope.get()
    return scope if isinstance(scope, OwnerLease) else None


@contextmanager
def bind_lease(lease: OwnerLease):
    if not isinstance(lease, OwnerLease) or (_scope.get() is not None and _scope.get() != lease):
        raise WorkspaceResetError("workspace_lease_rebind_forbidden")
    token = _scope.set(lease)
    try:
        yield lease
    finally:
        _scope.reset(token)


@contextmanager
def _reset_scope(owner, epoch, reset_id):
    # Only the reset manager imports this internal capability. Never returned by an API.
    token = _scope.set(_ResetScope(owner, epoch, reset_id))
    try:
        yield
    finally:
        _scope.reset(token)


def register_connection(conn):
    """Snapshot the current immutable capability on EVERY application connection.

    A connection retained across checkouts (``Store``) carries a one-element
    ``lease_scope_holder``: its SQL functions read the holder, and every checkout calls
    this again to re-snapshot, so each checkout sees exactly the scope it began in.
    """
    holder = getattr(conn, "lease_scope_holder", None)
    if holder is not None:
        holder[0] = _scope.get()
        return
    scope = _scope.get()
    conn.create_function("workspace_lease_owner", 0, lambda: scope.owner if scope else None)
    conn.create_function("workspace_lease_epoch", 0, lambda: scope.epoch if scope else None)
    conn.create_function(
        "workspace_lease_reset",
        0,
        lambda: scope.reset_id if isinstance(scope, _ResetScope) else None,
    )
    conn.create_function(
        "workspace_lease_mode",
        0,
        lambda: "reset" if isinstance(scope, _ResetScope) else "normal" if scope else "none",
    )


def register_retained_connection(conn):
    """Install the lease functions once on a connection that outlives one checkout."""
    holder = conn.lease_scope_holder = [None]

    def scope():
        return holder[0]

    conn.create_function("workspace_lease_owner", 0, lambda: s.owner if (s := scope()) else None)
    conn.create_function("workspace_lease_epoch", 0, lambda: s.epoch if (s := scope()) else None)
    conn.create_function(
        "workspace_lease_reset",
        0,
        lambda: s.reset_id if isinstance(s := scope(), _ResetScope) else None,
    )
    conn.create_function(
        "workspace_lease_mode",
        0,
        lambda: "reset" if isinstance(s := scope(), _ResetScope) else "normal" if s else "none",
    )


def _state(conn, owner):
    row = conn.execute(
        "SELECT epoch,phase,reset_id FROM workspace_control WHERE owner=?", (owner,)
    ).fetchone()
    return tuple(row) if row else (0, "ready", None)


def guard_connection(conn, write=True):
    """Call AFTER BEGIN IMMEDIATE; triggers enforce owner rows even for unbound connections.

    Unbound schema/metadata initialization is permitted. It grants no owner DML rights.
    No SQL statements, including reads, should reuse a checkout across lease scopes; a
    retained physical connection re-snapshots the scope at every checkout.
    """
    scope = _scope.get()
    if not write or scope is None:
        return
    epoch, phase, reset_id = _state(conn, scope.owner)
    if isinstance(scope, _ResetScope):
        valid = epoch == scope.epoch and reset_id == scope.reset_id and phase != "ready"
    else:
        valid = epoch == scope.epoch and phase == "ready"
    if not valid:
        raise WorkspaceResetError(
            "workspace_resetting" if phase != "ready" else "workspace_epoch_expired",
            "正在重新开始，请等完成后再操作。"
            if phase != "ready"
            else "这里的资料刚被清空，请刷新后继续。",
        )


def capture_lease(store, owner):
    """Only request entry/startup may capture. An old task cannot upgrade its capability."""
    if _scope.get() is not None:
        raise WorkspaceResetError("workspace_lease_rebind_forbidden")
    with store.connection() as conn:
        epoch, phase, _ = _state(conn, owner)
    if phase != "ready":
        raise WorkspaceResetError("workspace_resetting", "正在重新开始，请等完成后再操作。")
    return OwnerLease(owner, epoch)


def check_lease(store, lease=None):
    selected = lease or _scope.get()
    if selected is None:
        raise WorkspaceResetError("workspace_lease_required")
    with store.connection() as conn:
        epoch, phase, reset_id = _state(conn, selected.owner)
    valid = epoch == selected.epoch and (
        (isinstance(selected, OwnerLease) and phase == "ready")
        or (
            isinstance(selected, _ResetScope) and reset_id == selected.reset_id and phase != "ready"
        )
    )
    if not valid:
        raise WorkspaceResetError(
            "workspace_epoch_expired",
            "这里的资料刚被清空或换过，刚才那一步没有执行。请刷新页面后再来一次。",
        )
    return selected


def recovery_owners(store):
    """Enumerate ready owners; caller binds each captured lease and filters every recovery SQL."""
    with store.connection() as conn:
        existing = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        owners = set()
        for table in OWNER_TABLES:
            if table in existing:
                owners.update(
                    row[0]
                    for row in conn.execute(
                        f"SELECT DISTINCT owner FROM {table} WHERE owner IS NOT NULL"
                    )
                )
        return sorted(owner for owner in owners if _state(conn, owner)[1] == "ready")


def install_schema(conn):
    """Idempotent DDL, without executescript's implicit commit. No business row mutation."""
    register_connection(conn)
    conn.execute("""CREATE TABLE IF NOT EXISTS workspace_control(
        owner TEXT PRIMARY KEY,epoch INTEGER NOT NULL CHECK(epoch>=0),
        phase TEXT NOT NULL,reset_id TEXT,updated_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS workspace_resets(
        owner TEXT NOT NULL,reset_id TEXT NOT NULL,request_id TEXT,
        from_epoch INTEGER NOT NULL,to_epoch INTEGER,phase TEXT NOT NULL,
        token_hash TEXT NOT NULL,expires_at REAL NOT NULL,roster_digest TEXT NOT NULL,
        accepted_at TEXT,file_manifest_json TEXT NOT NULL DEFAULT '[]',
        counts_json TEXT NOT NULL DEFAULT '{}',error_code TEXT,completed_at TEXT,
        orphan_check_required INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(owner,reset_id),UNIQUE(owner,request_id))""")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(workspace_resets)")}
    if "orphan_check_required" not in columns:
        conn.execute(
            "ALTER TABLE workspace_resets ADD COLUMN orphan_check_required "
            "INTEGER NOT NULL DEFAULT 0"
        )
    if "quiesce_state" not in columns:
        conn.execute(
            "ALTER TABLE workspace_resets ADD COLUMN quiesce_state TEXT NOT NULL DEFAULT 'pending'"
        )
    if "mode" not in columns:
        # Rows created before archiving existed were deletes. New rows record what the user saw.
        conn.execute("ALTER TABLE workspace_resets ADD COLUMN mode TEXT NOT NULL DEFAULT 'delete'")
    from .workspace_archive import install_archive_schema

    install_archive_schema(conn)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in OWNER_TABLES:
        if table not in tables:
            continue
        for operation, row in (("INSERT", "NEW"), ("UPDATE", "NEW"), ("DELETE", "OLD")):
            owner = f"{row}.owner"
            allowed = f"""({owner} IS NOT NULL AND {owner}=workspace_lease_owner() AND (
                (workspace_lease_mode()='normal'
                 AND COALESCE((SELECT epoch FROM workspace_control WHERE owner={owner}),0)
                     =workspace_lease_epoch()
                 AND COALESCE((SELECT phase FROM workspace_control WHERE owner={owner}),'ready')
                     ='ready')
                OR (workspace_lease_mode()='reset'
                 AND (SELECT epoch FROM workspace_control WHERE owner={owner})
                     =workspace_lease_epoch()
                 AND (SELECT reset_id FROM workspace_control WHERE owner={owner})
                     =workspace_lease_reset()
                 AND (SELECT phase FROM workspace_control WHERE owner={owner})!='ready')
            ))"""
            if operation == "UPDATE":
                allowed = f"(OLD.owner IS NEW.owner AND {allowed})"
            name = f"workspace_guard_{table}_{operation.lower()}"
            conn.execute(f"""CREATE TRIGGER IF NOT EXISTS {name}
                BEFORE {operation} ON {table} WHEN NOT COALESCE({allowed},0)
                BEGIN SELECT RAISE(ABORT,'workspace_write_denied'); END""")


@dataclass
class _Resource:
    lease: OwnerLease
    kind: str
    stop: Callable[[], object]
    done: Callable[[], bool]
    control: bool = False


class ResourceHandle:
    def __init__(self, registry, resource):
        self._registry, self._resource = registry, resource

    def release(self):
        # Release is allowed only when the underlying resource actually ended.
        if not self._resource.done():
            raise WorkspaceResetError("workspace_resource_still_running")
        self._registry._discard(self._resource)


class OperationRegistry:
    def __init__(self):
        self._resources: list[_Resource] = []
        self._lock = threading.RLock()
        self._fences = {}

    @contextmanager
    def registration_barrier(self):
        """Hold across durable epoch commit and fence; task registration uses this same lock."""
        with self._lock:
            yield

    def fence(self, owner, epoch):
        with self._lock:
            self._fences[owner] = (epoch, True)

    def open(self, owner, epoch):
        with self._lock:
            self._fences[owner] = (epoch, False)

    def track_resource(self, lease, *, kind, stop, done):
        if not isinstance(lease, OwnerLease):
            raise WorkspaceResetError("workspace_lease_required")
        resource = _Resource(lease, kind, stop, done)
        with self._lock:
            minimum, blocked = self._fences.get(lease.owner, (0, False))
            denied = blocked or lease.epoch < minimum
            if not denied:
                self._resources.append(resource)
        if denied:
            stop()
            raise WorkspaceResetError("workspace_epoch_expired", "正在重新开始，请等完成后再操作。")
        return ResourceHandle(self, resource)

    def _discard(self, resource):
        with self._lock:
            if resource in self._resources:
                self._resources.remove(resource)

    def track_task(self, task, lease=None, *, kind="task", stop=None):
        handle = self.track_resource(
            lease or current_lease(),
            kind=kind,
            stop=stop or task.cancel,
            done=task.done,
        )
        task.add_done_callback(lambda _: handle.release())
        return handle

    def _track_reset_task(self, task):
        scope = _scope.get()
        if not isinstance(scope, _ResetScope):
            raise WorkspaceResetError("workspace_reset_scope_required")
        resource = _Resource(
            OwnerLease(scope.owner, scope.epoch), "reset_quiesce", task.cancel, task.done, True
        )
        with self._lock:
            self._resources.append(resource)
        handle = ResourceHandle(self, resource)
        task.add_done_callback(lambda _: handle.release())
        return handle

    def pending(self, owner):
        with self._lock:
            resources = list(self._resources)
        result = []
        for resource in resources:
            if resource.lease.owner != owner:
                continue
            if resource.done():
                self._discard(resource)
            else:
                result.append(resource)
        return result

    def counts(self, owner):
        result = {}
        for resource in self.pending(owner):
            kind = resource.kind.partition("@")[0]  # live capture kinds carry @<session>
            result[kind] = result.get(kind, 0) + 1
        return result

    def owners(self):
        with self._lock:
            owners = {resource.lease.owner for resource in self._resources}
        return sorted(owner for owner in owners if self.pending(owner))

    def signal(self, owner):
        for resource in self.pending(owner):
            if resource.control:
                continue
            result = resource.stop()
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                raise WorkspaceResetError("workspace_stop_callback_must_be_synchronous")

    async def stop_and_drain(self, owner, timeout=30):
        self.signal(owner)
        deadline = time.monotonic() + timeout
        while self.pending(owner):
            if time.monotonic() >= deadline:
                raise WorkspaceResetError(
                    "reset_drain_timeout", "任务还在停止中，原来的资料都还在，请重试。"
                )
            await asyncio.sleep(0.02)

    async def run_thread(self, fn, *args, stop=None, kind="worker"):
        lease = current_lease()
        if lease is None:
            raise WorkspaceResetError("workspace_lease_required")
        finished = threading.Event()
        handle = self.track_resource(
            lease,
            kind=kind,
            stop=stop or (lambda: None),
            done=finished.is_set,
        )

        def perform():
            try:
                return fn(*args)
            finally:
                finished.set()

        task = asyncio.create_task(asyncio.to_thread(perform))

        # Shield preserves the true thread lifetime when the owning coroutine is cancelled.
        def settled(value):
            handle.release()
            if not value.cancelled():
                value.exception()  # Retrieve exceptions when the caller was cancelled.

        task.add_done_callback(settled)
        return await asyncio.shield(task)


def __getattr__(name):
    # Lazy export also permits importing the state module directly without a cycle.
    if name == "WorkspaceResetManager":
        from .workspace_reset_state import WorkspaceResetManager

        return WorkspaceResetManager
    raise AttributeError(name)

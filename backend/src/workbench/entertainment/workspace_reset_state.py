"""Durable, owner-scoped reset orchestration. Used only through workspace_reset."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from .workspace_archive import copy_owner_rows, record_archive
from .workspace_archive import staged_path as archive_staged_path
from .workspace_reset import (
    OWNER_TABLES,
    RuntimeLock,
    WorkspaceResetError,
    _reset_scope,
    _state,
    acquire_runtime_lock,
    guard_connection,
    install_schema,
    register_connection,
)
from .workspace_reset_files import OwnedFiles

PUBLIC_OPS = (
    "dy_resolve",
    "dy_profile",
    "dy_search",
    "dy_works",
    "dy_comments",
    "dy_replies",
    "ks_profile",
    "ks_search",
    "ks_works",
    "ks_comments",
    "ks_replies",
)


def _now():
    return datetime.now(UTC).isoformat()


# A cancelled reset is settled: nothing was deleted and the workspace is usable again.
SETTLED = ("complete", "cancelled")
CANCEL_REFUSED = "这次清空资料的状态已经变化，不能取消，请刷新页面看最新进度。"
CANCEL_REFUSALS = {
    "reset_cancel_files_moved": "这次已经开始清空资料，不能再取消，请继续完成。",
    "reset_cancel_phase_unsafe": "这次已经开始清空资料，不能再取消，请继续完成。",
}


def _files_untouched(root, manifest):
    """Every captured file is still at its source and nothing sits at its trash slot.

    A move is journalled only after the rename succeeds, so a crash in between leaves a
    "pending" item whose file is already in workspace-reset-trash. Check the disk, not just
    the journal; anything unexpected (bad entry, source gone, slot occupied) counts as moved."""
    root = Path(root)
    for item in manifest:
        source, staged = item.get("source"), item.get("staged")
        if not isinstance(source, str) or not isinstance(staged, str):
            return False
        if not os.path.lexists(root / source):
            return False
        try:
            os.lstat(root / staged)
        except FileNotFoundError:
            continue
        except OSError:
            return False  # cannot tell: treat as moved
        return False
    return True


def cancellation_problem(row, control, root=None):
    """Why this accepted reset cannot be cancelled, or None. Shared by the in-app action and
    the offline maintenance command. Cancelling only changes reset state and the workspace gate;
    it is allowed only while no business row was deleted and no owned file was moved.

    root (the data directory) enables the on-disk check of the file manifest; every caller
    that can act on the answer passes it."""
    if row is None:
        return "workspace_reset_not_found"
    if row["accepted_at"] is None or row["phase"] in SETTLED:
        return "reset_cancel_not_applicable"
    if row["phase"] != "blocked_drain":
        return "reset_cancel_phase_unsafe"
    try:
        manifest = json.loads(row["file_manifest_json"] or "[]")
    except ValueError:
        return "reset_cancel_manifest_unreadable"
    if any(item.get("state") != "pending" for item in manifest):
        return "reset_cancel_files_moved"
    if root is not None and not _files_untouched(root, manifest):
        return "reset_cancel_files_moved"
    if control is None or (control["epoch"], control["reset_id"]) != (
        row["to_epoch"],
        row["reset_id"],
    ):
        return "reset_cancel_binding_changed"
    if control["phase"] == "ready":
        return "reset_cancel_binding_changed"
    return None


def cancel_rows(db, owner, reset_id, *, reason):
    """Inside an open write transaction: mark the reset cancelled, reopen the workspace.

    The epoch stays at the reset's new epoch so every old lease remains fenced; clients reread
    the session and continue with all data intact. No business table is touched."""
    db.execute(
        """UPDATE workspace_resets SET phase='cancelled',error_code=?,orphan_check_required=0,
        completed_at=? WHERE owner=? AND reset_id=?""",
        (reason, _now(), owner, reset_id),
    )
    db.execute(
        """UPDATE workspace_control SET phase='ready',reset_id=NULL,updated_at=?
        WHERE owner=? AND reset_id=?""",
        (_now(), owner, reset_id),
    )


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class WorkspaceResetManager:
    def __init__(
        self,
        store,
        registry,
        *,
        quiesce_owner,
        drain_timeout=30,
        runtime_lock=None,
        process_audit=None,
        archive=False,
    ):
        self.store, self.registry, self.quiesce_owner = store, registry, quiesce_owner
        # 初始化把旧工作区归档而不是删除（设置键 workspace_reset_archive_enabled）。
        # A callable is read at preview and again before rows are removed, never cached.
        self._archive_setting = archive if callable(archive) else (lambda: bool(archive))
        self.root, self.path = Path(store.root), Path(store.path)
        self.drain_timeout = drain_timeout
        self.tasks = {}
        self.quiesce_tasks = {}
        self._lock_fd = None
        self.files = None
        self._runtime_marker = self.root / ".workspace-runtime-state.json"
        self._runtime_risk = False
        self._runtime_lock = runtime_lock or acquire_runtime_lock(self.root)
        if (
            not isinstance(self._runtime_lock, RuntimeLock)
            or self._runtime_lock.root != self.root
            or self._runtime_lock.fd is None
            or self._runtime_lock.claimed
        ):
            raise WorkspaceResetError("workspace_runtime_lock_invalid")
        self._runtime_lock.claimed = True
        self._lock_fd = self._runtime_lock.fd
        try:
            self.files = OwnedFiles(self.root)
            with self._db(True) as db:
                install_schema(db)
            self._runtime_risk = self._read_runtime_risk()
            self._write_runtime_marker(clean=False)
            if self._runtime_risk:
                self._latch_unclean_resets()
                self._settle_runtime_risk(process_audit)
        except BaseException:
            self.close()
            raise

    def _read_runtime_risk(self):
        if self._runtime_marker.is_symlink():
            raise WorkspaceResetError("workspace_runtime_marker_invalid")
        if not self._runtime_marker.exists():
            return False
        try:
            if self._runtime_marker.stat().st_size > 4096:
                return True
            previous = json.loads(self._runtime_marker.read_text())
            return previous.get("clean") is not True or previous.get("orphan_risk") is True
        except (ValueError, OSError, AttributeError):
            return True

    def _write_runtime_marker(self, *, clean):
        temp = self.root / (".workspace-runtime-state-" + uuid4().hex + ".tmp")
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as output:
            output.write(_json({"clean": clean, "orphan_risk": self._runtime_risk}))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, self._runtime_marker)
        self._sync_directory(self.root)

    def _latch_unclean_resets(self):
        with self._db() as db:
            rows = db.execute("""SELECT owner,reset_id,to_epoch FROM workspace_resets
                WHERE accepted_at IS NOT NULL
                AND phase NOT IN ('complete','cleanup_pending','cancelled')""").fetchall()
        for owner, reset_id, epoch in rows:
            with _reset_scope(owner, epoch, reset_id), self._db(True) as db:
                db.execute(
                    """UPDATE workspace_resets SET orphan_check_required=1,
                    phase='blocked_drain',error_code='reset_orphan_check_required'
                    WHERE owner=? AND reset_id=?""",
                    (owner, reset_id),
                )
                db.execute(
                    """UPDATE workspace_control SET phase='blocked_drain'
                    WHERE owner=? AND reset_id=?""",
                    (owner, reset_id),
                )

    def _settle_runtime_risk(self, process_audit):
        """Root cause of the stuck resets: after one unclean shutdown the whole next
        process kept orphan risk, so every reset a user confirmed during its lifetime was
        latched at accept time and could only be cleared by an operator. Already-latched resets
        stay latched (the user may cancel them; the operator tool may resume them), but once the
        same process audit as the offline tool shows no other process uses this data root, new
        resets accepted by this process are no longer born latched."""
        if process_audit is None:
            from .workspace_reset_recovery import audit_processes as process_audit
        try:
            process_audit(self.root)
        except Exception:
            return
        self._runtime_risk = False
        self._write_runtime_marker(clean=False)

    @contextmanager
    def _db(self, write=False):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        register_connection(db)
        db.execute("PRAGMA busy_timeout=15000")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
                guard_connection(db)
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise
        finally:
            db.close()

    def _archive_enabled(self):
        try:
            return bool(self._archive_setting())
        except Exception:
            return True  # Unknown setting: keep data rather than delete it.

    def _tables(self, db):
        existing = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return [table for table in OWNER_TABLES if table in existing]

    def _accounts(self, db, owner):
        return [
            json.loads(row[0])
            for row in db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='account' ORDER BY id",
                (owner,),
            )
        ]

    @staticmethod
    def _roster(accounts):
        return hashlib.sha256(_json(sorted(item["id"] for item in accounts)).encode()).hexdigest()

    def _counts(self, db, owner):
        return {
            table: db.execute(f"SELECT count(*) FROM {table} WHERE owner=?", (owner,)).fetchone()[0]
            for table in self._tables(db)
        }

    def preview(self, owner):
        token, reset_id = secrets.token_urlsafe(32), uuid4().hex
        with self._db(True) as db:
            epoch, phase, _ = _state(db, owner)
            if phase != "ready":
                raise WorkspaceResetError(
                    "workspace_resetting",
                    "正在重新开始，请等完成后再操作；进度点「查看进度」能看到。",
                )
            accounts = self._accounts(db, owner)
            counts = self._counts(db, owner)
            expires = time.time() + 300
            mode = "archive" if self._archive_enabled() else "delete"
            db.execute(
                """INSERT INTO workspace_resets
                (owner,reset_id,from_epoch,phase,token_hash,expires_at,roster_digest,counts_json,
                mode) VALUES(?,?,?,'preview',?,?,?,?,?)""",
                (
                    owner,
                    reset_id,
                    epoch,
                    hashlib.sha256(token.encode()).hexdigest(),
                    expires,
                    self._roster(accounts),
                    _json(counts),
                    mode,
                ),
            )
        if mode == "archive":
            return {
                "token": token,
                "reset_id": reset_id,
                "expires_at": expires,
                "workspace_epoch": epoch,
                "scope_version": 1,
                "mode": mode,
                "accounts": [
                    {k: a.get(k) for k in ("id", "nickname", "platform")} for a in accounts
                ],
                "counts": counts,
                "active_operations": self.registry.counts(owner),
                "scope_notice": (
                    "会先停止这台设备上正在进行的任务，进行中的陪跑会自动结束。已添加的账号、画像、"
                    "今晚方案、陪跑、建议、复盘、助理对话和连接状态，重新开始后都不会再出现。"
                ),
                "excluded_notice": (
                    "原来的记录会作为测试档案保留在服务器上，方便排查问题，重新开始后页面上看不到。"
                    "不影响其他设备上的资料、朋友的数据、系统配置和知识库。"
                ),
            }
        return {
            "token": token,
            "reset_id": reset_id,
            "expires_at": expires,
            "workspace_epoch": epoch,
            "scope_version": 1,
            "mode": mode,
            "accounts": [{k: a.get(k) for k in ("id", "nickname", "platform")} for a in accounts],
            "counts": counts,
            "active_operations": self.registry.counts(owner),
            "scope_notice": (
                "会停止这台设备上正在进行的任务，清空你添加的全部账号及关联的画像、今晚方案、直播、建议和复盘。"
                "数量为当前统计，也会清空停止期间产生的关联数据。"
            ),
            "excluded_notice": (
                "不影响其他设备上的资料、朋友的数据、系统配置、凭据和成品知识库。"
                "无法证明归属的历史共享缓存及部署备份保留。"
            ),
        }

    def _find(self, db, owner, reset_id):
        row = db.execute(
            "SELECT * FROM workspace_resets WHERE owner=? AND reset_id=?", (owner, reset_id)
        ).fetchone()
        if not row:
            raise WorkspaceResetError(
                "workspace_reset_not_found", "找不到这次清空资料的记录。", 404
            )
        return dict(row)

    def _control(self, db, owner):
        return db.execute(
            "SELECT epoch,phase,reset_id FROM workspace_control WHERE owner=?", (owner,)
        ).fetchone()

    def _busy(self, owner, reset_id):
        key = owner, reset_id
        return any(
            key in tasks and not tasks[key].done() for tasks in (self.tasks, self.quiesce_tasks)
        )

    def status(self, owner, reset_id):
        with self._db() as db:
            row = self._find(db, owner, reset_id)
            control = self._control(db, owner)
        archive = row["mode"] == "archive"
        kept = "原来的资料都还在" if archive else "资料尚未删除"
        return {
            "reset_id": reset_id,
            "status": row["phase"],
            "stage": row["phase"],
            "mode": row["mode"],
            "workspace_epoch": row["to_epoch"]
            if row["to_epoch"] is not None
            else row["from_epoch"],
            "counts": json.loads(row["counts_json"]),
            "can_retry": not row["orphan_check_required"]
            and row["phase"] in {"blocked_drain", "blocked_files", "cleanup_pending"},
            "can_cancel": cancellation_problem(row, control, self.root) is None
            and not self._busy(owner, reset_id),
            "error": None
            if row["phase"] == "cancelled"
            else {
                "code": row["error_code"],
                "message": (
                    "服务重启过，这次清空没能自动继续。资料都还在，可以点「取消，保留资料」接着用。"
                    if row["orphan_check_required"]
                    else f"当前存储无法提供文件身份校验，{kept}，需要维护确认。"
                    if row["error_code"] == "reset_identity_unavailable"
                    else f"任务还在停止中，{kept}，可重试。"
                    if row["phase"] == "blocked_drain"
                    else "还没准备好重新开始，请点「再试一次」继续。"
                    if archive
                    else "清空还没完成，请点「再试一次」继续。"
                ),
            }
            if row["error_code"]
            else None,
        }

    def current(self, owner):
        with self._db() as db:
            _, phase, reset_id = _state(db, owner)
        return self.status(owner, reset_id) if phase != "ready" and reset_id else None

    def _accept(self, owner, token, request_id, confirmed):
        if confirmed is not True:
            raise WorkspaceResetError(
                "workspace_confirmation_required", "请先确认要清空哪些资料。", 422
            )
        try:
            if str(UUID(request_id)) != request_id:
                raise ValueError()
        except (ValueError, AttributeError, TypeError):
            raise WorkspaceResetError(
                "workspace_request_id_invalid", "请求编号不正确。", 422
            ) from None
        with self._db(True) as db:
            same = db.execute(
                "SELECT reset_id FROM workspace_resets WHERE owner=? AND request_id=?",
                (owner, request_id),
            ).fetchone()
            if same:
                reset_id = same[0]
            else:
                digest = hashlib.sha256(str(token).encode()).hexdigest()
                row = db.execute(
                    "SELECT * FROM workspace_resets WHERE owner=? AND token_hash=?", (owner, digest)
                ).fetchone()
                if not row or row["phase"] != "preview" or row["expires_at"] < time.time():
                    raise WorkspaceResetError(
                        "workspace_preview_expired", "确认页面已过期，请重新查看范围。"
                    )
                epoch, phase, _ = _state(db, owner)
                if (
                    phase != "ready"
                    or epoch != row["from_epoch"]
                    or not hmac.compare_digest(
                        self._roster(self._accounts(db, owner)), row["roster_digest"]
                    )
                ):
                    raise WorkspaceResetError(
                        "workspace_preview_changed", "要清空的资料刚变过，请重新确认。"
                    )
                reset_id = row["reset_id"]
                db.execute(
                    """INSERT INTO workspace_control VALUES(?,?,'quiescing',?,?)
                    ON CONFLICT(owner) DO UPDATE SET epoch=excluded.epoch,
                    phase=excluded.phase,reset_id=excluded.reset_id,updated_at=excluded.updated_at""",
                    (owner, epoch + 1, reset_id, _now()),
                )
                db.execute(
                    """UPDATE workspace_resets SET request_id=?,to_epoch=?,phase='quiescing',
                    accepted_at=?,orphan_check_required=? WHERE owner=? AND reset_id=?""",
                    (request_id, epoch + 1, _now(), int(self._runtime_risk), owner, reset_id),
                )
        return reset_id

    async def confirm(self, owner, token, request_id, confirmed):
        with self.registry.registration_barrier():
            reset_id = self._accept(owner, token, request_id, confirmed)
            self._launch(owner, reset_id)
        return self.status(owner, reset_id)

    def _launch(self, owner, reset_id):
        key = owner, reset_id
        if key in self.tasks and not self.tasks[key].done():
            return
        status = self.status(owner, reset_id)
        if status["status"] in SETTLED:
            return
        self.registry.fence(owner, status["workspace_epoch"])
        self.tasks[key] = asyncio.create_task(
            self._run(owner, reset_id), context=contextvars.Context()
        )

    async def cancel(self, owner, reset_id):
        """User action: give up a stuck reset and keep every record (第四批 F 线)."""
        if self._busy(owner, reset_id):
            raise WorkspaceResetError("reset_cancel_busy", "还在停止任务，请稍等几秒再取消。")
        with self._db() as db:
            row = self._find(db, owner, reset_id)
        if row["phase"] == "cancelled":
            # Second tab / double click: already done, report the settled state.
            return self.status(owner, reset_id)
        with _reset_scope(owner, row["to_epoch"], reset_id), self._db(True) as db:
            row = self._find(db, owner, reset_id)
            problem = cancellation_problem(row, self._control(db, owner), self.root)
            if problem:
                raise WorkspaceResetError(problem, CANCEL_REFUSALS.get(problem, CANCEL_REFUSED))
            cancel_rows(db, owner, reset_id, reason="reset_cancelled_by_user")
        self.registry.open(owner, row["to_epoch"])
        return self.status(owner, reset_id)

    async def retry(self, owner, reset_id):
        status = self.status(owner, reset_id)
        if not status["can_retry"]:
            return status
        self._launch(owner, reset_id)
        return self.status(owner, reset_id)

    def _quiesce_task(self, owner, reset_id):
        key = owner, reset_id
        task = self.quiesce_tasks.get(key)
        if task and (not task.done() or (not task.cancelled() and task.exception() is None)):
            return task
        with self._db(True) as db:
            db.execute(
                "UPDATE workspace_resets SET quiesce_state='running' WHERE owner=? AND reset_id=?",
                (owner, reset_id),
            )

        async def run():
            state = "completed"
            try:
                await self.quiesce_owner(owner)
            except BaseException:
                state = "failed"
                raise
            finally:
                with self._db(True) as db:
                    db.execute(
                        "UPDATE workspace_resets SET quiesce_state=? WHERE owner=? AND reset_id=?",
                        (state, owner, reset_id),
                    )

        task = asyncio.create_task(run())
        task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
        self.quiesce_tasks[key] = task
        self.registry._track_reset_task(task)
        return task

    async def recover_pending(self):
        with self._db() as db:
            rows = db.execute("""SELECT owner,reset_id FROM workspace_resets
                WHERE accepted_at IS NOT NULL
                AND phase NOT IN ('complete','cancelled')""").fetchall()
        for owner, reset_id in rows:
            self._launch(owner, reset_id)
        if rows:
            await asyncio.gather(*(self.tasks[(o, r)] for o, r in rows))

    def _phase(self, owner, reset_id, phase, *, error=None, manifest=None, counts=None):
        with self._db(True) as db:
            row = self._find(db, owner, reset_id)
            db.execute(
                """UPDATE workspace_resets SET phase=?,error_code=?,file_manifest_json=?,
                counts_json=?,completed_at=? WHERE owner=? AND reset_id=?""",
                (
                    phase,
                    error,
                    _json(manifest) if manifest is not None else row["file_manifest_json"],
                    _json(counts) if counts is not None else row["counts_json"],
                    _now() if phase == "complete" else None,
                    owner,
                    reset_id,
                ),
            )
            db.execute(
                "UPDATE workspace_control SET phase=?,updated_at=? WHERE owner=? AND reset_id=?",
                ("ready" if phase == "complete" else phase, _now(), owner, reset_id),
            )

    def _safe_path(self, relative):
        path = Path(relative)
        if path.is_absolute() or not path.parts or any(p in {".", ".."} for p in path.parts):
            raise WorkspaceResetError("reset_file_path_invalid")
        result = self.root / path
        current = self.root
        if current.is_symlink():
            raise WorkspaceResetError("reset_file_symlink")
        for part in path.parts:
            current = current / part
            if current.is_symlink():
                raise WorkspaceResetError("reset_file_symlink")
        return result

    def _plain_tree(self, path):
        if path.is_symlink():
            raise WorkspaceResetError("reset_file_symlink")
        if path.is_dir():
            for root, dirs, files in os.walk(path, followlinks=False):
                if any((Path(root) / name).is_symlink() for name in dirs + files):
                    raise WorkspaceResetError("reset_file_symlink")

    @staticmethod
    def _sync_directory(path):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _manifest(self, owner, reset_id, archive=False, extra=()):
        """``extra``: further owner-proven relative paths (account deletion adds the owner's
        ``workspace-archive/<reset_id>`` directories); captured exactly like the rest."""
        paths = set(extra)
        with self._db() as db:
            keys, namespaces = set(), {""}
            for table in ("documents", "revisions"):
                for kind, key, payload in db.execute(
                    f"SELECT kind,id,payload FROM {table} WHERE owner=?", (owner,)
                ):
                    value = json.loads(payload)
                    if kind in {
                        "account",
                        "profile",
                        "analysis",
                        "analysis-raw",
                        "collection",
                        "job",
                        "plan",
                    }:
                        keys.add(key)
                    if ":" in kind and kind.partition(":")[0] in {
                        "evidence",
                        "evidence-snapshot",
                        "media-source",
                        "asr",
                    }:
                        keys.add(kind.partition(":")[2])
                    if isinstance(value.get("account_id"), str):
                        keys.add(value["account_id"])
                    if kind == "cache_namespace" and isinstance(value.get("id"), str):
                        namespaces.add(value["id"])
            for key in keys:
                digest = hashlib.sha256((owner + ":" + key).encode()).hexdigest()[:24]
                paths.add("media/" + digest)
            for table, column, root in (
                ("live_sessions", "id", "live-media"),
                ("live_reviews", "id", "review-diagnostics"),
            ):
                if table in self._tables(db):
                    for (value,) in db.execute(
                        f"SELECT {column} FROM {table} WHERE owner=?", (owner,)
                    ):
                        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value):
                            raise WorkspaceResetError("reset_owned_identifier_invalid")
                        # Schema keys include owner, while these legacy filesystem roots do not.
                        # A colliding ID is not a provably exclusive path and must be retained.
                        if db.execute(
                            f"SELECT 1 FROM {table} WHERE {column}=? AND owner<>? LIMIT 1",
                            (value, owner),
                        ).fetchone():
                            continue
                        paths.add(root + "/" + value)
        paths.add("provider-cache/owners/" + hashlib.sha256(owner.encode()).hexdigest())
        cache = self._safe_path("provider-cache")
        if cache.is_dir():
            for request in cache.glob("*.request.json"):
                self._plain_tree(request)
                if not request.is_file() or request.stat().st_size > 8_000_000:
                    continue
                try:
                    query = json.loads(request.read_text())
                except (ValueError, UnicodeError):
                    continue
                candidate = request.name.removesuffix(".request.json")
                if not re.fullmatch(r"[a-f0-9]{64}", candidate):
                    continue
                owned = any(
                    hashlib.sha256(
                        (owner + ns + op + json.dumps(query, sort_keys=True)).encode()
                    ).hexdigest()
                    == candidate
                    for ns in namespaces
                    for op in PUBLIC_OPS
                )
                if owned:
                    for pattern in (
                        candidate + ".json",
                        candidate + ".request.json",
                        candidate + "-*.part.json",
                        "invalid-" + candidate + "-*.json",
                        "invalid-page-" + candidate + "-*.json",
                    ):
                        paths.update(str(p.relative_to(self.root)) for p in cache.glob(pattern))
        result = []
        for relative in sorted(paths):
            path = self._safe_path(relative)
            if path.exists():
                self._plain_tree(path)
                staged = (
                    archive_staged_path(reset_id, len(result))
                    if archive
                    else f"workspace-reset-trash/{reset_id}/items/{len(result)}"
                )
                result.append(
                    {
                        "source": relative,
                        "staged": staged,
                        "state": "pending",
                        "identity": self.files.capture(relative, staged, reset_id),
                    }
                )
        return result

    def _stage_item(self, item):
        """Narrow fault boundary: successful move precedes the manager's journal update."""
        self.files.move(item["source"], item["staged"], item["identity"])

    def _source_absent(self, item):
        if self.files.validate(item["source"], item["identity"], absent=True):
            raise WorkspaceResetError("reset_source_reappeared")

    def _purge_item(self, item):
        """Narrow fault boundary: fd-based purge precedes the manager's journal update."""
        self.files.purge(item["staged"], item["identity"], deleting=True)

    async def _run(self, owner, reset_id):
        with self._db() as db:
            row = self._find(db, owner, reset_id)
        if row["phase"] in SETTLED or row["accepted_at"] is None:
            return
        # Archive when the user confirmed an archive, or when archiving is on now: a reset
        # confirmed earlier as a delete (e.g. stuck before this release) then keeps its data.
        archive = row["mode"] == "archive" or self._archive_enabled()
        with _reset_scope(owner, row["to_epoch"], reset_id):
            try:
                if row["phase"] != "cleanup_pending":
                    self._phase(owner, reset_id, "quiescing")
                    started = time.monotonic()
                    try:
                        self.registry.signal(owner)
                        task = self._quiesce_task(owner, reset_id)
                        done, _ = await asyncio.wait({task}, timeout=self.drain_timeout)
                        if task not in done:
                            raise WorkspaceResetError("reset_drain_timeout")
                        task.result()
                        await self.registry.stop_and_drain(
                            owner, max(0, self.drain_timeout - (time.monotonic() - started))
                        )
                    except (Exception, asyncio.CancelledError) as exc:
                        self._phase(
                            owner, reset_id, "blocked_drain", error="reset_drain_incomplete"
                        )
                        if isinstance(exc, asyncio.CancelledError):
                            raise
                        return
                    if row["orphan_check_required"]:
                        self._phase(
                            owner, reset_id, "blocked_drain", error="reset_orphan_check_required"
                        )
                        return
                    manifest = json.loads(row["file_manifest_json"])
                    # Read again after stopping tasks; only ever switches towards keeping data.
                    archive = archive or self._archive_enabled()
                    if not manifest:
                        manifest = self._manifest(owner, reset_id, archive)
                    self._phase(owner, reset_id, "staging", manifest=manifest)
                    for item in manifest:
                        if item.get("identity", {}).get("version") != 2:
                            raise WorkspaceResetError("reset_file_identity_missing")
                        if item["state"] == "pending":
                            self._stage_item(item)
                            item["state"] = "staged"
                            self._phase(owner, reset_id, "staging", manifest=manifest)
                        else:
                            self._source_absent(item)
                            self.files.validate(item["staged"], item["identity"], staged=True)
                    archive = archive or self._archive_enabled()
                    with self._db(True) as db:
                        counts = self._counts(db, owner)
                        if archive:
                            # Same transaction as the delete: either every row is archived
                            # and removed, or nothing changes and the reset can be retried.
                            copied = copy_owner_rows(db, owner, reset_id, self._tables(db))
                            if copied != counts:
                                raise WorkspaceResetError("reset_archive_incomplete")
                            record_archive(
                                db,
                                owner,
                                reset_id,
                                from_epoch=row["from_epoch"],
                                to_epoch=row["to_epoch"],
                                archived_at=_now(),
                                counts=counts,
                                files=self._archived_files(manifest),
                            )
                        for table in self._tables(db):
                            db.execute(f"DELETE FROM {table} WHERE owner=?", (owner,))
                        db.execute(
                            """UPDATE workspace_resets SET phase='cleanup_pending',
                            counts_json=?,file_manifest_json=?,error_code=NULL,mode=?
                            WHERE owner=? AND reset_id=?""",
                            (
                                _json(counts),
                                _json(manifest),
                                "archive" if archive else row["mode"],
                                owner,
                                reset_id,
                            ),
                        )
                        db.execute(
                            "UPDATE workspace_control SET phase='cleanup_pending' WHERE owner=?",
                            (owner,),
                        )
                else:
                    manifest = json.loads(row["file_manifest_json"])
                if archive:
                    self._finish_archive(owner, reset_id, row, manifest)
                    self.registry.open(owner, row["to_epoch"])
                    return
                for item in manifest:
                    self._source_absent(item)
                    if item["state"] not in {"deleting", "deleted"}:
                        self.files.validate(item["staged"], item["identity"], staged=True)
                        item["state"] = "deleting"
                        self._phase(owner, reset_id, "cleanup_pending", manifest=manifest)
                    if item["state"] == "deleted":
                        if self.files.validate(
                            item["staged"],
                            item["identity"],
                            staged=True,
                            deleting=True,
                            absent=True,
                        ):
                            raise WorkspaceResetError("reset_deleted_object_reappeared")
                    else:
                        self._purge_item(item)
                    item["state"] = "deleted"
                    self._phase(owner, reset_id, "cleanup_pending", manifest=manifest)
                self._phase(owner, reset_id, "complete", manifest=manifest)
                self.registry.open(owner, row["to_epoch"])
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # Never expose provider errors, paths, payloads, or credentials.
                with self._db() as db:
                    current = self._find(db, owner, reset_id)["phase"]
                self._phase(
                    owner,
                    reset_id,
                    "cleanup_pending" if current == "cleanup_pending" else "blocked_files",
                    error=error.code
                    if isinstance(error, WorkspaceResetError)
                    else "reset_cleanup_incomplete",
                )

    @staticmethod
    def _archived_files(manifest):
        return [
            {"source": item["source"], "archived": item["staged"]}
            for item in manifest
            if item.get("state") != "deleted"
        ]

    def _finish_archive(self, owner, reset_id, row, manifest):
        """Moved files stay where staging put them; nothing is purged.

        A reset confirmed as a delete before this release may already have removed its rows
        (cleanup_pending): keep whatever files are still staged (a purge that was interrupted
        may have left part of one) and say rows were not archived."""
        for item in manifest:
            if item.get("state") != "deleted":
                item["state"] = "archived"
        with self._db(True) as db:
            if row["phase"] == "cleanup_pending" and row["mode"] != "archive":
                record_archive(
                    db,
                    owner,
                    reset_id,
                    from_epoch=row["from_epoch"],
                    to_epoch=row["to_epoch"],
                    archived_at=_now(),
                    counts={},
                    files=self._archived_files(manifest),
                    rows_archived=False,
                )
            db.execute(
                "UPDATE workspace_resets SET mode='archive' WHERE owner=? AND reset_id=?",
                (owner, reset_id),
            )
        self._phase(owner, reset_id, "complete", manifest=manifest)

    async def shutdown(self):
        tasks = set(self.tasks.values()) | set(self.quiesce_tasks.values())
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=self.drain_timeout)
        else:
            pending = set()
        if pending or self.registry.owners():
            raise WorkspaceResetError("workspace_shutdown_incomplete")
        self._write_runtime_marker(clean=True)
        self.close()

    def close(self):
        if any(not task.done() for task in (*self.tasks.values(), *self.quiesce_tasks.values())):
            raise WorkspaceResetError("workspace_shutdown_incomplete")
        if self.files is not None:
            self.files.close()
            self.files = None
        if self._lock_fd is not None:
            self._runtime_lock.close()
            self._lock_fd = None

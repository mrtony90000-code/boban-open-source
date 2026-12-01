"""第二阶段：中控 + 工作进程。

Off unless the setting ``live_workers_enabled`` is true; with it off nothing in this module is
constructed and the single-process behaviour is unchanged (no new tables either).

Roles:

- 中控 (controller, ``run_entertainment.py --serve``): admission (on air, preparation,
  portrait, capacity, maintenance gate), the assignment table, and forwarding every
  session-scoped runtime request to the worker that runs the session.
- 工作进程 (worker, ``run_entertainment.py --worker w1``): runs the sessions assigned to it
  (capture, events, ASR, advice, audience, voiceprint) with the very same LiveController code,
  answers the forwarded requests, and sends a heartbeat every 2 seconds.

Interfaces are HTTP with an HMAC signature (key derived from the product DB secret), so a worker
on another machine only needs another storage layer later.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import contextvars
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

log = logging.getLogger(__name__)

# Internal interface version: the controller only assigns to workers reporting the same one.
INTERNAL_VERSION = "p2.1"
WORKER_ID = re.compile(r"w[1-8]")
HEARTBEAT_SECONDS = 2.0
# A worker is eligible for new sessions only with a heartbeat this recent.
FRESH_SECONDS = 6.0
# Step 1 (no takeover yet): a worker silent this long has its sessions marked interrupted.
ORPHAN_SECONDS = 15.0
# A running assignment missing from the worker's report is ended only when it is older than
# this (the report may have been collected before the start reached the worker).
REPORT_GRACE_SECONDS = 15.0
# A start queues behind the owner lock on the worker, as in the single process (a reconnect
# of another account of the workspace may hold it ~35 s); failover only on transport errors.
START_TIMEOUT_SECONDS = 45.0
CALL_TIMEOUT_SECONDS = 30.0
RECONNECT_TIMEOUT_SECONDS = 75.0
# A worker whose pid is still alive on this host is "hung", not gone: wait this long first.
HUNG_SECONDS = 60.0
# Review #3 (self-stop, minimal): a worker that has had no answer from the controller this long
# lets go of its sessions (no writes), so a lost worker never runs captures on its own.
SELF_STOP_SECONDS = 60.0
# Step 4 (takeover on): the controller moves a silent worker's sessions after ORPHAN_SECONDS
# (process gone) or TAKEOVER_HUNG_SECONDS (process hung), so a worker cut off from the
# controller must have let go before that: it stops alone after SELF_STOP_TAKEOVER_SECONDS,
# or PLANNED_RESTART_SECONDS while the controller announced its own restart.
TAKEOVER_HUNG_SECONDS = 30.0
SELF_STOP_TAKEOVER_SECONDS = 20.0
PLANNED_RESTART_SECONDS = 90.0
# Sessions whose worker is gone are moved at most this many per second (the data
# service allows 10 calls a second; a move costs one or two room lookups).
TAKEOVER_PER_SECOND = 5
# A session that found no worker to move to for this long is ended (interrupted).
MOVING_LIMIT_SECONDS = 120.0
# Moves run this many at a time (each waits for a room lookup on the new worker).
MOVE_PARALLEL = 8
# After a worker refused a move (e.g. the room lookup failed), wait this long before retrying.
MOVE_RETRY_SECONDS = 10.0
# Rolling handover (planned moves of a drained worker): the new worker answers the takeover
# once the session runs there with interactions connected, waiting at most this long (it then
# reports "connected" in its heartbeat); the source and prepare calls are bounded too.
HANDOVER_CONNECT_SECONDS = 15.0
HANDOVER_ROOM_TIMEOUT_SECONDS = 5.0
PREPARE_TIMEOUT_SECONDS = 20.0
# A handover answered as not connected is closed as ``unconfirmed`` this long after the
# new worker's own wait (it is then reported, never waited for).
HANDOVER_CONFIRM_MARGIN_SECONDS = 30.0
# Finished handover records stay visible in the operations view this long.
HANDOVER_KEEP_SECONDS = 600.0
HANDOVER_PENDING = ("preparing", "switching", "connecting", "failed")
# Hung worker processes (same host) get SIGTERM, then SIGKILL this much later.
KILL_GRACE_SECONDS = 10.0
# Reaper rounds whose own sleep overshot this much are skipped (the controller was stalled,
# so silence says nothing about the workers).
REAPER_STALL_SECONDS = 4.0
VIEW_TIMEOUT_SECONDS = 8.0
SIGNATURE_WINDOW_SECONDS = 30.0
DEFAULT_CAPACITY = 10
# a worker whose event loop lags more than this gets no new sessions.
DEFAULT_MAX_LAG_MS = 1000
LIVE_ACTIVE = ("connecting", "running", "reconnecting")


def enabled(settings) -> bool:
    return (settings or {}).get("live_workers_enabled") is True


def port_for(worker_id: str) -> int:
    """Fixed numbering (w1→8901 … w8→8908) keeps the Caddy routes static."""
    if not WORKER_ID.fullmatch(worker_id or ""):
        raise ValueError("worker_id_invalid")
    return 8900 + int(worker_id[1:])


def max_lag_ms(settings) -> float:
    try:
        value = float((settings or {}).get("live_worker_max_lag_ms", DEFAULT_MAX_LAG_MS))
    except (TypeError, ValueError):
        return DEFAULT_MAX_LAG_MS
    return min(max(value, 50.0), 60000.0) if value == value else DEFAULT_MAX_LAG_MS


def takeover_enabled(settings) -> bool:
    return enabled(settings) and (settings or {}).get("live_worker_takeover_enabled") is True


def capacity(settings) -> int:
    try:
        value = int((settings or {}).get("live_worker_capacity", DEFAULT_CAPACITY))
    except (TypeError, ValueError):
        return DEFAULT_CAPACITY
    return min(max(value, 1), 64)


# ---- locks (control lock + work locks) --------------------------------------
class WorkerLock:
    """Exclusive per worker id (no id runs twice) plus a shared lock among all workers.

    The controller keeps the existing exclusive ``.workspace-runtime.lock`` (the control lock).
    Offline tools that need every process gone take ``.workspace-workers.lock`` exclusively.
    """

    def __init__(self, root: Path, worker_id: str):
        if not WORKER_ID.fullmatch(worker_id or ""):
            raise ValueError("worker_id_invalid")
        root = Path(root)
        if not root.is_absolute() or root != root.resolve():
            raise ValueError("workspace_runtime_root_invalid")
        self.fds = []
        try:
            for name, mode in (
                (".workspace-workers.lock", fcntl.LOCK_SH),
                (f".workspace-worker-{worker_id}.lock", fcntl.LOCK_EX),
            ):
                parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    fd = os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                finally:
                    os.close(parent)
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                except OSError:
                    os.close(fd)
                    raise RuntimeError("live_worker_already_running") from None
                self.fds.append(fd)
        except BaseException:
            self.close()
            raise

    def close(self):
        while self.fds:
            fd = self.fds.pop()
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


# ---- signatures --------------------------------------------------------------------------
class InternalAuth:
    """HMAC over (time, method, path?query, owner, body digest). Loopback or private network
    only; the key is derived from the product DB secret and never leaves the processes."""

    TS, SIG, OWNER = "x-boban-internal-ts", "x-boban-internal-sig", "x-boban-internal-owner"

    def __init__(self, secret: str, *, clock=time.time):
        self.key = hmac.new(secret.encode(), b"boban-live-internal-v1", hashlib.sha256).digest()
        self.clock = clock

    def _mac(self, ts, method, target, owner, body):
        digest = hashlib.sha256(body or b"").hexdigest()
        message = "\n".join((ts, method.upper(), target, owner or "", digest)).encode()
        return hmac.new(self.key, message, hashlib.sha256).hexdigest()

    def headers(self, method, target, owner=None, body=b""):
        ts = str(int(self.clock()))
        headers = {self.TS: ts, self.SIG: self._mac(ts, method, target, owner, body)}
        if owner:
            headers[self.OWNER] = owner
        return headers

    def plausible(self, headers):
        """Cheap check before reading a body: fresh timestamp and a signature-shaped value."""
        ts, sig = headers.get(self.TS) or "", headers.get(self.SIG) or ""
        return bool(
            re.fullmatch(r"[0-9]{1,12}", ts)
            and re.fullmatch(r"[0-9a-f]{64}", sig)
            and abs(self.clock() - int(ts)) <= SIGNATURE_WINDOW_SECONDS
        )

    def verify(self, headers, method, target, body=b""):
        """(valid, owner or None). ``headers`` is any case-insensitive mapping."""
        ts, sig = headers.get(self.TS), headers.get(self.SIG)
        owner = headers.get(self.OWNER) or None
        if not ts or not sig or not re.fullmatch(r"[0-9]{1,12}", ts):
            return False, None
        if abs(self.clock() - int(ts)) > SIGNATURE_WINDOW_SECONDS:
            return False, None
        expected = self._mac(ts, method, target, owner, body)
        return hmac.compare_digest(expected, sig), owner


# ---- step 3: pages talk to the worker directly --------------------------------
DIRECT_PREFIX = re.compile(r"/api/entertainment/live/w/(w[1-8])/([0-9a-f]{32})(/.*)?")
# What a page may ask a worker directly: the poll, picture slices and the playback queries,
# and the doorbell (a short event stream, view token in the header like the poll).
DIRECT_REST = re.compile(r"(?:|/media/[^/]+|/playback(?:/fallback|/report)?|/doorbell)")
VIEW_TOKEN_SECONDS = 600
VIEW_TOKEN_BUCKET = 300
# Picture addresses carry their token in the URL (a player cannot add headers) and must stay
# the same for the whole session, so the media token lives past the two-hour protection.
MEDIA_TOKEN_SECONDS = 3 * 3600
TOKEN_HEADER = "x-live-view-token"
DIRECT_BODY_LIMIT = 16 * 1024
# On a worker, how the session view should carry its route (the worker never renews a
# page's view token, so a token still expires and the page then asks the controller, which
# checks the login again): ("mint",) for a request the controller forwarded (login checked
# there), ("echo", token) for a page's direct request, None for everything else.
ROUTE_MODE: contextvars.ContextVar = contextvars.ContextVar("live_route_mode", default=None)


def direct_enabled(settings) -> bool:
    return enabled(settings) and (settings or {}).get("live_direct_routes_enabled") is True


class ViewTokens:
    """Short signed capabilities for one session (owner, sid, term, scope, expiry)."""

    def __init__(self, secret: str, *, clock=time.time):
        self.key = hmac.new(secret.encode(), b"boban-live-view-v1", hashlib.sha256).digest()
        self.clock = clock

    def _sign(self, body: bytes) -> str:
        return hmac.new(self.key, body, hashlib.sha256).hexdigest()[:40]

    def mint(self, owner, sid, term, scope="view"):
        now = self.clock()
        if scope == "media":
            expires = int(now) + MEDIA_TOKEN_SECONDS
            expires -= expires % 3600  # stable for an hour: the address does not churn
            expires += 3600
        else:
            # Bucketed so a page polling every 1.5 s gets the same token for minutes.
            expires = int(now // VIEW_TOKEN_BUCKET + 1) * VIEW_TOKEN_BUCKET + VIEW_TOKEN_SECONDS
        body = json.dumps(
            {"o": owner, "s": sid, "t": int(term), "c": scope, "e": expires},
            separators=(",", ":"),
        ).encode()
        encoded = base64.urlsafe_b64encode(body).decode().rstrip("=")
        return encoded + "." + self._sign(body)

    def verify(self, token, sid):
        """{"owner", "term", "scope"} for a valid unexpired token of ``sid``, else None."""
        if not isinstance(token, str) or len(token) > 512 or "." not in token:
            return None
        encoded, mac = token.rsplit(".", 1)
        try:
            body = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
            data = json.loads(body)
        except (ValueError, TypeError):
            return None
        if not hmac.compare_digest(self._sign(body), mac) or not isinstance(data, dict):
            return None
        if data.get("s") != sid or not isinstance(data.get("e"), int) or data["e"] < self.clock():
            return None
        if not isinstance(data.get("o"), str) or not isinstance(data.get("t"), int):
            return None
        return {"owner": data["o"], "term": data["t"], "scope": data.get("c")}


def route_fields(tokens, worker_id, owner, sid, term, *, echo=None):
    """Session fields that let the page poll the worker directly (step 3). ``echo``: the
    page's own view token, handed back unchanged (no new media token either)."""
    if echo is not None:
        return {"route_base": f"/api/entertainment/live/w/{worker_id}", "view_token": echo}
    return {
        "route_base": f"/api/entertainment/live/w/{worker_id}",
        "view_token": tokens.mint(owner, sid, term),
        "media_token": tokens.mint(owner, sid, term, "media"),
    }


def target_of(path: str, query: str | bytes | None) -> str:
    if isinstance(query, bytes):
        query = query.decode("latin-1")
    return path + ("?" + query if query else "")


# ---- tables ------------------------------------------------------------------
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS live_workers(
        worker_id TEXT PRIMARY KEY, host TEXT NOT NULL, port INTEGER NOT NULL, pid INTEGER,
        boot_id TEXT NOT NULL, started_at TEXT, version TEXT, heartbeat_at REAL NOT NULL,
        state TEXT NOT NULL, sessions INTEGER NOT NULL DEFAULT 0,
        capacity INTEGER NOT NULL DEFAULT 0, loop_lag_ms_p95 REAL, main_cpu REAL, rss_mb REAL,
        stats TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS live_assignments(
        sid TEXT PRIMARY KEY, owner TEXT NOT NULL, account_id TEXT NOT NULL,
        worker_id TEXT NOT NULL, worker_boot TEXT NOT NULL, term INTEGER NOT NULL,
        assigned_at REAL NOT NULL, state TEXT NOT NULL, updated_at REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS live_assignments_worker ON live_assignments(state, worker_id)",
    "CREATE INDEX IF NOT EXISTS live_assignments_owner ON live_assignments(state, owner)",
)
# Columns added after the first release of these tables (step 4).
LATER_COLUMNS = (
    ("live_workers", "drain", "INTEGER NOT NULL DEFAULT 0"),
    ("live_assignments", "moving_since", "REAL"),
)
# moving: reserved for takeover (step 4); counted like running for capacity.
HELD = ("running", "moving")


class WorkerTable:
    """Control-plane rows. Own connection: not owner data, so no workspace lease applies."""

    def __init__(self, path: Path, *, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        with self.write() as db:
            for statement in SCHEMA:
                db.execute(statement)
            for table, column, kind in LATER_COLUMNS:
                if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")

    @contextmanager
    def read(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=15000")
            yield db
        finally:
            db.close()

    @contextmanager
    def write(self):
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=15000")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")
        finally:
            db.close()

    # workers
    def heartbeat(self, info):
        stats = info.get("stats") if isinstance(info.get("stats"), dict) else {}
        with self.write() as db:
            db.execute(
                "INSERT INTO live_workers(worker_id,host,port,pid,boot_id,started_at,version,"
                "heartbeat_at,state,sessions,capacity,loop_lag_ms_p95,main_cpu,rss_mb,stats) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(worker_id) DO UPDATE SET "
                "host=excluded.host,port=excluded.port,pid=excluded.pid,boot_id=excluded.boot_id,"
                "started_at=excluded.started_at,version=excluded.version,"
                "heartbeat_at=excluded.heartbeat_at,state=excluded.state,"
                "sessions=excluded.sessions,capacity=excluded.capacity,"
                "loop_lag_ms_p95=excluded.loop_lag_ms_p95,main_cpu=excluded.main_cpu,"
                "rss_mb=excluded.rss_mb,stats=excluded.stats",
                (
                    info["worker_id"],
                    info["host"],
                    int(info["port"]),
                    info.get("pid"),
                    info["boot_id"],
                    info.get("started_at"),
                    info.get("version"),
                    self.clock(),
                    info.get("state") or "up",
                    len(info.get("sessions") or ()),
                    int(info.get("capacity") or 0),
                    info.get("loop_lag_ms_p95"),
                    info.get("main_cpu"),
                    info.get("rss_mb"),
                    json.dumps(stats, separators=(",", ":")),
                ),
            )

    def workers(self):
        with self.read() as db:
            rows = db.execute("SELECT * FROM live_workers ORDER BY worker_id").fetchall()
        return [{**dict(row), "stats": json.loads(row["stats"] or "{}")} for row in rows]

    def worker(self, worker_id):
        return next((w for w in self.workers() if w["worker_id"] == worker_id), None)

    def set_drain(self, worker_id, drain):
        with self.write() as db:
            return (
                db.execute(
                    "UPDATE live_workers SET drain=? WHERE worker_id=?",
                    (int(bool(drain)), worker_id),
                ).rowcount
                > 0
            )

    def mark_moving(self, sid, term):
        """The holder of ``sid`` (at ``term``) is gone: the session waits for a new worker.
        Only that exact holding row changes (step 4 review: a stale row moves nothing). The
        two-minute clock starts when a running session starts waiting, never earlier."""
        now = self.clock()
        with self.write() as db:
            return (
                db.execute(
                    "UPDATE live_assignments SET updated_at=?,moving_since=CASE WHEN "
                    "state='running' THEN ? ELSE COALESCE(moving_since,?) END,state='moving' "
                    "WHERE sid=? AND term=? AND state IN ('running','moving')",
                    (now, now, now, sid, term),
                ).rowcount
                > 0
            )

    def reassign(self, sid, term, worker):
        """Next term on ``worker`` for a waiting session still at ``term`` (the row stays
        ``moving`` until the worker confirms). None when someone else changed it meanwhile."""
        with self.write() as db:
            changed = db.execute(
                "UPDATE live_assignments SET worker_id=?,worker_boot=?,term=term+1,"
                "assigned_at=?,updated_at=? WHERE sid=? AND term=? AND state='moving'",
                (worker["worker_id"], worker["boot_id"], self.clock(), self.clock(), sid, term),
            ).rowcount
        return term + 1 if changed else None

    def settled(self, sid, term):
        """A move finished: the session runs again at ``term``."""
        with self.write() as db:
            return (
                db.execute(
                    "UPDATE live_assignments SET state='running',moving_since=NULL,updated_at=? "
                    "WHERE sid=? AND term=? AND state='moving'",
                    (self.clock(), sid, term),
                ).rowcount
                > 0
            )

    def reopen(self, sid, term, state):
        """Undo an ``end`` whose follow-up failed, so the reaper looks at it again."""
        with self.write() as db:
            db.execute(
                "UPDATE live_assignments SET state=?,updated_at=? "
                "WHERE sid=? AND term=? AND state='ended'",
                (state, self.clock(), sid, term),
            )

    def mark_worker(self, worker_id, state):
        with self.write() as db:
            db.execute("UPDATE live_workers SET state=? WHERE worker_id=?", (state, worker_id))

    def assign(self, sid, owner, account_id, worker):
        """New assignment for a just created session (term 1), or the next term."""
        at = self.clock()
        with self.write() as db:
            row = db.execute("SELECT term FROM live_assignments WHERE sid=?", (sid,)).fetchone()
            term = (row["term"] if row else 0) + 1
            db.execute(
                "INSERT INTO live_assignments(sid,owner,account_id,worker_id,worker_boot,term,"
                "assigned_at,state,updated_at) VALUES(?,?,?,?,?,?,?,'running',?) "
                "ON CONFLICT(sid) DO UPDATE SET worker_id=excluded.worker_id,"
                "worker_boot=excluded.worker_boot,term=excluded.term,"
                "assigned_at=excluded.assigned_at,state='running',updated_at=excluded.updated_at",
                (sid, owner, account_id, worker["worker_id"], worker["boot_id"], term, at, at),
            )
        return term

    def end(self, sid, *, worker_id=None, term=None, state=None):
        """Mark ended; with worker/term/state only if that is still the holding. True if changed."""
        sql = (
            "UPDATE live_assignments SET state='ended',updated_at=? WHERE sid=? AND state!='ended'"
        )
        args = [self.clock(), sid]
        if state is not None:
            sql += " AND state=?"
            args.append(state)
        if worker_id is not None:
            sql += " AND worker_id=?"
            args.append(worker_id)
        if term is not None:
            sql += " AND term=?"
            args.append(term)
        with self.write() as db:
            return db.execute(sql, args).rowcount > 0

    def get(self, sid):
        with self.read() as db:
            row = db.execute("SELECT * FROM live_assignments WHERE sid=?", (sid,)).fetchone()
        return dict(row) if row else None

    def held(self, *, owner=None, worker_id=None):
        sql = f"SELECT * FROM live_assignments WHERE state IN ({','.join('?' * len(HELD))})"
        args = list(HELD)
        if owner is not None:
            sql += " AND owner=?"
            args.append(owner)
        if worker_id is not None:
            sql += " AND worker_id=?"
            args.append(worker_id)
        with self.read() as db:
            return [dict(row) for row in db.execute(sql + " ORDER BY assigned_at", args)]

    def held_count(self):
        with self.read() as db:
            return db.execute(
                f"SELECT count(*) FROM live_assignments WHERE state IN "
                f"({','.join('?' * len(HELD))})",
                HELD,
            ).fetchone()[0]


# ---- controller side -----------------------------------------------------------------------
class WorkerUnavailable(Exception):
    pass


def unavailable_error():
    from .service import ServiceError

    # Neutral wording only (前端不露服务商 / 不暴露工作进程).
    return ServiceError("live_worker_unavailable", "服务器正在维护，请稍后再开始。", 503)


class WorkerDispatch:
    """Controller half: choose a worker, keep the assignment table, forward requests."""

    def __init__(self, live, store, settings, *, client_factory=None, clock=time.time):
        import httpx

        self.live, self.store, self.settings = live, store, settings
        self.clock = clock
        self.table = WorkerTable(store.path, clock=clock)
        self.auth = InternalAuth(store.secret())
        self.tokens = ViewTokens(store.secret())
        self.started = clock()
        self.client = (client_factory or httpx.AsyncClient)(
            timeout=CALL_TIMEOUT_SECONDS, trust_env=False
        )
        self.reaper = None
        self.forwarded = collections.Counter()  # internal monitoring
        self.planned_until = None  # monotonic end of an announced controller restart
        self.killing = {}  # worker_id -> (pid, monotonic SIGTERM time)
        self.moving_now = set()  # sids being moved right now (reaper, heartbeat, drain)
        self.background = set()
        self.retry_at = {}  # sid -> monotonic time before which no new move is tried
        self.pace_lock = asyncio.Lock()
        self.next_move = 0.0
        self.move_slots = asyncio.Semaphore(MOVE_PARALLEL)
        # Rolling handover: sid -> {from, to, term, state, gap_ms, room, prepared, at}. A
        # rolling release restarts a drained worker only once every session it handed over
        # runs on its new worker with interactions connected (or has ended). Changed only on
        # the controller's event loop (``self.loop``; the heartbeat hands its part over).
        self.handovers = {}
        self.reserved = collections.Counter()  # worker_id -> slots reserved by moves under way
        self.loop = None

    # selection
    def capacity(self):
        return capacity(self.settings)

    def draining_workers(self, owner, account_id):
        """Workers still tearing down a capture of this account (heartbeat ``draining``).

        A new start of that account must wait for them, as in the single process; the worker
        that runs the old capture checks it exactly, so the start goes there.
        """
        now = self.clock()
        return {
            w["worker_id"]
            for w in self.table.workers()
            if now - w["heartbeat_at"] <= ORPHAN_SECONDS
            and [owner, account_id] in (w["stats"].get("draining") or [])
        }

    def qualifies(self, worker, held, *, now, ignore_drain=False):
        """May take a session now (``candidates``); ``ignore_drain``: would, once undrained."""
        cap = self.capacity()
        lag_limit = max_lag_ms(self.settings)
        return bool(
            worker["state"] == "up"
            and (ignore_drain or not worker.get("drain"))
            and now - worker["heartbeat_at"] <= FRESH_SECONDS
            and worker["version"] == INTERNAL_VERSION
            and (worker["loop_lag_ms_p95"] is None or worker["loop_lag_ms_p95"] <= lag_limit)
            and held[worker["worker_id"]] < min(cap, worker["capacity"] or cap)
        )

    def load(self):
        """Held sessions per worker plus the slots reserved by moves under way (a move
        reserves its target before its first await, so parallel moves never overfill one)."""
        return collections.Counter(a["worker_id"] for a in self.table.held()) + self.reserved

    def reserve(self, worker_id):
        """Reserve one slot on ``worker_id`` if it still qualifies with every held session and
        reservation counted (no await between the check and the count). True if reserved."""
        worker = self.table.worker(worker_id)
        if worker is None or not self.qualifies(worker, self.load(), now=self.clock()):
            return False
        self.reserved[worker_id] += 1
        return True

    def unreserve(self, worker_id):
        self.reserved[worker_id] -= 1
        if self.reserved[worker_id] <= 0:
            del self.reserved[worker_id]

    def candidates(self, *, owner=None):
        now = self.clock()
        held = self.load()
        mine = (
            collections.Counter(a["worker_id"] for a in self.table.held(owner=owner))
            if owner
            else {}
        )
        eligible = [w for w in self.table.workers() if self.qualifies(w, held, now=now)]
        eligible.sort(
            key=lambda w: (
                mine.get(w["worker_id"], 0),  # spread one workspace's two sessions
                w["loop_lag_ms_p95"] if w["loop_lag_ms_p95"] is not None else 0,
                held[w["worker_id"]],
                w["worker_id"],
            )
        )
        return eligible

    def base_url(self, worker):
        return f"http://{worker['host']}:{int(worker['port'])}"

    async def call(self, worker, method, path, *, owner=None, payload=None, timeout=None):
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        headers = self.auth.headers(method, path, owner, body)
        if payload is not None:
            headers["content-type"] = "application/json"
        return await self.client.request(
            method,
            self.base_url(worker) + path,
            content=body or None,
            headers=headers,
            timeout=timeout or CALL_TIMEOUT_SECONDS,
        )

    def held_count(self):
        return self.table.held_count()

    def running_sids(self, owner):
        return {row["sid"] for row in self.table.held(owner=owner)}

    def account_sids(self, owner, account_id):
        return {
            row["sid"] for row in self.table.held(owner=owner) if row["account_id"] == account_id
        }

    def closing_sids(self, owner):
        """Sessions whose end-of-session work still runs in a worker (heartbeat ``closing``)."""
        now = self.clock()
        return {
            sid
            for w in self.table.workers()
            if not self.gone(w) and now - w["heartbeat_at"] <= ORPHAN_SECONDS
            for who, sid in (w["stats"].get("closing") or [])
            if who == owner
        }

    def closing(self, owner, sid):
        return sid in self.closing_sids(owner)

    def route(self, sid):
        """The worker row running ``sid`` (held assignment), else None."""
        assignment = self.table.get(sid)
        if not assignment or assignment["state"] not in HELD:
            return None, assignment
        return self.table.worker(assignment["worker_id"]), assignment

    async def start(self, owner, value, room, *, room_age, advice_enabled, lease_epoch):
        """Assign and start on a worker. Raises WorkerUnavailable."""
        sid = value["id"]
        tried = set()
        draining = self.draining_workers(owner, value["account_id"])
        for _ in range(2):
            choices = [w for w in self.candidates(owner=owner) if w["worker_id"] not in tried]
            if draining:
                choices = [w for w in choices if w["worker_id"] in draining]
                if not choices and not tried:
                    from .service import ServiceError

                    raise ServiceError(
                        "live_media_cleanup_pending",
                        "上一段画面还在收尾，请过几秒再试一次。",
                        409,
                    )
            if not choices:
                break
            worker = choices[0]
            tried.add(worker["worker_id"])
            term = self.table.assign(sid, owner, value["account_id"], worker)
            payload = {
                "sid": sid,
                "term": term,
                "workspace_epoch": lease_epoch,
                "room": room,
                "room_age": room_age,
                "advice_enabled": advice_enabled,
            }
            try:
                response = await self.call(
                    worker,
                    "POST",
                    "/internal/live/start",
                    owner=owner,
                    payload=payload,
                    timeout=START_TIMEOUT_SECONDS,
                )
            except Exception as error:  # noqa: BLE001 - transport errors: try the next one
                log.warning(
                    "live worker start failed worker=%s sid=%s: %s",
                    worker["worker_id"],
                    sid[:8],
                    type(error).__name__,
                )
                self.table.end(sid, worker_id=worker["worker_id"], term=term)
                await self.release_quietly(worker, owner, sid, term)
                continue
            if response.status_code == 200:
                return worker["worker_id"]
            self.table.end(sid, worker_id=worker["worker_id"], term=term)
            if _code(response) == "live_worker_not_holder":
                break  # the assignment was ended meanwhile (a stop): do not start elsewhere
            error = _service_error_from(response)
            if error is not None:
                raise error  # the worker's own refusal (e.g. capture still draining)
            await self.release_quietly(worker, owner, sid, term)
        raise WorkerUnavailable()

    async def release_quietly(self, worker, owner, sid, term):
        """A start whose answer was lost may still have launched: tell it to let go."""
        try:
            await self.call(
                worker,
                "POST",
                "/internal/live/release",
                owner=owner,
                payload={"sid": sid, "term": term},
                timeout=3,
            )
        except Exception:  # noqa: BLE001 - the heartbeat reconcile releases it otherwise
            pass

    async def session_call(self, owner, sid, path, payload, *, timeout=None, end_waiting=False):
        """POST an internal session action to the worker that holds ``sid``.

        Returns the decoded answer, or None when no worker holds this session (the caller
        then handles it locally). A route that went stale while the call was on its way
        (the session moved) is followed once to the new holder.
        """
        worker, assignment = self.route(sid)
        for _ in range(2):
            if assignment is None or assignment["state"] not in HELD:
                return None
            if assignment["state"] == "moving" and sid not in self.moving_now:
                if not end_waiting:
                    # Waiting for a worker: it carries on by itself once one is free. Only a
                    # stop ends it here (2nd review: a reconnect must never end the session).
                    raise _action_unavailable()
                # Waiting for a worker, no move under way: nobody runs it, so the streamer's
                # stop is answered here (step 4 review: no 503 for up to 2 minutes).
                if self.table.end(sid, term=assignment["term"], state="moving"):
                    return None
                assignment = self.table.get(sid)  # it changed meanwhile: look again
                worker = self.table.worker(assignment["worker_id"]) if assignment else None
                continue
            if worker is None:
                raise unavailable_error()
            try:
                response = await self.call(
                    worker,
                    "POST",
                    path,
                    owner=owner,
                    payload={**payload, "sid": sid, "term": assignment["term"]},
                    timeout=timeout,
                )
            except Exception:  # noqa: BLE001
                raise _action_unavailable() from None
            if response.status_code == 200:
                return response.json()
            if response.status_code == 409 and _code(response) == "live_worker_not_holder":
                current = self.table.get(sid)
                if current and current["state"] in HELD and current["term"] != assignment["term"]:
                    # Moved meanwhile: ask the new holder (from the row just read).
                    assignment, worker = current, self.table.worker(current["worker_id"])
                    continue
                if current and current["state"] in HELD:
                    raise _action_unavailable()  # being moved right now
                return None  # ended: handle it here
            error = _service_error_from(response)
            if error is not None:
                raise error
            raise _action_unavailable()
        raise _action_unavailable()

    async def stop(self, owner, sid, reason):
        result = await self.session_call(
            owner, sid, "/internal/live/stop", {"reason": reason}, end_waiting=True
        )
        if result is not None:
            self.table.end(sid)
        return result

    async def reconnect(self, owner, sid):
        return await self.session_call(
            owner, sid, "/internal/live/reconnect", {}, timeout=RECONNECT_TIMEOUT_SECONDS
        )

    async def broadcast(self, path, *, owner=None, payload=None, timeout=10.0, every=False):
        """POST to every fresh worker (``every``: every worker not known to be gone);
        returns {worker_id: decoded answer or None}."""
        now = self.clock()
        workers = [
            w
            for w in self.table.workers()
            if (every and not self.gone(w))
            or (w["state"] != "down" and now - w["heartbeat_at"] <= ORPHAN_SECONDS)
        ]

        async def one(worker):
            try:
                response = await self.call(
                    worker, "POST", path, owner=owner, payload=payload or {}, timeout=timeout
                )
                return response.json() if response.status_code == 200 else None
            except Exception:  # noqa: BLE001
                return None

        answers = await asyncio.gather(*(one(w) for w in workers))
        return {w["worker_id"]: answer for w, answer in zip(workers, answers, strict=True)}

    async def quiesce_owner(self, owner):
        """Workspace reset / identity change: every worker drops this owner's sessions.

        The workers only cancel and forget (their writes are fenced by the reset anyway); the
        controller's own quiesce then finishes the rows under the reset scope.
        """
        answers = await self.broadcast(
            "/internal/owners/quiesce", owner=owner, payload={}, timeout=60.0, every=True
        )
        failed = [worker for worker, answer in answers.items() if answer is None]
        if failed:
            # continue only when every worker confirmed (the reset retries).
            from .workspace_reset import WorkspaceResetError

            log.warning("live worker quiesce unanswered workers=%s", ",".join(failed))
            raise WorkspaceResetError(
                "reset_drain_timeout", "任务还在停止中，原来的资料都还在，请重试。"
            )
        for row in self.table.held(owner=owner):
            self.table.end(row["sid"])
        return answers

    async def counts(self):
        """Release maintenance: what the workers still run (unreachable counts as busy)."""
        totals = {"live_tasks": 0, "capture_resources": 0, "workers_unreachable": 0}
        answers = await self.broadcast("/internal/status", payload={}, timeout=5.0)
        for answer in answers.values():
            if answer is None:
                totals["workers_unreachable"] += 1
                continue
            totals["live_tasks"] += int(answer.get("live_tasks") or 0)
            totals["capture_resources"] += int(answer.get("capture_resources") or 0)
        return totals

    async def forward(self, request, worker, *, body=None, timeout=VIEW_TIMEOUT_SECONDS):
        """Proxy one already authenticated page request to ``worker`` (same path)."""
        from fastapi.responses import Response

        path = request.url.path
        target = target_of(path, request.url.query)
        raw = body if body is not None else await request.body()
        headers = self.auth.headers(request.method, target, request.state.owner, raw)
        for name in ("content-type", "x-workspace-epoch", "x-request-id"):
            if request.headers.get(name) is not None:
                headers[name] = request.headers[name]
        trace = getattr(request.state, "trace_id", None)
        if trace and "x-request-id" not in headers:
            headers["x-request-id"] = trace
        response = await self.client.request(
            request.method,
            self.base_url(worker) + target,
            content=raw or None,
            headers=headers,
            timeout=timeout,
        )
        self.forwarded[request.method + " " + _route_kind(path)] += 1
        keep = {
            name: value
            for name, value in response.headers.items()
            if name.lower() in {"content-type", "x-live-start-attempt"}
        }
        return Response(response.content, status_code=response.status_code, headers=keep)

    # heartbeat + reconcile
    def heartbeat(self, info, *, gate_active=False):
        if not WORKER_ID.fullmatch(str(info.get("worker_id") or "")) or not info.get("boot_id"):
            raise ValueError("heartbeat_invalid")
        self.table.heartbeat(info)
        worker_id, boot = info["worker_id"], info["boot_id"]
        reported = {
            str(item.get("sid")): int(item.get("term") or 0)
            for item in info.get("sessions") or ()
            if isinstance(item, dict)
        }
        if self.handovers:
            updates = {
                str(item.get("sid")): (int(item.get("term") or 0), item.get("handover"))
                for item in info.get("sessions") or ()
                if isinstance(item, dict) and str(item.get("sid")) in self.handovers
            }
            if updates:
                self.on_loop(self.note_connected, worker_id, updates)
        collected = float(info.get("collected_at") or 0)
        lost, release = [], []
        held = self.table.held(worker_id=worker_id)
        for row in held:
            if row["worker_boot"] != boot:
                lost.append(row)  # assigned to an earlier run of this worker id
            elif (
                row["sid"] not in reported and row["assigned_at"] < collected - REPORT_GRACE_SECONDS
            ):
                lost.append(row)  # ended on the worker (or its run task is gone)
        holding = {row["sid"]: row["term"] for row in held if row["worker_boot"] == boot}
        for sid, term in reported.items():
            if holding.get(sid) != term:
                release.append(sid)
        for row in held:
            if (
                row["state"] == "moving"
                and row["worker_boot"] == boot
                and reported.get(row["sid"]) == row["term"]
                and row["sid"] not in self.moving_now
            ):
                # This worker runs it at the moved-to term, but the move was never marked done
                # (the controller restarted in between): settle it here, so the two-minute
                # limit never ends a session that is running.
                self.table.settled(row["sid"], row["term"])
        return (
            lost,
            release,
            {
                "ok": True,
                "version": INTERNAL_VERSION,
                "release": release,
                "maintenance": bool(gate_active),
                "self_stop_seconds": self.self_stop_seconds(),
            },
        )

    def self_stop_seconds(self):
        """How long a worker may go without an answer before it lets go (step 4)."""
        if self.planned_until is not None and time.monotonic() < self.planned_until:
            return PLANNED_RESTART_SECONDS
        return SELF_STOP_TAKEOVER_SECONDS if takeover_enabled(self.settings) else SELF_STOP_SECONDS

    def plan_restart(self, seconds=PLANNED_RESTART_SECONDS):
        """The controller is about to restart on purpose: workers wait longer before they
        let go. Announced in heartbeat replies, so do it a few seconds before stopping."""
        self.planned_until = time.monotonic() + max(10.0, float(seconds))

    @staticmethod
    def pid_alive(worker):
        """Same-host check (tier 1: every worker listens on 127.0.0.1)."""
        pid = worker.get("pid")
        if worker.get("host") not in {"127.0.0.1", "localhost"} or not isinstance(pid, int):
            return None
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def hung_seconds(self):
        return TAKEOVER_HUNG_SECONDS if takeover_enabled(self.settings) else HUNG_SECONDS

    def gone(self, worker):
        """Known not to run any more: silent past ORPHAN_SECONDS with its process gone, or
        past the hung limit while the process still exists (hung; review #1)."""
        silent = self.clock() - worker["heartbeat_at"]
        if self.pid_alive(worker) is False:
            # three missed heartbeats and the process is gone → take over now.
            limit = FRESH_SECONDS if takeover_enabled(self.settings) else ORPHAN_SECONDS
            return silent > limit
        return silent > self.hung_seconds()

    @staticmethod
    def is_worker_process(pid, worker_id):
        """Only a live worker process of this id is ever signalled: never this process, and
        never a pid that was reused by something else (Linux /proc; elsewhere: never)."""
        if not isinstance(pid, int) or pid <= 1 or pid == os.getpid():
            return False
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        except OSError:
            return False
        return b"workbench.entertainment.live_worker_entry" in argv and worker_id.encode() in argv

    def stop_hung(self, worker):
        """Step 4: a hung worker process on this host gets SIGTERM, then SIGKILL.
        Its sessions are already being moved; this only ends the leftover process."""
        import signal

        pid = worker.get("pid")
        if (
            not takeover_enabled(self.settings)
            or self.pid_alive(worker) is not True
            or not self.is_worker_process(pid, worker["worker_id"])
        ):
            self.killing.pop(worker["worker_id"], None)
            return None
        started = self.killing.get(worker["worker_id"])
        try:
            if started is None or started[0] != pid:
                os.kill(pid, signal.SIGTERM)
                self.killing[worker["worker_id"]] = (pid, time.monotonic())
                return "SIGTERM"
            if time.monotonic() - started[1] >= KILL_GRACE_SECONDS:
                os.kill(pid, signal.SIGKILL)
                return "SIGKILL"
        except (ProcessLookupError, PermissionError):
            self.killing.pop(worker["worker_id"], None)
        return None

    async def move(self, row, *, exclude=(), keep_if_nowhere=False, handover=False):
        """Step 4: run a held session on another worker at the next term.

        The new worker resumes it like a reconnect: same session, next capture epoch (which
        fences every event the old holder might still write), stored data kept. Every table
        change is conditional on the term read here, so a stale row moves nothing. Returns the
        new worker id, or None (it stays ``moving``, or ``running`` with ``keep_if_nowhere``).

        A target slot is reserved (``reserve``) before the first await and given back once the
        reassigned row counts there, so parallel moves never overfill a worker.

        ``handover`` (a drained, healthy holder; make-before-break): before anything changes,
        the old holder names the room it captures (trusted when its capture proves it live)
        and the new worker makes the interaction handshake for it while the old one still
        captures; only then the fenced switch (next term, epoch bump on the new worker), which
        starts the new capture on that room right away. The new worker answers once the
        session runs there (with interactions connected, when they were on the old worker). A
        crash takeover sends the room this controller knows, which the new worker reuses only
        when fresh or confirmed by one status call.
        """
        sid, owner, term = row["sid"], row["owner"], row["term"]
        if time.monotonic() < self.retry_at.get(sid, 0):
            return None
        self.loop = asyncio.get_running_loop()
        choices = [w for w in self.candidates(owner=owner) if w["worker_id"] not in exclude]
        if not choices and keep_if_nowhere:
            return None  # a drained but healthy worker keeps it until somewhere frees up
        current = self.table.get(sid)
        if not current or current["term"] != term or current["state"] not in HELD:
            return None  # moved, ended or reassigned since this row was read
        # A session whose planned handover is still pending stays tracked when a later round
        # (or the waiting-session path) moves it.
        earlier = self.handovers.get(sid) or {}
        track = handover or earlier.get("state") in HANDOVER_PENDING
        # Unknown (no record) counts as required: never confirm on "running" alone by default.
        need_events = earlier.get("need_events") is not False
        paced = False
        room = room_age = None
        trusted = False
        reserved = prepared_on = prepared_id = landed = None
        try:
            if handover and choices and current["state"] == "running":
                # Reserve before the first await: parallel moves see this slot as taken.
                reserved = next(
                    (w["worker_id"] for w in choices if self.reserve(w["worker_id"])), None
                )
                if reserved is None:
                    return None  # every target filled up meanwhile: kept, next round
                choices.sort(key=lambda w: w["worker_id"] != reserved)
                await self.pace()
                paced = True
                self.handovers[sid] = {
                    "from": current["worker_id"],
                    "to": reserved,
                    "term": term,
                    "state": "preparing",
                    "gap_ms": None,
                    "room": None,
                    "prepared": False,
                    "need_events": False,
                    "reason": None,
                    "at": self.clock(),
                }
                known = await self.source_room(current["worker_id"], owner, sid, term)
                if known is not None:
                    room, room_age = known.get("room"), known.get("room_age")
                    trusted = known.get("trusted") is True and isinstance(room, dict)
                # Wait for interactions on the new worker unless the old one said they were
                # down there. Unknown (an old worker of the previous release, or no answer)
                # counts as required: a stream that never reconnects ends as unconfirmed.
                need_events = known is None or known.get("events_connected") is not False
                if room is None:
                    room, room_age = self.known_room(owner, current["account_id"])
                if room is not None:
                    prepared_id = await self.prepare_on(choices[0], owner, sid, room)
                    if prepared_id is not None:
                        prepared_on = reserved
                self.update_handover(sid, prepared=prepared_on is not None, need_events=need_events)
            else:
                room, room_age = self.known_room(owner, current["account_id"])
            if not self.table.mark_moving(sid, term):
                if handover:
                    self.handovers.pop(sid, None)  # ended or moved meanwhile: nothing moved
                return None
            for worker in choices:
                if worker["worker_id"] != reserved:
                    if not self.reserve(worker["worker_id"]):
                        continue  # filled up meanwhile
                    if reserved is not None:
                        self.unreserve(reserved)
                    reserved = worker["worker_id"]
                new_term = self.table.reassign(sid, term, worker)
                self.unreserve(reserved)  # the reassigned row counts there from now on
                reserved = None
                if new_term is None:
                    if track:
                        self.handovers.pop(sid, None)  # changed meanwhile: its own path tracks
                    return None
                term = new_term
                if not paced:
                    await self.pace()
                paced = False
                if track:
                    self.handovers[sid] = {
                        "from": current["worker_id"],
                        "prepared": False,
                        "room": None,
                        **(self.handovers.get(sid) or {}),
                        "to": worker["worker_id"],
                        "term": term,
                        "state": "switching",
                        "need_events": need_events,
                        "reason": None,
                        "gap_ms": None,
                        "at": self.clock(),
                    }
                try:
                    response = await self.call(
                        worker,
                        "POST",
                        "/internal/live/takeover",
                        owner=owner,
                        payload={
                            "sid": sid,
                            "term": term,
                            "room": room,
                            "room_age": room_age,
                            "room_trusted": trusted,
                            "handover": track,
                            "need_events": need_events,
                        },
                        timeout=RECONNECT_TIMEOUT_SECONDS,
                    )
                except Exception:  # noqa: BLE001 - transport: try the next worker
                    await self.release_quietly(worker, owner, sid, term)
                    continue
                if response.status_code == 200:
                    if self.table.settled(sid, term):
                        self.retry_at.pop(sid, None)
                        landed = worker["worker_id"]
                        info = _handover_info(response)
                        if track:
                            self.update_handover(sid, **_handover_record(info, self.clock()))
                        info = info or {}
                        log.warning(
                            "live session moved sid=%s from=%s to=%s term=%d kind=%s gap_ms=%s "
                            "room=%s prepared=%s",
                            sid[:8],
                            current["worker_id"],
                            worker["worker_id"],
                            term,
                            "drain" if handover else "takeover",
                            info.get("gap_ms")
                            if info.get("connected")
                            else info.get("ended") or "pending",
                            info.get("room"),
                            int(bool(info.get("prepared"))),
                        )
                        return worker["worker_id"]
                    await self.release_quietly(worker, owner, sid, term)
                    return None  # stopped or reassigned while it was being moved
                await self.release_quietly(worker, owner, sid, term)
                if _code(response) in {"live_inactive", "live_not_found"}:
                    self.table.end(sid, term=term)  # it ended meanwhile: nothing to move
                    return None
                if track:
                    self.update_handover(sid, state="failed")
                # The worker refused (e.g. the room lookup failed): every other worker would
                # make the same paid lookup, so wait before the next attempt.
                self.retry_at[sid] = time.monotonic() + MOVE_RETRY_SECONDS
                return None
            if track:
                self.update_handover(sid, state="failed")
            return None  # nobody could be reached or nowhere to go: the next round tries again
        finally:
            if reserved is not None:
                self.unreserve(reserved)
            if prepared_on is not None and prepared_on != landed:
                # The prepared handshake was not used: the worker drops it now.
                target = self.table.worker(prepared_on)
                if target is not None:
                    self.spawn(self.drop_prepared(target, owner, sid, prepared_id))

    def update_handover(self, sid, **fields):
        """Change a handover record if it still exists (``handover_pending`` drops records of
        sessions that ended while a move was awaiting)."""
        record = self.handovers.get(sid)
        if record is not None:
            record.update(fields)

    def on_loop(self, function, *args):
        """Run ``function`` on the controller's event loop: handover records are only ever
        changed there (the heartbeat runs in a worker thread)."""
        loop = self.loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is None or running is loop or loop.is_closed() or not loop.is_running():
            function(*args)
        else:
            try:
                loop.call_soon_threadsafe(function, *args)
            except RuntimeError:
                pass  # the loop closed meanwhile (shutdown): the records go with it

    def known_room(self, owner, account_id):
        """(room, age seconds) this controller resolved for the account, else (None, None)."""
        cached = (getattr(self.live, "resolved", None) or {}).get((owner, account_id))
        if not cached or not isinstance(cached[1], dict):
            return None, None
        room = {k: v for k, v in cached[1].items() if not str(k).startswith("_")}
        return room, round(max(0.0, time.monotonic() - cached[0]), 1)

    async def source_room(self, worker_id, owner, sid, term):
        """The drained holder's current room (``LiveController.handover_room``), or None."""
        worker = self.table.worker(worker_id)
        if worker is None:
            return None
        try:
            response = await self.call(
                worker,
                "POST",
                "/internal/live/handover-room",
                owner=owner,
                payload={"sid": sid, "term": term},
                timeout=HANDOVER_ROOM_TIMEOUT_SECONDS,
            )
            value = response.json() if response.status_code == 200 else None
        except Exception:  # noqa: BLE001 - the new worker then confirms or looks up the room
            return None
        return value if isinstance(value, dict) else None

    async def prepare_on(self, worker, owner, sid, room):
        """The new worker makes the interaction handshake ahead of the switch (best effort).
        Returns the prepared handshake's id, or None."""
        try:
            response = await self.call(
                worker,
                "POST",
                "/internal/live/prepare",
                owner=owner,
                payload={"sid": sid, "room": room},
                timeout=PREPARE_TIMEOUT_SECONDS,
            )
            value = response.json() if response.status_code == 200 else {}
        except Exception:  # noqa: BLE001 - the switch then connects normally
            return None
        if not isinstance(value, dict) or value.get("prepared") is not True:
            return None
        prepared_id = value.get("id")
        return prepared_id if isinstance(prepared_id, str) else ""

    async def drop_prepared(self, worker, owner, sid, prepared_id):
        """Forget a prepared handshake the move did not use, only that very one (a newer
        prepare for the same session may have replaced it meanwhile)."""
        try:
            await self.call(
                worker,
                "POST",
                "/internal/live/prepare",
                owner=owner,
                payload={"sid": sid, "drop": True, "prepared_id": prepared_id},
                timeout=5.0,
            )
        except Exception:  # noqa: BLE001 - the heartbeat prunes it within 45 s anyway
            pass

    def expire_handovers(self):
        """A handover answered as not connected that is still not confirmed well after the new
        worker's own wait ends is closed as ``unconfirmed`` (reported, never waited for)."""
        now = self.clock()
        for record in self.handovers.values():
            if (
                record["state"] == "connecting"
                and now - record["at"] > HANDOVER_CONNECT_SECONDS + HANDOVER_CONFIRM_MARGIN_SECONDS
            ):
                record.update(state="unconfirmed", reason="not_connected_in_time")

    def handover_pending(self, worker_id=None):
        """Handover records (from ``worker_id``) not yet connected whose session still runs."""
        self.expire_handovers()
        held = {row["sid"] for row in self.table.held()}
        pending = []
        for sid, record in list(self.handovers.items()):
            if sid not in held:
                if record["state"] in HANDOVER_PENDING:
                    self.handovers.pop(sid, None)  # ended meanwhile: nothing left to wait for
                continue
            if record["state"] in HANDOVER_PENDING and worker_id in (None, record["from"]):
                pending.append(sid)
        return pending

    def note_connected(self, worker_id, reported):
        """Heartbeat (on the loop, see ``on_loop``): a moved session that was not connected
        when its takeover answered is now connected, or will not be (its epoch moved on, the
        session ended, or the new worker no longer tracks it)."""
        for sid, (term, info) in reported.items():
            record = self.handovers.get(sid)
            if (
                record is None
                or record["state"] != "connecting"
                or record["to"] != worker_id
                or record["term"] != term
            ):
                continue
            if not isinstance(info, dict):
                record.update(state="unconfirmed", reason="not_tracked")
            elif info.get("connected") is True:
                record.update(state="connected", gap_ms=info.get("gap_ms"))
            elif info.get("ended"):
                record.update(state="unconfirmed", reason=str(info["ended"])[:40])
            else:
                continue
            log.warning(
                "live session moved sid=%s from=%s to=%s term=%d kind=drain gap_ms=%s "
                "room=%s prepared=%s (after the answer: %s)",
                sid[:8],
                record["from"],
                worker_id,
                term,
                record.get("gap_ms"),
                record.get("room"),
                int(bool(record.get("prepared"))),
                record["state"] if record["state"] == "connected" else record.get("reason"),
            )

    async def pace(self):
        """at most TAKEOVER_PER_SECOND moves start per second, server-wide."""
        async with self.pace_lock:
            wait = self.next_move - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self.next_move = max(self.next_move, time.monotonic()) + 1 / TAKEOVER_PER_SECOND

    async def settle_lost(self, rows, *, exclude=(), keep_if_nowhere=False, handover=False):
        """Sessions whose worker went away: moved to another worker with takeover on (several
        at a time, paced server-wide), otherwise ended as interrupted (step 1 behaviour). One
        failing row never stops the others."""
        if not takeover_enabled(self.settings):
            for row in rows:
                try:
                    await asyncio.to_thread(self.live.interrupt_lost, row)
                except Exception:  # noqa: BLE001
                    log.warning("live session not settled sid=%s", row["sid"][:8], exc_info=True)
            return

        async def one(row):
            if row["sid"] in self.moving_now:
                return
            self.moving_now.add(row["sid"])
            try:
                async with self.move_slots:
                    await self.move(
                        row, exclude=exclude, keep_if_nowhere=keep_if_nowhere, handover=handover
                    )
            except Exception:  # noqa: BLE001
                log.warning("live session not moved sid=%s", row["sid"][:8], exc_info=True)
            finally:
                self.moving_now.discard(row["sid"])

        await asyncio.gather(*(one(row) for row in rows))

    def spawn(self, coroutine):
        task = asyncio.get_running_loop().create_task(coroutine)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    async def reap_once(self):
        """One reaper round (every HEARTBEAT_SECONDS on the controller)."""
        self.loop = asyncio.get_running_loop()
        stale = await asyncio.to_thread(self.stale_workers)
        for worker in stale:
            held = await asyncio.to_thread(self.table.held, worker_id=worker["worker_id"])
            await self.settle_lost(
                [row for row in held if row["state"] == "running"],
                exclude={worker["worker_id"]},
            )
            signal_sent = self.stop_hung(worker)
            if signal_sent:
                log.warning("live worker %s hung: %s", worker["worker_id"], signal_sent)
            if worker["state"] != "down":
                self.table.mark_worker(worker["worker_id"], "down")
                log.warning("live worker down worker=%s", worker["worker_id"])
        if takeover_enabled(self.settings):
            self.drain_round()
        waiting = [r for r in await asyncio.to_thread(self.table.held) if r["state"] == "moving"]
        if not takeover_enabled(self.settings):
            # Switched off with sessions still waiting: end them like a gone worker's.
            await self.settle_lost(waiting)
            return
        if self.clock() - self.started < self.hung_seconds():
            return await self.settle_lost([r for r in waiting if r["sid"] not in self.moving_now])
        for row in await asyncio.to_thread(self.moving_too_long):
            if row["sid"] in self.moving_now:
                continue  # a move is under way right now: let it finish
            # No worker could take it for MOVING_LIMIT_SECONDS. interrupt_lost
            # ends exactly this row's term first, so a move that just finished is kept.
            # Reason: the known "service_restart" (diagnostic reason codes and page texts).
            await asyncio.to_thread(self.live.interrupt_lost, row, only_moving=True)
        await self.settle_lost([r for r in waiting if r["sid"] not in self.moving_now])

    async def drain(self, worker_id):
        """Rolling release: no new sessions for ``worker_id``; its sessions move elsewhere
        (handed over make-before-break). What cannot move yet is retried every reaper round
        (``drain_round``) while the worker stays drained and healthy."""
        if not takeover_enabled(self.settings):
            raise ValueError("takeover_disabled")
        if not self.table.set_drain(worker_id, True):
            raise ValueError("worker_unknown")
        rows = [row for row in self.table.held(worker_id=worker_id) if row["state"] == "running"]
        # A healthy drained worker keeps a session no other worker can take yet.
        self.spawn(self.settle_lost(rows, exclude={worker_id}, keep_if_nowhere=True, handover=True))
        return len(rows)

    def drain_round(self):
        """Every reaper round: the running sessions of each drained, healthy worker that are
        not being moved right now are tried again (in the background; never interrupted for
        want of a target: ``keep_if_nowhere``). A drained worker that went silent is left to
        the crash takeover above."""
        now = self.clock()
        self.expire_handovers()
        self.prune_handovers()
        for worker in self.table.workers():
            if (
                not worker.get("drain")
                or worker["state"] != "up"
                or now - worker["heartbeat_at"] > FRESH_SECONDS
            ):
                continue
            rows = [
                row
                for row in self.table.held(worker_id=worker["worker_id"])
                if row["state"] == "running" and row["sid"] not in self.moving_now
            ]
            if rows:
                self.spawn(
                    self.settle_lost(
                        rows, exclude={worker["worker_id"]}, keep_if_nowhere=True, handover=True
                    )
                )

    def prune_handovers(self):
        now = self.clock()
        for sid, record in list(self.handovers.items()):
            if (
                record["state"] not in HANDOVER_PENDING
                and now - record["at"] > HANDOVER_KEEP_SECONDS
            ):
                self.handovers.pop(sid, None)

    def overview(self):
        """Internal operations view: every worker with its held sessions (no owner data).

        ``accepting``: would get a session now (exactly ``candidates``); ``ready``: would,
        once undrained; ``handing_over``: sessions it handed over that do not yet run with
        interactions connected on their new worker. ``handovers``: recent handovers (sid
        prefix only) with the measured gap."""
        now = self.clock()
        rows = self.table.held()
        held = collections.Counter(row["worker_id"] for row in rows)
        load = held + self.reserved  # what ``candidates`` counts (moves under way included)
        moving = sum(1 for row in rows if row["state"] == "moving")
        pending = collections.Counter(
            self.handovers[sid]["from"] for sid in self.handover_pending()
        )
        return {
            "workers": [
                {
                    "worker_id": w["worker_id"],
                    "state": w["state"],
                    "drain": bool(w.get("drain")),
                    "version": w["version"],
                    "heartbeat_age_s": round(now - w["heartbeat_at"], 1),
                    "boot": hashlib.sha256(w["boot_id"].encode()).hexdigest()[:12],
                    "held": held.get(w["worker_id"], 0),
                    "loop_lag_ms_p95": w["loop_lag_ms_p95"],
                    "accepting": self.qualifies(w, load, now=now),
                    "ready": self.qualifies(w, load, now=now, ignore_drain=True),
                    "handing_over": pending.get(w["worker_id"], 0),
                }
                for w in self.table.workers()
            ],
            "handovers": [
                {
                    "sid": sid[:8],
                    **{k: record.get(k) for k in ("from", "to", "term", "state", "gap_ms")},
                    "room": record.get("room"),
                    "prepared": bool(record.get("prepared")),
                    "reason": record.get("reason"),
                }
                for sid, record in sorted(self.handovers.items(), key=lambda x: x[1]["at"])
            ],
            "moving": moving,
            "version": INTERNAL_VERSION,
            "self_stop_seconds": self.self_stop_seconds(),
        }

    def moving_too_long(self):
        now = self.clock()
        return [
            row
            for row in self.table.held()
            if row["state"] == "moving"
            and now - (row.get("moving_since") or row["updated_at"]) > MOVING_LIMIT_SECONDS
        ]

    def stale_workers(self):
        """Workers whose sessions the controller ends: silent past ORPHAN_SECONDS with the
        process gone, or past HUNG_SECONDS while it still exists (review #1)."""
        now = self.clock()
        if now - self.started < ORPHAN_SECONDS:
            return []  # just started: give the workers time to find us
        up_for = now - self.started
        # A live process is judged hung only once this controller itself has been up for the
        # whole hung window (its last heartbeats may predate our restart).
        return [
            w
            for w in self.table.workers()
            if self.gone(w) and (self.pid_alive(w) is False or up_for > self.hung_seconds())
        ]

    async def close(self):
        if self.reaper is not None:
            self.reaper.cancel()
            await asyncio.gather(self.reaper, return_exceptions=True)
        await self.client.aclose()


def _route_kind(path):
    """view / current / playback / advice / ... (no ids: internal counters only)."""
    parts = path.split("/")
    if len(parts) > 3 and parts[3] == "accounts":
        return "current"
    if len(parts) > 5 and parts[3] == "live":
        return parts[5]
    return "view" if len(parts) > 3 and parts[3] == "live" else "other"


def _handover_info(response):
    """The new worker's handover answer ({connected, gap_ms, room, prepared}); {} when it
    has none for this move, None when the answer has no such field (previous release)."""
    try:
        value = response.json()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(value, dict) or "handover" not in value:
        return None
    return value["handover"] if isinstance(value["handover"], dict) else {}


def _handover_record(info, now):
    """Record fields from the new worker's answer (``_handover_info``)."""
    if info is None:
        # A worker of the previous release cannot tell: reported, never waited for.
        return {"state": "unverified", "reason": "previous_release"}
    fields = {
        "gap_ms": info.get("gap_ms"),
        "room": info.get("room"),
        "prepared": bool(info.get("prepared")),
        "at": now,
    }
    if info.get("connected"):
        return {**fields, "state": "connected"}
    if info.get("ended") == "session_ended":
        return {**fields, "state": "ended", "reason": "session_ended"}  # nothing to wait for
    if info.get("ended"):
        # Still running there but will never be confirmed (e.g. its epoch moved on).
        return {**fields, "state": "unconfirmed", "reason": str(info["ended"])[:40]}
    return {**fields, "state": "connecting"}


def _code(response):
    try:
        return (response.json().get("error") or {}).get("code")
    except Exception:  # noqa: BLE001
        return None


def _service_error_from(response):
    """The worker's ServiceError, rebuilt for the page (4xx answers only)."""
    from .service import ServiceError

    if not 400 <= response.status_code < 500:
        return None
    try:
        error = response.json().get("error") or {}
    except Exception:  # noqa: BLE001
        return None
    code, message = error.get("code"), error.get("message")
    if not isinstance(code, str) or not isinstance(message, str):
        return None
    if code in {"live_worker_not_holder", "internal_auth_failed"}:
        return None
    return ServiceError(code, message, response.status_code, details=error.get("details"))


def _action_unavailable():
    from .service import ServiceError

    return ServiceError("live_worker_unavailable", "正在重新连接，请稍后再试。", 503)


# ---- worker side ---------------------------------------------------------------------------
class LoopLag:
    """Event loop delay: one ``asyncio.sleep(0)`` timing per second, p95 of 60."""

    def __init__(self, size=60):
        self.samples = collections.deque(maxlen=size)

    async def run(self):
        while True:
            started = time.perf_counter()
            await asyncio.sleep(0)
            self.samples.append((time.perf_counter() - started) * 1000)
            await asyncio.sleep(1)

    def p95(self):
        if not self.samples:
            return None
        ordered = sorted(self.samples)
        return round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))], 2)


def _proc_stats(previous):
    """(main thread CPU cores since previous, rss MB, new previous). Linux only; else None."""
    pid = os.getpid()
    cpu = rss = None
    current = previous
    try:
        fields = Path(f"/proc/{pid}/task/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        ticks = int(fields[11]) + int(fields[12])
        current = (time.monotonic(), ticks)
        if previous:
            elapsed = current[0] - previous[0]
            if elapsed > 0:
                cpu = round((ticks - previous[1]) / os.sysconf("SC_CLK_TCK") / elapsed, 3)
        pages = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
        rss = round(pages * os.sysconf("SC_PAGE_SIZE") / 1048576, 1)
    except (OSError, ValueError, IndexError):
        pass
    return cpu, rss, current


class WorkerRuntime:
    """Worker half: heartbeat to the controller and release what it no longer holds."""

    def __init__(
        self,
        live,
        store,
        settings,
        *,
        worker_id,
        port,
        controller_url,
        host="127.0.0.1",
        client_factory=None,
    ):
        import httpx

        if not WORKER_ID.fullmatch(worker_id or ""):
            raise ValueError("worker_id_invalid")
        self.live, self.store, self.settings = live, store, settings
        self.worker_id, self.port, self.host = worker_id, int(port), host
        self.controller_url = controller_url.rstrip("/")
        self.boot_id = uuid4().hex
        self.started_at = time.time()
        self.started_monotonic = time.monotonic()
        self.auth = InternalAuth(store.secret())
        self.tokens = ViewTokens(store.secret())
        self.table = WorkerTable(store.path)
        self.client = (client_factory or httpx.AsyncClient)(timeout=5, trust_env=False)
        self.lag = LoopLag()
        self.tasks = []
        self.proc = None
        self.last_ack = None  # monotonic time of the last controller answer
        self.stopped_alone = False
        # From the controller's replies: shorter once it can move sessions (step 4), longer
        # while it announced its own restart.
        self.self_stop_seconds = SELF_STOP_SECONDS
        self.state = "up"

    def holds(self, owner, sid, term):
        """Tier 1 shares the DB: the assignment row is the authority for a start/action."""
        row = self.table.get(sid)
        return bool(
            row
            and row["state"] in HELD
            and row["owner"] == owner
            and row["worker_id"] == self.worker_id
            and row["worker_boot"] == self.boot_id
            and (term is None or row["term"] == term)
        )

    def sessions(self):
        """The sessions this worker holds (set at start, dropped when a session really ends
        or is released; a manual reconnect keeps it, though its run task is replaced)."""
        live = self.live
        for key in list(live.worker_closing):
            task = live.tasks.get(key)
            if task is None or task.done():
                live.worker_closing.pop(key, None)  # its run loop is over: nothing left to write
        report = []
        prune = getattr(live, "prune_prepared_events", None)
        if prune is not None:
            prune()  # an unused prepared handshake never outlives its usefulness
        for (owner, sid), term in list(live.worker_terms.items()):
            task = live.tasks.get((owner, sid))
            if (task is not None and not task.done()) or (owner, sid) in live.worker_busy:
                item = {"sid": sid, "owner": owner, "term": term}
                handover = live.handover_state(owner, sid, term)
                if handover is not None:
                    item["handover"] = handover  # a session moved here: connected yet?
                report.append(item)
        return report

    def stats(self):
        live = self.live
        owners = {key[0] for key in live.tasks} | {who for who, _ in live.draining.values()}
        owners |= set(live.service.registry.owners())
        capture = sum(sum(live.pending_capture_resources(owner).values()) for owner in owners)
        tasks = sum(1 for task in list(live.tasks.values()) if not task.done())
        held = set(live.worker_terms)
        closing = sorted(
            [owner, sid]
            for (owner, sid), task in list(live.tasks.items())
            if not task.done() and (owner, sid) not in held
        )
        return {
            "live_tasks": tasks,
            "capture_resources": capture,
            "draining": self.draining(),
            "closing": closing,
            # Monitoring: this process's outbound calls of the last ten minutes,
            # counts only (no owner or identity field); the controller adds them up.
            "providers": self.providers(),
        }

    @staticmethod
    def providers():
        try:
            return {}
        except Exception:  # noqa: BLE001 - a heartbeat never fails on monitoring
            return {}

    def draining(self):
        """[owner, account] pairs with a capture still alive here (step 2: a new start of
        that account is sent to this worker, whose own check then decides)."""
        from .live import CAPTURE_KINDS

        live, pairs = self.live, set()
        sids = {(who, tag) for _task, (who, tag) in list(live.draining.items()) if tag}
        for owner in live.service.registry.owners():
            for resource in live.service.registry.pending(owner):
                kind, _, tag = resource.kind.partition("@")
                if kind in CAPTURE_KINDS and tag:
                    sids.add((owner, tag))
        for owner, sid in sids:
            try:
                value = live.store.get(owner, sid)
            except Exception:  # noqa: BLE001 - a report must not fail on one row
                continue
            if value and value.get("account_id"):
                pairs.add((owner, value["account_id"]))
        return sorted([owner, account] for owner, account in pairs)

    def payload(self):
        cpu, rss, self.proc = _proc_stats(self.proc)
        return {
            "worker_id": self.worker_id,
            "host": self.host,
            "port": self.port,
            "pid": os.getpid(),
            "boot_id": self.boot_id,
            "started_at": self.started_at,
            "version": INTERNAL_VERSION,
            "state": self.state,
            "collected_at": time.time(),
            "sessions": self.sessions(),
            "capacity": capacity(self.settings),
            "loop_lag_ms_p95": self.lag.p95(),
            "main_cpu": cpu,
            "rss_mb": rss,
            "stats": self.stats(),
        }

    async def beat(self):
        body = json.dumps(self.payload(), separators=(",", ":")).encode()
        path = "/internal/workers/heartbeat"
        headers = {
            **self.auth.headers("POST", path, None, body),
            "content-type": "application/json",
        }
        response = await self.client.post(self.controller_url + path, content=body, headers=headers)
        if response.status_code != 200:
            raise WorkerUnavailable(f"heartbeat_{response.status_code}")
        self.last_ack = time.monotonic()
        self.stopped_alone = False
        answer = response.json()
        window = answer.get("self_stop_seconds")
        if isinstance(window, (int, float)) and 5 <= window <= 600:
            self.self_stop_seconds = float(window)
        for sid in answer.get("release") or ():
            await self.live.release_local_sid(str(sid))
        return answer

    async def heartbeat_loop(self):
        failures = 0
        while True:
            try:
                await self.beat()
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as error:  # noqa: BLE001 - the controller may be restarting
                failures += 1
                if failures in (1, 5) or failures % 30 == 0:
                    log.warning(
                        "live worker heartbeat failed worker=%s count=%d: %s",
                        self.worker_id,
                        failures,
                        type(error).__name__,
                    )
                await self.stop_if_alone()
            await asyncio.sleep(HEARTBEAT_SECONDS)

    async def stop_if_alone(self):
        """No controller answer for SELF_STOP_SECONDS: let go of every session (no state is
        written; the controller has ended them, or will when it is back)."""
        since = self.last_ack if self.last_ack is not None else self.started_monotonic
        if self.stopped_alone or time.monotonic() - since < self.self_stop_seconds:
            return
        self.stopped_alone = True
        held = list(self.live.worker_terms)
        if held:
            log.warning(
                "live worker %s: no controller answer for %ss, releasing %d sessions",
                self.worker_id,
                int(self.self_stop_seconds),
                len(held),
            )
        for owner, sid in held:
            await self.live.release_local(owner, sid)

    def start(self):
        self.tasks = [
            asyncio.create_task(self.lag.run()),
            asyncio.create_task(self.heartbeat_loop()),
        ]

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.client.aclose()

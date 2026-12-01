"""Release maintenance gate: the application half of the release's atomic quiesce.

A release may interrupt running companion sessions.  The
release script used to stop sessions and then install the Caddy gate; an anchor could start
again in between.  Here the order is closed inside the process that owns the sessions:

1. ``activate``: from this moment every new start / reconnect is refused with
   「系统升级中，约 X 分钟后可重新开始。」 (starts already inside the handler are counted);
2. every running session is stopped through the product's own stop (``LiveController.stop``,
   reason ``system_maintenance``): data kept, the last audio piece saved, nothing deleted;
   ``activate`` only raises the gate and starts this sweep in the background (it may take a
   few seconds per session), so the release script's request never waits on it;
3. ``status`` reports ``quiet`` only when no start is in flight, no session is active, no live
   task or capture resource remains and no advice round is running.  Each ``status`` call
   while the gate is up sweeps again, so a start that raced the activation is stopped too.

The gate lives in memory only and expires by itself ``GRACE_MINUTES`` after the announced
time (so a short announcement cannot lapse before the release has stopped the service), so a
release that dies before lifting it never leaves starts blocked for long; a restart clears it.

Control is a local endpoint authenticated by a random token written to the data root at
start-up (0600, owned by the service user).  Only root and the service user can read it; a
request that came through the reverse proxy (``X-Forwarded-For``) is always refused.
"""

from __future__ import annotations

import hmac
import logging
import math
import os
import re
import secrets
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse

from .service import ServiceError

TOKEN_NAME = "release-maintenance.token"
ROUTE = "/_internal/release-maintenance"
HEADER = "x-boban-maintenance-token"
MAX_MINUTES = 60
GRACE_MINUTES = 10
STOP_REASON = "system_maintenance"
LIVE_ACTIVE = ("starting", "connecting", "running", "reconnecting", "stopping")


def message_for(minutes: int) -> str:
    return f"系统升级中，约 {minutes} 分钟后可重新开始。"


class ReleaseMaintenance:
    def __init__(self, root: Path, *, clock=time.monotonic, wall=lambda: datetime.now(UTC)):
        self.root = Path(root)
        self.clock = clock
        self.wall = wall
        self.until: float | None = None  # gate expiry (announced time + grace)
        self.announced: float | None = None  # what the anchor is told
        self.until_wall: datetime | None = None
        self.sweeping = None  # background sweep task
        self.inflight = 0
        self.token = secrets.token_hex(32)
        self.interrupted: list[dict] = []
        self._write_token()

    # ---- token -------------------------------------------------------------------------
    @property
    def token_path(self) -> Path:
        return self.root / TOKEN_NAME

    def _write_token(self) -> None:
        temporary = self.root / f".{TOKEN_NAME}.{os.getpid()}.tmp"
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as file:
            file.write(self.token + "\n")
        os.replace(temporary, self.token_path)

    def remove_token(self) -> None:
        """Called at shutdown: an older version started later never answers this token."""
        try:
            if self.token_path.read_text().strip() == self.token:
                self.token_path.unlink()
        except OSError:
            pass

    def authorized(self, headers) -> bool:
        if headers.get("x-forwarded-for") or headers.get("forwarded"):
            return False
        offered = headers.get(HEADER) or ""
        return hmac.compare_digest(offered.encode(), self.token.encode())

    # ---- gate --------------------------------------------------------------------------
    def active(self) -> bool:
        if self.until is None:
            return False
        if self.clock() >= self.until:
            self.until = self.announced = self.until_wall = None  # expired by itself
            return False
        return True

    def remaining_minutes(self) -> int:
        if not self.active():
            return 0
        return max(1, math.ceil((self.announced - self.clock()) / 60))

    def error(self) -> ServiceError:
        return ServiceError("system_maintenance", message_for(self.remaining_minutes()), 503)

    def require_open(self) -> None:
        if self.active():
            raise self.error()

    @contextmanager
    def admission(self):
        """Wrap a start/reconnect: refused while the gate is up, counted while in flight."""
        self.require_open()
        self.inflight += 1
        try:
            yield
        finally:
            self.inflight -= 1

    def activate(self, minutes) -> None:
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise ValueError("maintenance_minutes_invalid")
        if not 1 <= minutes <= MAX_MINUTES:
            raise ValueError("maintenance_minutes_invalid")
        self.announced = self.clock() + minutes * 60
        self.until = self.announced + GRACE_MINUTES * 60
        self.until_wall = self.wall() + timedelta(minutes=minutes)
        self.interrupted = []

    def lift(self) -> None:
        self.until = self.announced = self.until_wall = None

    def record(self, entry: dict) -> None:
        if all(e.get("session_id") != entry.get("session_id") for e in self.interrupted):
            self.interrupted.append(entry)

    def session_marks(self) -> dict:
        """Written onto a session this gate stopped, for the page's Chinese notice."""
        return {
            "maintenance_until": self.until_wall.isoformat() if self.until_wall else None,
            "maintenance_minutes": self.remaining_minutes(),
        }


# ---- application wiring (kept here so api.py only gains a few lines) ----------------------
def _active_sessions(store):
    marks = ",".join("?" * len(LIVE_ACTIVE))
    with store.connection() as db:
        return db.execute(
            "SELECT owner, id, account_id, json_extract(payload,'$.status') FROM live_sessions "
            f"WHERE json_extract(payload,'$.status') IN ({marks}) ORDER BY owner, id",
            LIVE_ACTIVE,
        ).fetchall()


async def sweep(store, live, gate) -> list[dict]:
    """Stop every active session through the product's own stop (data kept)."""
    import logging

    from .errors.render import short_hash
    from .workspace_reset import WorkspaceResetError, bind_lease, capture_lease

    stopped = []
    for owner, sid, account, status in _active_sessions(store):
        if status == "starting":
            continue  # a start still inside its handler; admission() stops it when it returns
        try:
            lease = capture_lease(store, owner)
        except WorkspaceResetError:
            continue  # a workspace reset owns this owner; it stays counted (not quiet)
        try:
            with bind_lease(lease):
                await stop_session(live, gate, owner, sid)
        except Exception:
            logging.getLogger(__name__).warning("release maintenance stop failed", exc_info=True)
            continue
        entry = {
            "session_id": sid,
            "account_id": account,
            "owner": short_hash("o", owner),
            "status_before": status,
            "stopped_at": gate.wall().isoformat(),
        }
        gate.record(entry)
        stopped.append(entry)
    return stopped


async def stop_session(live, gate, owner, sid) -> None:
    """Stop with reason system_maintenance and mark the session for the page's notice.

    ``LiveController.stop`` first raises the session's cancel request and then queues for the
    owner lock; if the session's own run() takes the lock first (e.g. its capture window just
    ended) it ends the session as ``user_stop``.  This stop was the release's, so relabel it:
    the page must not tell the anchor they stopped it themselves.
    """
    await live.stop(owner, sid, reason=STOP_REASON)
    marks = gate.session_marks()
    if live.require(owner, sid).get("stop_reason") == "user_stop":
        marks["stop_reason"] = STOP_REASON
    live.update(owner, sid, **marks)


async def stop_if_gated(store, live, gate, owner, result) -> None:
    """A start/reconnect that was admitted before the gate went up finished after it."""
    if not gate.active():
        return
    session = (result or {}).get("session") if isinstance(result, dict) else None
    sid = session.get("id") if isinstance(session, dict) else None
    if sid:
        from .errors.render import short_hash

        # Called inside the owner's own request: its lease is already bound.
        await stop_session(live, gate, owner, sid)
        gate.record(
            {
                "session_id": sid,
                "account_id": session.get("account_id"),
                "owner": short_hash("o", owner),
                "status_before": "admitted_before_gate:" + str(session.get("status")),
                "stopped_at": gate.wall().isoformat(),
            }
        )
    raise gate.error()


def counts(store, live, gate) -> dict:
    sessions = _active_sessions(store)
    with store.connection() as db:
        advice = db.execute(
            "SELECT count(*) FROM live_advice_state "
            "WHERE json_extract(payload,'$.round.status')='running'"
        ).fetchone()[0]
    owners = (
        {key[0] for key in live.tasks}
        | {who for who, _ in list(live.draining.values())}
        | set(live.service.registry.owners())
    )
    capture = sum(sum(live.pending_capture_resources(owner).values()) for owner in owners)
    tasks = sum(1 for task in list(live.tasks.values()) if not task.done())
    sweeping = gate.sweeping is not None and not gate.sweeping.done()
    out = {
        "sweeping": int(sweeping),
        "inflight_starts": gate.inflight,
        "live_sessions": len(sessions),
        "live_tasks": tasks,
        "capture_resources": capture,
        "advice_running": advice,
    }
    out["quiet"] = not any(out.values())
    return out


OPERATOR_STOP_REASON = "operator_stop"


async def stop_one(store, live, sid) -> dict | None:
    """Ops (ux-tech): stop one active session by id, through the product's own stop.

    Data kept, nothing deleted; the gate is not involved (other sessions keep running). The
    answer names the session the same way the gate's ``interrupted`` list does; None when no
    active session has this id. A session still inside its start handler is left alone (it
    has nothing running yet; ask again a few seconds later).
    """
    from .errors.render import short_hash
    from .workspace_reset import bind_lease, capture_lease

    for owner, found, account, status in _active_sessions(store):
        if found != sid or status == "starting":
            continue
        with bind_lease(capture_lease(store, owner)):
            await live.stop(owner, sid, reason=OPERATOR_STOP_REASON)
            if live.require(owner, sid).get("stop_reason") == "user_stop":
                # Same race as stop_session above: the run took the lock first.
                live.update(owner, sid, stop_reason=OPERATOR_STOP_REASON)
            # What really ended it: the run loop may have ended it first for its own reason.
            after = live.require(owner, sid)
        return {
            "session_id": sid,
            "account_id": account,
            "owner": short_hash("o", owner),
            "status_before": status,
            "status": after.get("status"),
            "stop_reason": after.get("stop_reason"),
            "stopped_at": datetime.now(UTC).isoformat(),
        }
    return None


WORKER_ACTIONS = frozenset({"workers", "worker_drain", "worker_undrain", "plan_controller_restart"})


def install_routes(app, store, live, gate) -> None:
    import asyncio

    def background_sweep():
        # One sweep at a time; each stop may take seconds (capture teardown), so the control
        # request returns at once and status reports progress ("sweeping").
        if gate.sweeping is not None and not gate.sweeping.done():
            return
        if any(row[3] != "starting" for row in _active_sessions(store)):
            gate.sweeping = asyncio.create_task(sweep(store, live, gate))

    async def full_counts():
        tally = counts(store, live, gate)
        workers = getattr(live, "workers", None)
        if workers is not None:
            # P2: captures run in live worker processes; an unreachable one is not quiet.
            extra = await workers.counts()
            for key in ("live_tasks", "capture_resources"):
                tally[key] += extra[key]
            tally["workers_unreachable"] = extra["workers_unreachable"]
            tally["quiet"] = not any(value for key, value in tally.items() if key != "quiet")
        return tally

    @app.post(ROUTE, include_in_schema=False)
    async def release_maintenance(request: Request):
        if not gate.authorized(request.headers):
            return JSONResponse({"error": {"code": "not_found"}}, status_code=404)
        try:
            body = await request.json()
        except Exception:
            body = None
        action = body.get("action") if isinstance(body, dict) else None
        if action == "activate":
            try:
                gate.activate(body.get("minutes"))
            except ValueError:
                return JSONResponse({"error": {"code": "invalid_request"}}, status_code=422)
            background_sweep()
        elif action == "status":
            if gate.active():
                background_sweep()  # again: a start that raced the activation
        elif action == "lift":
            gate.lift()
        elif action == "stop_session":
            sid = body.get("session_id")
            if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-f]{32}", sid):
                return JSONResponse({"error": {"code": "invalid_request"}}, status_code=422)
            try:
                stopped = await stop_one(store, live, sid)
            except Exception:
                logging.getLogger(__name__).warning("operator stop failed", exc_info=True)
                return JSONResponse({"error": {"code": "stop_failed"}}, status_code=500)
            # A session still inside its start handler is not stopped (nothing runs yet); say
            # so, so the operator retries a few seconds later instead of doubting the id.
            starting = stopped is None and any(
                row[1] == sid and row[3] == "starting" for row in _active_sessions(store)
            )
            # The usual tally follows (workers included), so the caller sees what still runs.
            tally = await full_counts()
            return {
                "active": gate.active(),
                "stopped": stopped,
                "starting": starting,
                "live_sessions": tally["live_sessions"],
                "quiet": tally["quiet"],
            }
        elif action in WORKER_ACTIONS:
            # P2 step 4 (rolling release): only with live workers; same token as the gate.
            workers = getattr(live, "workers", None)
            if workers is None:
                return JSONResponse({"error": {"code": "invalid_request"}}, status_code=422)
            worker_id = body.get("worker_id")
            try:
                if action == "worker_drain":
                    moved = await workers.drain(str(worker_id))
                    return {"draining": worker_id, "moving": moved, **workers.overview()}
                if action == "worker_undrain":
                    if not workers.table.set_drain(str(worker_id), False):
                        raise ValueError("worker_unknown")
                elif action == "plan_controller_restart":
                    workers.plan_restart(float(body.get("seconds") or 90))
            except (ValueError, TypeError):
                return JSONResponse({"error": {"code": "invalid_request"}}, status_code=422)
            return workers.overview()
        else:
            return JSONResponse({"error": {"code": "invalid_request"}}, status_code=422)
        tally = await full_counts()
        return {
            "active": gate.active(),
            "remaining_minutes": gate.remaining_minutes(),
            "message": message_for(gate.remaining_minutes()) if gate.active() else None,
            "interrupted": list(gate.interrupted),
            **tally,
        }

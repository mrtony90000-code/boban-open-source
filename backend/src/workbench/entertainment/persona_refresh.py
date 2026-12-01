"""通用规则 7：画像每 7 天自动更新一次，只更新近期用过的账号.

Once an hour the app checks each Douyin or Kuaishou account (Kuaishou since C 线): if
its persona is at least REFRESH_DAYS old and the account was used within RECENT_DAYS (persona
viewed or a live session started), a refresh analysis is started. At most one refresh starts
per tick.

Every start is recorded as last_refresh_attempt_at; an account is not retried within
RETRY_HOURS of an attempt. A failed refresh (persona created_at unchanged) therefore backs off
instead of re-running paid collection every hour and holding the single slot from others.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta

from .workspace_reset import WorkspaceResetError, bind_lease, capture_lease, recovery_owners

REFRESH_DAYS = 7
RECENT_DAYS = 14
RETRY_HOURS = 24
INTERVAL_SECONDS = 3600
FIRST_DELAY_SECONDS = 300
log = logging.getLogger(__name__)


def _time(value):
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def touch(store, owner, key, now=None):
    """Remember that the streamer looked at this account (cheap; at most hourly writes)."""
    now = now or datetime.now(UTC)
    usage = store.get(owner, "account-usage", key) or {}
    last = _time(usage.get("last_viewed_at"))
    if last and now - last < timedelta(hours=1):
        return
    store.put(owner, "account-usage", key, {**usage, "last_viewed_at": now.isoformat()})


def last_used(store, owner, key):
    times = [_time((store.get(owner, "account-usage", key) or {}).get("last_viewed_at"))]
    try:
        with store.connection() as db:
            row = db.execute(
                "SELECT MAX(json_extract(payload,'$.started_at')) FROM live_sessions "
                "WHERE owner=? AND account_id=?",
                (owner, key),
            ).fetchone()
    except sqlite3.OperationalError:  # live tables not installed yet
        row = None
    times.append(_time(row[0]) if row and row[0] else None)
    times = [t for t in times if t]
    return max(times) if times else None


def _live_now(store, owner, key):
    try:
        with store.connection() as db:
            row = db.execute(
                "SELECT 1 FROM live_sessions WHERE owner=? AND account_id=? AND "
                "json_extract(payload,'$.status') IN "
                "('starting','connecting','running','reconnecting')",
                (owner, key),
            ).fetchone()
    except sqlite3.OperationalError:
        return False
    return bool(row)


def due_accounts(service, owner, now=None, days=REFRESH_DAYS):
    now = now or datetime.now(UTC)
    store = service.store
    with store.connection() as db:
        rows = db.execute(
            "SELECT id, payload FROM documents WHERE owner=? AND kind='account'", (owner,)
        ).fetchall()
    due = []
    for key, payload in rows:
        account = json.loads(payload)
        if account.get("platform") not in ("douyin", "kuaishou") or account.get("replaced_at"):
            continue
        persona = store.get(owner, "persona", key) or {}
        made = _time(persona.get("created_at"))
        if not made or now - made < timedelta(days=days):
            continue
        # A job left "running" by a restart has no task: only a live task blocks the account.
        task = getattr(service, "tasks", {}).get((owner, key))
        if task and not task.done():
            continue
        if _live_now(store, owner, key):
            continue
        tried = _time((store.get(owner, "account-usage", key) or {}).get("last_refresh_attempt_at"))
        if tried and now - tried < timedelta(hours=RETRY_HOURS):
            continue
        used = last_used(store, owner, key)
        if not used or now - used > timedelta(days=RECENT_DAYS):
            continue
        due.append(key)
    return due


def mark_attempt(store, owner, key, now):
    usage = store.get(owner, "account-usage", key) or {}
    store.put(owner, "account-usage", key, {**usage, "last_refresh_attempt_at": now.isoformat()})


def tick(service, now=None):
    """Start at most one due refresh. Returns (owner, key) or None."""
    now = now or datetime.now(UTC)
    days = service.settings.get("persona_auto_refresh_days", REFRESH_DAYS)
    if not days:
        return None
    running = getattr(service, "refreshing", None)
    if running and not running.done():
        return None  # 同一时间只跑 1 个自动刷新
    gate = getattr(service, "owner_gate", None)
    for owner in sorted(recovery_owners(service.store)):
        if gate is not None and not gate(owner):
            continue  # disabled/deleting workspace, or unclaimed under auth_mode=required
        try:
            lease = capture_lease(service.store, owner)
        except WorkspaceResetError:
            continue
        with bind_lease(lease):
            for key in due_accounts(service, owner, now, days):
                mark_attempt(service.store, owner, key, now)
                try:
                    service.start_analysis(owner, key, refresh=True, trigger="auto")
                except Exception:
                    log.exception("persona auto refresh could not start")
                    continue
                service.refreshing = service.tasks.get((owner, key))
                return owner, key
    return None


async def run(service):
    await asyncio.sleep(FIRST_DELAY_SECONDS)
    while True:
        try:
            tick(service)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("persona auto refresh tick failed")
        await asyncio.sleep(INTERVAL_SECONDS)

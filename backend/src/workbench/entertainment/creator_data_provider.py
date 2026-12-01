"""The account's own creator-center statistics, read through TikHub with its saved login.

Runs only while the account is connected under the current consent text, which names this use.
The login goes to TikHub in the request body, never in a URL. Only aggregate numbers are kept:
no raw response, no login, no error text.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx

from workbench.execution.credentials import project_credentials
from workbench.execution.usage_log import record as record_usage

BASE = "https://api.tikhub.io/api/v1/douyin/creator_v2/"
LIMIT = 512 * 1024
HISTORY_DAYS = 90
# Candidate keys per metric; upstream naming is not contractually documented, so the parser
# accepts known spellings and records which ones it actually found.
SESSION_KEYS = {
    "started_at": ("startTime", "start_time", "beginTime"),
    "duration": ("duration", "liveDuration", "live_duration"),
    "viewers": ("watchCnt", "watch_cnt", "watchUcnt", "watch_ucnt", "totalUser"),
    "avg_online": ("acu", "avgOnline", "avg_online", "avgUserCnt"),
    "peak_online": ("pcu", "maxOnline", "max_online", "peakOnline"),
    "avg_stay_seconds": ("avgWatchDuration", "avg_watch_duration", "avgWatchTime"),
    "new_follows": ("newFollowCnt", "new_follow_cnt", "followCnt", "newFansCnt"),
    "consume_users": ("liveConsumeUcnt", "consume_ucnt", "payUcnt"),
    "fans_consume_users": ("liveFansConsumeUcntTd", "fans_consume_ucnt"),
    "fans_viewers": ("fansWatchUcnt", "fans_watch_ucnt", "fanWatchCnt"),
    "fanclub_new": ("newFansClubCnt", "fansClubJoinCnt", "new_fans_club_cnt"),
}


class CreatorDataError(Exception):
    pass


class CreatorDisconnected(Exception):
    pass


def _find_list(value, names, depth=0):
    if depth > 5:
        return None
    if isinstance(value, dict):
        for name in names:
            if isinstance(value.get(name), list):
                return value[name]
        for item in value.values():
            found = _find_list(item, names, depth + 1)
            if found is not None:
                return found
    return None


def _number(row, keys):
    for key in keys:
        value = row.get(key)
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                continue
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def parse_history(value):
    rows = _find_list(value, ("series", "list", "rooms", "items")) or []
    sessions, found = [], set()
    for row in rows[:400]:
        if not isinstance(row, dict):
            continue
        item = {}
        for name, keys in SESSION_KEYS.items():
            number = _number(row, keys)
            if number is not None:
                item[name] = number
                found.add(name)
        if item:
            sessions.append(item)
    return sessions, sorted(found)


def parse_active(value):
    rows = _find_list(value, ("active_time", "activeTime", "active", "ActiveTime")) or []
    out = []
    for row in rows[:48]:
        if not isinstance(row, dict):
            continue
        name = row.get("name") or row.get("key") or row.get("label")
        share = _number(row, ("ratio", "share", "value", "percent"))
        if name and share is not None:
            out.append({"name": str(name)[:20], "share": share if share <= 1 else share / 100})
    return sorted(out, key=lambda r: -r["share"])


def parse_fan_ratio(value):
    if isinstance(value, dict):
        for key in ("fans_ratio", "fansRatio", "fan_ratio", "follower_ratio", "fansRate"):
            number = _number(value, (key,))
            if number is not None:
                return number if number <= 1 else number / 100
        for item in value.values():
            found = parse_fan_ratio(item)
            if found is not None:
                return found
    return None


def summarize(history, active, fan_ratio, found):
    # Upstream order is undocumented: sort by start time so "last 30" means the most recent.
    ordered = sorted(
        enumerate(history),
        key=lambda pair: (
            pair[1].get("started_at") is None,
            pair[1].get("started_at") or 0,
            pair[0],
        ),
    )
    sessions = [row for _, row in ordered][-30:]
    estimates = [s["fans_viewers"] for s in sessions if s.get("fans_viewers") is not None] or [
        s["viewers"] * fan_ratio for s in sessions if fan_ratio is not None and s.get("viewers")
    ]
    return {
        "version": 1,
        "fetched_at": datetime.now(UTC).isoformat(),
        "sessions": sessions,
        "live_fans_estimate": round(sum(estimates) / len(estimates)) if estimates else None,
        "active_time": active[:6],
        "fan_ratio": fan_ratio,
        "fields_found": found,
        "source": "creator_center_authorized",
    }


class CreatorDataProvider:
    def __init__(self, service, *, transport=None, key_loader=None):
        self.service = service
        self.transport = transport
        self.key_loader = key_loader or (
            lambda: project_credentials().load("tikhub", mode="real").value
        )

    def connected(self, owner, account_id):
        """Connected with a usable credential and a recorded consent. Decrypts nothing."""
        connections = getattr(self.service, "connections", None)
        if not connections:
            return False
        try:
            records = connections.records
            lease = records.lease(owner)
            with records.store.connection() as db:
                row = records.row(db, lease, account_id)
            return bool(
                row and row["identity_state"] == "matched" and records.creator_data_consent(row)
            )
        except Exception:
            return False

    def available(self, owner, account_id):
        connections = getattr(self.service, "connections", None)
        if not connections or connections.crypto is None:
            return None
        try:
            return connections.records.authorized_credential(owner, account_id, connections.crypto)
        except Exception:
            return None

    async def _post(self, client, key, name, body, owner=None, account_id=None):
        if owner is not None and not self.connected(owner, account_id):
            # Disconnected while this refresh was running: stop reading immediately.
            raise CreatorDisconnected()
        try:
            response = await client.post(
                BASE + name,
                json=body,
                headers={"Authorization": "Bearer " + key},
            )
        except httpx.HTTPError:
            record_usage("tikhub", name, "transport_error")
            raise
        except asyncio.CancelledError:
            record_usage("tikhub", name, "cancelled")
            raise
        record_usage("tikhub", name, response.status_code)
        if response.status_code >= 300 or len(response.content) > LIMIT:
            raise CreatorDataError(f"{name}_http_{response.status_code}")
        value = json.loads(response.content)
        if not isinstance(value, dict) or value.get("data") is None:
            raise CreatorDataError(f"{name}_empty")
        return value["data"]

    async def refresh(self, owner, account_id, work_ids=()):
        """Fetch and store aggregate creator data. Returns the stored doc or None."""
        found = self.available(owner, account_id)
        if not found:
            return None
        _snapshot, cookie = found
        key = self.key_loader()
        today = datetime.now(UTC).date()
        start = today - timedelta(days=HISTORY_DAYS)
        result = {"errors": []}
        try:
            async with httpx.AsyncClient(
                transport=self.transport,
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(15, connect=4),
            ) as client:
                history, active, fan_ratio, fields_found = [], [], None, []
                try:
                    data = await self._post(
                        client,
                        key,
                        "fetch_live_room_history_list",
                        {
                            "cookie": cookie,
                            "start_date": start.isoformat(),
                            "end_date": today.isoformat(),
                            "limit": 100,
                            "need_living": 0,
                            "download": 0,
                        },
                        owner,
                        account_id,
                    )
                    history, fields_found = parse_history(data)
                except (CreatorDataError, httpx.HTTPError, ValueError) as error:
                    result["errors"].append(str(error)[:60] or "history_failed")
                for work_id in list(work_ids)[:2]:
                    try:
                        data = await self._post(
                            client,
                            key,
                            "fetch_item_audience_portrait",
                            {"cookie": cookie, "item_id": str(work_id)},
                            owner,
                            account_id,
                        )
                        active = active or parse_active(data)
                        data = await self._post(
                            client,
                            key,
                            "fetch_item_audience_others",
                            {"cookie": cookie, "item_id": str(work_id)},
                            owner,
                            account_id,
                        )
                        fan_ratio = fan_ratio if fan_ratio is not None else parse_fan_ratio(data)
                    except (CreatorDataError, httpx.HTTPError, ValueError) as error:
                        result["errors"].append(str(error)[:60] or "item_failed")
        finally:
            cookie = ""
        doc = {
            **summarize(history, active, fan_ratio, fields_found),
            "errors": result["errors"][:6],
        }
        if not history and not active and fan_ratio is None:
            doc["sessions"] = None  # authorized but nothing usable; persona treats as absent
        if not self.connected(owner, account_id):
            return None  # disconnected during the last request: keep nothing
        self.service.store.put(owner, "creator-data", account_id, doc)
        return doc

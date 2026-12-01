"""Read-only queries for the admin console.

Identity data comes from ``identity.sqlite3``; business metadata is read from the business
database opened read-only. Only metadata leaves here: no transcripts, advice, reviews or
credentials, and no owner strings (workspaces are addressed by ``workspace_id``).
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta, timezone

from ..account_origin import is_system_pick
from ..workspace_archive import list_archives
from . import ratelimit as rl
from .errors import IdentityError
from .service import IdentityService, normalize_phone, now

CST = timezone(timedelta(hours=8))
PAGE = 50
MAX_OFFSET = 100_000
MAX_RANGE_DAYS = 92
HEX32 = re.compile(r"[a-f0-9]{32}")
HEX64 = re.compile(r"[a-f0-9]{64}")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
USER_STATUSES = ("active", "disabled", "deleting", "deleted")
WORKSPACE_STATUSES = ("unclaimed", "active", "system", "disabled", "deleting", "deleted")


def bad_request() -> IdentityError:
    return IdentityError("invalid_request")


def offset_of(cursor: str | None) -> int:
    if cursor in (None, ""):
        return 0
    if not cursor.isdigit() or int(cursor) > MAX_OFFSET:
        raise bad_request()
    return int(cursor)


def page(rows: list, offset: int) -> dict:
    more = len(rows) > PAGE
    return {"items": rows[:PAGE], "next_cursor": str(offset + PAGE) if more else None}


def _iso_seconds(value) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return int(parsed.timestamp())


def day_of(value: str | None, default: datetime) -> datetime:
    if value in (None, ""):
        return default
    if not DATE.fullmatch(value):
        raise bad_request()
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=CST)
    except ValueError:
        raise bad_request() from None


class AdminQueries:
    def __init__(self, identity: IdentityService):
        self.identity = identity
        self.store = identity.store

    # -- business database (read-only) ---------------------------------------------

    def _business(self) -> sqlite3.Connection | None:
        path = self.identity.business_path
        if not path.exists():
            return None
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    @staticmethod
    def _tables(db) -> set[str]:
        return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def account_counts(self, owners: list[str]) -> dict[str, int]:
        if not owners:
            return {}
        db = self._business()
        if db is None:
            return {}
        try:
            marks = ",".join("?" * len(owners))
            return {
                row[0]: row[1]
                for row in db.execute(
                    f"SELECT owner, COUNT(*) FROM documents WHERE kind='account' "
                    f"AND owner IN ({marks}) GROUP BY owner",
                    owners,
                )
            }
        finally:
            db.close()

    def workspace_meta(self, owner: str) -> dict:
        """Status-independent business metadata of one workspace."""
        meta = {
            "epoch": None,
            "phase": None,
            "accounts": [],
            "archive_count": 0,
            "live_count": 0,
            "last_used_at": None,
        }
        db = self._business()
        if db is None:
            return meta
        try:
            tables = self._tables(db)
            if "workspace_control" in tables:
                row = db.execute(
                    "SELECT epoch, phase FROM workspace_control WHERE owner=?", (owner,)
                ).fetchone()
                if row:
                    meta["epoch"], meta["phase"] = row["epoch"], row["phase"]
            current = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='workspace' AND id='current'",
                (owner,),
            ).fetchone()
            current_id = json.loads(current[0]).get("account_id") if current else None
            connected = set()
            if "platform_connections" in tables:
                connected = {
                    row[0]
                    for row in db.execute(
                        "SELECT account_id FROM platform_connections WHERE owner=? "
                        "AND connection_state='connected'",
                        (owner,),
                    )
                }
            for row in db.execute(
                "SELECT id, payload FROM documents WHERE owner=? AND kind='account' ORDER BY id",
                (owner,),
            ):
                item = json.loads(row["payload"])
                meta["accounts"].append(
                    {
                        "account_id": str(row["id"])[:64],
                        "nickname": str(item.get("nickname") or "未命名账号")[:40],
                        "handle": str(item.get("handle") or "")[:40],
                        "platform": item.get("platform") or "douyin",
                        "current": row["id"] == current_id,
                        "douyin_login_connected": row["id"] in connected,
                        "trial": is_system_pick(item),
                    }
                )
            if "live_sessions" in tables:
                last = None
                count = 0
                for row in db.execute("SELECT payload FROM live_sessions WHERE owner=?", (owner,)):
                    # 系统帮找的账号的场次和自己的账号一样计入陪跑场次。
                    count += 1
                    stamp = _iso_seconds(json.loads(row[0]).get("started_at"))
                    if stamp and (last is None or stamp > last):
                        last = stamp
                meta["live_count"], meta["last_used_at"] = count, last
        finally:
            db.close()
        # The archive index is read only through its own read-only listing (the mirrors carry
        # no workspace guard, so no other module names those tables).
        meta["archive_count"] = len(
            list_archives(
                self.identity.business_path, workspace=IdentityService.workspace_id(owner)
            )
        )
        return meta

    # -- users ----------------------------------------------------------------------

    def _user_rows(self, conn, rows) -> list[dict]:
        users = [dict(row) for row in rows]
        if not users:
            return []
        ids = [u["user_id"] for u in users]
        marks = ",".join("?" * len(ids))
        owners: dict[str, list[str]] = {}
        for row in conn.execute(
            f"SELECT user_id, owner FROM memberships WHERE user_id IN ({marks})", ids
        ):
            owners.setdefault(row[0], []).append(row[1])
        wechat = {
            row[0]
            for row in conn.execute(
                f"SELECT user_id FROM identities WHERE kind='wechat' AND user_id IN ({marks})",
                ids,
            )
        }
        counts = self.account_counts([o for group in owners.values() for o in group])
        return [
            {
                "user_id": u["user_id"],
                "phone_masked": u["phone_masked"],
                "wechat_bound": u["user_id"] in wechat,
                "status": u["status"],
                "created_at": u["created_at"],
                "last_login_at": u["last_login_at"],
                "workspace_count": len(owners.get(u["user_id"], [])),
                "account_count": sum(counts.get(o, 0) for o in owners.get(u["user_id"], [])),
            }
            for u in users
        ]

    def users(self, sort: str, status: str | None, cursor: str | None) -> dict:
        if sort not in ("created", "last_login") or (status and status not in USER_STATUSES):
            raise bad_request()
        offset = offset_of(cursor)
        order = "created_at DESC" if sort == "created" else "COALESCE(last_login_at,0) DESC"
        where, args = ("WHERE status=?", [status]) if status else ("", [])
        with self.store.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM users {where} ORDER BY {order}, user_id LIMIT ? OFFSET ?",
                [*args, PAGE + 1, offset],
            ).fetchall()
            return page(self._user_rows(conn, rows), offset)

    def search(self, phone: str | None, user_id: str | None, account: str | None) -> dict:
        given = [v for v in (phone, user_id, account) if v not in (None, "")]
        if len(given) != 1:
            raise bad_request()
        with self.store.connection() as conn:
            if phone:
                assert self.identity.keys is not None
                hashed = self.identity.keys.phone_hash(normalize_phone(phone))
                rows = conn.execute("SELECT * FROM users WHERE phone_hash=?", (hashed,)).fetchall()
                return {"users": self._user_rows(conn, rows), "workspaces": []}
            if user_id:
                if not HEX32.fullmatch(user_id):
                    raise bad_request()
                rows = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchall()
                return {"users": self._user_rows(conn, rows), "workspaces": []}
        text = (account or "").strip().casefold()
        if not 1 <= len(text) <= 40:
            raise bad_request()
        owners = []
        db = self._business()
        if db is not None:
            try:
                for row in db.execute("SELECT owner, payload FROM documents WHERE kind='account'"):
                    item = json.loads(row[1])
                    nickname = str(item.get("nickname") or "").casefold()
                    handle = str(item.get("handle") or "").casefold()
                    if text in nickname or text == handle:
                        owners.append(row[0])
            finally:
                db.close()
        owners = list(dict.fromkeys(owners))[:PAGE]
        with self.store.connection() as conn:
            members = {}
            if owners:
                marks = ",".join("?" * len(owners))
                for row in conn.execute(
                    f"SELECT user_id, owner FROM memberships WHERE owner IN ({marks})", owners
                ):
                    members.setdefault(row[1], []).append(row[0])
            ids = list(dict.fromkeys(u for o in owners for u in members.get(o, [])))
            rows = (
                conn.execute(
                    f"SELECT * FROM users WHERE user_id IN ({','.join('?' * len(ids))})", ids
                ).fetchall()
                if ids
                else []
            )
            users = self._user_rows(conn, rows)
            spaces = [
                self._workspace_row(conn, owner, members.get(owner, []))
                for owner in owners
                if not members.get(owner)
            ]
        return {"users": users, "workspaces": [s for s in spaces if s]}

    def user_detail(self, user_id: str) -> dict:
        if not HEX32.fullmatch(user_id):
            raise IdentityError("user_not_found")
        current = now()
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            if row is None:
                raise IdentityError("user_not_found")
            summary = self._user_rows(conn, [row])[0]
            sessions = [
                {
                    "session_ref": s["session_ref"],
                    "device": s["ua_summary"],
                    "ip_prefix": s["ip_prefix"],
                    "created_at": s["created_at"],
                    "last_seen_at": s["last_seen_at"],
                    "active": s["revoked_at"] is None
                    and s["idle_expires_at"] > current
                    and s["absolute_expires_at"] > current,
                    "revoked_reason": s["revoked_reason"],
                }
                for s in conn.execute(
                    "SELECT * FROM sessions WHERE user_id=? ORDER BY last_seen_at DESC LIMIT 50",
                    (user_id,),
                )
            ]
            workspaces = []
            for m in conn.execute(
                "SELECT m.owner, m.role, m.created_at FROM memberships m WHERE m.user_id=?",
                (user_id,),
            ):
                item = self._workspace_row(conn, m["owner"], [user_id])
                if item:
                    item["role"] = m["role"]
                    workspaces.append(item)
        login_methods = ["phone"] + (["wechat"] if summary["wechat_bound"] else [])
        return {
            "user": {**summary, "disabled_reason": row["disabled_reason"]},
            "login_methods": login_methods,
            "sessions": sessions,
            "workspaces": workspaces,
        }

    # -- workspaces -----------------------------------------------------------------

    def _workspace_row(self, conn, owner: str, members: list[str] | None = None) -> dict | None:
        row = conn.execute("SELECT * FROM workspaces WHERE owner=?", (owner,)).fetchone()
        if members is None:
            members = [
                r[0]
                for r in conn.execute("SELECT user_id FROM memberships WHERE owner=?", (owner,))
            ]
        summary = self.identity.owner_summary(owner)
        return {
            "workspace_id": row["workspace_id"] if row else IdentityService.workspace_id(owner),
            "status": row["status"] if row else "unregistered",
            "origin": row["origin"] if row else None,
            "registered_at": row["registered_at"] if row else None,
            "claimed_at": row["claimed_at"] if row else None,
            "claimed_by": row["claimed_by"] if row else None,
            "claim_basis": row["claim_basis"] if row else None,
            "members": members,
            "accounts": summary["accounts"],
            "account_count": summary["account_count"],
            "live_count": summary["live_count"],
            "last_used_at": summary["last_used_at"],
        }

    def workspaces(self, status: str | None, cursor: str | None) -> dict:
        if status and status not in WORKSPACE_STATUSES:
            raise bad_request()
        offset = offset_of(cursor)
        where, args = ("WHERE status=?", [status]) if status else ("", [])
        with self.store.connection() as conn:
            owners = [
                r[0]
                for r in conn.execute(
                    f"SELECT owner FROM workspaces {where} "
                    "ORDER BY registered_at DESC, owner LIMIT ? OFFSET ?",
                    [*args, PAGE + 1, offset],
                )
            ]
            return page([self._workspace_row(conn, o) for o in owners], offset)

    def owner_of(self, workspace_id: str) -> str:
        if not HEX64.fullmatch(workspace_id or ""):
            raise IdentityError("workspace_not_found")
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT owner FROM workspaces WHERE workspace_id=?", (workspace_id,)
            ).fetchone()
        if row is None:
            raise IdentityError("workspace_not_found")
        return row[0]

    def workspace_detail(self, workspace_id: str) -> dict:
        owner = self.owner_of(workspace_id)
        with self.store.connection() as conn:
            base = self._workspace_row(conn, owner)
        meta = self.workspace_meta(owner)
        return {
            **{k: v for k, v in base.items() if k != "accounts"},
            "epoch": meta["epoch"],
            "phase": meta["phase"],
            "accounts": meta["accounts"],
            "archive_count": meta["archive_count"],
        }

    # -- usage ----------------------------------------------------------------------

    def usage(self, group: str, period: str, start: str | None, end: str | None) -> dict:
        if group not in ("user", "workspace") or period not in ("day", "week", "month"):
            raise bad_request()
        today = datetime.now(CST).replace(hour=0, minute=0, second=0, microsecond=0)
        first = day_of(start, today - timedelta(days=29))
        last = day_of(end, today)
        if last < first or (last - first).days > MAX_RANGE_DAYS:
            raise bad_request()
        lo, hi = int(first.timestamp()), int((last + timedelta(days=1)).timestamp())

        def bucket(stamp: int) -> str:
            moment = datetime.fromtimestamp(stamp, CST)
            if period == "day":
                return moment.strftime("%Y-%m-%d")
            if period == "week":
                return (moment - timedelta(days=moment.weekday())).strftime("%Y-%m-%d")
            return moment.strftime("%Y-%m")

        with self.store.connection() as conn:
            member_of = {r[0]: r[1] for r in conn.execute("SELECT owner, user_id FROM memberships")}
        totals: dict[tuple[str, str], dict] = {}

        def add(owner: str, stamp: int, field: str, amount: int = 1):
            if group == "user":
                key = member_of.get(owner) or "unassigned"
            else:
                key = IdentityService.workspace_id(owner)
            entry = totals.setdefault(
                (key, bucket(stamp)),
                {
                    "live_count": 0,
                    "live_seconds": 0,
                    "trial_live_count": 0,
                    "portrait_count": 0,
                    "ai_calls": 0,
                },
            )
            entry[field] += amount

        db = self._business()
        current = now()
        if db is not None:
            try:
                tables = self._tables(db)
                if "live_sessions" in tables:
                    for row in db.execute("SELECT owner, payload FROM live_sessions"):
                        item = json.loads(row[1])
                        started = _iso_seconds(item.get("started_at"))
                        if started is None or not lo <= started < hi:
                            continue
                        stopped = _iso_seconds(item.get("stopped_at")) or current
                        if is_system_pick(item):
                            # 照常计入陪跑场次和时长；这里只另记一个其中多少场是系统帮找的。
                            add(row[0], started, "trial_live_count")
                        add(row[0], started, "live_count")
                        add(
                            row[0], started, "live_seconds", max(0, min(stopped, current) - started)
                        )
                for row in db.execute("SELECT owner, payload FROM calls WHERE owner IS NOT NULL"):
                    item = json.loads(row[1])
                    stamp = _iso_seconds(item.get("at"))
                    if stamp is None or not lo <= stamp < hi or item.get("provider") != "deepseek":
                        continue
                    add(row[0], stamp, "ai_calls")
                    if item.get("operation") == "profile":
                        add(row[0], stamp, "portrait_count")
            finally:
                db.close()
        rows = [{"key": key, "bucket": b, **values} for (key, b), values in sorted(totals.items())]
        return {
            "group": group,
            "period": period,
            "from": first.strftime("%Y-%m-%d"),
            "to": last.strftime("%Y-%m-%d"),
            "rows": rows,
        }

    # -- sms ------------------------------------------------------------------------

    def sms_stats(self, date: str | None) -> dict:
        today = datetime.now(CST).replace(hour=0, minute=0, second=0, microsecond=0)
        day = day_of(date, today)
        start = int(day.timestamp())
        # rate_counters day windows start at the Beijing midnight (ratelimit.day_start).
        assert rl.day_start(start) == start
        cap = self.identity.daily_cap()
        limits = {
            "sms_phone_1d": 10,
            "sms_ip_1d": 50,
            "sms_admin_1d": 20,
        }
        with self.store.connection() as conn:
            used = rl.count(conn, "sms_global_day", "all", start)
            at_limit = {
                scope: conn.execute(
                    "SELECT COUNT(*) FROM rate_counters WHERE scope=? AND window_start=? "
                    "AND count>=?",
                    (scope, start, limit),
                ).fetchone()[0]
                for scope, limit in limits.items()
            }
            hourly_hits = {
                scope: conn.execute(
                    "SELECT COUNT(*) FROM rate_counters WHERE scope=? AND window_start>=? "
                    "AND window_start<? AND count>=?",
                    (scope, start, start + 86400, limit),
                ).fetchone()[0]
                for scope, limit in (
                    ("sms_phone_1h", 5),
                    ("sms_ip_1h", 20),
                    ("sms_client_1h", 10),
                )
            }
            challenges = {
                f"{row['purpose']}:{row['send_status']}": row["n"]
                for row in conn.execute(
                    "SELECT purpose, send_status, COUNT(*) AS n FROM sms_challenges "
                    "WHERE created_at>=? AND created_at<? GROUP BY purpose, send_status",
                    (start, start + 86400),
                )
            }
            locks = conn.execute(
                "SELECT COUNT(*) FROM rate_locks WHERE scope LIKE 'verify_lock_%' AND until>?",
                (now(),),
            ).fetchone()[0]
        if cap and used >= cap:
            level = "stopped"
        elif cap and used * 5 >= cap * 4:
            level = "alert"
        elif cap and used * 2 >= cap:
            level = "captcha"
        else:
            level = "normal"
        return {
            "date": day.strftime("%Y-%m-%d"),
            "used": used,
            "cap": cap,
            "level": level,
            "at_daily_limit": at_limit,
            "hourly_windows_at_limit": hourly_hits,
            "challenges": challenges,
            "active_verify_locks": locks,
        }

    # -- audit ----------------------------------------------------------------------

    def audit(
        self,
        table: str,
        start: str | None,
        end: str | None,
        admin_id: str | None,
        cursor: str | None,
    ) -> dict:
        if table not in ("admin", "user"):
            raise bad_request()
        if admin_id and (table != "admin" or not HEX32.fullmatch(admin_id)):
            raise bad_request()
        if cursor not in (None, "") and (not cursor.isdigit() or len(cursor) > 18):
            raise bad_request()
        name = "admin_audit" if table == "admin" else "user_audit"
        where, args = [], []
        if start:
            where.append("at >= ?")
            args.append(int(day_of(start, datetime.now(CST)).timestamp()))
        if end:
            where.append("at < ?")
            args.append(int((day_of(end, datetime.now(CST)) + timedelta(days=1)).timestamp()))
        if admin_id:
            where.append("admin_id = ?")
            args.append(admin_id)
        if cursor:
            where.append("id < ?")
            args.append(int(cursor))
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        with self.store.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM {name} {clause} ORDER BY id DESC LIMIT ?", [*args, PAGE + 1]
            ).fetchall()
        items = []
        for row in rows[:PAGE]:
            item = dict(row)
            try:
                item["detail"] = json.loads(item.pop("detail_json"))
            except ValueError:
                item["detail"] = {}
            item["row_hash"] = item["row_hash"][:16]
            item.pop("prev_hash", None)
            items.append(item)
        return {
            "items": items,
            "next_cursor": str(rows[PAGE - 1]["id"]) if len(rows) > PAGE else None,
        }

"""Identity service: auth modes, SMS login, sessions and claims.

The workspace ``owner`` never changes: users point at existing owners through ``memberships``.
Everything here writes only ``identity.sqlite3``; the business database is read (claim checks).
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import sqlite3
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import captcha as captcha_mod
from . import ratelimit as rl
from .audit import Audit
from .errors import IdentityError
from .keys import IdentityKeys, token_hash
from .sms import FakeSender, make_sender, mask
from .store import IdentityStore

log = logging.getLogger("workbench.entertainment.identity")

MODES = ("off", "optional", "required")
MINUTE, HOUR, DAY = 60, 3600, 86400
SESSION_IDLE, SESSION_ABSOLUTE, SEEN_REFRESH = 30 * DAY, 90 * DAY, HOUR
CODE_TTL, MAX_CODE_ATTEMPTS = 300, 5
CLAIM_LIMIT = 5
LOCK_OWN_FAILURES = 5
DEFAULT_CONSENT_VERSION = "2026-11-09"
# 协议正文文件（纯文本）的大小上限。
LEGAL_MAX_BYTES = 256 * 1024
LEGAL_DOCS = {
    "terms": ("auth_terms_file", "用户协议"),
    "privacy": ("auth_privacy_file", "隐私政策"),
}
USABLE_WORKSPACE = ("active", "system")
SCRIPT_UA = (
    "curl",
    "python",
    "wget",
    "httpclient",
    "go-http",
    "okhttp",
    "java/",
    "libwww",
    "scrapy",
    "node-fetch",
    "axios",
    "headless",
)
PHONE = re.compile(r"1[3-9]\d{9}")
OWNER = re.compile(r"[a-f0-9]{48}")


def now() -> int:
    return int(time.time())


def normalize_phone(raw: object) -> str:
    """'+86' + 11 digits, or ``phone_invalid`` (mainland mobile only, no IoT 140–149)."""
    if not isinstance(raw, str) or len(raw) > 32:
        raise IdentityError("phone_invalid")
    value = re.sub(r"[\s\-]", "", raw)
    if value.startswith("+86"):
        value = value[3:]
    elif value.startswith("86") and len(value) == 13:
        value = value[2:]
    if not PHONE.fullmatch(value) or value.startswith("14"):
        raise IdentityError("phone_invalid")
    return "+86" + value


def _address(host: str | None):
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return None
    if address.version == 6 and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def ip_key(host: str | None) -> str:
    """Rate-limit key: the IPv4 address, or the IPv6 /64."""
    address = _address(host)
    if address is None:
        return "unknown"
    if address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def ip_prefix(host: str | None) -> str:
    """Stored/audited form: IPv4 first three octets, IPv6 /64."""
    address = _address(host)
    if address is None:
        return "unknown"
    if address.version == 6:
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return ".".join(str(address).split(".")[:3]) + ".*"


def ua_summary(ua: str | None) -> str:
    ua = ua or ""
    browser = next(
        (
            name
            for token, name in (
                ("MicroMessenger", "WeChat"),
                ("Edg/", "Edge"),
                ("Firefox/", "Firefox"),
                ("Chrome/", "Chrome"),
                ("Safari/", "Safari"),
            )
            if token in ua
        ),
        "其他浏览器",
    )
    system = next(
        (
            name
            for token, name in (
                ("iPhone", "iOS"),
                ("iPad", "iPadOS"),
                ("Android", "Android"),
                ("Windows", "Windows"),
                ("Mac OS X", "macOS"),
                ("Linux", "Linux"),
            )
            if token in ua
        ),
        "其他系统",
    )
    return f"{browser} / {system}"


def scripted_ua(ua: str | None) -> bool:
    lowered = (ua or "").strip().lower()
    return not lowered or any(token in lowered for token in SCRIPT_UA)


def masked(e164: str) -> str:
    return mask(e164)


@dataclass
class Auth:
    """How a request is identified (``request.state.auth``)."""

    state: str = "anonymous"  # anonymous | device | user
    owner: str | None = None
    user_id: str | None = None
    user: dict | None = None
    session_hash: str | None = None
    device_owner: str | None = None
    error: str | None = None  # legacy code to answer business routes with
    workspace: str | None = None  # ready | none | unavailable (user state only)
    extra: dict = field(default_factory=dict)


@dataclass
class Client:
    """Request facts the identity layer may use (never the raw cookies of other names)."""

    host: str | None
    user_agent: str | None
    client_id: str | None  # boban_auth_client cookie value


class IdentityService:
    def __init__(self, data_root: Path, settings: dict, business_path: Path, *, public: bool):
        self.settings = settings
        self.business_path = Path(business_path)
        self.store = IdentityStore(Path(data_root))
        self.audit = Audit(self.store)
        mode = settings.get("auth_mode", "off")
        if mode not in MODES:
            log.warning("unknown auth_mode setting; running with auth_mode=off")
            mode = "off"
        self.mode = mode
        self.keys: IdentityKeys | None = None
        if settings.get("identity_key_path"):
            self.keys = IdentityKeys.from_file(
                Path(settings["identity_key_path"]),
                str(settings.get("identity_key_id") or ""),
                Path(data_root),
            )
        if self.mode != "off" and self.keys is None:
            raise ValueError("auth_mode_requires_identity_key")
        # 协议正文和站外联系方式是打开登录的前置条件。缺了不拒绝启动
        # （漏配不能变成全站停服）：照常运行，只是不开放新登录；required 按 optional 跑
        # （设备工作区照常可用），记日志，由 app 发运行告警。发布预检（the release script check）先拦下。
        self.configured_mode = mode
        self.legal_problems: list[str] = self._legal_problems() if mode != "off" else []
        if self.legal_problems:
            log.error("auth_legal_not_ready problems=%s", ",".join(self.legal_problems))
            if self.mode == "required":
                self.mode = "optional"
        self.sender = make_sender(settings, Path(data_root), public=public)
        self.quiesce = None  # async callable(owner), bound by the app
        self._watchers: dict[str, dict] = defaultdict(dict)
        self._last_cap_alert = 0
        from .deletion import AccountDeletion  # (imports this module)

        self.deletion = AccountDeletion(self)

    # ------------------------------------------------------------------ settings

    @property
    def identity_ready(self) -> bool:
        """登录体系本身可用（开了、有密钥）：已登录用户的操作（注销、验证身份）和后台管理员登录看它。"""
        return self.mode != "off" and self.keys is not None

    @property
    def login_available(self) -> bool:
        """开放新登录：还要协议正文和站外联系方式都在。"""
        return self.identity_ready and not self.legal_problems

    def _legal_file(self, kind: str) -> Path | None:
        value = self.settings.get(LEGAL_DOCS[kind][0])
        return Path(value) if isinstance(value, str) and Path(value).is_absolute() else None

    def _legal_text(self, kind: str) -> str | None:
        """The document's text, or None when missing, empty, too large or unreadable."""
        path = self._legal_file(kind)
        if path is None:
            return None
        try:
            if not path.is_file() or path.stat().st_size > LEGAL_MAX_BYTES:
                return None
            text = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return None
        return text or None

    def _legal_problems(self) -> list[str]:
        problems = [f"{kind}_missing" for kind in LEGAL_DOCS if self._legal_text(kind) is None]
        if not self.support_contact():
            problems.append("support_contact_missing")
        return problems

    def support_contact(self) -> str:
        """站外联系方式（例如「微信：xxx」），显示在登录前那几页的「请联系我们」后面。"""
        value = self.settings.get("support_contact")
        return value.strip()[:80] if isinstance(value, str) else ""

    def legal_doc(self, kind: str) -> dict:
        """《用户协议》《隐私政策》正文（纯文本）；没有就 legal_doc_unavailable。"""
        if kind not in LEGAL_DOCS:
            raise IdentityError("legal_doc_unavailable")
        text = self._legal_text(kind)
        if text is None:
            raise IdentityError("legal_doc_unavailable")
        return {
            "kind": kind,
            "title": LEGAL_DOCS[kind][1],
            "version": self.consent_versions()[kind],
            "text": text,
        }

    def consent_versions(self) -> dict:
        return {
            "terms": str(self.settings.get("auth_terms_version") or DEFAULT_CONSENT_VERSION),
            "privacy": str(self.settings.get("auth_privacy_version") or DEFAULT_CONSENT_VERSION),
        }

    def daily_cap(self) -> int:
        value = self.settings.get("sms_daily_cap", 500)
        return value if isinstance(value, int) and value >= 0 else 500

    def _require_login(self, *, new_login: bool = False):
        """new_login：用户新登录（发登录验证码、登录）要求 login_available；其余（注销、/me、
        后台管理员）只要求 identity_ready，协议正文缺了也不能挡住注销。"""
        if not (self.login_available if new_login else self.identity_ready):
            raise IdentityError("login_disabled")

    # ------------------------------------------------------------------ workspaces

    @staticmethod
    def workspace_id(owner: str) -> str:
        return hashlib.sha256(owner.encode()).hexdigest()

    def workspace(self, owner: str) -> dict | None:
        with self.store.connection() as conn:
            row = conn.execute("SELECT * FROM workspaces WHERE owner=?", (owner,)).fetchone()
        return dict(row) if row else None

    def _device_state(self, conn, owner: str) -> tuple[bool, sqlite3.Row | None]:
        """(usable by the old device cookie, workspaces row)."""
        if conn.execute(
            "SELECT 1 FROM legacy_device_revocations WHERE owner=?", (owner,)
        ).fetchone():
            return False, None
        row = conn.execute("SELECT * FROM workspaces WHERE owner=?", (owner,)).fetchone()
        if row is None or row["status"] == "unclaimed":
            return True, row
        if row["status"] == "system":
            member = conn.execute(
                "SELECT 1 FROM memberships WHERE owner=? LIMIT 1", (owner,)
            ).fetchone()
            return member is None, row
        return False, row

    def register(self, conn, owner: str, *, status="unclaimed", origin="beta") -> bool:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO workspaces(owner,workspace_id,status,origin,registered_at) "
            "VALUES (?,?,?,?,?)",
            (owner, self.workspace_id(owner), status, origin, now()),
        )
        return cursor.rowcount == 1

    def owner_allowed(self, owner: str, *, background: bool = False) -> bool:
        """Entries outside the HTTP middleware (capability, background jobs; ."""
        row = self.workspace(owner)
        if row is None:
            return True
        if row["status"] in ("disabled", "deleting", "deleted"):
            return False
        if background and row["status"] == "unclaimed" and self.mode == "required":
            return False
        return True

    # ------------------------------------------------------------------ sessions

    def _session_row(self, conn, token: str | None):
        if not token or len(token) > 128:
            return None
        row = conn.execute(
            "SELECT s.*, u.status AS user_status, u.phone_masked, u.created_at AS user_created "
            "FROM sessions s JOIN users u USING(user_id) WHERE s.token_hash=?",
            (token_hash(token),),
        ).fetchone()
        current = now()
        if (
            row is None
            or row["revoked_at"] is not None
            or row["user_status"] == "deleted"
            or current >= row["idle_expires_at"]
            or current >= row["absolute_expires_at"]
        ):
            return None
        return row

    def session(self, token: str | None) -> dict | None:
        with self.store.connection() as conn:
            row = self._session_row(conn, token)
        if row is None:
            return None
        current = now()
        if current - row["last_seen_at"] >= SEEN_REFRESH:
            with self.store.connection(write=True) as conn:
                conn.execute(
                    "UPDATE sessions SET last_seen_at=?, idle_expires_at=? "
                    "WHERE token_hash=? AND revoked_at IS NULL",
                    (
                        current,
                        min(current + SESSION_IDLE, row["absolute_expires_at"]),
                        row["token_hash"],
                    ),
                )
        return dict(row)

    def authenticate(self, session_token: str | None, device_owner: str | None) -> Auth:
        """ Never trusts anything but server rows and signed cookies."""
        session = self.session(session_token)
        if session is not None:
            user = {
                "user_id": session["user_id"],
                "phone_masked": session["phone_masked"],
                "wechat_bound": False,
            }
            auth = Auth(
                state="user",
                user_id=session["user_id"],
                user=user,
                session_hash=session["token_hash"],
                device_owner=device_owner,
            )
            if session["user_status"] == "deleting":
                # cooling-off / deletion under way. The account may only see its
                # deletion (and cancel it); the workspace is unavailable (BB-USR-3004).
                auth.error, auth.workspace = "workspace_unavailable", "unavailable"
                auth.extra["deletion"] = self.deletion.for_user(session["user_id"]) or {
                    "state": "deleting",
                    "can_cancel": False,
                }
                return auth
            if session["user_status"] != "active":
                auth.error, auth.workspace = "account_disabled", "unavailable"
                return auth
            owner = session["current_owner"]
            if owner is None:
                auth.error, auth.workspace = "workspace_required", "none"
                return auth
            with self.store.connection() as conn:
                ok = conn.execute(
                    "SELECT 1 FROM memberships m JOIN workspaces w USING(owner) "
                    "WHERE m.user_id=? AND m.owner=? AND w.status IN ('active','system')",
                    (session["user_id"], owner),
                ).fetchone()
            if not ok:
                auth.error, auth.workspace = "workspace_unavailable", "unavailable"
                return auth
            auth.owner, auth.workspace = owner, "ready"
            return auth
        if device_owner:
            with self.store.connection() as conn:
                usable, row = self._device_state(conn, device_owner)
            if usable and self.mode in ("off", "optional"):
                if self.mode == "optional" and row is None:
                    with self.store.connection(write=True) as conn:
                        self.register(conn, device_owner)
                return Auth(state="device", owner=device_owner, device_owner=device_owner)
            return Auth(device_owner=device_owner, error="login_required")
        return Auth(error="session_required" if self.mode == "off" else "login_required")

    def _new_session(self, conn, user_id: str, owner: str | None, client: Client) -> str:
        token = secrets.token_urlsafe(32)
        current = now()
        conn.execute(
            "INSERT INTO sessions(token_hash,session_ref,user_id,current_owner,created_at,"
            "last_seen_at,idle_expires_at,absolute_expires_at,ip_prefix,ua_summary) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                token_hash(token),
                secrets.token_hex(8),
                user_id,
                owner,
                current,
                current,
                current + SESSION_IDLE,
                current + SESSION_ABSOLUTE,
                ip_prefix(client.host),
                ua_summary(client.user_agent),
            ),
        )
        return token

    def _revoke(self, conn, where: str, args: tuple, reason: str) -> list[str]:
        hashes = [
            row[0]
            for row in conn.execute(
                f"SELECT token_hash FROM sessions WHERE revoked_at IS NULL AND {where}", args
            )
        ]
        if hashes:
            conn.execute(
                f"UPDATE sessions SET revoked_at=?, revoked_reason=? "
                f"WHERE revoked_at IS NULL AND {where}",
                (now(), reason, *args),
            )
        return hashes

    def _notify(self, hashes: list[str]) -> None:
        """Wake long connections of revoked sessions; safe from any thread."""
        for value in hashes:
            for event, loop in list(self._watchers.get(value, {}).items()):
                try:
                    loop.call_soon_threadsafe(event.set)
                except RuntimeError:  # loop already closed
                    pass

    def watch(self, session_hash: str) -> asyncio.Event:
        """Event set when this session is revoked (long connections close on it)."""
        event = asyncio.Event()
        self._watchers[session_hash][event] = asyncio.get_running_loop()
        return event

    def unwatch(self, session_hash: str, event: asyncio.Event) -> None:
        events = self._watchers.get(session_hash)
        if events is not None:
            events.pop(event, None)
            if not events:
                self._watchers.pop(session_hash, None)

    def logout(self, token: str | None, client: Client) -> int:
        if not token or len(token) > 128:
            return 0
        with self.store.connection(write=True) as conn:
            row = conn.execute(
                "SELECT user_id FROM sessions WHERE token_hash=? AND revoked_at IS NULL",
                (token_hash(token),),
            ).fetchone()
            hashes = self._revoke(conn, "token_hash=?", (token_hash(token),), "logout")
            if row:
                self.audit.append(
                    "user", conn, user_id=row[0], action="logout", ip_prefix=ip_prefix(client.host)
                )
        self._notify(hashes)
        return len(hashes)

    def logout_all(self, token: str | None, client: Client) -> int:
        with self.store.connection() as conn:
            row = self._session_row(conn, token)
        if row is None:
            return self.logout(token, client)
        return self.revoke_sessions(
            row["user_id"],
            reason="logout_all",
            actor={"kind": "user", "id": row["user_id"], "ip_prefix": ip_prefix(client.host)},
        )

    def revoke_sessions(
        self, user_id: str, session_ref: str | None = None, *, reason: str, actor: dict
    ) -> int:
        with self.store.connection(write=True) as conn:
            if session_ref is None:
                hashes = self._revoke(conn, "user_id=?", (user_id,), reason)
            else:
                hashes = self._revoke(
                    conn, "user_id=? AND session_ref=?", (user_id, session_ref), reason
                )
            if actor.get("kind") == "user":
                self.audit.append(
                    "user",
                    conn,
                    user_id=user_id,
                    action="logout_all" if reason == "logout_all" else "session_revoked",
                    ip_prefix=actor.get("ip_prefix"),
                    detail={"revoked": len(hashes), "reason": reason},
                )
        self._notify(hashes)
        return len(hashes)

    # ------------------------------------------------------------------ captcha

    def captcha_new(self, client: Client) -> dict:
        current = now()
        with self.store.connection(write=True) as conn:
            if (
                rl.incr(conn, "captcha_ip_1m", ip_key(client.host), rl.window_start(current, 60))
                > 20
            ):
                raise IdentityError("sms_rate_limited", details={"retry_after": 60 - current % 60})
            text = captcha_mod.answer()
            captcha_id = secrets.token_hex(16)
            conn.execute(
                "INSERT INTO captchas(captcha_id,answer_mac,created_at,expires_at) "
                "VALUES (?,?,?,?)",
                (
                    captcha_id,
                    self._captcha_mac(captcha_id, text),
                    current,
                    current + captcha_mod.TTL,
                ),
            )
            conn.execute("DELETE FROM captchas WHERE expires_at < ?", (current - DAY,))
        return {
            "captcha_id": captcha_id,
            "image": captcha_mod.render(text),
            "expires_in": captcha_mod.TTL,
        }

    def _captcha_mac(self, captcha_id: str, text: str) -> str:
        normalized = captcha_mod.normalize(text)
        if self.keys is not None:
            return self.keys.mac("captcha_mac", captcha_id, normalized)
        # Login disabled (no key): a captcha can still be shown for frontend development.
        return hashlib.sha256(f"{captcha_id}\x1f{normalized}".encode()).hexdigest()

    def captcha_check(self, conn, captcha_id, answer) -> bool | None:
        """True passed / False wrong / None missing or expired. Consumes it either way."""
        if not isinstance(captcha_id, str) or not isinstance(answer, str) or len(answer) > 16:
            return None
        row = conn.execute(
            "SELECT * FROM captchas WHERE captcha_id=? AND consumed_at IS NULL AND expires_at>?",
            (captcha_id, now()),
        ).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE captchas SET consumed_at=? WHERE captcha_id=?", (now(), captcha_id))
        return secrets.compare_digest(row["answer_mac"], self._captcha_mac(captcha_id, answer))

    # ------------------------------------------------------------------ SMS

    def _captcha_needed(self, conn, phone_hash, client: Client, current: int, purpose) -> bool:
        if purpose == "reverify":
            # Signed-in account re-verifying its own number: no picture puzzle; the
            # per-number limits and the site cap below still apply.
            return False
        hour = rl.window_start(current, HOUR)
        if (
            purpose == "login"
            and rl.count(conn, "sms_global_day", "all", rl.day_start(current)) * 2
            >= self.daily_cap()
        ):
            return True
        if rl.count(conn, "sms_ip_1h", ip_key(client.host), hour) >= 2:
            return True
        if client.client_id and rl.count(conn, "sms_client_1h", client.client_id, hour) >= 2:
            return True
        if scripted_ua(client.user_agent):
            return True
        return (
            rl.count(conn, "verify_fail_phone_15m", phone_hash, rl.window_start(current, 900)) >= 10
        )

    def send_code(
        self,
        phone: object,
        client: Client,
        *,
        captcha_id=None,
        captcha_answer=None,
        purpose: str = "login",
        admin_key: str | None = None,
    ) -> dict:
        """``purpose='admin_login'`` skips the site cap;
        the caller decides whether the number is an admin and passes ``admin_key``."""
        self._require_login(new_login=purpose == "login")
        e164 = normalize_phone(phone)
        assert self.keys is not None
        phone_hash = self.keys.phone_hash(e164)
        current = now()
        hour, day = rl.window_start(current, HOUR), rl.day_start(current)
        ipk = ip_key(client.host)
        captcha_error = None
        blocked = None
        with self.store.connection(write=True) as conn:
            rl.prune(conn, current)
            if self._captcha_needed(conn, phone_hash, client, current, purpose):
                passed = (
                    self.captcha_check(conn, captcha_id, captcha_answer)
                    if captcha_id is not None
                    else None
                )
                if passed is None:
                    captcha_error = "captcha_required"
                elif passed is False:
                    captcha_error = "captcha_invalid"
            if captcha_error is None:
                checks = [
                    ("sms_phone_1m", phone_hash, rl.window_start(current, MINUTE), 1, MINUTE),
                    ("sms_phone_1h", phone_hash, hour, 5, HOUR),
                    ("sms_phone_1d", phone_hash, day, 10, DAY),
                    ("sms_ip_1h", ipk, hour, 20, HOUR),
                    ("sms_ip_1d", ipk, day, 50, DAY),
                ]
                if client.client_id:
                    checks.append(("sms_client_1h", client.client_id, hour, 10, HOUR))
                if purpose == "admin_login":
                    checks.append(("sms_admin_1d", admin_key or phone_hash, day, 20, DAY))
                for scope, key, start, limit, span in checks:
                    if blocked is None and rl.count(conn, scope, key, start) >= limit:
                        retry = start + span - current if span != DAY else day + DAY - current
                        blocked = IdentityError("sms_rate_limited", details={"retry_after": retry})
                if (
                    blocked is None
                    and purpose in ("login", "reverify")
                    and rl.count(conn, "sms_global_day", "all", day) >= self.daily_cap()
                ):
                    blocked = IdentityError(
                        "sms_busy", details={"retry_after": day + DAY - current}
                    )
            # Refused sends still commit: a captcha consumed above stays consumed (no reuse).
            if captcha_error is None and blocked is None:
                for scope, key, start, _, _ in checks:
                    rl.incr(conn, scope, key, start)
                if purpose in ("login", "reverify"):
                    used = rl.incr(conn, "sms_global_day", "all", day)
                    self._cap_alert(used, current)
                code = f"{secrets.randbelow(10**6):06d}"
                challenge_id = secrets.token_hex(16)
                conn.execute(
                    "UPDATE sms_challenges SET superseded_at=? WHERE phone_hash=? AND purpose=? "
                    "AND consumed_at IS NULL AND superseded_at IS NULL",
                    (current, phone_hash, purpose),
                )
                conn.execute(
                    "INSERT INTO sms_challenges(challenge_id,phone_hash,purpose,code_mac,"
                    "created_at,expires_at) VALUES (?,?,?,?,?,?)",
                    (
                        challenge_id,
                        phone_hash,
                        purpose,
                        self.keys.mac("code_mac", e164, code, challenge_id),
                        current,
                        current + CODE_TTL,
                    ),
                )
        if captcha_error:
            # Commit first: the consumed captcha stays consumed.
            raise IdentityError(captcha_error)
        if blocked is not None:
            raise blocked
        result = self.sender.send_code(e164, code, purpose=purpose)
        del code
        with self.store.connection(write=True) as conn:
            conn.execute(
                "UPDATE sms_challenges SET send_status=? WHERE challenge_id=?",
                ("sent" if result.ok else "failed", challenge_id),
            )
        log.info(
            "sms code challenge=%s phone=%s purpose=%s result=%s",
            challenge_id,
            masked(e164),
            purpose,
            result.code,
        )
        if not result.ok:
            raise IdentityError("sms_unavailable")
        return {"challenge_id": challenge_id, "expires_in": CODE_TTL, "resend_after": MINUTE}

    def _cap_alert(self, used: int, current: int) -> None:
        cap = self.daily_cap()
        if cap and used * 5 >= cap * 4 and current - self._last_cap_alert >= HOUR:
            self._last_cap_alert = current
            log.warning("sms_cap_alert used=%s cap=%s", used, cap)

    def check_code(
        self, challenge_id: object, phone: object, code: object, client: Client, purpose: str
    ) -> str:
        """Verify and consume a code. Returns the e164 number or raises IdentityError."""
        e164 = normalize_phone(phone)
        assert self.keys is not None
        phone_hash = self.keys.phone_hash(e164)
        current = now()
        failure = None
        with self.store.connection(write=True) as conn:
            for scope, key in (
                ("verify_lock_phone_ip", f"{phone_hash}|{ip_key(client.host)}"),
                ("verify_lock_phone_client", f"{phone_hash}|{client.client_id or '-'}"),
            ):
                if key.endswith("|-"):
                    continue
                left = rl.locked(conn, scope, key, current)
                if left:
                    raise IdentityError("verify_locked", details={"retry_after": left})
            row = (
                conn.execute(
                    "SELECT * FROM sms_challenges WHERE challenge_id=?", (challenge_id,)
                ).fetchone()
                if isinstance(challenge_id, str) and len(challenge_id) <= 64
                else None
            )
            if (
                row is None
                or row["phone_hash"] != phone_hash
                or row["purpose"] != purpose
                or row["consumed_at"] is not None
                or row["superseded_at"] is not None
                or row["expires_at"] <= current
                or row["attempts"] >= MAX_CODE_ATTEMPTS
            ):
                raise IdentityError("challenge_expired")
            valid = (
                isinstance(code, str)
                and re.fullmatch(r"\d{6}", code) is not None
                and secrets.compare_digest(
                    row["code_mac"], self.keys.mac("code_mac", e164, code, row["challenge_id"])
                )
            )
            if valid:
                conn.execute(
                    "UPDATE sms_challenges SET consumed_at=? WHERE challenge_id=?",
                    (current, row["challenge_id"]),
                )
            else:
                attempts = row["attempts"] + 1
                conn.execute(
                    "UPDATE sms_challenges SET attempts=? WHERE challenge_id=?",
                    (attempts, row["challenge_id"]),
                )
                window = rl.window_start(current, 900)
                failures = rl.incr(conn, "verify_fail_phone_15m", phone_hash, window)
                # Lock only the IP / browser that produced the failures themselves, so a few
                # typos from the real owner never lock them out after someone else guessed.
                keyed = [("verify_lock_phone_ip", f"{phone_hash}|{ip_key(client.host)}")]
                if client.client_id:
                    keyed.append(("verify_lock_phone_client", f"{phone_hash}|{client.client_id}"))
                for scope, key in keyed:
                    own = rl.incr(conn, scope.replace("lock", "fail"), key, window)
                    if failures >= 10 and own >= LOCK_OWN_FAILURES:
                        rl.lock(conn, scope, key, current + 30 * MINUTE)
                failure = max(0, MAX_CODE_ATTEMPTS - attempts)
        if failure is not None:
            raise IdentityError("code_invalid", details={"attempts_left": failure})
        return e164

    def verify_login(
        self,
        challenge_id: object,
        phone: object,
        code: object,
        consent: object,
        client: Client,
        *,
        old_token: str | None = None,
    ) -> tuple[str, dict]:
        """Returns (new session token, response body).

         (v1.2+): ``next`` follows ``workspace`` only. Whether this device still
        holds a claimable workspace is answered afterwards by ``/session``'s ``claim_hint``.
        """
        self._require_login(new_login=True)
        normalize_phone(phone)
        versions = self.consent_versions()
        if not (
            isinstance(consent, dict)
            and consent.get("agreed") is True
            and consent.get("terms") == versions["terms"]
            and consent.get("privacy") == versions["privacy"]
        ):
            raise IdentityError("consent_required")
        e164 = self.check_code(challenge_id, phone, code, client, "login")
        assert self.keys is not None
        phone_hash = self.keys.phone_hash(e164)
        current = now()
        prefix = ip_prefix(client.host)
        disabled = False
        deleting = None
        with self.store.connection(write=True) as conn:
            user = conn.execute("SELECT * FROM users WHERE phone_hash=?", (phone_hash,)).fetchone()
            if user is not None and user["status"] == "deleting":
                # sign-in during the cooling-off only leads to the cancel page; once a
                # super admin started the deletion it is no longer possible.
                job = self.deletion._open_job(conn, user["user_id"])
                if job is None or job["state"] != "deleting":
                    disabled = "account_deleting"
                else:
                    deleting = self.deletion.public(job)
            new_user = user is None
            if new_user:
                user_id = uuid.uuid4().hex
                conn.execute(
                    "INSERT INTO users(user_id,status,phone_cipher,phone_key_id,phone_hash,"
                    "phone_masked,created_at,updated_at,last_login_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        user_id,
                        "active",
                        self.keys.encrypt_phone(user_id, e164),
                        self.keys.key_id,
                        phone_hash,
                        masked(e164),
                        current,
                        current,
                        current,
                    ),
                )
            else:
                user_id = user["user_id"]
                if user["status"] not in ("active", "deleting"):
                    disabled = True
            if not disabled:
                for doc, version in versions.items():
                    conn.execute(
                        "INSERT OR IGNORE INTO consents VALUES (?,?,?,?,?)",
                        (user_id, doc, version, current, prefix),
                    )
                conn.execute(
                    "UPDATE users SET last_login_at=?, updated_at=? WHERE user_id=?",
                    (current, current, user_id),
                )
                old = (
                    self._revoke(conn, "token_hash=?", (token_hash(old_token),), "relogin")
                    if old_token and len(old_token) <= 128
                    else []
                )
                owner = self._default_owner(conn, user_id)
                token = self._new_session(conn, user_id, owner, client)
                self.audit.append(
                    "user",
                    conn,
                    user_id=user_id,
                    action="login_new_user" if new_user else "login",
                    ip_prefix=prefix,
                    detail={"phone": masked(e164), "ua": ua_summary(client.user_agent)},
                )
        if disabled:
            raise IdentityError(disabled if isinstance(disabled, str) else "account_disabled")
        self._notify(old)
        body = {
            "user": {"user_id": user_id, "phone_masked": masked(e164), "wechat_bound": False},
            "new_user": new_user,
            "workspace": "ready" if owner else "none",
            "next": "claim_check" if owner is None else "ready",
        }
        if deleting is not None:
            body.update(workspace="unavailable", next="ready", deletion=deleting)
        return token, body

    @staticmethod
    def _blocked_member(conn, user_id: str) -> bool:
        return (
            conn.execute(
                "SELECT 1 FROM memberships m JOIN workspaces w USING(owner) "
                "WHERE m.user_id=? AND w.status IN ('disabled','deleting')",
                (user_id,),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _default_owner(conn, user_id: str) -> str | None:
        row = conn.execute(
            "SELECT m.owner FROM memberships m JOIN workspaces w USING(owner) "
            "WHERE m.user_id=? AND w.status IN ('active','system') ORDER BY m.created_at LIMIT 1",
            (user_id,),
        ).fetchone()
        return row[0] if row else None

    # ------------------------------------------------------------------ business reads

    def _business(self):
        return sqlite3.connect(f"file:{self.business_path}?mode=ro", uri=True, timeout=15)

    def owner_summary(self, owner: str) -> dict:
        """Accounts (nickname/platform), live count, last use; metadata only."""
        if not self.business_path.exists():
            return {"accounts": [], "account_count": 0, "live_count": 0, "last_used_at": None}
        db = self._business()
        try:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            accounts = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind='account' ORDER BY id",
                    (owner,),
                )
            ]
            current = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='workspace' AND id='current'",
                (owner,),
            ).fetchone()
            current_id = json.loads(current[0]).get("account_id") if current else None
            lives = (
                [
                    json.loads(row[0])
                    for row in db.execute(
                        "SELECT payload FROM live_sessions WHERE owner=?", (owner,)
                    )
                ]
                if "live_sessions" in tables
                else []
            )
        finally:
            db.close()
        last = None
        for item in lives:
            stamp = item.get("started_at") or item.get("created_at")
            try:
                value = int(datetime.fromisoformat(stamp).timestamp()) if stamp else None
            except (TypeError, ValueError):
                value = None
            if value and (last is None or value > last):
                last = value
        return {
            "accounts": [
                {
                    "nickname": str(item.get("nickname") or item.get("handle") or "未命名账号")[
                        :40
                    ],
                    "platform": item.get("platform") or "douyin",
                    "current": item.get("id") == current_id,
                }
                for item in accounts[:5]
            ],
            "account_count": len(accounts),
            "live_count": len(lives),
            "last_used_at": last,
        }

    def _has_content(self, owner: str) -> bool:
        summary = self.owner_summary(owner)
        return bool(summary["account_count"] or summary["live_count"])

    def _phase(self, owner: str) -> str:
        if not self.business_path.exists():
            return "ready"
        db = self._business()
        try:
            row = db.execute(
                "SELECT phase FROM workspace_control WHERE owner=?", (owner,)
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        finally:
            db.close()
        return row[0] if row else "ready"

    def _claim_reason(self, owner: str | None) -> str | None:
        if not owner or not OWNER.fullmatch(owner):
            return "no_device"
        with self.store.connection() as conn:
            if conn.execute(
                "SELECT 1 FROM legacy_device_revocations WHERE owner=?", (owner,)
            ).fetchone():
                return "not_claimable"
            row = conn.execute("SELECT status FROM workspaces WHERE owner=?", (owner,)).fetchone()
        if row is not None and row[0] == "system":
            return "system"
        if row is not None and row[0] != "unclaimed":
            return "not_claimable"
        if not self._has_content(owner):
            return "not_claimable"
        if self._phase(owner) != "ready":
            return "resetting"
        return None

    def device_claim_hint(self, auth: Auth) -> bool:
        return auth.device_owner is not None and self._claim_reason(auth.device_owner) is None

    # ------------------------------------------------------------------ claim / create

    def _user_workspace(self, user_id: str) -> tuple[str | None, str]:
        with self.store.connection() as conn:
            owner = self._default_owner(conn, user_id)
        if owner is None:
            return None, "none"
        return owner, "has_content" if self._has_content(owner) else "empty"

    def _claim_budget(self, conn, user_id: str, current: int) -> None:
        if rl.count(conn, "claim_user_1h", user_id, rl.window_start(current, HOUR)) >= CLAIM_LIMIT:
            raise IdentityError("claim_rate_limited")
        rl.incr(conn, "claim_user_1h", user_id, rl.window_start(current, HOUR))

    @staticmethod
    def _no_deletion(auth: Auth) -> None:
        """An account being deleted gets no workspace (BB-USR-3004), never a fresh one."""
        if auth.extra.get("deletion") is not None:
            raise IdentityError("workspace_unavailable")

    def claim_check(self, auth: Auth, client: Client) -> dict:
        if auth.state != "user" or auth.user_id is None or auth.error == "account_disabled":
            raise IdentityError("login_required")
        self._no_deletion(auth)
        _, user_workspace = self._user_workspace(auth.user_id)
        reason = self._claim_reason(auth.device_owner)
        if reason is None and user_workspace == "has_content":
            reason = "has_workspace"
        if reason is not None:
            return {"claimable": False, "reason": reason, "user_workspace": user_workspace}
        current = now()
        with self.store.connection(write=True) as conn:
            self._claim_budget(conn, auth.user_id, current)
            self.register(conn, auth.device_owner)
        summary = self.owner_summary(auth.device_owner)
        return {
            "claimable": True,
            "reason": None,
            "candidate": {
                "workspace_id": self.workspace_id(auth.device_owner),
                "accounts": summary["accounts"],
                "account_count": summary["account_count"],
                "last_used_at": summary["last_used_at"],
            },
            "user_workspace": user_workspace,
        }

    def claim(self, auth: Auth, workspace_id: object, client: Client) -> str:
        """Returns the claimed owner. """
        if auth.state != "user" or auth.user_id is None or auth.error == "account_disabled":
            raise IdentityError("login_required")
        self._no_deletion(auth)
        owner = auth.device_owner
        current = now()
        prefix = ip_prefix(client.host)
        with self.store.connection(write=True) as conn:
            self._claim_budget(conn, auth.user_id, current)
        reason = self._claim_reason(owner)
        if reason is None and workspace_id != self.workspace_id(owner):
            reason = "workspace_mismatch"
        if reason == "resetting":
            raise IdentityError("workspace_not_ready")
        if reason is not None:
            self.audit.append(
                "user",
                user_id=auth.user_id,
                action="claim_rejected",
                ip_prefix=prefix,
                detail={"reason": reason},
            )
            raise IdentityError("claim_unavailable")
        existing, kind = self._user_workspace(auth.user_id)
        if kind == "has_content":
            raise IdentityError("claim_has_workspace")
        with self.store.connection(write=True) as conn:
            self.register(conn, owner)
            # Re-check under the write lock (also when there was none: a parallel create or
            # claim must not leave the user with two workspaces).
            if self._default_owner(conn, auth.user_id) != existing or self._blocked_member(
                conn, auth.user_id
            ):
                raise IdentityError("claim_unavailable")
            cursor = conn.execute(
                "UPDATE workspaces SET status='active', claimed_at=?, claimed_by=?, "
                "claim_basis='device' WHERE owner=? AND status='unclaimed'",
                (current, auth.user_id, owner),
            )
            if cursor.rowcount != 1:
                raise IdentityError("claim_unavailable")
            conn.execute(
                "INSERT INTO memberships(user_id,owner,role,created_at) VALUES (?,?,?,?)",
                (auth.user_id, owner, "owner", current),
            )
            conn.execute(
                "INSERT OR REPLACE INTO legacy_device_revocations VALUES (?,?,?)",
                (owner, current, "claimed"),
            )
            if existing is not None:
                conn.execute(
                    "UPDATE workspaces SET status='deleted' WHERE owner=? AND origin='created'",
                    (existing,),
                )
                conn.execute(
                    "DELETE FROM memberships WHERE user_id=? AND owner=?",
                    (auth.user_id, existing),
                )
            conn.execute(
                "UPDATE sessions SET current_owner=? WHERE user_id=? AND revoked_at IS NULL "
                "AND (current_owner IS NULL OR current_owner=?)",
                (owner, auth.user_id, existing),
            )
            self.audit.append(
                "user",
                conn,
                user_id=auth.user_id,
                action="claim",
                target_kind="workspace",
                target_id=self.workspace_id(owner),
                ip_prefix=prefix,
                detail={"replaced_empty": self.workspace_id(existing) if existing else None},
            )
        return owner

    def create_workspace(self, auth: Auth, client: Client) -> tuple[str, bool]:
        if auth.state != "user" or auth.user_id is None or auth.error == "account_disabled":
            raise IdentityError("login_required")
        self._no_deletion(auth)
        current = now()
        with self.store.connection(write=True) as conn:
            if (
                conn.execute(
                    "SELECT 1 FROM users WHERE user_id=? AND status='active'", (auth.user_id,)
                ).fetchone()
                is None
            ):
                raise IdentityError("workspace_unavailable")
            # (v1.4): a usable workspace the user already has is returned first,
            # even when another of theirs is disabled; only without one does a disabled
            # workspace block (BB-USR-3004: it is not replaced by a fresh one).
            existing = self._default_owner(conn, auth.user_id)
            if existing is not None:
                owner, created = existing, False
            elif self._blocked_member(conn, auth.user_id):
                raise IdentityError("workspace_unavailable")
            else:
                owner, created = secrets.token_hex(24), True
                self.register(conn, owner, status="active", origin="created")
                conn.execute(
                    "UPDATE workspaces SET claimed_at=?, claimed_by=? WHERE owner=?",
                    (current, auth.user_id, owner),
                )
                conn.execute(
                    "INSERT INTO memberships(user_id,owner,role,created_at) VALUES (?,?,?,?)",
                    (auth.user_id, owner, "owner", current),
                )
                self.audit.append(
                    "user",
                    conn,
                    user_id=auth.user_id,
                    action="workspace_create",
                    target_kind="workspace",
                    target_id=self.workspace_id(owner),
                    ip_prefix=ip_prefix(client.host),
                )
            conn.execute(
                "UPDATE sessions SET current_owner=? WHERE user_id=? AND revoked_at IS NULL "
                "AND current_owner IS NULL",
                (owner, auth.user_id),
            )
        return owner, created

    def me(self, auth: Auth) -> dict:
        if auth.state != "user" or auth.user_id is None or auth.error == "account_disabled":
            raise IdentityError("login_required")
        with self.store.connection() as conn:
            user = conn.execute("SELECT * FROM users WHERE user_id=?", (auth.user_id,)).fetchone()
            count = conn.execute(
                "SELECT count(*) FROM sessions WHERE user_id=? AND revoked_at IS NULL "
                "AND idle_expires_at>? AND absolute_expires_at>?",
                (auth.user_id, now(), now()),
            ).fetchone()[0]
            created = conn.execute(
                "SELECT created_at FROM sessions WHERE token_hash=?", (auth.session_hash,)
            ).fetchone()
            workspace = (
                conn.execute(
                    "SELECT w.*, m.role FROM workspaces w JOIN memberships m USING(owner) "
                    "WHERE m.user_id=? AND w.owner=?",
                    (auth.user_id, auth.owner),
                ).fetchone()
                if auth.owner
                else None
            )
        return {
            "user": {
                "user_id": user["user_id"],
                "phone_masked": user["phone_masked"],
                "wechat_bound": False,
                "created_at": user["created_at"],
                "status": user["status"],
            },
            "sessions": {"count": count, "current_created_at": created[0] if created else None},
            "workspace": {
                "workspace_id": workspace["workspace_id"],
                "role": workspace["role"],
                "origin": workspace["origin"],
                "claimed_at": workspace["claimed_at"],
            }
            if workspace
            else None,
            # only while this account is being deleted (answer otherwise unchanged).
            **(
                {"deletion": deletion} if (deletion := self.deletion.for_user(auth.user_id)) else {}
            ),
        }

    # ------------------------------------------------------------------ admin line

    def reveal_phone(self, user_id: str) -> str:
        assert self.keys is not None
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT phone_cipher FROM users WHERE user_id=? AND status!='deleted'", (user_id,)
            ).fetchone()
        if row is None:
            raise IdentityError("user_not_found")
        return self.keys.decrypt_phone(user_id, row[0])

    def _owners_of(self, conn, user_id: str) -> list[str]:
        return [
            row[0]
            for row in conn.execute("SELECT owner FROM memberships WHERE user_id=?", (user_id,))
        ]

    async def disable_user(self, user_id: str, reason: str, actor: dict) -> int:
        with self.store.connection(write=True) as conn:
            row = conn.execute("SELECT status FROM users WHERE user_id=?", (user_id,)).fetchone()
            if row is None:
                raise IdentityError("user_not_found")
            conn.execute(
                "UPDATE users SET status='disabled', disabled_reason=?, updated_at=? "
                "WHERE user_id=? AND status='active'",
                (reason, now(), user_id),
            )
            hashes = self._revoke(conn, "user_id=?", (user_id,), "disabled")
            owners = self._owners_of(conn, user_id)
            for owner in owners:
                conn.execute(
                    "INSERT OR IGNORE INTO legacy_device_revocations VALUES (?,?,?)",
                    (owner, now(), "disabled"),
                )
        self._notify(hashes)
        if self.quiesce is not None:
            for owner in owners:
                # Graceful stop through the product's own path; data kept.
                await self.quiesce(owner)
        return len(hashes)

    def enable_user(self, user_id: str, reason: str, actor: dict) -> None:
        with self.store.connection(write=True) as conn:
            cursor = conn.execute(
                "UPDATE users SET status='active', disabled_reason=NULL, updated_at=? "
                "WHERE user_id=? AND status='disabled'",
                (now(), user_id),
            )
            if (
                cursor.rowcount == 0
                and not conn.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,)).fetchone()
            ):
                raise IdentityError("user_not_found")

    def bind_workspace(self, owner: str, user_id: str, basis: str, note: str, actor: dict) -> None:
        """Admin manual binding; the admin line checks the super role."""
        if basis not in ("admin_offline", "admin_control_proof"):
            raise IdentityError("bind_not_allowed")
        current = now()
        with self.store.connection(write=True) as conn:
            if not conn.execute(
                "SELECT 1 FROM users WHERE user_id=? AND status='active'", (user_id,)
            ).fetchone():
                raise IdentityError("user_not_found")
            row = conn.execute("SELECT status FROM workspaces WHERE owner=?", (owner,)).fetchone()
            if row is None:
                raise IdentityError("workspace_not_found")
            if (
                row[0] not in ("unclaimed", "system")
                or conn.execute("SELECT 1 FROM memberships WHERE owner=?", (owner,)).fetchone()
            ):
                raise IdentityError("bind_not_allowed")
            existing = self._default_owner(conn, user_id)
        if existing is not None and self._has_content(existing):
            raise IdentityError("bind_not_allowed")
        with self.store.connection(write=True) as conn:
            if self._default_owner(conn, user_id) != existing:
                raise IdentityError("bind_not_allowed")
            cursor = conn.execute(
                "UPDATE workspaces SET status=CASE status WHEN 'system' THEN 'system' "
                "ELSE 'active' END, claimed_at=?, claimed_by=?, claim_basis=? "
                "WHERE owner=? AND status IN ('unclaimed','system')",
                (current, user_id, basis, owner),
            )
            if cursor.rowcount != 1:
                raise IdentityError("bind_not_allowed")
            conn.execute(
                "INSERT INTO memberships(user_id,owner,role,created_at) VALUES (?,?,?,?)",
                (user_id, owner, "owner", current),
            )
            conn.execute(
                "INSERT OR REPLACE INTO legacy_device_revocations VALUES (?,?,?)",
                (owner, current, "admin_bound"),
            )
            if existing is not None:
                conn.execute(
                    "UPDATE workspaces SET status='deleted' WHERE owner=? AND origin='created'",
                    (existing,),
                )
                conn.execute(
                    "DELETE FROM memberships WHERE user_id=? AND owner=?", (user_id, existing)
                )
            conn.execute(
                "UPDATE sessions SET current_owner=? WHERE user_id=? AND revoked_at IS NULL "
                "AND (current_owner IS NULL OR current_owner=?)",
                (owner, user_id, existing),
            )

    def unbind_workspace(self, owner: str, reason: str, actor: dict) -> None:
        """Within 7 days of the claim/binding; membership only, no business data touched."""
        current = now()
        with self.store.connection(write=True) as conn:
            row = conn.execute("SELECT * FROM workspaces WHERE owner=?", (owner,)).fetchone()
            if row is None:
                raise IdentityError("workspace_not_found")
            if row["status"] in ("deleting", "deleted"):
                # unbinding would turn it 'unclaimed' and take it off the deletion.
                raise IdentityError("workspace_deleting")
            if (
                not row["claimed_at"]
                or current - row["claimed_at"] > 7 * DAY
                or row["origin"] != "beta"
            ):
                raise IdentityError("unbind_window_passed")
            users = [
                r[0]
                for r in conn.execute("SELECT user_id FROM memberships WHERE owner=?", (owner,))
            ]
            conn.execute("DELETE FROM memberships WHERE owner=?", (owner,))
            conn.execute(
                "UPDATE workspaces SET status=CASE status WHEN 'system' THEN 'system' "
                "ELSE 'unclaimed' END, claimed_at=NULL, claimed_by=NULL, claim_basis=NULL "
                "WHERE owner=?",
                (owner,),
            )
            for user_id in users:
                conn.execute(
                    "UPDATE sessions SET current_owner=NULL WHERE user_id=? AND current_owner=?",
                    (user_id, owner),
                )
            # The device cookie stays revoked: the owner re-claims through an admin.


def fake_sender(service: IdentityService) -> FakeSender | None:
    return service.sender if isinstance(service.sender, FakeSender) else None

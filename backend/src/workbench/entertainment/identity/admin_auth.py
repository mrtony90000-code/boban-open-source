"""Admin accounts, strong login, sessions and confirm tokens.

- Admins exist only through the CLI (``admin_cli``); there is no web registration.
- Login = SMS code (``purpose='admin_login'``, outside the site cap) **and** TOTP (or a one-time
  recovery code). Any failure answers the same generic ``admin_login_failed``; five failures
  in a row lock the admin for 15 minutes. A TOTP step is accepted once (replay window 90 s).
- Session cookie ``boban_admin``: random 256-bit token, only its SHA-256 is stored; idle 30 min,
  absolute 8 h. Confirm tokens: 60 s, one use, issued after a fresh TOTP.
- Phone numbers never reach logs; the audit keeps ``phone_masked`` only.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import secrets
import struct
import uuid
from dataclasses import dataclass
from urllib.parse import quote

from ..brand import brand
from . import ratelimit as rl
from . import service as service_mod
from .errors import IdentityError
from .keys import token_hash
from .service import Client, IdentityService, ip_key, ip_prefix, masked, normalize_phone, now
from .sms import mask

log = logging.getLogger("workbench.entertainment.identity.admin")

ROLES = ("super", "support")
COOKIE = "boban_admin"
CONFIRM_HEADER = "x-admin-confirm"
IDLE, ABSOLUTE, SEEN_REFRESH = 30 * 60, 8 * 3600, 60
CONFIRM_TTL = 60
MAX_FAILURES, LOCK_SECONDS = 5, 15 * 60
TOTP_STEP, TOTP_DIGITS = 30, 6
RECOVERY_COUNT = 10
VERIFY_WINDOW, VERIFY_PER_IP = 15 * 60, 20
RECOVERY_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
ISSUER = brand("播伴AI后台")


class AdminError(IdentityError):
    """Admin-line error; ``code`` is registered in the ADM module of the error catalog."""

    MESSAGES = {
        "admin_login_failed": "验证没通过。请重新获取验证码再试；连续失败多次会暂时锁定 15 分钟。",
        "admin_login_unavailable": "后台登录暂未开放。",
        "admin_confirm_required": "这个操作需要先输入动态码确认，请重新确认后再试。",
        "admin_totp_invalid": "动态码不对或已经用过，请等下一个动态码再试。",
        "admin_forbidden": "当前管理员没有这个操作的权限。",
        "reason_required": "请填写操作原因。",
    }
    STATUS = {
        "admin_login_failed": 422,
        "admin_login_unavailable": 403,
        "admin_confirm_required": 428,
        "admin_totp_invalid": 422,
        "admin_forbidden": 403,
        "reason_required": 422,
    }

    def __init__(self, code: str, details: dict | None = None):
        super().__init__(code, self.STATUS[code], details)
        self.message = self.MESSAGES[code]


# ---------------------------------------------------------------------- TOTP (RFC 6238)


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _b32(secret: str) -> bytes:
    return base64.b32decode(secret + "=" * (-len(secret) % 8))


def totp_at(secret: str, step: int) -> str:
    digest = hmac.new(_b32(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 10**TOTP_DIGITS:0{TOTP_DIGITS}d}"


def totp_match(secret: str, code: object, current: int, last_step: int | None) -> int | None:
    """Matched step (current ±1, newer than ``last_step``) or None."""
    if not isinstance(code, str) or len(code) != TOTP_DIGITS or not code.isdigit():
        return None
    base = current // TOTP_STEP
    for step in (base - 1, base, base + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(totp_at(secret, step), code):
            return step
    return None


def otpauth_uri(secret: str, label: str) -> str:
    return (
        f"otpauth://totp/{quote(ISSUER)}:{quote(label)}?secret={secret}"
        f"&issuer={quote(ISSUER)}&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_STEP}"
    )


def new_recovery_codes() -> list[str]:
    def one():
        raw = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(10))
        return raw[:5] + "-" + raw[5:]

    return [one() for _ in range(RECOVERY_COUNT)]


def _normal_recovery(code: str) -> str:
    return code.strip().lower().replace("-", "").replace(" ", "")


# ---------------------------------------------------------------------- admin service


@dataclass(frozen=True)
class Admin:
    admin_id: str
    role: str
    phone_masked: str
    session_hash: str | None = None


class AdminAuth:
    def __init__(self, identity: IdentityService):
        self.identity = identity
        self.store = identity.store
        self.audit = identity.audit

    # -- key material ---------------------------------------------------------------

    @property
    def keys(self):
        if self.identity.keys is None:
            raise AdminError("admin_login_unavailable")
        return self.identity.keys

    def _aad(self, admin_id: str) -> str:
        return "admin:" + admin_id

    def _recovery_hash(self, admin_id: str, code: str) -> str:
        return self.keys.mac("totp_enc", "recovery", admin_id, _normal_recovery(code))

    def _totp_secret(self, row) -> str:
        return self.keys.decrypt("totp_enc", row["totp_cipher"], self._aad(row["admin_id"]))

    # -- CLI side -------------------------------------------------------------------

    def create(self, phone: str, role: str) -> dict:
        """Create an admin. Returns the TOTP secret, URI and recovery codes (shown once)."""
        if role not in ROLES:
            raise ValueError("admin_role_invalid")
        e164 = normalize_phone(phone)
        keys = self.keys
        admin_id = uuid.uuid4().hex
        secret = new_totp_secret()
        codes = new_recovery_codes()
        current = now()
        with self.store.connection(write=True) as conn:
            if conn.execute(
                "SELECT 1 FROM admins WHERE phone_hash=?", (keys.phone_hash(e164),)
            ).fetchone():
                raise ValueError("admin_phone_exists")
            conn.execute(
                "INSERT INTO admins(admin_id,phone_hash,phone_cipher,phone_key_id,phone_masked,"
                "role,totp_cipher,totp_last_step,recovery_hashes,failed_count,locked_until,"
                "status,created_at) VALUES (?,?,?,?,?,?,?,NULL,?,0,NULL,'active',?)",
                (
                    admin_id,
                    keys.phone_hash(e164),
                    keys.encrypt("phone_enc", e164, self._aad(admin_id)),
                    keys.key_id,
                    mask(e164),
                    role,
                    keys.encrypt("totp_enc", secret, self._aad(admin_id)),
                    json.dumps([self._recovery_hash(admin_id, c) for c in codes]),
                    current,
                ),
            )
            self.audit.append(
                "admin",
                conn,
                admin_id=admin_id,
                action="admin_create",
                target_kind="admin",
                target_id=admin_id,
                detail={"by": "cli", "role": role, "phone_masked": mask(e164)},
            )
        return {
            "admin_id": admin_id,
            "role": role,
            "phone_masked": mask(e164),
            "totp_secret": secret,
            "otpauth_uri": otpauth_uri(secret, mask(e164)),
            "recovery_codes": codes,
        }

    def reset_totp(self, admin_id: str) -> dict:
        """New TOTP secret and recovery codes; revokes the admin's sessions."""
        secret = new_totp_secret()
        codes = new_recovery_codes()
        with self.store.connection(write=True) as conn:
            row = conn.execute("SELECT * FROM admins WHERE admin_id=?", (admin_id,)).fetchone()
            if row is None:
                raise ValueError("admin_not_found")
            conn.execute(
                "UPDATE admins SET totp_cipher=?, totp_last_step=NULL, recovery_hashes=?, "
                "failed_count=0, locked_until=NULL WHERE admin_id=?",
                (
                    self.keys.encrypt("totp_enc", secret, self._aad(admin_id)),
                    json.dumps([self._recovery_hash(admin_id, c) for c in codes]),
                    admin_id,
                ),
            )
            self._revoke_admin_sessions(conn, admin_id)
            self.audit.append(
                "admin",
                conn,
                admin_id=admin_id,
                action="admin_totp_reset",
                target_kind="admin",
                target_id=admin_id,
                detail={"by": "cli"},
            )
        return {
            "admin_id": admin_id,
            "totp_secret": secret,
            "otpauth_uri": otpauth_uri(secret, row["phone_masked"]),
            "recovery_codes": codes,
        }

    def set_status(self, admin_id: str, status: str) -> None:
        if status not in ("active", "disabled"):
            raise ValueError("admin_status_invalid")
        with self.store.connection(write=True) as conn:
            cursor = conn.execute(
                "UPDATE admins SET status=?, failed_count=0, locked_until=NULL WHERE admin_id=?",
                (status, admin_id),
            )
            if cursor.rowcount != 1:
                raise ValueError("admin_not_found")
            if status == "disabled":
                self._revoke_admin_sessions(conn, admin_id)
            self.audit.append(
                "admin",
                conn,
                admin_id=admin_id,
                action="admin_disable" if status == "disabled" else "admin_enable",
                target_kind="admin",
                target_id=admin_id,
                detail={"by": "cli"},
            )

    def list_admins(self) -> list[dict]:
        with self.store.connection() as conn:
            return [
                dict(row)
                for row in conn.execute(
                    "SELECT admin_id, role, phone_masked, status, created_at, locked_until "
                    "FROM admins ORDER BY created_at"
                )
            ]

    # -- login ----------------------------------------------------------------------

    def _admin_by_phone(self, conn, e164: str):
        return conn.execute(
            "SELECT * FROM admins WHERE phone_hash=? AND status='active'",
            (self.keys.phone_hash(e164),),
        ).fetchone()

    def send_code(self, phone: object, client: Client, *, captcha_id=None, captcha_answer=None):
        """Same answer whether or not the number is an admin (no enumeration)."""
        if not self.identity.identity_ready:
            raise AdminError("admin_login_unavailable")
        e164 = normalize_phone(phone)
        with self.store.connection() as conn:
            row = self._admin_by_phone(conn, e164)
        if row is not None:
            return self.identity.send_code(
                e164,
                client,
                captcha_id=captcha_id,
                captcha_answer=captcha_answer,
                purpose="admin_login",
                admin_key=row["admin_id"],
            )
        return self._shadow_send(e164, client, captcha_id, captcha_answer)

    def _shadow_send(self, e164: str, client: Client, captcha_id, captcha_answer) -> dict:
        """Mirror the checks of ``IdentityService.send_code`` for a non-admin number, without
        creating a challenge or sending anything, so both answers look identical."""
        identity = self.identity
        phone_hash = self.keys.phone_hash(e164)
        current = service_mod.now()  # the same clock as IdentityService.send_code's windows
        hour, day = rl.window_start(current, 3600), rl.day_start(current)
        ipk = ip_key(client.host)
        captcha_error = None
        with self.store.connection(write=True) as conn:
            if identity._captcha_needed(conn, phone_hash, client, current, "admin_login"):
                passed = (
                    identity.captcha_check(conn, captcha_id, captcha_answer)
                    if captcha_id is not None
                    else None
                )
                if passed is None:
                    captcha_error = "captcha_required"
                elif passed is False:
                    captcha_error = "captcha_invalid"
            if captcha_error is None:
                checks = [
                    ("sms_phone_1m", phone_hash, rl.window_start(current, 60), 1, 60),
                    ("sms_phone_1h", phone_hash, hour, 5, 3600),
                    ("sms_phone_1d", phone_hash, day, 10, 86400),
                    ("sms_ip_1h", ipk, hour, 20, 3600),
                    ("sms_ip_1d", ipk, day, 50, 86400),
                ]
                if client.client_id:
                    checks.append(("sms_client_1h", client.client_id, hour, 10, 3600))
                for scope, key, start, limit, span in checks:
                    if rl.count(conn, scope, key, start) >= limit:
                        retry = start + span - current if span != 86400 else day + 86400 - current
                        raise IdentityError("sms_rate_limited", details={"retry_after": retry})
                for scope, key, start, _, _ in checks:
                    rl.incr(conn, scope, key, start)
        if captcha_error:
            raise IdentityError(captcha_error)
        return {"challenge_id": secrets.token_hex(16), "expires_in": 300, "resend_after": 60}

    def _fail(self, conn, row, client: Client, reason: str, *, revoke: bool) -> None:
        """One second-factor failure. Only reachable after a valid SMS code (login) or with a
        live admin session (confirm), so knowing the phone number alone cannot lock an admin."""
        failures = row["failed_count"] + 1
        locked = failures >= MAX_FAILURES
        conn.execute(
            "UPDATE admins SET failed_count=?, locked_until=? WHERE admin_id=?",
            (0 if locked else failures, now() + LOCK_SECONDS if locked else None, row["admin_id"]),
        )
        self.audit.append(
            "admin",
            conn,
            admin_id=row["admin_id"],
            action="admin_locked" if locked else "admin_login_failed",
            ip_prefix=ip_prefix(client.host),
            detail={"step": reason, "failures": failures},
        )
        if locked and revoke:
            # Confirm-token brute force from inside a session: end the session(s) too.
            self._revoke_admin_sessions(conn, row["admin_id"])
        if locked:
            log.warning("admin_alert action=admin_locked admin=%s", row["admin_id"])

    def verify(self, challenge_id, phone, code, totp, client: Client) -> tuple[str, Admin]:
        """SMS + TOTP. Returns (session token, admin). Any failure: ``admin_login_failed``."""
        if not self.identity.identity_ready:
            raise AdminError("admin_login_unavailable")
        try:
            e164 = normalize_phone(phone)
        except IdentityError:
            raise AdminError("admin_login_failed") from None
        current = now()
        # Per-address throttle before anything else (admin or not, same path): limits code
        # guessing and audit flooding. Same clock as the core's windows.
        wall = service_mod.now()
        with self.store.connection(write=True) as conn:
            window = rl.window_start(wall, VERIFY_WINDOW)
            if rl.incr(conn, "admin_verify_ip", ip_key(client.host), window) > VERIFY_PER_IP:
                raise AdminError("admin_login_failed")
        with self.store.connection() as conn:
            row = self._admin_by_phone(conn, e164)
        # The SMS step runs for every number so both paths do the same work.
        try:
            self.identity.check_code(challenge_id, e164, code, client, "admin_login")
            sms_ok = True
        except IdentityError:
            sms_ok = False
        if row is None:
            raise AdminError("admin_login_failed")
        if not sms_ok or (row["locked_until"] and row["locked_until"] > current):
            # A wrong SMS code does not count toward the admin's lock (anyone who knows the
            # number could otherwise lock the admin out); it is audited only.
            with self.store.connection(write=True) as conn:
                self.audit.append(
                    "admin",
                    conn,
                    admin_id=row["admin_id"],
                    action="admin_login_failed",
                    ip_prefix=ip_prefix(client.host),
                    detail={"step": "sms" if not sms_ok else "locked"},
                )
            raise AdminError("admin_login_failed")
        with self.store.connection(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM admins WHERE admin_id=?", (row["admin_id"],)
            ).fetchone()
            step = totp_match(self._totp_secret(row), totp, current, row["totp_last_step"])
            recovery_left = None
            if step is None and isinstance(totp, str) and 8 <= len(totp) <= 16:
                hashes = json.loads(row["recovery_hashes"])
                candidate = self._recovery_hash(row["admin_id"], totp)
                if candidate in hashes:
                    hashes.remove(candidate)
                    recovery_left = len(hashes)
                    conn.execute(
                        "UPDATE admins SET recovery_hashes=? WHERE admin_id=?",
                        (json.dumps(hashes), row["admin_id"]),
                    )
            failed = step is None and recovery_left is None
            if failed:
                self._fail(conn, row, client, "totp", revoke=False)
            else:
                conn.execute(
                    "UPDATE admins SET failed_count=0, locked_until=NULL, "
                    "totp_last_step=COALESCE(?, totp_last_step) WHERE admin_id=?",
                    (step, row["admin_id"]),
                )
                token = secrets.token_urlsafe(32)
                conn.execute(
                    "INSERT INTO admin_sessions(token_hash,admin_id,created_at,last_seen_at,"
                    "idle_expires_at,absolute_expires_at,ip_prefix) VALUES (?,?,?,?,?,?,?)",
                    (
                        token_hash(token),
                        row["admin_id"],
                        current,
                        current,
                        current + IDLE,
                        current + ABSOLUTE,
                        ip_prefix(client.host),
                    ),
                )
                self.audit.append(
                    "admin",
                    conn,
                    admin_id=row["admin_id"],
                    action="admin_login",
                    ip_prefix=ip_prefix(client.host),
                    detail={"second_factor": "totp" if step is not None else "recovery_code"}
                    | ({"recovery_left": recovery_left} if recovery_left is not None else {}),
                )
        if failed:
            raise AdminError("admin_login_failed")
        log.warning("admin_alert action=admin_login admin=%s", row["admin_id"])
        return token, Admin(row["admin_id"], row["role"], row["phone_masked"], token_hash(token))

    # -- sessions -------------------------------------------------------------------

    @staticmethod
    def _revoke_admin_sessions(conn, admin_id: str) -> None:
        conn.execute(
            "UPDATE admin_sessions SET revoked_at=? WHERE admin_id=? AND revoked_at IS NULL",
            (now(), admin_id),
        )

    def session(self, token: object) -> Admin | None:
        if not isinstance(token, str) or not 20 <= len(token) <= 64:
            return None
        hashed = token_hash(token)
        current = now()
        with self.store.connection() as conn:
            row = conn.execute(
                "SELECT s.*, a.role, a.phone_masked, a.status "
                "FROM admin_sessions s JOIN admins a ON a.admin_id = s.admin_id "
                "WHERE s.token_hash=?",
                (hashed,),
            ).fetchone()
        if (
            row is None
            or row["revoked_at"] is not None
            or row["status"] != "active"
            or row["idle_expires_at"] <= current
            or row["absolute_expires_at"] <= current
        ):
            return None
        if current - row["last_seen_at"] >= SEEN_REFRESH:
            with self.store.connection(write=True) as conn:
                conn.execute(
                    "UPDATE admin_sessions SET last_seen_at=?, idle_expires_at=? "
                    "WHERE token_hash=? AND revoked_at IS NULL",
                    (current, min(current + IDLE, row["absolute_expires_at"]), hashed),
                )
        return Admin(row["admin_id"], row["role"], row["phone_masked"], hashed)

    def logout(self, admin: Admin, client: Client) -> None:
        with self.store.connection(write=True) as conn:
            conn.execute(
                "UPDATE admin_sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                (now(), admin.session_hash),
            )
            self.audit.append(
                "admin",
                conn,
                admin_id=admin.admin_id,
                action="admin_logout",
                ip_prefix=ip_prefix(client.host),
            )

    # -- confirm tokens -------------------------------------------------------------

    def issue_confirm(self, admin: Admin, totp: object, client: Client) -> dict:
        current = now()
        with self.store.connection(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM admins WHERE admin_id=?", (admin.admin_id,)
            ).fetchone()
            secret = self._totp_secret(row)
            step = totp_match(secret, totp, current, row["totp_last_step"])
            replay = (
                step is None
                and row["totp_last_step"] is not None
                and isinstance(totp, str)
                and hmac.compare_digest(totp_at(secret, row["totp_last_step"]), totp)
            )
            if step is None:
                if not replay:  # re-typing the code just used is a mistake, not an attack
                    self._fail(conn, row, client, "confirm_totp", revoke=True)
                ok = False
            else:
                ok = True
                conn.execute(
                    "UPDATE admins SET failed_count=0, totp_last_step=? WHERE admin_id=?",
                    (step, admin.admin_id),
                )
                token = secrets.token_urlsafe(32)
                conn.execute(
                    "INSERT INTO admin_confirm_tokens(token_hash,admin_id,created_at,expires_at) "
                    "VALUES (?,?,?,?)",
                    (token_hash(token), admin.admin_id, current, current + CONFIRM_TTL),
                )
                conn.execute(
                    "DELETE FROM admin_confirm_tokens WHERE expires_at < ?", (current - 86400,)
                )
        if not ok:
            raise AdminError("admin_totp_invalid")
        return {"token": token, "expires_in": CONFIRM_TTL}

    def consume_confirm(self, admin: Admin, token: object) -> None:
        if not isinstance(token, str) or not 20 <= len(token) <= 64:
            raise AdminError("admin_confirm_required")
        with self.store.connection(write=True) as conn:
            cursor = conn.execute(
                "UPDATE admin_confirm_tokens SET consumed_at=? WHERE token_hash=? AND admin_id=? "
                "AND consumed_at IS NULL AND expires_at > ?",
                (now(), token_hash(token), admin.admin_id, now()),
            )
        if cursor.rowcount != 1:
            raise AdminError("admin_confirm_required")


__all__ = [
    "COOKIE",
    "CONFIRM_HEADER",
    "Admin",
    "AdminAuth",
    "AdminError",
    "masked",
    "otpauth_uri",
    "totp_at",
    "totp_match",
]

"""The account's own Douyin login, used to receive its own live room in full.

Without a login the platform sends only light gift messages. With it, the events connection
gets full gift frames (sender, gift, count, value). Nothing is ever sent but protocol
heartbeats and acknowledgements.

Rules enforced here, not by callers:
- Own room only. The room must come from the uid-keyed resolve, and its owner, the account and
  the verified login must have the same uid. Any mismatch means no login is used.
- The login is decrypted in memory for one handshake. It is never put on the room, session,
  events, logs, exceptions or the page.
- Only known Douyin login cookie names are forwarded.
- Disconnecting stops its use at once.
- A failed or unaccepted login falls back to the anonymous connection; the session continues.
"""

from __future__ import annotations

import json
import re
import threading
import time

OWN_ROOM_SOURCE = "uid_live_status_and_room_owner"
LOGIN_COOKIES = frozenset({"sessionid", "sessionid_ss", "sid_tt"})
# Douyin web login/session cookies only; analytics, creator-site and unknown names are dropped.
FORWARD_COOKIES = LOGIN_COOKIES | frozenset(
    {
        "sid_guard",
        "uid_tt",
        "uid_tt_ss",
        "sid_ucp_v1",
        "ssid_ucp_v1",
        "passport_csrf_token",
        "passport_csrf_token_default",
        "odin_tt",
        "ttwid",
        "msToken",
        "s_v_web_id",
        "d_ticket",
        "n_mh",
        "passport_auth_status",
        "passport_auth_status_ss",
    }
)
NAME = re.compile(r"[A-Za-z0-9_\-]{1,64}")
VALUE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{0,4096}")
MAX_HEADER = 12 * 1024
# After an authorized connection fails or the login is not honoured, stay anonymous this long
# before trying the login again within the same session (``pause``).
RETRY_AFTER_SECONDS = 900
# Automatic downgrades (``downgrade``): the first pause is short and doubles on each further
# downgrade of the same session, capped. When it is over the events loop switches the running
# anonymous connection back to the login by itself.
DOWNGRADE_PAUSE_SECONDS = {
    "owner_login_not_effective": 300,
    "owner_login_connect_failed": 300,
}
DOWNGRADE_PAUSE_MAX_SECONDS = 1800
RETRYABLE_REASONS = frozenset(DOWNGRADE_PAUSE_SECONDS)
FALLBACK_REASONS = frozenset(
    {
        "owner_login_connect_failed",
        "owner_login_not_effective",
        "owner_disconnected",
        "owner_credential_unavailable",
    }
)


def login_cookie_header(raw, ttwid=None):
    """Allowlisted ``name=value; ...`` from a stored Cookie header, or None without a login.

    Malformed pairs are dropped, never echoed. ``ttwid`` (anonymous, from bootstrap) is used
    only when the stored set has none.
    """
    if not isinstance(raw, str) or len(raw) > 64 * 1024:
        return None
    pairs = {}
    for part in raw.split(";"):
        name, sep, value = part.strip().partition("=")
        if not sep or name not in FORWARD_COOKIES or name in pairs:
            continue
        value = value.strip()
        if not NAME.fullmatch(name) or not VALUE.fullmatch(value) or not value:
            continue
        pairs[name] = value
    if not LOGIN_COOKIES & pairs.keys():
        return None
    if "ttwid" not in pairs and isinstance(ttwid, str) and VALUE.fullmatch(ttwid) and ttwid:
        pairs["ttwid"] = ttwid
    header = "; ".join(f"{name}={value}" for name, value in pairs.items())
    return header if len(header) <= MAX_HEADER else None


def own_room(room, account_uid):
    """The room was resolved by the account uid and its owner re-matched (live_providers)."""
    if not isinstance(room, dict) or not account_uid:
        return False
    return bool(
        room.get("platform") == "douyin"
        and room.get("status") == "live"
        and room.get("identity_verified") is True
        and room.get("identity_source") == OWN_ROOM_SOURCE
        and str(room.get("account_uid") or "") == str(account_uid)
        and re.fullmatch(r"\d{5,24}", str(room.get("room_id") or ""))
    )


class OwnerGiftAuth:
    """Per-session handle bound to one owner + account. Holds no plaintext between calls."""

    def __init__(self, connections, owner, account_id, account_uid):
        self._connections = connections
        self.owner, self.account_id = owner, account_id
        self.account_uid = str(account_uid or "")
        self._lock = threading.Lock()
        self._revoked = False
        self._paused_until = 0.0
        self.last_reason = None
        # Set by the events loop once this session's login feed delivered a full gift frame;
        # later reconnects with the login are shown as full straight away.
        self.proven = False
        # Periodic login check (live.py): "unchecked" | "valid" | "expired"; never the cookie.
        self.login_state = "unchecked"
        self.checked_at = None
        self.expired_strikes = 0
        self.expired_revision = None  # credential_revision of the login found expired
        # Session-level counters of automatic downgrades to the anonymous connection and of
        # automatic switches back to the login (logged and shown in ``gift_feed``).
        self.downgrades = 0
        self.restores = 0

    source = "own"

    @property
    def expired(self):
        return self.login_state == "expired"

    def mark_checked(self, state, at):
        with self._lock:
            if state in ("valid", "expired"):
                self.login_state = state
            self.checked_at = at

    def connection_state(self):
        """Stored state of the login account's connection row (no decryption), or None."""
        try:
            row, _account = self._row()
        except Exception:
            return None
        return row["connection_state"] if row else "not_connected"

    def refresh(self):
        """Reconcile the in-memory login state with the stored connection (no decryption).

        - expired, and the streamer reconnected (a new credential revision is connected and
          eligible again) → back to "unchecked", the login is used again;
        - not expired, but the stored login was found expired elsewhere (the connection page's
          manual check, or another session) → "expired".
        """
        if self._revoked:
            return self.login_state
        if self.login_state == "expired":
            try:
                row, _account = self._row()
            except Exception:
                return self.login_state
            if (
                row
                and row["credential_revision"] != self.expired_revision
                and self.eligible() is True
            ):
                with self._lock:
                    self.login_state, self.expired_strikes = "unchecked", 0
                    self.checked_at = None
            return self.login_state
        if self.eligible() is False and self.connection_state() == "reconnect_required":
            with self._lock:
                self.login_state = "expired"
                self.expired_revision = None
        return self.login_state

    def __repr__(self):
        return (
            f"<OwnerGiftAuth account={self.account_id!r} credential=redacted>"
        )

    __str__ = __repr__

    def __reduce__(self):  # never pickled / copied into stored state
        raise TypeError("OwnerGiftAuth is not serializable")

    @property
    def revoked(self):
        return self._revoked

    def revoke(self):
        with self._lock:
            self._revoked = True

    def pause(self, reason, seconds=RETRY_AFTER_SECONDS):
        with self._lock:
            self.proven = False  # a paused login has to prove itself again
            self.last_reason = reason
            self._paused_until = time.monotonic() + seconds

    def downgrade(self, reason):
        """Automatic downgrade: pause the login with a growing pause; returns the seconds."""
        with self._lock:
            self.downgrades += 1
            base = DOWNGRADE_PAUSE_SECONDS.get(reason, RETRY_AFTER_SECONDS)
            seconds = min(base * 2 ** (self.downgrades - 1), DOWNGRADE_PAUSE_MAX_SECONDS)
        self.pause(reason, seconds)
        return seconds

    def retry_due(self):
        """True once an automatic downgrade's pause is over (no decryption, no I/O)."""
        with self._lock:
            return bool(
                not self._revoked
                and self.login_state != "expired"
                and self.last_reason in RETRYABLE_REASONS
                and self._paused_until
                and time.monotonic() >= self._paused_until
            )

    def note_restored(self):
        with self._lock:
            self.restores += 1
            self._paused_until = 0.0
            return self.restores

    def feed_counters(self):
        return {"downgrades": self.downgrades, "restores": self.restores}

    def _row(self):
        records = self._connections.records
        lease = records.lease(self.owner)
        with records.store.connection() as db:
            return records.row(db, lease, self.account_id), records.account(
                db, lease, self.account_id
            )

    def eligible(self):
        """Connected + matched + stored credential + verified uid == account uid. No decrypt.

        True / False, or None when the record could not be read (callers must not treat that
        as eligible; the events loop does not treat it as a disconnect either).
        """
        if self._revoked or self._connections is None:
            return False
        try:
            row, account = self._row()
        except Exception:
            return None
        if (
            not row
            or row["connection_state"] != "connected"
            or row["identity_state"] != "matched"
            or not row["ciphertext"]
            or row["account_revision"] != account.get("revision", 1)
            or str(account.get("uid") or "") != self.account_uid
            or account.get("platform") != "douyin"
        ):
            return False
        if not self._connections.records.creator_data_consent(row):
            return False
        try:
            verified = json.loads(row["verified_identity_json"] or "{}")
        except ValueError:
            return False
        return str(verified.get("uid") or "") == self.account_uid

    def credential(self):
        """Decrypted stored Cookie set of the login account (caller drops it at once)."""
        crypto = getattr(self._connections, "crypto", None)
        if crypto is None:
            return None
        found = self._connections.records.authorized_credential(
            self.owner, self.account_id, crypto
        )
        return found

    def header_for(self, room, ttwid=None):
        """(Cookie header, None) for the account's own live room, else (None, reason)."""
        if not own_room(room, self.account_uid):
            return None, "room_not_owner"
        with self._lock:
            if self._revoked:
                return None, "owner_disconnected"
            if self.login_state == "expired":
                return None, "login_expired"
            if time.monotonic() < self._paused_until:
                return None, self.last_reason or "owner_login_connect_failed"
        if self.eligible() is not True:
            return None, "owner_not_connected"
        if getattr(self._connections, "crypto", None) is None:
            return None, "owner_credential_unavailable"
        try:
            found = self.credential()
        except Exception:
            found = None
        if not found:
            return None, "owner_credential_unavailable"
        row, raw = found
        try:
            verified = json.loads(row.get("verified_identity_json") or "{}")
        except ValueError:
            verified = {}
        if str(verified.get("uid") or "") != self.account_uid:
            raw = None
            return None, "room_not_owner"
        header = login_cookie_header(raw, ttwid)
        raw = None  # drop the decrypted set; only the allowlisted header leaves this call
        if not header:
            return None, "owner_credential_unavailable"
        return header, None


def gift_capability(room, feed=None, *, eligible=False):
    """How complete the gift feed is. ``feed`` is the session's ``gift_feed``."""
    if (room or {}).get("platform") not in (None, "douyin"):
        return {
            "status": "unavailable",
            "reason": "kuaishou_live_interaction_not_connected",
            "message": "快手的实时互动还没接入，暂时看不到礼物。",
        }
    feed = feed if isinstance(feed, dict) else {}
    if feed.get("mode") == "authorized":
        if feed.get("confirmed"):
            return {
                "status": "full",
                "reason": "owner_authorized",
                "message": "已用抖音登录接收直播间礼物：送礼人昵称、礼物名、数量和"
                "抖币价值按平台消息显示。",
            }
        return {
            "status": "partial",
            "reason": "owner_authorized_unconfirmed",
            # Logged in and waiting: not yet known to be complete or partial.
            "message": "已用抖音登录连接直播间，正在等第一条礼物；收到后会显示送礼人昵称、"
            "礼物名和数量。",
        }
    if feed.get("reason") == "login_expired":
        return {
            "status": "partial",
            "reason": "login_expired",
            "message": "抖音登录已失效，请到「账号接入」重新连接抖音。重新连接前收不到单条礼物"
            "和送礼人昵称。",
        }
    if feed.get("reason") in FALLBACK_REASONS:
        return {
            "status": "partial",
            "reason": "owner_authorized_fallback",
            "detail": feed["reason"],
            "message": (
                "你已断开抖音账号连接，已停止使用登录凭据"
                if feed["reason"] == "owner_disconnected"
                else "用抖音登录没能连上直播间"
            )
            + "，已自动改用游客连接：收不到单条礼物和送礼人昵称。"
            # These switch back to the login by themselves once the pause is over.
            + ("稍后会自动换回登录，" if feed["reason"] in RETRYABLE_REASONS else "")
            + "陪跑照常进行。",
        }
    if feed.get("reason") == "room_not_owner":
        # Connected, but this room was not confirmed as the account's own: no credential used.
        return {
            "status": "partial",
            "reason": "owner_authorized_fallback",
            "detail": "room_not_owner",
            "message": "这个直播间没能确认是你连接的账号本人开的，为安全起见没有使用你的抖音登录："
            "现在是游客连接，收不到单条礼物和送礼人昵称。陪跑照常进行。",
        }
    if eligible and not feed:
        # Before the first events connection only; a running anonymous feed (not connected,
        # or another streamer's room) is described as anonymous below.
        return {
            "status": "partial",
            "reason": "owner_authorized_pending",
            "message": "开始陪跑后会用抖音登录接收礼物；连上之后等第一条礼物。",
        }
    return {
        "status": "partial",
        "reason": "anonymous_light_gifts_only",
        "message": "现在是游客连接，收不到单条礼物和送礼人昵称；登录抖音后才能完整接收。",
    }


FEED_REASONS = FALLBACK_REASONS | {
    "room_not_owner",
    "owner_not_connected",
    "login_expired",
    None,
}


def clean_feed(value):
    """The stored/emitted ``gift_feed``: static codes and small numbers only."""
    if not isinstance(value, dict) or value.get("mode") not in ("authorized", "anonymous"):
        return None
    reason = value.get("reason")
    out = {
        "mode": value["mode"],
        "reason": reason if reason in FEED_REASONS else None,
        "confirmed": value.get("confirmed") is True,
    }
    for key in (
        "full_gifts",
        "light_gifts",
        "light_superseded",
        "peer_gifts",
        "downgrades",
        "restores",
    ):
        number = value.get(key)
        if type(number) is int and 0 <= number <= 10_000_000:
            out[key] = number
    return out

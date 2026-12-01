"""Whether a live session may use its account's own login, and the periodic login check.

The check is the same read-only request as the connection page's manual check. An expired login
is shown plainly; the session keeps running anonymously. The decrypted login only lives inside
``check_login`` for one request.
"""

from __future__ import annotations

import asyncio
import logging

from .live_gift_auth import OwnerGiftAuth
from .store import now
from .workspace_reset import check_lease

log = logging.getLogger(__name__)

LOGIN_MESSAGES = {
    "valid": "已用抖音登录接收本人直播间互动（只读：不会发弹幕、送礼或点赞）。",
    "expired": "抖音登录已失效，请到「账号接入」重新连接抖音。",
    "unchecked": "已连接抖音登录，正在确认登录是否有效。",
    "none": "未登录抖音：收不到单条礼物和送礼人昵称；登录抖音后才能完整接收。",
}
# An "expired" verdict needs this many consecutive answers before it is acted on, so one odd
# reply never makes the streamer reconnect.
EXPIRED_CONFIRMATIONS = 2


def check_interval(settings):
    try:
        value = float(settings.get("live_login_check_seconds", 600))
    except (TypeError, ValueError):
        return 600.0
    return value if 120 <= value <= 3600 else 600.0


def login_choice(service, settings, owner, account_id):
    """The account's uid when its own login may be used, or None. Decrypts nothing."""
    connections = getattr(service, "connections", None)
    if connections is None or getattr(connections, "crypto", None) is None:
        return None
    try:
        account = service.account(owner, account_id)
    except Exception:
        return None
    if account.get("platform") != "douyin" or not account.get("uid"):
        return None
    auth = OwnerGiftAuth(connections, owner, account_id, account["uid"])
    return str(account["uid"]) if auth.eligible() is True else None


def login_view(auth, choice_available):
    """``session.login`` for the page. No credential, only state and plain text."""
    if auth is None or auth.revoked:
        state = "unchecked" if choice_available else "none"
        source = checked_at = None
    else:
        state, source, checked_at = auth.login_state, auth.source, auth.checked_at
    return {
        "state": state,
        "checked_at": checked_at,
        "source": source,
        "message": LOGIN_MESSAGES[state],
    }


async def check_login(auth, connections, store, *, timeout=12):
    """One read-only identity lookup with the session's login. Returns the state it set.

    "valid" / "expired", or None when the answer was not conclusive (network, upstream, not
    connected any more). Never raises; never logs or returns the Cookie.
    """
    from .platform_connection_models import ConnectionError as ConnectionFailure

    identity = getattr(connections, "identity", None)
    if auth is None or auth.revoked or identity is None or not getattr(identity, "configured", 0):
        return None
    if auth.expired:
        # Known expired: no more lookups with a dead login; a reconnect (refresh) resets it.
        return None
    cookie = None
    try:
        lease = check_lease(store)
        found = await asyncio.to_thread(auth.credential)
        if not found:
            # Cleared elsewhere (manual check / another session): reflect it, no request.
            state = await asyncio.to_thread(auth.refresh)
            return "expired" if state == "expired" else None
        row, cookie = found
        verdict, code = None, "connection_session_expired"
        try:
            result = await asyncio.wait_for(identity.resolve(cookie, lease), timeout)
            if str(result.get("uid") or "") == auth.account_uid:
                verdict = "valid"
            else:
                verdict, code = "expired", "connection_identity_mismatch"
        except ConnectionFailure as error:
            if error.code == "connection_session_expired":
                verdict = "expired"
            else:
                log.info("live login check inconclusive code=%s", error.code)
        except TimeoutError:
            log.info("live login check inconclusive code=timeout")
        finally:
            cookie = None
        if verdict is None:
            auth.expired_strikes = 0  # "consecutive" means consecutive answers
            return None
        if verdict == "expired":
            auth.expired_strikes = getattr(auth, "expired_strikes", 0) + 1
            if auth.expired_strikes < EXPIRED_CONFIRMATIONS:
                log.info("live login check expired strike=%s", auth.expired_strikes)
                return None
            auth.expired_revision = row.get("credential_revision")
            auth.mark_checked("expired", now())
            # Same effect as the connection page's manual check: the account now asks for a
            # reconnect there too (the stored ciphertext is cleared; nothing else changes).
            try:
                await asyncio.to_thread(
                    connections.records.check_credential_current, row, expired=True, code=code
                )
            except Exception:
                log.info("live login expiry not recorded on the connection row")
            log.warning("live login expired")
            return "expired"
        if verdict == "valid":
            auth.expired_strikes = 0
            auth.mark_checked("valid", now())
            return "valid"
        return None
    except Exception as error:
        log.info("live login check skipped class=%s", type(error).__name__)
        return None
    finally:
        cookie = None

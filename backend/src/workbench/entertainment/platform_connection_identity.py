"""Fixed first-party session owner lookup; never trusts client-reported identity."""

from __future__ import annotations

import asyncio
import re

import httpx

from .platform_connection_models import ConnectionError, strict_json
from .workspace_reset import check_lease

IDENTITY_URL = "https://creator.douyin.com/aweme/v1/creator/pc/user/info/"


def parse_identity(value):
    if not isinstance(value, dict) or type(value.get("status_code")) is not int:
        raise ConnectionError("connection_identity_response_invalid", 502)
    if value["status_code"] in (4, 8):
        raise ConnectionError("connection_session_expired", 409)
    if value["status_code"] != 0:
        raise ConnectionError("connection_identity_rejected", 502)
    uid = value.get("uid")
    if not isinstance(uid, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", uid):
        raise ConnectionError("connection_identity_response_invalid", 502)
    # Only the observed root uid is authoritative. Unobserved aliases are never guessed.
    if "user_id" in value and value["user_id"] != uid:
        raise ConnectionError("connection_identity_response_invalid", 502)
    result = {"uid": uid}
    if "sec_uid" in value:
        sec = value["sec_uid"]
        if not isinstance(sec, str) or not re.fullmatch(r"MS4w[A-Za-z0-9_-]{4,156}", sec):
            raise ConnectionError("connection_identity_response_invalid", 502)
        result["sec_uid"] = sec
    return result


class OfficialIdentityResolver:
    configured = True

    def __init__(self, store, *, transport=None):
        self.store, self.transport = store, transport

    async def resolve(self, cookie, lease):
        check_lease(self.store, lease)
        task = asyncio.current_task()
        finished = False
        handle = self.store.registry.track_resource(
            lease, kind="connection_http", stop=task.cancel, done=lambda: finished
        )
        try:
            async with httpx.AsyncClient(
                transport=self.transport,
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(8, connect=3),
            ) as client:
                async with client.stream(
                    "GET",
                    IDENTITY_URL,
                    headers={
                        "Cookie": cookie,
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                        "User-Agent": "Mozilla/5.0",
                        "Referer": "https://creator.douyin.com/",
                    },
                ) as response:
                    check_lease(self.store, lease)
                    if response.status_code == 401:
                        raise ConnectionError("connection_session_expired", 409)
                    if response.status_code != 200:
                        raise ConnectionError("connection_identity_rejected", 502)
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise ConnectionError("connection_response_encoding", 502)
                    raw = bytearray()
                    async for chunk in response.aiter_raw():
                        check_lease(self.store, lease)
                        if len(raw) + len(chunk) > 16384:
                            raise ConnectionError("connection_response_limit", 502)
                        raw.extend(chunk)
                    try:
                        value = strict_json(bytes(raw))
                    except ConnectionError:
                        raise ConnectionError("connection_identity_response_invalid", 502) from None
                    finally:
                        raw.clear()
                    result = parse_identity(value)
                    del value
                    check_lease(self.store, lease)
                    return result
        except httpx.TimeoutException:
            raise ConnectionError("connection_upstream_timeout", 504) from None
        except httpx.HTTPError:
            raise ConnectionError("connection_upstream_unavailable", 502) from None
        finally:
            cookie = ""
            finished = True
            handle.release()

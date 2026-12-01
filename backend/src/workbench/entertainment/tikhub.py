"""Optional TikHub data source: account lookup, profiles, works, comments and audience data.

TikHub (https://tikhub.io) is an independent paid service. Bring your own key: set
``"data_provider": "tikhub"`` and ``"external_public_enabled": true`` in the settings, and put
the key in ``TIKHUB_API_KEY`` or in the private file ``tikhub-api-key`` (see the README).

What this client will not do: call anything outside ``ENDPOINTS``, use another host, follow
redirects, or send a platform cookie or login. Live rooms are in tikhub_live.py and off by default.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from datetime import UTC, datetime
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from workbench.execution.credentials import project_credentials
from workbench.execution.usage_log import record as record_usage

from . import douyin_lookup, kuaishou_lookup
from .providers import (
    SHARED_SCOPE,
    ProviderError,
    Providers,
    shared_cache_fresh,
)
from .store import now
from .workspace_reset import check_lease

BASES = {"global": "https://api.tikhub.io", "cn": "https://api.tikhub.dev"}
MAX_RESPONSE_BYTES = 8_000_000
RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
# Never sent, whatever a caller passes: this client works without any platform login.
FORBIDDEN_PARAMS = frozenset(
    {"cookie", "cookies", "token", "access_token", "authorization", "api_key", "apikey", "password"}
)
# Lookup answers are reused for ten minutes only, so a changed handle shows up on a re-query.
LOOKUP_TTL_SECONDS = 600
LOOKUP_TTL = frozenset(
    {
        "dy_lookup_search",
        "dy_lookup_search_billboard",
        "dy_lookup_exact",
        "ks_lookup_search",
        "ks_lookup_profile",
    }
)

DY, KS = "/api/v1/douyin/", "/api/v1/kuaishou/app/"
ENDPOINTS = {
    # account lookup
    "dy_lookup_profile_app": ("GET", DY + "app/v3/handler_user_profile"),
    "dy_lookup_profile_web": ("GET", DY + "web/handler_user_profile_v4"),
    "dy_lookup_exact": ("GET", DY + "web/handler_user_profile_v2"),
    "dy_lookup_resolve": ("GET", DY + "web/get_sec_user_id"),
    "dy_lookup_search": ("POST", DY + "douplus/search_user"),
    "dy_lookup_search_billboard": ("GET", DY + "billboard/fetch_hot_account_search_list"),
    "ks_lookup_search": ("GET", KS + "search_user_v2"),
    "ks_lookup_profile": ("GET", KS + "fetch_one_user_v2"),
    # profiles, works and comments
    "dy_profile": ("GET", DY + "web/handler_user_profile"),
    "dy_works": ("GET", DY + "app/v3/fetch_user_post_videos"),
    "dy_works_web": ("GET", DY + "web/fetch_user_post_videos"),
    "dy_comments": ("GET", DY + "app/v3/fetch_video_comments"),
    "dy_replies": ("GET", DY + "app/v3/fetch_video_comment_replies"),
    "ks_profile": ("GET", KS + "fetch_one_user_v2"),
    "ks_works": ("GET", KS + "fetch_user_post_v2"),
    "ks_comments": ("GET", KS + "fetch_video_comment"),
    "ks_replies": ("GET", KS + "fetch_video_sub_comments"),
    # portrait
    "dy_pt_profile": ("GET", DY + "app/v3/handler_user_profile"),
    "dy_pt_profile_backup": ("GET", DY + "web/handler_user_profile_v4"),
    "dy_pt_stats": ("GET", DY + "app/v3/fetch_video_statistics"),
    "dy_pt_stats_backup": ("GET", DY + "app/v3/fetch_multi_video_statistics"),
    "dy_pt_mix": ("GET", DY + "app/v3/fetch_video_mix_detail"),
    "dy_pt_mix_works": ("GET", DY + "app/v3/fetch_video_mix_post_list"),
    "dy_pt_room": ("GET", DY + "web/fetch_user_live_videos_by_room_id_v2"),
    "dy_pt_growth": ("POST", DY + "index/fetch_daren_compare_users_stable"),
    "dy_pt_index_fans": ("POST", DY + "index/fetch_daren_great_user_fans_info"),
    "dy_pt_fans_portrait": ("GET", DY + "billboard/fetch_hot_account_fans_portrait_list"),
    "dy_pt_fans_authors": ("GET", DY + "billboard/fetch_hot_account_fans_interest_account_list"),
    "dy_pt_fans_topics": ("GET", DY + "billboard/fetch_hot_account_fans_interest_topic_list"),
    "dy_pt_fans_search": ("GET", DY + "billboard/fetch_hot_account_fans_interest_search_list"),
    "dy_pt_word_cloud": ("GET", DY + "billboard/fetch_hot_comment_word_list"),
    "dy_pt_xingtu_id": ("GET", DY + "xingtu/get_xingtu_kolid_by_uid"),
    "dy_pt_xingtu_base": ("GET", DY + "xingtu_v2/get_author_base_info"),
    "dy_pt_xingtu_base_backup": ("GET", DY + "xingtu/kol_base_info_v1"),
    "dy_pt_xingtu_daily": ("GET", DY + "xingtu/kol_daily_fans_v1"),
    "dy_pt_xingtu_fans": ("GET", DY + "xingtu_v2/get_author_fans_distribution"),
}
# The only call whose input is a JSON body; every other call (POST too) uses the query string.
BODY_OPERATIONS = frozenset({"dy_lookup_search"})

IMAGE_HOSTS = (
    "douyinpic.com",
    "douyincdn.com",
    "kwai.net",
    "kwaicdn.com",
    "ksyuncdn.com",
    "yximgs.com",
    "kwimgs.com",
)


def clean_url(value):
    """An https picture address on a known host, else None."""
    if not isinstance(value, str):
        return None
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and any(
        host == family or host.endswith("." + family) for family in IMAGE_HOSTS
    ):
        return value
    return None


def avatar(user):
    value = (
        user.get("avatar_thumb")
        or user.get("avatar_medium")
        or user.get("headurl")
        or user.get("headUrl")
    )
    if isinstance(value, dict):
        value = (value.get("url_list") or [None])[0]
    return clean_url(value)


def limits(operation):
    """(attempts, seconds per attempt): lookups answer quickly or not at all."""
    if operation.startswith("ks_lookup_"):
        return 2, 6
    if operation.startswith("dy_lookup_"):
        return 1, 5 if operation == "dy_lookup_profile_web" else 6
    if operation.startswith("dy_pt_"):
        return 2, 12
    return 3, 40


def parse_response(body):
    """TikHub's own envelope: ``{"code": 200, "data": …}``."""
    if not 0 < len(body) <= MAX_RESPONSE_BYTES:
        raise ProviderError("public_response_too_large")
    try:
        result = json.loads(body)
    except (ValueError, UnicodeError):
        raise ProviderError("public_response_invalid") from None
    if (
        not isinstance(result, dict)
        or result.get("code") != 200
        or not isinstance(result.get("data"), (dict, list, str))
    ):
        raise ProviderError("public_source_rejected")
    return result


def base_url(settings):
    base = settings.get("tikhub_base", "global")
    if base not in BASES:
        raise ValueError("tikhub_base must be one of: " + ", ".join(BASES))
    return BASES[base]


async def send(base, method, path, query, key, *, seconds, json_body=False, transport=None):
    """(status, body) of one request. The key travels in the header only."""
    if any(str(name).lower().replace("-", "_") in FORBIDDEN_PARAMS for name in query):
        raise ProviderError("public_parameter_forbidden")
    options = (
        {"json": query}
        if json_body
        else {"params": {k: v for k, v in query.items() if v is not None}}
    )
    async with (
        httpx.AsyncClient(
            base_url=base,
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(seconds),
        ) as client,
        client.stream(
            method,
            path,
            headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
            **options,
        ) as response,
    ):
        if response.status_code != 200:
            return response.status_code, b""
        chunks, size = [], 0
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ProviderError("public_response_too_large")
            chunks.append(chunk)
        return 200, b"".join(chunks)


class TikHubProviders(Providers):
    http_transport = None  # tests inject an httpx.MockTransport
    retry_pause = 1.0  # seconds, times the attempt number

    def __init__(self, store, settings, **options):
        super().__init__(store, settings, **options)
        self.base = base_url(settings)
        self.gate = asyncio.Semaphore(
            max(1, min(6, int(settings.get("public_concurrency", 4))))
        )

    # -- one request ---------------------------------------------------------------------------

    async def _request(self, operation, query, key):
        method, path = ENDPOINTS[operation]
        return await send(
            self.base,
            method,
            path,
            query,
            key,
            seconds=limits(operation)[1],
            json_body=operation in BODY_OPERATIONS,
            transport=self.http_transport,
        )

    async def _call(self, operation, query, key):
        attempts, seconds = limits(operation)
        for attempt in range(1, attempts + 1):
            status, outcome, body = None, "transport_error", b""
            try:
                async with asyncio.timeout(seconds):
                    status, body = await self._request(operation, query, key)
                outcome = status
            except (TimeoutError, httpx.TimeoutException):
                outcome = "public_timeout"
            except httpx.HTTPError:
                # The exception text can carry the address and its parameters: never logged.
                outcome = "transport_error"
            except asyncio.CancelledError:
                record_usage("tikhub", operation, "cancelled")
                raise
            record_usage("tikhub", operation, outcome)
            if status == 200:
                return body
            if status in (401, 403):
                raise ProviderError("public_credential_unavailable")
            retry = status is None or status in RETRY_STATUS
            if not retry or attempt == attempts:
                if status == 429:
                    raise ProviderError("public_rate_limited")
                raise ProviderError(
                    "public_timeout" if outcome == "public_timeout" else "public_unavailable"
                )
            await asyncio.sleep(attempt * self.retry_pause)
        raise ProviderError("public_unavailable")

    # -- cache -----------------------------------------------------------------------------------

    def _cache_key(self, owner, operation, query):
        generation = self.store.get(owner, "cache_namespace", "current") or {}
        text = owner + generation.get("id", "") + operation + json.dumps(query, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()

    def _cache_file(self, owner, lease, operation, query, shared):
        root = self.store.root / "provider-cache"
        if shared:
            text = "shared-public-v1" + operation + json.dumps(query, sort_keys=True)
            return root / "shared" / (hashlib.sha256(text.encode()).hexdigest() + ".json")
        # Same folder layout the workspace reset clears.
        folder = root / "owners" / hashlib.sha256(owner.encode()).hexdigest() / str(lease.epoch)
        return folder / (self._cache_key(owner, operation, query) + ".json")

    @staticmethod
    def _cache_usable(operation, path, shared):
        if not path.is_file():
            return False
        if shared:
            return shared != "write" and shared_cache_fresh(path)
        if operation in LOOKUP_TTL:
            return time.time() - path.stat().st_mtime <= LOOKUP_TTL_SECONDS
        return True

    def invalidate_public_cache(self, owner, operation, query):
        lease = self.workspace_lease(owner)
        for shared in (None, SHARED_SCOPE.get()):
            path = self._cache_file(owner, lease, operation, query, shared)
            if path.is_file():
                check_lease(self.store, lease)
                path.unlink(missing_ok=True)

    async def public(self, owner, operation, query):
        lease = self.workspace_lease(owner)
        if not self.settings.get("external_public_enabled", False):
            raise ProviderError("public_disabled")
        if operation not in ENDPOINTS:
            raise ProviderError("public_operation_unknown")
        if any(str(name).lower().replace("-", "_") in FORBIDDEN_PARAMS for name in query):
            raise ProviderError("public_parameter_forbidden")
        shared = None if "_lookup_" in operation else SHARED_SCOPE.get()
        path = self._cache_file(owner, lease, operation, query, shared)
        if self._cache_usable(operation, path, shared):
            try:
                result = parse_response(path.read_bytes())
                self.validate_public_result(operation, query, result)
                fetched = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()
                return {**result, "_fetched_at": fetched, "_cached": True}
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
        try:
            key = project_credentials().load("tikhub").value
        except Exception:
            raise ProviderError("public_credential_unavailable") from None
        started = time.monotonic()
        async with self.gate:
            check_lease(self.store, lease)
            body = await self._call(operation, query, key)
        check_lease(self.store, lease)
        self.store.receipt(
            owner,
            {
                "provider": "tikhub",
                "operation": operation,
                "status": 200,
                "seconds": round(time.monotonic() - started, 3),
            },
        )
        result = parse_response(body)
        self.validate_public_result(operation, query, result)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        part = path.with_name(f"{path.stem}-{uuid4().hex}.part")
        part.touch(mode=0o600)
        part.write_bytes(body)
        check_lease(self.store, lease)
        part.replace(path)
        return {**result, "_fetched_at": now(), "_cached": False}

    @classmethod
    def validate_public_result(cls, operation, query, result):
        """A profile is only kept when it really is the account that was asked for."""
        try:
            if operation in ("dy_lookup_profile_app", "dy_lookup_profile_web"):
                douyin_lookup.profile_identity(result, query["sec_user_id"])
            elif operation == "dy_lookup_search":
                douyin_lookup.summaries(result, "douplus")
            elif operation == "dy_lookup_search_billboard":
                douyin_lookup.summaries(result, "billboard")
            elif operation == "dy_lookup_exact":
                douyin_lookup.exact_target(result)
            elif operation == "ks_lookup_profile":
                kuaishou_lookup.profile_identity(result, query["user_id"])
            elif operation == "ks_lookup_search":
                kuaishou_lookup.summaries(result)
            elif operation == "dy_profile":
                cls.normalize_profile(result, "douyin", query["sec_user_id"])
            elif operation == "ks_profile":
                cls.normalize_profile(result, "kuaishou", query["user_id"])
        except (douyin_lookup.LookupError, kuaishou_lookup.LookupError) as error:
            raise ProviderError(str(error)) from None

    # -- accounts ------------------------------------------------------------------------------

    async def resolve(self, owner, platform, query):
        module = douyin_lookup if platform == "douyin" else kuaishou_lookup
        return await module.resolve(self, owner, query.strip())

    async def lookup_profile(self, owner, sec):
        try:
            return await douyin_lookup.lookup_profile(self, owner, sec)
        except TimeoutError:
            raise ProviderError("public_timeout") from None

    async def kuaishou_lookup_profile(self, owner, uid):
        return await kuaishou_lookup.pick_check(self, owner, uid)

    async def profile(self, owner, platform, key):
        douyin = platform == "douyin"
        raw = await self.public(
            owner,
            "dy_profile" if douyin else "ks_profile",
            {"sec_user_id" if douyin else "user_id": key},
        )
        return self.normalize_profile(raw, platform, key)

    @staticmethod
    def normalize_profile(raw, platform, key):
        data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
        checked_at = raw.get("_fetched_at") or now()
        if platform == "douyin":
            user = data.get("user") if isinstance(data.get("user"), dict) else {}
            uid, sec = str(user.get("uid") or ""), user.get("sec_uid")
            if not uid or not sec or sec != key:
                raise ProviderError("profile_identity_mismatch")
            handles = [str(v) for v in (user.get("unique_id"), user.get("short_id")) if v]
            return {
                "id": "dy-" + uid,
                "platform": platform,
                "uid": uid,
                "sec_uid": sec,
                "nickname": user.get("nickname") or "未返回昵称",
                "handle": handles[0] if handles else "",
                "public_handles": list(dict.fromkeys(handles)),
                "bio": user.get("signature") or "",
                "avatar": avatar(user),
                "url": "https://www.douyin.com/user/" + sec,
                "followers": user.get("follower_count"),
                "declared_works": user.get("aweme_count"),
                "source": "public_profile",
                "checked_at": checked_at,
            }
        profile = data.get("userProfile") if isinstance(data.get("userProfile"), dict) else {}
        user = profile.get("profile") if isinstance(profile.get("profile"), dict) else {}
        counts = profile.get("ownerCount") if isinstance(profile.get("ownerCount"), dict) else {}
        uid = str(user.get("user_id") or "")
        if not uid.isdigit() or (key.isdigit() and uid != key):
            raise ProviderError("profile_identity_mismatch")
        eid = user.get("eid")
        if not (isinstance(eid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", eid)):
            eid = None
        if not key.isdigit():
            if eid is None:
                raise ProviderError("profile_identity_unverified")
            if eid != key:
                raise ProviderError("profile_identity_mismatch")
        return {
            "id": "ks-" + uid,
            "platform": platform,
            "uid": uid,
            "eid": eid,
            "nickname": user.get("user_name") or "未返回昵称",
            "handle": user.get("kwaiId") or "",
            "bio": user.get("user_text") or user.get("description") or "",
            "avatar": kuaishou_lookup.ks_avatar(user),
            "url": "https://www.kuaishou.com/profile/" + eid if eid else None,
            "followers": counts.get("fan"),
            "declared_works": counts.get("photo_public"),
            "source": "public_profile",
            "checked_at": checked_at,
        }

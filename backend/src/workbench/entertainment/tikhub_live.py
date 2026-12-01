"""Real Douyin live rooms, through your own TikHub key. Off unless ``live_connector`` is on.

TikHub finds the room and returns the material for an anonymous connection (signature and
guest cookie). This module then connects to Douyin's own web live channel and reads the
public live stream. Those are not official open APIs: they can change or stop working, and
using them may break the platform's rules. Read the README before turning this on.

Addresses with signatures and the guest cookie stay in this process: they are never logged,
stored or sent to the page.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import httpx

from workbench.execution.credentials import project_credentials
from workbench.execution.usage_log import record as record_usage
from workbench.media.network import NetworkPolicy

from . import tikhub
from .live_domains import LIVE_DOMAINS
from .live_gift_auth import RETRYABLE_REASONS
from .live_gifts import GIFT_METHODS, classify
from .live_pk import PkTracker
from .live_wire import WireError, blob, decode_push, integer, text
from .live_providers import (
    KS_START_LOOKUP,
    PREPARED_EVENTS_SECONDS,
    LiveStopped,
    _expires,
    stamp,
    until_stopped,
)
from .live_providers import LiveProviders as LiveInterface
from .providers import ProviderError
from .workspace_reset import check_lease

live_log = logging.getLogger("workbench.entertainment.live")
EVENTS_CONSECUTIVE_FAILURES = 5
EVENTS_BACKOFF_SECONDS = 1
# Rate bound instead of a lifetime cap: each reconnect costs one to three provider calls.
EVENTS_WINDOW_SECONDS = 600
EVENTS_WINDOW_RECONNECTS = 10
# P2 rolling handover: an interaction-stream handshake prepared ahead of a planned move is used
# for the first connection only while it is this fresh (else a normal handshake is made).
# P2 收尾（开场调用预算）: anonymous connection material reused inside one process.
# The anonymous cookie depends only on the user agent; the websocket signature on (room id,
# visitor id, user agent) — reused only for exactly those inputs and only for a short while,
# because the platform may time-stamp it. Both are dropped as soon as a connection made with
# them fails before its first frame (``forget_bootstrap``). 0 in the setting turns reuse off.
BOOTSTRAP_COOKIE_REUSE_SECONDS = 6 * 3600
BOOTSTRAP_SIGNATURE_REUSE_SECONDS = 1800
BOOTSTRAP_CACHE_MAX = 512
# One shared anonymous cookie goes to at most this many connections (reconnects included),
# then a new one is fetched: ~100 sessions never all carry one cookie (1 call per 20 opens).
BOOTSTRAP_COOKIE_MAX_CONNECTIONS = 20
# The room owner was matched on one room call by a room id already known, with no status call
# by uid. Not the uid-keyed resolve: an owner login is never attached on this basis. Only a
# room that itself says live (status 2) passes this way; real test: this endpoint answers
# status 0 for rooms that are live, so the 试看 start always pairs it with a status call.
KNOWN_ROOM_SOURCE = "known_room_owner"


def events_reason(error):
    """Static reason code only; never exception text."""
    if isinstance(error, ProviderError) and error.args and error.args[0] == "live_no_frames":
        return "live_no_frames"
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, ConnectionResetError):
        return "connection_reset"
    return "live_connection_failed"


UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
ENDPOINTS = {
    "dy_status": "/api/v1/douyin/web/fetch_user_live_info_by_uid",
    "dy_room_id": "/api/v1/douyin/web/fetch_user_live_videos_by_room_id_v2",
    "dy_live": "/api/v1/douyin/web/fetch_user_live_videos_by_sec_uid",
    "dy_room": "/api/v1/douyin/web/fetch_user_live_videos",
    "dy_im": "/api/v1/douyin/web/fetch_live_im_fetch",
    "dy_signature": "/api/v1/douyin/web/generate_wss_xb_signature",
    "dy_cookie": "/api/v1/douyin/web/generate_ttwid",
    "dy_anchor_search": "/api/v1/douyin/xingtu_v2/search_anchor",
    "dy_profile_uid": "/api/v1/douyin/web/fetch_user_profile_by_uid",
    "ks_live": "/api/v1/kuaishou/app/fetch_user_live_info",
    "ks_search_live": "/api/v1/kuaishou/app/search_live",
}


# a 连麦 list not refreshed for this long is forgotten. The platform re-sends it
# every few seconds while guests change and on (re)join; the longest quiet gap seen
# in a steady 九宫格 room was 108 s, so this stays well above it.
ON_MIC_STALE_SECONDS = 300.0






class GiftFeedDowngrade(Exception):
    """Leave the owner-authorized connection now and reconnect anonymously (not a failure)."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# Owner-authorized connection: re-check the stored connection (no decryption) this often, and
# treat the login as not honoured after this many light gifts *received by this room's
# streamer* with no full gift frame, over at least this long. light
# frames relayed from the PK / 连麦 opponent no longer count (field 5 is the receiving
# anchor); the old 5-in-60s rule fired on 6 opponent gifts and left a session anonymous for
# good. The authoritative "login is gone" signal is the periodic login check (live_login).
AUTH_RECHECK_SECONDS = 3
AUTH_LIGHT_WITHOUT_FULL = 8
AUTH_NOT_EFFECTIVE_AFTER_SECONDS = 120
# Pause the owner login only after this many consecutive authorized handshakes that failed or
# closed before a single frame (a lone network timeout is not a refusal).
AUTH_HANDSHAKE_FAILURES = 2
# Once this session's login has delivered full gifts, a later "not honoured" verdict needs
# more evidence (some gift types may only ever come as light frames).
AUTH_LIGHT_WITHOUT_FULL_PROVEN = 20
# An authorized connection that dies sooner than this counts as a failed handshake.
AUTH_MIN_HEALTHY_SECONDS = 5
# After a downgrade the anonymous connection switches back to the login by itself once the
# pause is over (OwnerGiftAuth.retry_due); checked this often while anonymous.
AUTH_RETRY_CHECK_SECONDS = 15
# Every gift frame is stored as received (nothing is dropped or held back here). When the
# login feed sends one gift both as a light and a full frame, the gift ledger pairs them
# one-to-one (live_gifts.light_twins) so the gift is counted once.


def _auth_counters(auth):
    """{"downgrades", "restores"} of a session's login handle (0 for handles without them)."""
    return {
        "downgrades": int(getattr(auth, "downgrades", 0) or 0),
        "restores": int(getattr(auth, "restores", 0) or 0),
    }


def _downgrade(auth, reason):
    """Automatic downgrade with a growing pause (OwnerGiftAuth.downgrade); plain pause else."""
    if hasattr(auth, "downgrade"):
        auth.downgrade(reason)
    else:
        auth.pause(reason)




# status_reason of an "offline" answer read from the absence of any live record.
NO_LIVE_RECORD = "no_live_record"
KS_SEARCH_LIVE_SECONDS = 6
# a Kuaishou start (live info + the optional count search) answers within
# 15 s; each live-info attempt gets 7 s, the count search only runs with ≥ 4 s left.
KS_RESOLVE_SECONDS = 15
KS_LIVE_ATTEMPT_SECONDS = 7
KS_SEARCH_LIVE_MIN_SECONDS = 4
# Set around a live start's own lookup (live.py): only that one retries a slow live-info call.




def count_text(value):
    """「1.2万」「3456」「10w+」 → an approximate whole number, or None."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([万wW]?)\s*\+?\s*", value[:20])
    if not match:
        return None
    number = float(match[1]) * (10_000 if match[2] else 1)
    return int(number) if number < 10**9 else None


def dictionaries(value, depth=0):
    if depth > 12:
        return
    if isinstance(value, dict):
        yield value
        for key, child in value.items():
            if key == "room_data" and isinstance(child, str) and len(child) < 2 * 1024 * 1024:
                try:
                    yield from dictionaries(json.loads(child), depth + 1)
                except ValueError:
                    pass
            else:
                yield from dictionaries(child, depth + 1)
    elif isinstance(value, list):
        for child in value[:200]:
            yield from dictionaries(child, depth + 1)


def identity_matches(owner, account):
    if not isinstance(owner, dict):
        return False
    expected_uid, expected_sec = str(account.get("uid") or ""), account.get("sec_uid")
    uids = [
        str(owner[key])
        for key in ("uid", "user_id", "userId", "principalId", "id_str", "id")
        if owner.get(key) not in (None, "")
    ]
    secs = [owner[key] for key in ("sec_uid", "sec_user_id") if owner.get(key) not in (None, "")]
    if expected_uid and any(uid != expected_uid for uid in uids):
        return False
    if expected_sec and any(sec != expected_sec for sec in secs):
        return False
    return bool((uids and expected_uid) or (secs and expected_sec))


def allowed_media(value):
    if not isinstance(value, str) or len(value) > 16384:
        return None
    try:
        NetworkPolicy(LIVE_DOMAINS, allow_http=True).parse(value)
    except ValueError:
        return None
    return value


def _safe_host(url):
    """Hostname only (no path/query/signature) for internal diagnostics."""
    if not isinstance(url, str) or len(url) > 16384:
        return None
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    if not host or len(host) > 253 or not host.isascii():
        return None
    return re.sub(r"[^a-z0-9.-]", "?", host)


def media_locator(room):
    """Prefer direct FLV; log (hosts only) when a room offers addresses but none is allowed."""
    candidates = media_candidates(room)
    chosen = next((url for url in candidates if allowed_media(url)), None)
    if chosen is None and candidates:
        hosts = sorted({h for h in map(_safe_host, candidates) if h})[:6]
        live_log.warning(
            "live media address not allowed candidates=%s hosts=%s", len(candidates), hosts
        )
    elif chosen is None:
        stream = room.get("stream_url") or room.get("streamUrl") if isinstance(room, dict) else None
        playlists = []
        if isinstance(stream, dict):
            playlists = [stream.get("hls_pull_url")]
            hls_map = stream.get("hls_pull_url_map")
            if isinstance(hls_map, dict):
                playlists.extend(hls_map.values())
        hosts = sorted({h for h in map(_safe_host, playlists) if h})[:6]
        if hosts:
            # Only playlist (HLS) addresses: no direct FLV reader exists for them yet.
            live_log.warning("live media only playlist addresses hosts=%s", hosts)
    return chosen


# Fallback order when the platform gives no bitrate: lowest first. Measured: md
# 480x360/640x360 15 fps ~0.85 Mbps, ld 540p 25 fps ~1.1, sd 720p ~2, hd 720p 60 fps ~6.
LOW_FIRST = ("md", "ld", "sd", "hd", "uhd", "origin")


HEVC_CODECS = frozenset({"h265", "hevc", "bytevc1", "hvc1", "hev1"})


def tier_codecs(stream):
    """Video codec Douyin states per tier (``sdk_params.VCodec``), lowercased; tiers that
    state none are absent. 线: the direct picture prefers an H.264 tier, since many
    browsers cannot play H.265 from HLS."""
    data = stream.get("live_core_sdk_data") if isinstance(stream, dict) else None
    data = data.get("pull_data", {}) if isinstance(data, dict) else {}
    raw = data.get("stream_data") if isinstance(data, dict) else None
    if not isinstance(raw, str) or len(raw) >= 1_000_000:
        return {}
    try:
        tiers = json.loads(raw).get("data")
    except (ValueError, AttributeError, RecursionError):
        return {}
    codecs = {}
    for name, tier in tiers.items() if isinstance(tiers, dict) else ():
        main = tier.get("main") if isinstance(tier, dict) else None
        try:
            params = json.loads(main.get("sdk_params") or "{}") if isinstance(main, dict) else {}
        except (ValueError, TypeError, RecursionError):
            params = {}
        codec = params.get("VCodec") or params.get("vcodec") if isinstance(params, dict) else None
        if isinstance(codec, str) and re.fullmatch(r"[A-Za-z0-9]{2,12}", codec):
            codecs[str(name)] = codec.lower()
    return codecs


def stream_tiers(stream):
    """Video tiers of Douyin's ``stream_data``, lowest bitrate first (the page
    shows a small window and the streamer does not watch themselves, so the lowest tier is
    enough). The audio track is the same AAC on every tier, so recognition is unaffected.
    Returns [(name, {"flv":..., "hls":...})]; the audio-only ``ao`` tier is excluded."""
    data = stream.get("live_core_sdk_data") if isinstance(stream, dict) else None
    data = data.get("pull_data", {}) if isinstance(data, dict) else {}
    raw = data.get("stream_data") if isinstance(data, dict) else None
    if not isinstance(raw, str) or len(raw) >= 1_000_000:
        return []
    try:
        tiers = json.loads(raw).get("data")
    except (ValueError, AttributeError, RecursionError):
        return []
    rows = []
    for name, tier in tiers.items() if isinstance(tiers, dict) else ():
        main = tier.get("main") if isinstance(tier, dict) else None
        if name == "ao" or not isinstance(main, dict):
            continue
        try:
            params = json.loads(main.get("sdk_params") or "{}")
            rate = int(params.get("vbitrate") or 0) if isinstance(params, dict) else 0
        except (ValueError, TypeError, OverflowError, RecursionError):
            rate = 0
        rank = LOW_FIRST.index(name) if name in LOW_FIRST else len(LOW_FIRST)
        urls = {k: main.get(k) for k in ("flv", "hls") if isinstance(main.get(k), str)}
        if urls:
            rows.append((rate, rank, str(name), urls))
    # Bitrate only when every tier states one; otherwise the name order (md lowest), so a
    # lone "hd" with a bitrate can never jump ahead of an unlabelled "md".
    by_rate = all(rate > 0 for rate, *_ in rows)
    rows.sort(key=lambda row: (row[0], row[1], row[2]) if by_rate else (row[1], row[2]))
    return [(name, urls) for _, _, name, urls in rows]


def media_source(room, chosen):
    """B-1: what kind of pull address a capture uses (internal logs/diagnostics only).

    Format, quality key and host; never the path, query or signature.
    """
    if not isinstance(chosen, str):
        return None
    try:
        path = urlsplit(chosen).path.lower()
    except ValueError:
        return None
    quality = None
    stream = (
        (room.get("stream_url") or room.get("streamUrl") or room) if isinstance(room, dict) else {}
    )
    flv = None
    if isinstance(stream, dict):
        flv = stream.get("flv_pull_url") or stream.get("flvPullUrl")
    if isinstance(flv, dict):
        quality = next((str(k)[:16] for k, v in flv.items() if v == chosen), None)
    if quality is None and isinstance(stream, dict):
        # l3b: the lowest tier usually comes from stream_data (e.g. "md").
        quality = next((n[:16] for n, u in stream_tiers(stream) if u.get("flv") == chosen), None)
    return {
        "format": "hls" if path.endswith(".m3u8") else "flv" if ".flv" in path else "other",
        "quality": quality,
        "host": _safe_host(chosen),
    }


def media_candidates(room):
    """Every pull address the room offers, lowest tier first. Nested playlists need a
    separately validated HLS reader, so only direct FLV-style addresses are listed."""
    stream = room.get("stream_url") or room.get("streamUrl") or room
    candidates = []
    if isinstance(stream, dict):
        candidates.extend(urls["flv"] for _, urls in stream_tiers(stream) if "flv" in urls)
        flv = stream.get("flv_pull_url") or stream.get("flvPullUrl") or {}
        if isinstance(flv, dict):
            # Without stream_data: SD1 (~540p 1 Mbps) is the lowest named tier; the picture
            # is remuxed as delivered, so the tier sets the bandwidth (l3b-capacity).
            for quality in ("SD1", "SD2", "HD1", "FULL_HD1", "ORIGIN"):
                if quality in flv:
                    candidates.append(flv[quality])
            candidates.extend(flv.values())
        elif isinstance(flv, str):
            candidates.append(flv)
        for key in ("flv_pull_url", "flvPullUrl", "playUrl", "url"):
            if isinstance(stream.get(key), str):
                candidates.append(stream[key])
        data = stream.get("live_core_sdk_data")
        data = data.get("pull_data", {}) if isinstance(data, dict) else {}
        raw = data.get("stream_data") if isinstance(data, dict) else None
        if isinstance(raw, str) and len(raw) < 1_000_000:
            try:
                for row in dictionaries(json.loads(raw)):
                    if isinstance(row.get("flv"), str):
                        candidates.append(row["flv"])
            except ValueError:
                pass
    # Kuaishou uses nested adaptationSet/representation in playUrls (lowest tier first).
    # an H.264 address, when one is offered, goes before the H.265 ones
    # (named …Hevc….flv / codec "HEVC"), which only a newer ffmpeg can read.
    nested = []
    for row in dictionaries(room):
        for key in ("url", "playUrl", "play_url", "flv", "flvUrl"):
            value = row.get(key)
            if isinstance(value, str) and ".flv" in urlsplit(value).path.lower():
                codec = str(row.get("codec") or "").lower()
                hevc = codec in HEVC_CODECS or "hevc" in urlsplit(value).path.lower()
                nested.append((hevc, len(nested), value))
    candidates.extend(value for _, _, value in sorted(nested))
    return candidates


DIRECT_TIERS = ("SD1", "SD2", "HD1", "FULL_HD1")
_PLAIN_URL = re.compile(r"[!#-\[\]-~]+")  # printable ASCII except space, '"' and backslash


def _https(url):
    """A platform address the page itself may load: https on a platform CDN host (same
    allow-list as the server's reader), default port, no credentials. The server never
    fetches these, so playlists are fine here (the server's own reader refuses them)."""
    # Printable ASCII only and no backslash: browsers read "\\" as "/", so
    # "https://evil.com\\.douyincdn.com/" would otherwise pass as a platform host.
    if not isinstance(url, str) or len(url) > 16384 or not _PLAIN_URL.fullmatch(url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme not in ("http", "https") or parts.username or parts.password:
        return None
    if port not in (None, 80 if parts.scheme == "http" else 443, 443):
        return None
    if not any(host == d or host.endswith("." + d) for d in LIVE_DOMAINS):
        return None
    if parts.scheme == "http":
        if port is not None:
            return None
        url = "https" + url[len("http") :]
    return url




def direct_media(room):
    """Douyin play addresses the streamer's page can load straight from the platform CDN
    plus the audio-only tier for recognition. Lowest tier first (see
    stream_tiers). Private: never stored or logged; the API hands the picture addresses
    only to the session's own workspace. None when no usable address exists."""
    stream = room.get("stream_url") if isinstance(room, dict) else None
    if not isinstance(stream, dict):
        return None
    options = [(n, _https(u.get("hls")), _https(u.get("flv"))) for n, u in stream_tiers(stream)]
    hls_map = stream.get("hls_pull_url_map")
    flv_map = stream.get("flv_pull_url")
    hls_map = hls_map if isinstance(hls_map, dict) else {}
    flv_map = flv_map if isinstance(flv_map, dict) else {}
    options += [(q, _https(hls_map.get(q)), _https(flv_map.get(q))) for q in DIRECT_TIERS]
    options = [(n, h, f) for n, h, f in options if h or f]
    codecs = tier_codecs(stream)
    # Lowest tier first, but an H.264 (or unlabelled) tier before any H.265 one.
    options.sort(key=lambda option: codecs.get(option[0]) in HEVC_CODECS)
    tier, hls, flv = options[0] if options else (None, None, None)
    audio = None
    data = stream.get("live_core_sdk_data")
    data = data.get("pull_data", {}) if isinstance(data, dict) else {}
    raw = data.get("stream_data") if isinstance(data, dict) else None
    if isinstance(raw, str) and len(raw) < 1_000_000:
        try:
            tiers = json.loads(raw).get("data") or {}
            main = (tiers.get("ao") or {}).get("main") or {}
            audio = _https(main.get("flv"))
        except (ValueError, AttributeError, RecursionError):
            audio = None
    if tier is None and audio is None:
        return None
    # The page's deadline: the picture addresses only (the audio tier is the server's).
    expiry = [e for e in (_expires(hls), _expires(flv)) if e]
    return {
        "tier": tier,
        "hls": hls,
        "flv": flv,
        "audio": audio,
        "expires_at": min(expiry) if expiry else None,
        "codec": "hevc" if codecs.get(tier) in HEVC_CODECS else codecs.get(tier),
    }


# 抖音房间的直播模式（房间接口的 live_room_mode）：3 是语音直播——语音厅/点唱厅这类房间推下来的
# 画面只是一整块纯色底图。
VOICE_ROOM_MODES = frozenset({3})


def room_mode(room):
    """The room's live mode (an int), or None when the room does not give one."""
    value = room.get("live_room_mode") if isinstance(room, dict) else None
    return value if type(value) is int else None


def online_from_room(room):
    for key in ("user_count", "userCount", "watchingCount", "onlineCount"):
        value = room.get(key)
        if (type(value) is int and value >= 0) or (isinstance(value, str) and value.isdecimal()):
            return {
                "value": int(value),
                "text": str(value),
                "approximate": True,
                "source": "room." + key,
            }
    text_value = room.get("user_count_str") or room.get("watchingCountText")
    return {
        "value": None,
        "text": text(text_value, 80) or "未提供",
        "approximate": True,
        "source": "room_public_snapshot",
    }


def normalize_douyin(raw, account, *, current_live_verified=False):
    rooms = [
        row
        for row in dictionaries(raw)
        if ("stream_url" in row or "room_id" in row or "id_str" in row)
        and isinstance(row.get("owner"), dict)
    ]
    matched = [row for row in rooms if identity_matches(row.get("owner"), account)]
    if not matched:
        # This operation can return a profile-like webcast user. Its status=1
        # is a USER status, never a room-live flag. Only a nonempty web_rid
        # permits a second room request; otherwise current-room state is unknown.
        direct_users = [
            row
            for row in dictionaries(raw)
            if row.get("sec_uid")
            and (row.get("id_str") or row.get("id"))
            and identity_matches(row, account)
        ]
        if direct_users and not rooms:
            return {
                "platform": "douyin",
                "account_uid": str(account["uid"]),
                "status": "unknown",
                "status_reason": "live_room_not_returned",
                "nickname": text(direct_users[0].get("nickname"), 80),
                "room_id": None,
                "media_url": None,
                "public_url": account.get("url"),
                "identity_verified": True,
                "resolved_at": stamp(),
            }
        if rooms:
            raise ProviderError("live_room_identity_mismatch")
        # A matching identity without a room carries no evidence of live/offline state.
        users = [row.get("user") for row in dictionaries(raw) if isinstance(row.get("user"), dict)]
        if any(identity_matches(owner, account) for owner in users):
            return {
                "platform": "douyin",
                "account_uid": str(account["uid"]),
                "status": "unknown",
                "status_reason": "live_room_not_returned",
                "nickname": account.get("nickname"),
                "room_id": None,
                "media_url": None,
                "public_url": account.get("url"),
                "identity_verified": True,
                "resolved_at": stamp(),
            }
        raise ProviderError("live_room_identity_unverified")
    unique = {str(row.get("id_str") or row.get("id") or row.get("room_id")): row for row in matched}
    if len(unique) != 1:
        raise ProviderError("live_room_ambiguous")
    room_id, room = next(iter(unique.items()))
    if not re.fullmatch(r"\d{5,24}", room_id):
        raise ProviderError("live_room_id_missing")
    owner = room["owner"]
    web_rid = str(room.get("web_rid") or owner.get("web_rid") or "")
    web_rid = web_rid if re.fullmatch(r"\d{3,24}", web_rid) else None
    status = (
        "live"
        if room.get("status") == 2
        else "offline"
        if room.get("status") in (3, 4)
        else "unknown"
    )
    if current_live_verified and status == "unknown":
        status = "live"
    media = media_locator(room) if status == "live" else None
    return {
        "platform": "douyin",
        "account_uid": str(account["uid"]),
        "sec_uid": account.get("sec_uid"),
        "room_id": room_id,
        "web_rid": web_rid,
        "status": status,
        "room_status_raw": room.get("status"),
        "title": text(room.get("title"), 160) or "标题未提供",
        "nickname": text(owner.get("nickname"), 80) or account.get("nickname"),
        "media_url": media,
        "media_source": media_source(room, media),
        "media_status": "available" if media else "not_available",
        "direct_media": direct_media(room) if status == "live" else None,
        "online": online_from_room(room),
        "room_mode": room_mode(room),
        "identity_verified": True,
        "public_url": "https://live.douyin.com/" + web_rid if web_rid else account.get("url"),
        "resolved_at": stamp(),
    }


def web_ids(account):
    """The streamer's web ids for the Kuaishou interaction token :
    an account found by search has its 快手号 (``handle``) but often no eid / profile URL."""
    return {key: account[key] for key in ("eid", "handle") if account.get(key)}


def normalize_kuaishou(raw, account):
    # The API is keyed by numeric uid. When an owner is returned, it must also match.
    containers = list(dictionaries(raw))
    streams = [row for row in containers if "liveStream" in row or "live_stream" in row]
    if not streams:
        icon = raw.get("dynamicIconV2") if isinstance(raw, dict) else None
        if isinstance(icon, dict) and icon.get("isLive") is False:
            return {
                "platform": "kuaishou",
                "account_uid": str(account["uid"]),
                "status": "offline",
                # one "not live" answer is not proof the stream ended (the same
                # flaky reads happen as on Douyin): the same two-answer rule decides.
                "status_reason": NO_LIVE_RECORD,
                "nickname": account.get("nickname"),
                "room_id": None,
                "media_url": None,
                "identity_verified": False,
                "identity_source": "uid_parameter_only",
                "public_url": account.get("url"),
                **web_ids(account),
                "resolved_at": stamp(),
            }
        raise ProviderError("live_response_unrecognized")
    container = streams[0]
    room = container.get("liveStream") or container.get("live_stream")
    owner = container.get("user") or container.get("author")
    if isinstance(room, dict):
        owner = room.get("user") or room.get("author") or owner
    if owner and not identity_matches(owner, account):
        raise ProviderError("live_room_identity_mismatch")
    if room is None:
        return {
            "platform": "kuaishou",
            "account_uid": str(account["uid"]),
            "status": "offline",
            "status_reason": NO_LIVE_RECORD,
            "nickname": account.get("nickname"),
            "room_id": None,
            "media_url": None,
            "identity_verified": bool(owner),
            "public_url": account.get("url"),
            **web_ids(account),
            "resolved_at": stamp(),
        }
    if not isinstance(room, dict):
        raise ProviderError("live_response_unrecognized")
    room_id = str(room.get("id") or room.get("liveStreamId") or room.get("live_stream_id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,128}", room_id):
        raise ProviderError("live_room_id_missing")
    media = media_locator(room)
    return {
        "platform": "kuaishou",
        "account_uid": str(account["uid"]),
        "room_id": room_id,
        "status": "live",
        "title": text(room.get("caption") or room.get("title"), 160) or "标题未提供",
        "nickname": text((owner or {}).get("user_name") or (owner or {}).get("name"), 80)
        or account.get("nickname"),
        "media_url": media,
        "media_source": media_source(room, media),
        "media_status": "available" if media else "not_available",
        "online": online_from_room(room),
        "identity_verified": bool(owner),
        "identity_source": "uid_parameter_and_response_owner" if owner else "uid_parameter_only",
        "public_url": account.get("url"),
        **web_ids(account),
        "resolved_at": stamp(),
    }


class TikHubLiveProviders(LiveInterface):
    event_platforms = frozenset({"douyin"})
    http_transport = None  # tests inject an httpx.MockTransport

    def __init__(self, settings, private_root, store=None):
        self.store = store
        self.settings, self.private_root = settings, Path(private_root).resolve()
        self.base = tikhub.base_url(settings)
        self.transport_gate = asyncio.Semaphore(2)
        # Connection material reused across sessions/reconnects of this process (BOOTSTRAP_*):
        # (operation, inputs…) -> (value, monotonic fetched at).
        self.clock = time.monotonic
        self._bootstrap_cache = OrderedDict()
        self._bootstrap_locks = {}
        self._shared_cookies = OrderedDict()  # cookie values handed out from the cache
        # url of a connection built with reused material -> True (stale-material retry).
        self._reused_urls = OrderedDict()

    async def call(self, operation, query, *, seconds=25, hard=False):
        """``hard``: the whole call (after the transport gate, so queueing behind other
        sessions does not count) ends ``seconds`` + 1.5 s in, instead of the usual + 10 s
        allowance (Kuaishou start budget)."""
        if self.store is not None:
            check_lease(self.store)
        if not self.settings.get("external_public_enabled", False):
            raise ProviderError("public_disabled")
        if operation not in ENDPOINTS:
            raise ProviderError("live_operation_not_allowed")
        try:
            key = project_credentials().load("tikhub").value
        except Exception:
            raise ProviderError("public_credential_unavailable") from None
        async with self.transport_gate:
            if self.store is not None:
                check_lease(self.store)
            outcome = "unavailable"
            try:
                async with asyncio.timeout(seconds + (1.5 if hard else 10)):
                    status, body = await tikhub.send(
                        self.base,
                        "GET",
                        ENDPOINTS[operation],
                        query,
                        key,
                        seconds=seconds,
                        transport=self.http_transport,
                    )
                outcome = status
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except ProviderError:
                raise ProviderError("live_response_size_limit") from None
            except (TimeoutError, httpx.HTTPError):
                # The exception text can carry the address and its parameters: never logged.
                raise ProviderError("live_provider_unavailable") from None
            finally:
                record_usage("tikhub", operation, outcome)
        if status in (401, 403):
            raise ProviderError("public_credential_unavailable")
        if status != 200:
            raise ProviderError("public_rate_limited" if status == 429 else "public_unavailable")
        try:
            result = json.loads(body)
        except ValueError:
            raise ProviderError("live_provider_unavailable") from None
        if not isinstance(result, dict) or result.get("code") != 200:
            raise ProviderError("public_business_failed")
        return result.get("data")

    async def douyin_status_record(self, account):
        if not account.get("sec_uid") or not account.get("uid"):
            raise ProviderError("live_account_identity_missing")
        status = await self.call("dy_status", {"uid": str(account["uid"])})
        records = [row for row in dictionaries(status) if "live_status" in row and "user_id" in row]
        matches = [row for row in records if str(row["user_id"]) == str(account["uid"])]
        if not matches and records:
            raise ProviderError("live_status_identity_mismatch")
        if not matches:
            rows = list(dictionaries(status))
            if (
                not isinstance(status, (dict, list))
                or any("live_status" in row for row in rows)
                or any(row.get("status_code") not in (None, 0, "0") for row in rows)
            ):
                # No body (null, text), a live_status not tied to a user_id (a changed
                # shape), or an inner error code: nothing safe to read "offline" from.
                raise ProviderError("live_status_unrecognized")
            # (BB-LIVE-2000): an account that is not on air answers with no live record
            # at all (prod: right after a stream ended, and on 「正在直播吗」 checks of
            # accounts not on air). Offline, marked so a running session does not end on a
            # single such answer (see LiveController.room_end_reason).
            return {"live_status": 0, "user_id": str(account["uid"]), NO_LIVE_RECORD: True}
        if len(matches) != 1:
            raise ProviderError("live_status_ambiguous")
        return matches[0]

    async def search_anchors(self, keyword, page):
        """One search call: public streamers, those who went live most often first."""
        query = {"keyword": keyword, "page": page, "fans_min": 1000}
        query.update(sort_field="live_room_cnt_30d", sort_type=2)
        return await self.call("dy_anchor_search", query)

    async def live_status_by_uid(self, uid):
        """One status call by uid only (a search result has no sec_uid yet). offline = no live record."""
        status = await self.call("dy_status", {"uid": str(uid)})
        records = [row for row in dictionaries(status) if "live_status" in row and "user_id" in row]
        matches = [row for row in records if str(row["user_id"]) == str(uid)]
        if len(matches) != 1:
            return {"status": "offline" if not records else "unknown"}
        value = matches[0].get("live_status")
        room = str(matches[0].get("room_id") or "")
        return {
            "status": "live" if value == 1 else "offline" if value == 0 else "unknown",
            "room_id": room if value == 1 and re.fullmatch(r"\d{5,24}", room) else None,
        }

    async def room_snapshot(self, account, room_id):
        """One room call: current viewers (None when the platform gives none or the
        show has ended), whether the room is selling goods now (``has_commerce_goods`` /
        ``sell_goods``; None when neither field is there), whether the show has ended and the
        room's live mode (``room_mode``: 3 = 语音直播, None when not given). The room owner must
        be the account."""
        room_id = str(room_id)
        raw = await self.call("dy_room_id", {"room_id": room_id})
        result = normalize_douyin(raw, account, current_live_verified=True)
        if result.get("room_id") != room_id:
            raise ProviderError("live_room_identity_mismatch")
        value = (result.get("online") or {}).get("value")
        flags = [
            row.get(key)
            for row in dictionaries(raw)
            if str(row.get("id_str") or row.get("id") or "") == room_id
            and isinstance(row.get("owner"), dict)
            for key in ("has_commerce_goods", "sell_goods")
            if isinstance(row.get(key), bool)
        ]
        # The status call said live, but the room itself may already say this show has ended
        # (status 3/4 → "offline"): then there are no current viewers. The list refresh treats
        # it as offline, the scheduler as "no number" (not taken).
        ended = result.get("status") == "offline"
        return {
            "online": value if type(value) is int and value >= 0 and not ended else None,
            "selling": any(flags) if flags else None,
            "ended": ended,
            "room_mode": result.get("room_mode"),
        }

    async def profile_by_uid(self, uid):
        """Public profile by uid: uid, sec_uid, nickname (one call)."""
        data = await self.call("dy_profile_uid", {"uid": str(uid)})
        for row in dictionaries(data):
            if not row.get("sec_uid"):
                continue
            # The answer is the queried user; it usually carries no uid. A uid that is there
            # must match (the trial start later checks the profile behind sec_uid again).
            seen = row.get("uid") or row.get("user_id")
            if seen is None or str(seen) == str(uid):
                return {
                    "uid": str(uid),
                    "sec_uid": str(row["sec_uid"]),
                    "nickname": str(row.get("nickname") or "")[:40],
                }
        raise ProviderError("profile_identity_mismatch")

    async def live_status(self, account):
        """Douyin: one status call (live flag + room id), no pull addresses.

        Used by the in-session status poll and by reconnects that reuse an already
        resolved room: a Douyin pull address stays signed for days, so while the same
        room is live a full room lookup (a second call) brings nothing new.
        """
        if account.get("platform") != "douyin":
            raise ProviderError("live_operation_not_allowed")
        record = await self.douyin_status_record(account)
        room_id = str(record.get("room_id") or "")
        live = record.get("live_status") == 1
        offline = record.get("live_status") == 0
        result = {
            "platform": "douyin",
            "account_uid": str(account["uid"]),
            "status": "live" if live else "offline" if offline else "unknown",
            "room_id": room_id if live and re.fullmatch(r"\d{5,24}", room_id) else None,
            "status_only": True,
        }
        if record.get(NO_LIVE_RECORD):
            result["status_reason"] = NO_LIVE_RECORD
        return result

    async def resolve(self, account):
        if account.get("platform") == "douyin":
            record = await self.douyin_status_record(account)
            if record.get("live_status") != 1:
                return {
                    "platform": "douyin",
                    "account_uid": str(account["uid"]),
                    "status": "offline" if record.get("live_status") == 0 else "unknown",
                    "status_reason": NO_LIVE_RECORD
                    if record.get(NO_LIVE_RECORD)
                    else "provider_live_status",
                    "room_id": None,
                    "media_url": None,
                    "nickname": account.get("nickname"),
                    "public_url": account.get("url"),
                    "identity_verified": True,
                    "resolved_at": stamp(),
                }
            room_id = str(record.get("room_id") or "")
            if not re.fullmatch(r"\d{5,24}", room_id):
                raise ProviderError("live_status_room_missing")
            raw = await self.call("dy_room_id", {"room_id": room_id})
            result = normalize_douyin(raw, account, current_live_verified=True)
            if result.get("room_id") != room_id:
                raise ProviderError("live_room_identity_mismatch")
            result["identity_source"] = "uid_live_status_and_room_owner"
            return result
        if account.get("platform") == "kuaishou" and str(account.get("uid", "")).isdigit():
            started = time.monotonic()
            raw = await self.kuaishou_live_info(account, started)
            result = normalize_kuaishou(raw, account)
            remaining = KS_RESOLVE_SECONDS - (time.monotonic() - started)
            if (
                result.get("status") == "live"
                and not result.get("online", {}).get("value")
                and result.get("nickname")
                and self.settings.get("live_search_online_enabled", True)
                and remaining >= KS_SEARCH_LIVE_MIN_SECONDS
            ):
                try:
                    # Optional coarse count: only inside what is left of the whole budget,
                    # so a slow search never holds up the room. Skipped when
                    # too little is left: the periodic poll fills the count in later.
                    seconds = max(2, min(KS_SEARCH_LIVE_SECONDS, int(remaining) - 2))
                    search = await self.call(
                        "ks_search_live",
                        {"keyword": result["nickname"]},
                        seconds=seconds,
                        hard=True,
                    )
                    for row in dictionaries(search):
                        if str(row.get("liveStreamId") or "") == result[
                            "room_id"
                        ] and identity_matches(row.get("user"), account):
                            count = row.get("audienceCount")
                            if type(count) is int or isinstance(count, str):
                                result["online"] = {
                                    "value": count if type(count) is int else count_text(count),
                                    "text": str(count)[:80],
                                    "approximate": True,
                                    "source": "public_live_search.audienceCount",
                                }
                                break
                except (ProviderError, TimeoutError):
                    pass  # Optional coarse statistic never blocks media or changes identity.
            return result
        raise ProviderError("live_account_identity_missing")

    async def kuaishou_live_info(self, account, started):
        """The Kuaishou live-info call within KS_RESOLVE_SECONDS.

        One attempt usually answers in 3–6 s, but now and then a single one hangs for 20 s
        (19:08 start: 23.3 s, 20 s of it this call). Each attempt gets KS_LIVE_ATTEMPT_SECONDS;
        a slow or failed one is retried once within what is left of the budget, never past
        it. Only when no attempt answers in time does the lookup fail (nothing to open)."""
        query = {"user_id": str(account["uid"])}
        last = None
        # Only a live start retries: the 60 s poll and reconnect lookups try once,
        # so a slow data service never doubles their calls.
        for _ in range(2 if KS_START_LOOKUP.get() else 1):
            remaining = KS_RESOLVE_SECONDS - (time.monotonic() - started)
            if remaining < 4:
                break  # the 2 s minimum + 1.5 s grace would run past the budget
            seconds = max(2, min(KS_LIVE_ATTEMPT_SECONDS, int(remaining) - 2))
            try:
                return await self.call("ks_live", query, seconds=seconds, hard=True)
            except TimeoutError:
                last = ProviderError("public_timeout")
            except ProviderError as error:
                if str(error) in {
                    "public_disabled",
                    "live_operation_not_allowed",
                    "helper_unconfigured",
                    "public_credential_unavailable",
                    "public_rate_limited",
                    "live_response_size_limit",
                }:
                    raise
                last = error
        raise last or ProviderError("public_timeout")

    async def room_by_id(self, account, room_id, *, live_verified=False):
        """One room call for a room id already known (试看开场), same result shape as
        ``resolve``. The room's owner must be this account (uid and sec_uid). Without
        ``live_verified`` (a status call by uid that just said live) the room itself must say
        live: a room that ended or says nothing comes back offline/unknown, never live."""
        if account.get("platform") != "douyin" or not account.get("uid"):
            raise ProviderError("live_account_identity_missing")
        if not account.get("sec_uid"):
            raise ProviderError("live_account_identity_missing")
        room_id = str(room_id or "")
        if not re.fullmatch(r"\d{5,24}", room_id):
            raise ProviderError("live_status_room_missing")
        raw = await self.call("dy_room_id", {"room_id": room_id})
        result = normalize_douyin(raw, account, current_live_verified=live_verified)
        if result.get("room_id") not in (None, room_id):
            raise ProviderError("live_room_identity_mismatch")
        if result.get("room_id") is None:
            result["status"] = "unknown"
        result["identity_source"] = (
            "uid_live_status_and_room_owner" if live_verified else KNOWN_ROOM_SOURCE
        )
        return result

    def _reuse_seconds(self, key, default, ceiling):
        value = self.settings.get(key, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
            return float(default)
        return max(0.0, min(float(ceiling), float(value)))

    async def _bootstrap_value(self, operation, query, field, reuse, stop, *, max_uses=None):
        """(``field`` of one bootstrap call, reused?). The same inputs reuse it within
        ``reuse`` seconds and for at most ``max_uses`` connections (the first one included).
        Every real call still goes through ``call`` (usage log); a hit spends nothing."""
        key = (operation, *sorted(query.items()))

        def fresh():
            hit = self._bootstrap_cache.get(key)
            if (
                hit is not None
                and self.clock() - hit[1] < reuse
                and (max_uses is None or hit[2] < max_uses)
            ):
                self._bootstrap_cache[key] = (hit[0], hit[1], hit[2] + 1)
                return hit[0]
            self._bootstrap_cache.pop(key, None)
            return None

        async def fetch():
            value = fresh() if reuse > 0 else None
            if value is not None:
                return value, True
            data = await self.call(operation, query)
            value = data.get(field) if isinstance(data, dict) else None
            if not isinstance(value, str) or any(c in value for c in "\r\n"):
                raise ProviderError("live_bootstrap_invalid")
            if reuse > 0 and value and len(value) <= 16000:
                self._bootstrap_cache[key] = (value, self.clock(), 1)
                if operation == "dy_cookie":
                    self._shared_cookies[value] = True
                    while len(self._shared_cookies) > BOOTSTRAP_CACHE_MAX:
                        self._shared_cookies.popitem(last=False)
                while len(self._bootstrap_cache) > BOOTSTRAP_CACHE_MAX:
                    self._bootstrap_cache.popitem(last=False)
            return value, False

        async def shared():
            # Sessions starting together wait for one cookie call instead of each making one.
            async with self._bootstrap_locks.setdefault(operation, asyncio.Lock()):
                return await fetch()

        value = fresh() if reuse > 0 else None
        if value is not None:
            return value, True
        together = operation == "dy_cookie" and reuse > 0
        return await until_stopped(shared() if together else fetch(), stop)

    def shared_cookie(self, cookie):
        """The anonymous cookie may be (or have been) handed to several connections."""
        return isinstance(cookie, str) and cookie in self._shared_cookies

    async def private_ttwid(self, stop):
        """A fresh anonymous cookie for one session's logged-in header only: never cached
        and never handed to another connection (the shared one stays on anonymous ones)."""
        data = await until_stopped(self.call("dy_cookie", {"user_agent": UA}), stop)
        value = data.get("ttwid") if isinstance(data, dict) else None
        if not isinstance(value, str) or not value or any(c in value for c in "\r\n"):
            raise ProviderError("live_bootstrap_invalid")
        return value

    async def owner_header(self, auth, room, cookie, private, stop):
        """(header, reason, private) for an owner-authorized connection. The shared anonymous
        cookie never goes into a logged-in header: a stored login set brings its own ttwid
        (the connection helper stores every douyin.com cookie, ttwid included), and when one
        does not, a fresh session-private one is fetched (1 call). ``private`` is
        (ttwid, login generation): kept for this session's reconnects on the same login, and
        fetched again once the login changed (or after the
        caller dropped it on a refused handshake)."""
        own = None if self.shared_cookie(cookie) else cookie  # per-connection when not shared
        header, why = auth.header_for(room, own)
        if (
            header
            and own is None
            and not any(part.split("=", 1)[0] == "ttwid" for part in header.split("; "))
        ):
            generation = getattr(auth, "header_generation", getattr(auth, "login_generation", None))
            if private is None or private[1] != generation:
                private = (await self.private_ttwid(stop), generation)
            header, why = auth.header_for(room, private[0])
        return header, why, private

    def forget_bootstrap(self, room_id=None):
        """A connection failed before its first frame: the next attempt fetches a fresh
        cookie, and a fresh signature for this room (either may have been refused)."""
        for key in list(self._bootstrap_cache):
            if key[0] == "dy_cookie" or (
                key[0] == "dy_signature" and str(dict(key[1:]).get("room_id")) == str(room_id)
            ):
                self._bootstrap_cache.pop(key, None)

    async def bootstrap(self, room, visitor, stop):
        data = await until_stopped(
            self.call("dy_im", {"room_id": room["room_id"], "user_unique_id": visitor}), stop
        )
        if not isinstance(data, dict):
            raise ProviderError("live_bootstrap_invalid")
        extension = data.get("internal_ext")
        cursor = (data.get("extra") or {}).get("cursor")
        did = re.search(r"wss_push_did:(\d+)", extension) if isinstance(extension, str) else None
        if (
            did is None
            or not isinstance(cursor, str)
            or len(extension) > 8000
            or len(cursor) > 2000
        ):
            raise ProviderError("live_bootstrap_invalid")
        visitor = did.group(1)
        # The cursor above is fetched for every connection; the signature (same room, visitor
        # and user agent) and the anonymous cookie are reused (BOOTSTRAP_* above).
        signature, signature_reused = await self._bootstrap_value(
            "dy_signature",
            {"room_id": room["room_id"], "user_unique_id": visitor, "user_agent": UA},
            "x_bogus",
            self._reuse_seconds(
                "live_bootstrap_signature_reuse_seconds", BOOTSTRAP_SIGNATURE_REUSE_SECONDS, 3600
            ),
            stop,
        )
        cookie, cookie_reused = await self._bootstrap_value(
            "dy_cookie",
            {"user_agent": UA},
            "ttwid",
            self._reuse_seconds(
                "live_bootstrap_cookie_reuse_seconds", BOOTSTRAP_COOKIE_REUSE_SECONDS, 86400
            ),
            stop,
            max_uses=BOOTSTRAP_COOKIE_MAX_CONNECTIONS,
        )
        if len(signature) + len(cookie) > 16000:
            raise ProviderError("live_bootstrap_invalid")
        query = dict(
            app_name="douyin_web",
            version_code="180800",
            webcast_sdk_version="1.0.14-beta.0",
            update_version_code="1.0.14-beta.0",
            compress="gzip",
            device_platform="web",
            cookie_enabled="true",
            screen_width="1536",
            screen_height="864",
            browser_language="zh-CN",
            browser_platform="Win32",
            browser_name="Mozilla",
            browser_version=UA.removeprefix("Mozilla/"),
            browser_online="true",
            tz_name="Asia/Shanghai",
            cursor=cursor,
            internal_ext=extension,
            host="https://live.douyin.com",
            aid="6383",
            live_id="1",
            did_rule="3",
            endpoint="live_pc",
            support_wrds="1",
            user_unique_id=visitor,
            im_path="/webcast/im/fetch/",
            identity="audience",
            need_persist_msg_count="15",
            insert_task_id="",
            live_reason="",
            room_id=room["room_id"],
            heartbeatDuration="0",
            signature=signature,
        )
        url = "wss://webcast100-ws-web-lq.douyin.com/webcast/im/push/v2/?" + urlencode(query)
        if signature_reused or cookie_reused:
            # Which part was reused: a logged-in header never carries the shared cookie, so
            # there only a reused signature can be the stale part (events, free retry).
            self._reused_urls[url] = (signature_reused, cookie_reused)
            while len(self._reused_urls) > BOOTSTRAP_CACHE_MAX:
                self._reused_urls.popitem(last=False)
        return url, cookie, visitor

    async def prepare_events(self, room):
        """P2 rolling handover: the interaction-stream handshake (the paid bootstrap) made
        ahead of a planned move, while the old worker still captures. ``events`` uses it for
        its first connection when it is fresh and for the same room; otherwise it makes a
        normal handshake. Kept in memory only (never stored, never sent between processes)."""
        if room.get("platform") != "douyin":
            raise ProviderError("live_events_prepare_unsupported")
        if not self.settings.get("external_public_enabled", False):
            raise ProviderError("public_disabled")
        if room.get("status") != "live" or not room.get("identity_verified"):
            raise ProviderError("live_room_not_verified")
        url, cookie, visitor = await self.bootstrap(
            room, str(int(time.time() * 1_000_000)), asyncio.Event()
        )
        return {
            "room_id": str(room["room_id"]),
            "at": time.monotonic(),
            "bootstrap": (url, cookie, visitor),
        }

    @staticmethod
    def prepared_bootstrap(room):
        """The prepared handshake on ``room`` if still usable for it, else None."""
        prepared = room.get("_prepared_events")
        if (
            not isinstance(prepared, dict)
            or prepared.get("room_id") != str(room.get("room_id"))
            or not isinstance(prepared.get("at"), (int, float))
            or not 0 <= time.monotonic() - prepared["at"] <= PREPARED_EVENTS_SECONDS
        ):
            return None
        bootstrap = prepared.get("bootstrap")
        if not (isinstance(bootstrap, tuple) and len(bootstrap) == 3):
            return None
        return bootstrap

    async def events(self, room, stop):
        if room.get("platform") != "douyin":
            yield {
                "kind": "connection",
                "branch": "events",
                "status": "not_connected",
                "reason": "kuaishou_live_interaction_not_connected",
                "message": "快手实时互动待接入",
                "connection_epoch": 0,
                "received_at": stamp(),
            }
            return
        if not self.settings.get("external_public_enabled", False):
            raise ProviderError("public_disabled")
        if room.get("status") != "live" or not room.get("identity_verified"):
            raise ProviderError("live_room_not_verified")
        from websockets.asyncio.client import connect
        from websockets.exceptions import SecurityError

        class NoRedirectConnect(connect):
            def process_redirect(self, exc):
                return SecurityError("Live redirect rejected")

        visitor, seen = str(int(time.time() * 1_000_000)), OrderedDict()
        pk = PkTracker(room.get("account_uid"))
        # The session's last stored PK state (live.py): kept until a frame confirms it.
        pk.resume(room.get("pk_resume"), int(time.time() * 1000))
        logger = logging.Logger("workbench.quiet_live", level=logging.CRITICAL + 1)
        gap = None
        # Consecutive failures, not lifetime attempts: a connection that delivered a frame
        # earns a fresh budget. Production (PK): the socket dropped every ~25
        # seconds and the old lifetime cap of 4 ended interactions for the whole window.
        # Reconnects are rate-bounded per window instead (provider-call cost).
        failures, attempt, recent = 0, -1, []
        beats = 0  # heartbeat counter: a unique ping payload each time (B-1)
        # 主播授权收全礼物 (live_gift_auth): an OwnerGiftAuth handle bound to this session's
        # account. The Cookie itself is decrypted per handshake and never kept on ``room``.
        auth = room.get("_gift_auth")
        # light_gifts: light frames received by this room's streamer; peer_gifts: gifts the
        # PK / 连麦 opponent received (kept as ``peer_gift`` events, never counted as ours).
        counts = {"full_gifts": 0, "light_gifts": 0, "peer_gifts": 0}
        host_uid = str(room.get("account_uid") or "")
        full_receiver_filter = self.settings.get("live_gift_receiver_filter", True) is not False
        retrying = False  # this connection attempt is the automatic switch back to the login
        downgraded = False  # the last opened connection was anonymous after a downgrade
        # Session-level "is the login honoured" evidence (across reconnects): light frames on
        # authorized connections since the last full frame, and when that streak started.
        streak = {"light": 0, "since": None, "handshake_failures": 0}
        # This session's own anonymous cookie for logged-in headers (owner_header), and whether
        # the free retry after a failure on reused connection material was spent (B 2).
        private_ttwid, stale_retried = None, False
        # who is on the 连麦 list now (uid → nickname, from LinkMessage type 12
        # snapshots). Kept across reconnects until the next snapshot; a chat from one of them
        # (not our host) is marked ``on_mic`` so no reply card answers a guest on the mic.
        on_mic, on_mic_at = {}, None

        while failures < EVENTS_CONSECUTIVE_FAILURES:
            attempt += 1
            if self.store is not None:
                check_lease(self.store)
            if stop.is_set():
                return
            yield {
                "kind": "connection",
                "branch": "events",
                "status": "reconnecting",
                "message": "正在连接直播互动"
                if attempt == 0
                else "正在切换为登录连接"
                if retrying
                else "互动断线，正在有界重连",
                "attempt": attempt + 1,
                "connection_epoch": attempt + 1,
                "received_at": stamp(),
                "gap_started_at": gap,
                "gap_coverage": "not_proven_recovered" if gap else None,
            }
            mode, opened, frames_here, opened_at = "anonymous", False, 0, None
            url = None  # this attempt's bootstrap result (reused-material check below)
            try:
                prepared = self.prepared_bootstrap(room) if attempt == 0 else None
                if prepared is not None:
                    url, cookie, visitor = prepared  # made before the move (no paid call)
                else:
                    url, cookie, visitor = await self.bootstrap(room, visitor, stop)
                header, why = "ttwid=" + cookie, None
                # The login generation this handshake uses: when it changes, the loop below
                # reconnects.
                generation = getattr(auth, "login_generation", None)
                if auth is not None:
                    owner_header, why, private_ttwid = await self.owner_header(
                        auth, room, cookie, private_ttwid, stop
                    )
                    generation = getattr(auth, "header_generation", generation)
                    if owner_header:
                        header, mode = owner_header, "authorized"
                    owner_header = None
                proven = bool(getattr(auth, "proven", False)) and mode == "authorized"
                feed = {"mode": mode, "reason": why, "confirmed": proven, **counts}
                if auth is not None:
                    feed.update(_auth_counters(auth))
                socket = await until_stopped(
                    NoRedirectConnect(
                        url,
                        additional_headers={"User-Agent": UA, "Cookie": header},
                        origin="https://live.douyin.com",
                        proxy=None,
                        open_timeout=10,
                        close_timeout=1,
                        ping_interval=None,
                        compression=None,
                        max_size=2 * 1024 * 1024,
                        max_queue=16,
                        logger=logger,
                    ),
                    stop,
                )
                header = None  # the handshake is done; drop the only plaintext reference
                opened, opened_at = True, time.monotonic()
                if retrying or downgraded:
                    # First login connection after an automatic downgrade (or a login
                    # recovered from expiry): count the switch back.
                    retrying, downgraded = False, False
                    if mode == "authorized" and hasattr(auth, "note_restored"):
                        auth.note_restored()
                        live_log.warning(
                            "live events owner login restored downgrades=%s restores=%s",
                            *_auth_counters(auth).values(),
                        )
                        feed.update(_auth_counters(auth))
                downgraded = auth is not None and mode != "authorized" and why in RETRYABLE_REASONS
                try:
                    yield {
                        "kind": "connection",
                        "branch": "events",
                        "status": "connected",
                        "gift_feed": feed,
                        "message": "直播互动已连接；断线期间数据未证明补齐"
                        if gap
                        else "直播互动已连接（已登录）"
                        if mode == "authorized"
                        else "直播互动已连接",
                        "attempt": attempt + 1,
                        "connection_epoch": attempt + 1,
                        "received_at": stamp(),
                        "gap_started_at": gap,
                        "gap_coverage": "not_proven_recovered" if gap else None,
                    }
                    gap = None
                    last_received, last_ping = time.monotonic(), 0.0
                    last_auth_check = last_retry_check = time.monotonic()
                    while not stop.is_set():
                        if self.store is not None:
                            check_lease(self.store)
                        if (
                            mode != "authorized"
                            and why == "login_expired"
                            and getattr(auth, "login_state", "expired") != "expired"
                        ):
                            # The streamer reconnected the login: reconnect with it now.
                            raise GiftFeedDowngrade("login_restored")
                        if (
                            mode != "authorized"
                            and auth is not None
                            and not auth.revoked
                            and getattr(auth, "login_generation", None) != generation
                        ):
                            # The login changed while anonymous: reconnect so it is used.
                            raise GiftFeedDowngrade("login_restored")
                        if (
                            mode != "authorized"
                            and auth is not None
                            and why in RETRYABLE_REASONS
                            and time.monotonic() - last_retry_check >= AUTH_RETRY_CHECK_SECONDS
                        ):
                            last_retry_check = time.monotonic()
                            due = getattr(auth, "retry_due", None)
                            if due is not None and due() and auth.eligible() is True:
                                # The downgrade pause is over: switch back to the login now
                                # instead of waiting for this anonymous connection to drop.
                                retrying = True
                                raise GiftFeedDowngrade("login_retry")
                        if mode == "authorized":
                            if auth.revoked:
                                raise GiftFeedDowngrade("owner_disconnected")
                            if getattr(auth, "login_generation", None) != generation:
                                # The login changed: reconnect with the current one.
                                raise GiftFeedDowngrade("login_restored")
                            if getattr(auth, "expired", False):
                                # 登录有效性检查发现失效：改公开连接，页面明确提醒重新连接。
                                raise GiftFeedDowngrade("login_expired")
                            if time.monotonic() - last_auth_check >= AUTH_RECHECK_SECONDS:
                                last_auth_check = time.monotonic()
                                if auth.eligible() is False:
                                    auth.revoke()
                                    raise GiftFeedDowngrade("owner_disconnected")
                            needed = (
                                AUTH_LIGHT_WITHOUT_FULL_PROVEN
                                if getattr(auth, "proven", False)
                                else AUTH_LIGHT_WITHOUT_FULL
                            )
                            if (
                                streak["light"] >= needed
                                and streak["since"] is not None
                                and time.monotonic() - streak["since"]
                                >= AUTH_NOT_EFFECTIVE_AFTER_SECONDS
                            ):
                                streak.update(light=0, since=None)
                                auth.proven = False
                                _downgrade(auth, "owner_login_not_effective")
                                raise GiftFeedDowngrade("owner_login_not_effective")
                        if time.monotonic() - last_ping >= 5:
                            # B-1: a fixed ping payload made websockets raise
                            # ConcurrencyError whenever the previous pong was >5 s late, which
                            # tore the connection down and cost three provider calls per
                            # reconnect. The PushFrame "hb" heartbeat now carries a running
                            # seq_id, so every ping payload is unique and never collides.
                            beats += 1
                            await socket.ping(integer(1, beats) + blob(7, b"hb"))
                            last_ping = time.monotonic()
                        try:
                            raw = await until_stopped(
                                asyncio.wait_for(socket.recv(), timeout=2), stop
                            )
                        except TimeoutError:
                            if time.monotonic() - last_received > 90:
                                raise ProviderError("live_no_frames") from None
                            closing = pk.tick(int(time.time() * 1000))
                            if closing is not None:
                                yield {
                                    **closing,
                                    "received_at": stamp(),
                                    "connection_epoch": attempt + 1,
                                }
                            continue
                        last_received = time.monotonic()
                        frames_here += 1
                        if (
                            mode == "authorized"
                            and time.monotonic() - opened_at >= AUTH_MIN_HEALTHY_SECONDS
                        ):
                            streak["handshake_failures"] = 0
                        failures = 0  # This connection works; a later drop starts afresh.
                        try:
                            ack, rows = decode_push(raw)
                        except Exception as error:
                            # One frame the decoder cannot read (e.g. a new PK message
                            # shape) is skipped; it never tears down the connection.
                            if not isinstance(error, (WireError, ValueError, TypeError)):
                                live_log.warning(
                                    "live events frame skipped class=%s", type(error).__name__
                                )
                            yield {
                                "kind": "unknown",
                                "method": "local.unparsed_frame",
                                "text": "收到无法解析的帧",
                                "received_at": stamp(),
                                "payload_bytes": len(raw) if hasattr(raw, "__len__") else None,
                                "connection_epoch": attempt + 1,
                            }
                            continue
                        if ack:
                            await socket.send(ack)
                        for event in rows:
                            source_id = event.get("source_id") if isinstance(event, dict) else None
                            if not isinstance(source_id, str):
                                continue
                            if source_id in seen:
                                continue
                            seen[source_id] = True
                            if len(seen) > 20_000:
                                seen.popitem(last=False)
                            method = event.get("method")
                            own_gift = True
                            if event.get("kind") == "gift" and method in GIFT_METHODS:
                                # Only gifts received by this room's streamer count; the PK /
                                # 连麦 opponent's become ``peer_gift`` (live_gifts.classify).
                                scope = classify(
                                    event,
                                    host_uid,
                                    full_receiver_filter=full_receiver_filter,
                                )
                                if scope != "this_room":
                                    own_gift = False
                                    counts["peer_gifts"] += 1
                                    if method == "WebcastLightGiftMessage":
                                        method = None  # not ours: no counter, no streak
                                    # A full frame (even the opponent's) still proves the
                                    # login is honoured: it resets the streak / confirms
                                    # below, but is not counted as this room's gift.
                            if method == "WebcastLightGiftMessage":
                                counts["light_gifts"] += 1
                                if mode == "authorized":
                                    streak["light"] += 1
                                    if streak["since"] is None:
                                        streak["since"] = time.monotonic()
                            elif method == "WebcastGiftMessage":
                                counts["full_gifts"] += own_gift
                                if mode == "authorized":
                                    streak.update(light=0, since=None)
                                if mode == "authorized" and not getattr(auth, "proven", False):
                                    auth.proven = True
                                    yield {
                                        "kind": "connection",
                                        "branch": "events",
                                        "status": "connected",
                                        "message": "直播互动已连接（已登录，完整礼物）",
                                        "gift_feed": {
                                            "mode": "authorized",
                                            "reason": None,
                                            "confirmed": True,
                                            **counts,
                                            **_auth_counters(auth),
                                        },
                                        "attempt": attempt + 1,
                                        "connection_epoch": attempt + 1,
                                        "received_at": stamp(),
                                    }
                            fact = event.pop("pk", None)
                            if fact and isinstance(fact.get("mic_users"), dict):
                                on_mic, on_mic_at = fact.pop("mic_users"), time.monotonic()
                            elif (
                                fact
                                and fact.get("signal") == "WebcastLinkMessage"
                                and (
                                    fact.get("message_type") == 2
                                    or host_uid in (fact.get("leaving") or {})
                                )
                            ):
                                on_mic = {}  # the link closed / our host left it
                            elif fact and fact.get("leaving") and on_mic:
                                # guests leaving the link are viewers again (二审 #1)
                                on_mic = {
                                    uid: name
                                    for uid, name in on_mic.items()
                                    if uid not in fact["leaving"]
                                }
                            if on_mic and time.monotonic() - on_mic_at > ON_MIC_STALE_SECONDS:
                                on_mic = {}  # no fresh list for a long while: forget it
                            if (
                                host_uid  # our host unknown: she could be taken for a guest
                                and event.get("kind") == "chat"
                                and event.get("author_id")
                                and event["author_id"] in on_mic
                                and event["author_id"] != host_uid
                            ):
                                event["on_mic"] = True
                            if event.get("room_ended"):
                                # Close PK first: storing room_ended stops the session.
                                closing = pk.close(int(time.time() * 1000), "room_ended")
                                if closing is not None:
                                    yield {
                                        **closing,
                                        "received_at": stamp(),
                                        "connection_epoch": attempt + 1,
                                    }
                            yield {**event, "received_at": stamp(), "connection_epoch": attempt + 1}
                            state = pk.feed(fact, int(time.time() * 1000)) if fact else None
                            if state is not None:
                                yield {
                                    **state,
                                    "received_at": stamp(),
                                    "connection_epoch": attempt + 1,
                                }
                            if event.get("room_ended"):
                                return
                        # Busy rooms rarely time out above: check the carried-over state here too.
                        closing = pk.tick(int(time.time() * 1000))
                        if closing is not None:
                            yield {
                                **closing,
                                "received_at": stamp(),
                                "connection_epoch": attempt + 1,
                            }
                finally:
                    await socket.close()
            except (LiveStopped, asyncio.CancelledError):
                return
            except GiftFeedDowngrade as change:
                # Not a connection failure: reconnect at once (without the owner's login, or
                # with it again for login_restored / login_retry).
                gap = gap or stamp()
                if change.reason in ("login_retry", "login_restored"):
                    live_log.warning(
                        "live events owner login retry reason=%s downgrades=%s restores=%s",
                        change.reason,
                        *_auth_counters(auth).values(),
                    )
                    retrying = True
                else:
                    live_log.warning(
                        "live events owner login left reason=%s downgrades=%s restores=%s",
                        change.reason,
                        *_auth_counters(auth).values(),
                    )
                continue
            except Exception as error:
                if stop.is_set():
                    return
                if not frames_here and (opened or not isinstance(error, ProviderError)):
                    # Refused or closed before a single frame (a bootstrap call failing is a
                    # ProviderError before opening): never reuse that cookie/signature again.
                    self.forget_bootstrap(room.get("room_id"))
                    flags = self._reused_urls.pop(url, None) if url else None
                    # (signature reused, cookie reused). A logged-in header carries no shared
                    # cookie, so there only a reused signature earns the free retry.
                    stale = bool(flags) and (flags[0] if mode == "authorized" else any(flags))
                    if mode == "authorized":
                        private_ttwid = None  # the session's own cookie may be refused too
                    if stale and not stale_retried:
                        # Built on reused material that may have gone stale: retry at once with
                        # fresh material; neither a failure nor a refused login handshake.
                        stale_retried, gap = True, gap or stamp()
                        live_log.warning(
                            "live events reused material failed attempt=%s class=%s",
                            attempt + 1,
                            type(error).__name__,
                        )
                        continue
                elif frames_here:
                    stale_retried = False  # this connection worked: a later drop may retry
                # A failed switch-back attempt is an ordinary drop from here on (``downgraded``
                # still counts the restore once the login connects).
                retrying = False
                if mode == "authorized" and (
                    not opened
                    or not frames_here
                    or time.monotonic() - opened_at < AUTH_MIN_HEALTHY_SECONDS
                ):
                    # Handshake refused/risk-controlled, or closed before a single frame, twice
                    # in a row: fall back to anonymous for a while (RETRY_AFTER_SECONDS). An
                    # ordinary drop of a working connection reconnects with the login again.
                    streak["handshake_failures"] += 1
                    if streak["handshake_failures"] >= AUTH_HANDSHAKE_FAILURES:
                        streak["handshake_failures"] = 0
                        auth.proven = False
                        _downgrade(auth, "owner_login_connect_failed")
                        live_log.warning(
                            "live events owner login left reason=owner_login_connect_failed "
                            "downgrades=%s restores=%s",
                            *_auth_counters(auth).values(),
                        )
                failures += 1
                last = failures >= EVENTS_CONSECUTIVE_FAILURES
                gap = gap or stamp()
                live_log.warning(
                    "live events disconnected attempt=%s consecutive=%s class=%s",
                    attempt + 1,
                    failures,
                    type(error).__name__,
                )
                yield {
                    "kind": "connection",
                    "branch": "events",
                    "status": "failed" if last else "reconnecting",
                    "reason": events_reason(error),
                    "message": "互动连接失败，稍后自动再试" if last else "互动断线，正在自动重连",
                    "attempt": attempt + 1,
                    "connection_epoch": attempt + 1,
                    "gap_started_at": gap,
                    "gap_coverage": "not_proven_recovered",
                    "received_at": stamp(),
                }
                if last:
                    # No more signalling for now: do not leave a stale battle/linkmic state.
                    closing = pk.close(int(time.time() * 1000), "events_connection_failed")
                    if closing is not None:
                        yield {
                            **closing,
                            "received_at": stamp(),
                            "connection_epoch": attempt + 1,
                        }
                if not last:
                    now_ = time.monotonic()
                    recent = [at for at in recent if now_ - at < EVENTS_WINDOW_SECONDS]
                    delay = min(EVENTS_BACKOFF_SECONDS * 2 ** (failures - 1), 8)
                    if len(recent) >= EVENTS_WINDOW_RECONNECTS:
                        delay = max(delay, recent[0] + EVENTS_WINDOW_SECONDS - now_)
                        yield {
                            "kind": "connection",
                            "branch": "events",
                            "status": "reconnecting",
                            "reason": "live_events_rate_limited",
                            "message": f"互动断线较频繁，约{int(delay)}秒后再重连",
                            "attempt": attempt + 1,
                            "connection_epoch": attempt + 1,
                            "gap_started_at": gap,
                            "gap_coverage": "not_proven_recovered",
                            "received_at": stamp(),
                        }
                    recent.append(now_ + delay)
                    try:
                        await until_stopped(asyncio.sleep(delay), stop)
                    except LiveStopped:
                        return

    async def capture(self, room, stop, media_dir):
        from .live_capture import capture

        async for event in capture(self, room, stop, Path(media_dir)):
            yield event

    async def audio(self, room, stop):
        """Standalone callers still use the same capture implementation and cleanup."""
        folder = self.private_root / "live-audio" / str(int(time.time() * 1_000_000))
        async for event in self.capture(room, stop, folder):
            yield event

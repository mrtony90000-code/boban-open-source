"""Bounded Douyin protobuf decoding. Only understood public fields leave this module.

Field mappings are intentionally conservative: a gift frame is an observed gift
frame, not proof of its monetary value or final combo count.
"""

from __future__ import annotations

import hashlib
import re
import zlib
from collections import defaultdict

MAX_FRAME = 2 * 1024 * 1024
MAX_PAYLOAD = 4 * 1024 * 1024
MAX_FIELDS = 40_000
# PK / 连麦 signalling decoded by live_pk (imported lazily: live_pk imports this module).
PK_METHODS = frozenset(
    {
        "WebcastLinkMessage",
        "WebcastLinkMicBattleMethod",
        "WebcastLinkMicBattleFinishMethod",
        "WebcastBattleStatusMessage",
        "WebcastBattleEndPunishMessage",
        "LinkMicMethod",
        "WebcastLinkMicMethod",
        "WebcastLinkMicArmiesMethod",
        "WebcastAnchorLinkmicSilenceMessage",
        "WebcastLinkerContributeMessage",
        "WebcastProfitGameStatusMessage",
    }
)


class WireError(ValueError):
    pass


def varint(data, index):
    number = 0
    for shift in range(0, 70, 7):
        if index >= len(data):
            raise WireError("wire_truncated")
        byte = data[index]
        index += 1
        number |= (byte & 127) << shift
        if not byte & 128:
            if shift == 63 and byte > 1:
                raise WireError("wire_integer_overflow")
            return number, index
    raise WireError("wire_integer_overflow")


def fields(data):
    if not isinstance(data, bytes) or len(data) > MAX_PAYLOAD:
        raise WireError("wire_size_limit")
    result, index, count = defaultdict(list), 0, 0
    while index < len(data):
        tag, index = varint(data, index)
        number, wire = tag >> 3, tag & 7
        if not 1 <= number < 2**29:
            raise WireError("wire_field_invalid")
        if wire == 0:
            value, index = varint(data, index)
        elif wire in (1, 5):
            end = index + (8 if wire == 1 else 4)
            if end > len(data):
                raise WireError("wire_truncated")
            value, index = data[index:end], end
        elif wire == 2:
            size, index = varint(data, index)
            end = index + size
            if end > len(data):
                raise WireError("wire_truncated")
            value, index = data[index:end], end
        else:
            raise WireError("wire_type_unsupported")
        result[number].append(value)
        count += 1
        if count > MAX_FIELDS:
            raise WireError("wire_field_limit")
    return result


def first(value, key, default=None):
    return value.get(key, [default])[0]


def encode(number):
    if not isinstance(number, int) or number < 0:
        raise WireError("wire_integer_invalid")
    value = bytearray()
    while number > 127:
        value.append((number & 127) | 128)
        number >>= 7
    value.append(number)
    return bytes(value)


def blob(key, value):
    return encode((key << 3) | 2) + encode(len(value)) + value


def integer(key, value):
    return encode(key << 3) + encode(value)


def text(value, limit=2000):
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str):
        return None
    return "".join(c for c in value if ord(c) >= 32 and ord(c) != 127)[:limit].strip()


def scalar(value):
    if isinstance(value, bytes):
        return text(value)
    if type(value) is int:
        return str(value) if value > 2**53 - 1 else value
    return None


def user(value, user_field):
    raw = first(value, user_field)
    result = {"nickname": None, "nickname_status": "missing_user"}
    if raw is None:
        return result
    if not isinstance(raw, bytes):
        return {**result, "nickname_status": "invalid_user"}
    try:
        parsed = fields(raw)
    except WireError:
        return {**result, "nickname_status": "invalid_user"}
    raw_name = first(parsed, 3)
    if raw_name is None or raw_name == b"":
        return {**result, "nickname_status": "missing_nickname"}
    if not isinstance(raw_name, bytes):
        return {**result, "nickname_status": "invalid_nickname"}
    try:
        decoded_name = raw_name.decode("utf-8")
    except UnicodeDecodeError:
        return {**result, "nickname_status": "invalid_nickname"}
    if any(ord(char) < 32 or ord(char) == 127 for char in decoded_name):
        return {**result, "nickname_status": "invalid_nickname"}
    nickname = text(decoded_name, 80)
    if not nickname:
        return {**result, "nickname_status": "missing_nickname"}
    result.update(nickname=nickname, nickname_status="provided")
    # IDs stay strings; JavaScript cannot exactly represent most platform IDs.
    uid = first(parsed, 1)
    if type(uid) is int and uid:
        result["author_id"] = str(uid)
    result.update(badges(parsed))
    result.update(profile(parsed))
    if room_admin(parsed):
        result["room_admin"] = True
    return result


# Seen on a live window: a room admin's chat User carries the badge image
# ".../webcast/webcast_admin_badge.png" with the text "房管勋章" under fields 21, 61 and 78
# (badge lists). A 场控 account without platform admin rights carries neither.
ADMIN_BADGE_FIELDS = (21, 61, 78)
ADMIN_MARKERS = (b"webcast_admin_badge", "房管勋章".encode())


def room_admin(parsed):
    # Nested protobuf messages are embedded verbatim, so a substring test on each badge
    # field covers the image URL and the "房管勋章" text at any depth.
    for key in ADMIN_BADGE_FIELDS:
        for item in parsed.get(key, []):
            if isinstance(item, bytes) and any(m in item for m in ADMIN_MARKERS):
                return True
    return False


def _sub(parsed, key):
    raw = first(parsed, key)
    if not isinstance(raw, bytes):
        return None
    try:
        return fields(raw)
    except WireError:
        return None


# Field numbers used for viewer badges (they may change at any time):
#   User 23 payGrade{6 level}: the wealth level; equals the "new_user_grade_level_v1_<N>.png"
#     badge image in field 21 on every frame. (Up to this round the level was read from
#     21[0].6 — the badge image's imageType, always 1 or 7 — so every stored pay_grade before
#     this marker is meaningless; ``pay_grade_of`` ignores them.)
#   User 24 fansClub{1 data{1 name, 2 level, 3 status, 6 anchorId}}: anchorId was this room's
#     streamer or absent on every frame, never another streamer.
#   User 9 avatarThumb{1 urls}, 4 gender (1 male, 2 female), 38 displayId (抖音号), 46 secUid,
#     22 followInfo{2 followerCount}: present in plain-name rooms. In a masked room the platform
#     sends 111111 for uid / displayId / secUid, no gender, a masked nickname; level, fan club
#     and avatar still arrive.
BADGE_VALIDATION = "live_verified_v1"
OLD_BADGE_VALIDATION = "community_proto_unverified"
GRADE_BADGE = re.compile(rb"new_user_grade_level_v\d+_(\d{1,3})\.png")
MASKED_IDS = frozenset({"111111", "0"})
GENDERS = {1: "male", 2: "female"}
AVATAR_HOSTS = ("douyinpic.com", "douyincdn.com")


def pay_grade_of(event):
    """The viewer's wealth level (财富等级) when it was read from the verified field, else None."""
    grade = (event or {}).get("pay_grade")
    if type(grade) is not int or not 0 < grade <= 200:
        return None
    if event.get("badge_validation") == OLD_BADGE_VALIDATION:
        return None  # stored before a badge image type, not a level
    return grade


def badges(parsed):
    """Fan-club level / name (User.fansClub.data) and wealth level (User.payGrade.level)."""
    out = {}
    club = _sub(parsed, 24)
    data = _sub(club, 1) if club else None
    if data:
        level = first(data, 2)
        name = text(first(data, 1), 40) if isinstance(first(data, 1), bytes) else None
        if type(level) is int and 0 < level <= 100:
            out["fanclub_level"] = level
            if name:
                out["fanclub_name"] = name
    grade = _sub(parsed, 23)
    level = first(grade, 6) if grade else None
    if not (type(level) is int and 0 < level <= 200):
        level = None
        for item in parsed.get(21, []):
            found = GRADE_BADGE.search(item) if isinstance(item, bytes) else None
            if found:
                level = int(found.group(1))
                break
    if type(level) is int and 0 < level <= 200:
        out["pay_grade"] = level
    if out:
        out["badge_validation"] = BADGE_VALIDATION
    return out


def avatar(parsed):
    """A browser image URL from User.avatarThumb (HEIC skipped, signed URL kept verbatim)."""
    from urllib.parse import urlsplit

    image = _sub(parsed, 9)
    fallback = None
    for raw in (image or {}).get(1, [])[:4]:
        url = text(raw, 600) if isinstance(raw, bytes) else None
        if not url or len(url) >= 600:
            continue
        try:
            parts = urlsplit(url)
            host = parts.hostname or ""
        except ValueError:
            continue
        if (
            parts.scheme != "https"
            or parts.username
            or parts.password
            or not any(host == h or host.endswith("." + h) for h in AVATAR_HOSTS)
        ):
            continue
        path = parts.path.lower()
        if path.endswith((".heic", ".heif")):
            continue
        if path.endswith((".jpeg", ".jpg", ".png", ".webp", ".gif")):
            return url
        fallback = fallback or url
    return fallback


def profile(parsed):
    """Viewer facts beyond the name: avatar, 抖音号, homepage id, gender, follower count."""
    out = {}
    image = avatar(parsed)
    if image:
        out["avatar_url"] = image
    display = text(first(parsed, 38), 40) if isinstance(first(parsed, 38), bytes) else None
    if display and display not in MASKED_IDS and "*" not in display:
        out["display_id"] = display
    sec = text(first(parsed, 46), 120) if isinstance(first(parsed, 46), bytes) else None
    if sec and re.fullmatch(r"MS4wLjAB[A-Za-z0-9_-]{20,110}", sec):
        out["sec_uid"] = sec
    gender = GENDERS.get(first(parsed, 4))
    if gender:
        out["gender"] = gender
    follow = _sub(parsed, 22)
    followers = first(follow, 2) if follow else None
    if type(followers) is int and 0 <= followers < 10**10:
        out["follower_count"] = followers
    return out


# The most frequent frames (进场, 点赞) keep name, levels and avatar only: the profile card
# (抖音号, homepage, follower count, gender) comes from a viewer's chat / gift / follow.
PROFILE_ONLY = ("display_id", "sec_uid", "gender", "follower_count")


def lean(person):
    return {k: v for k, v in person.items() if k not in PROFILE_ONLY}


# Never model input: identifiers and image URLs. Levels, fan club and gender stay.
MODEL_DROP = ("avatar_url", "display_id", "sec_uid", "follower_count", "top_viewers")


def for_model(event):
    """A stored event without the page-only viewer fields, for prompts that dump events."""
    if not any(key in event for key in MODEL_DROP):
        return event
    return {k: v for k, v in event.items() if k not in MODEL_DROP}


def top_viewers(value):
    """RoomUserSeq 2 ranks{2 user, 3 rank}: this session's contribution board (top 3).

    No score is sent to a viewer connection; a hidden 神秘人 arrives as uid 111111.
    """
    out = []
    for raw in value.get(2, [])[:10]:  # skip broken entries, keep up to 3 valid ones
        if len(out) >= 3:
            break
        try:
            item = fields(raw) if isinstance(raw, bytes) else None
        except WireError:
            item = None
        if not item:
            continue
        rank = first(item, 3)
        if type(rank) is not int or not 1 <= rank <= 3:
            continue
        person = user(item, 2)
        if not person.get("nickname"):
            continue
        row = {"rank": rank, "nickname": person["nickname"]}
        aid = person.get("author_id")
        if aid and aid not in MASKED_IDS:
            row["author_id"] = aid
        else:
            row["hidden"] = True
        for key in ("pay_grade", "fanclub_level", "avatar_url"):
            if key in person and not (key == "avatar_url" and row.get("hidden")):
                row[key] = person[key]
        out.append(row)
    return sorted(out, key=lambda row: row["rank"])


# LightGiftMessage count fields: both were 1 on every single-gift frame observed so far;
# the larger one is used as the frame's count until a combo frame proves otherwise.
LIGHT_COUNT_FIELDS = (2, 3)

MAP = {
    "WebcastRoomStatsMessage": {
        2: "display_short",
        3: "display_middle",
        4: "display_long",
        5: "display_value",
        9: "total",
        10: "display_type",
    },
    "WebcastRoomUserSeqMessage": {
        3: "total",
        4: "popularity_text",
        6: "popularity",
        7: "total_user",
        8: "total_user_text",
        9: "total_text",
        10: "online_for_anchor",
        11: "total_pv_for_anchor",
    },
    "WebcastLikeMessage": {2: "count", 3: "total"},
    "WebcastSocialMessage": {3: "share_type", 4: "action", 5: "share_target", 6: "follow_count"},
    "WebcastGiftMessage": {
        2: "gift_id",
        4: "group_count",
        5: "repeat_count",
        6: "combo_count",
        9: "repeat_end",
        11: "group_id",
    },
    "WebcastMemberMessage": {3: "member_count", 9: "enter_type", 10: "action"},
    "WebcastControlMessage": {2: "status"},
}


GIFT_METHODS = ("WebcastGiftMessage", "WebcastLightGiftMessage")
# Numeric top-level fields of a gift frame kept verbatim (numbers only, no names/urls) so a
# later review can check each recorded gift against what the platform actually sent.
GIFT_WIRE_KEEP = 16


def _int(value):
    return value if type(value) is int and 0 <= value <= 2**53 - 1 else None


def _wire_numbers(value):
    out = {}
    for key in sorted(value)[:GIFT_WIRE_KEEP]:
        number = first(value, key)
        if type(number) is int:
            out[str(key)] = str(number) if number > 2**53 - 1 else number
    return out


def gift(method, value, *, platform="douyin"):
    """One gift frame → display fields. Name: frame, then bundled catalog, then "礼物#ID".

    ``WebcastGiftMessage`` (community proto): 2 giftId, 4 groupCount, 5 repeatCount,
    6 comboCount, 7 user, 9 repeatEnd, 15 gift{12 diamondCount, 16 name}.
    The receiving anchor: ``WebcastGiftMessage`` 8 toUser{1 id} (community proto), when
    present. ``receiver_uid`` is recorded as sent; whether the gift belongs to this session's
    room is decided by ``live_gifts.classify`` (the anchor uid is not known here).
    ``WebcastLightGiftMessage`` (layout read from live frames): 5 **receiving anchor** uid
    (not the sender: on all 190 stored frames up to it was never the session's
    streamer nor any viewer, and 10 of its 15 values were the PK opponent),
    7 gift{1 id, 3 diamondCount}, 13 {5 id, 12 diamondCount}, 2/3 counts (see
    ``LIGHT_COUNT_FIELDS``). No sender uid or nickname is carried. Unknown ids are still
    shown, never dropped.
    """
    from . import gift_catalog

    out = {
        "kind": "gift",
        "gift_validation": "observed_frame_only",
        "gift_wire": _wire_numbers(value),
    }
    frame_name = frame_diamonds = gift_id = None
    count = None
    if method == "WebcastGiftMessage":
        out.update(user(value, 7))
        if "author_id" not in out:
            # The sender uid still tells combo frames apart when the nickname is missing.
            sender = _sub(value, 7)
            uid = first(sender, 1) if sender else None
            if type(uid) is int and uid > 0:
                out["author_id"] = str(uid)
        gift_id = _int(first(value, 2))
        info = _sub(value, 15)
        if info:
            frame_diamonds = _int(first(info, 12))
            raw_name = first(info, 16)
            frame_name = text(raw_name, 40) if isinstance(raw_name, bytes) else None
            gift_id = gift_id or _int(first(info, 5))
        receiver = _sub(value, 8)
        to_uid = first(receiver, 1) if receiver else None
        if type(to_uid) is int and to_uid > 0:
            out["receiver_uid"] = str(to_uid)
        repeat = _int(first(value, 5)) or 1
        group = _int(first(value, 4)) or 1
        count = repeat * group
    else:
        info, extra = _sub(value, 7), _sub(value, 13)
        if info:
            gift_id = _int(first(info, 1))
            frame_diamonds = _int(first(info, 3))
            raw_name = first(info, 4)
            frame_name = text(raw_name, 40) if isinstance(raw_name, bytes) else None
        if extra:
            gift_id = gift_id or _int(first(extra, 5))
            if frame_diamonds is None:
                frame_diamonds = _int(first(extra, 12))
        receiver = first(value, 5)
        out.update(nickname=None, nickname_status="not_provided_by_platform")
        if type(receiver) is int and receiver > 0:
            out["receiver_uid"] = str(receiver)
        counts = [_int(first(value, key)) for key in LIGHT_COUNT_FIELDS]
        counts = [number for number in counts if number]
        count = max(counts) if counts else 1
    row = gift_catalog.lookup(platform, gift_id) if gift_id is not None else None
    name = frame_name or (row or {}).get("name")
    out["gift_name"] = name or gift_catalog.placeholder(gift_id)
    out["gift_name_source"] = "frame" if frame_name else "catalog" if name else "unknown"
    diamonds = frame_diamonds if frame_diamonds is not None else (row or {}).get("diamonds")
    if diamonds is not None and diamonds <= 10_000_000:
        out["gift_diamonds"] = diamonds
        out["gift_diamonds_source"] = "frame" if frame_diamonds is not None else "catalog"
    if gift_id is not None:
        out["gift_id"] = gift_id
    if row and row.get("combo") is not None:
        out["gift_combo"] = row["combo"]
    out["gift_count"] = max(1, min(count or 1, 100_000))
    total = diamonds * out["gift_count"] if diamonds is not None else None
    out["gift_tier"] = gift_catalog.tier(total)
    out["text"] = f"送出{out['gift_name']}" + (
        f" ×{out['gift_count']}" if out["gift_count"] > 1 else ""
    )
    return out


def decode_event(method, payload, message_id=0):
    if not isinstance(method, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,120}", method):
        raise WireError("wire_method_invalid")
    value = fields(payload)
    common_raw = first(value, 1, b"")
    common = fields(common_raw) if isinstance(common_raw, bytes) else {}
    mid = first(common, 2) or message_id
    stable_id = str(mid) if type(mid) is int and mid else hashlib.sha256(payload).hexdigest()
    event = {
        "kind": "unknown",
        "source": "douyin_wss",
        "method": method,
        "source_id": method + ":" + stable_id,
        "source_time_raw": str(first(common, 4, 0)),
        "text": "",
        "nickname": None,
        "nickname_status": "not_applicable",
        "fields": {
            name: scalar(first(value, key))
            for key, name in MAP.get(method, {}).items()
            if key in value
        },
    }
    if method in ("WebcastChatMessage", "WebcastScreenChatMessage", "WebcastEmojiChatMessage"):
        content_field = {
            "WebcastChatMessage": 3,
            "WebcastScreenChatMessage": 4,
            "WebcastEmojiChatMessage": 5,
        }[method]
        event.update(
            kind="chat",
            text=text(first(value, content_field)) or "[表情或内容未提供]",
            **user(value, 2),
        )
        if method == "WebcastChatMessage":
            event["source_time_raw"] = str(first(value, 15, first(common, 4, 0)))
    elif method == "WebcastMemberMessage":
        event.update(kind="enter", **lean(user(value, 2)))
        event["text"] = (
            (event["nickname"] + "进入直播间")
            if event["nickname"]
            else "观众进入直播间（昵称未提供）"
        )
    elif method == "WebcastLikeMessage":
        event.update(kind="like", text="收到点赞", **lean(user(value, 5)))
        event["metrics"] = {
            "likes_increment": event["fields"].get("count"),
            "likes_total": event["fields"].get("total"),
        }
    elif method == "WebcastSocialMessage":
        event.update(kind="social", **user(value, 2))
        event["text"] = {1: "关注", 3: "分享"}.get(event["fields"].get("action"), "社交互动")
    elif method in GIFT_METHODS:
        event.update(gift(method, value, platform="douyin"))
    elif method == "WebcastFansclubMessage":
        # type 2 = joined the fan club, 1 = level up (community proto).
        kind = first(value, 2)
        event.update(kind="fanclub", **user(value, 4))
        event["fanclub_action"] = {2: "join", 1: "upgrade"}.get(kind, "other")
        event["text"] = {"join": "加入了粉丝团", "upgrade": "粉丝团升级"}.get(
            event["fanclub_action"], "粉丝团动态"
        )
    elif method in ("WebcastRoomStatsMessage", "WebcastRoomUserSeqMessage"):
        event["kind"] = "stats"
        raw = event["fields"]
        label = raw.get("display_long") or raw.get("total_text") or raw.get("popularity_text")
        event["text"] = label if isinstance(label, str) else "收到房间统计"
        # Online is always a plain number: RoomStats.displayValue or RoomUserSeq.total
        # (current viewers). Display labels such as "22在线观众" stay in ``text`` only.
        if method == "WebcastRoomStatsMessage" and isinstance(label, str):
            value = raw.get("display_value")
            if value is None and (match := re.fullmatch(r"(\d{1,9})在线观众", label.strip())):
                value = int(match.group(1))  # proto3 omits a zero displayValue
            if "在线" in label and "累计" not in label and type(value) is int and value >= 0:
                event["metrics"] = {
                    "online": {
                        "value": value,
                        "text": str(value),
                        "approximate": True,
                        "source": "RoomStats.displayValue",
                    }
                }
        elif method == "WebcastRoomUserSeqMessage":
            ranked = top_viewers(value)
            if ranked:
                event["top_viewers"] = ranked
            value, source = raw.get("total"), "RoomUserSeq.total"
            if type(value) is not int:
                anchor = raw.get("online_for_anchor")
                value = int(anchor) if isinstance(anchor, str) and anchor.isdecimal() else None
                source = "RoomUserSeq.onlineUserForAnchor"
            if type(value) is int and 0 <= value <= 2**53 - 1:
                event["metrics"] = {
                    "online": {
                        "value": value,
                        "text": str(value),
                        "approximate": True,
                        "source": source,
                    }
                }
    elif method == "WebcastControlMessage":
        event.update(kind="control", text="直播间状态更新")
        event["room_ended"] = event["fields"].get("status") == 3
    elif method in PK_METHODS:
        from .live_pk import decode_pk

        event.update(kind="pk_signal", text="PK/连麦信令")
        fact = decode_pk(method, value)
        if fact:
            event["pk"] = fact
    elif method in (
        "WebcastRoomMessage",
        "WebcastRoomNotifyMessage",
        "WebcastRoomDataSyncMessage",
        "WebcastRoomStreamAdaptationMessage",
        "WebcastCommonTextMessage",
    ):
        event.update(kind="system", text="平台系统事件")
    else:
        event["text"] = "收到尚未支持解析的事件"
        event["payload_bytes"] = len(payload)
    for name in (
        "gift_id",
        "group_count",
        "repeat_count",
        "combo_count",
        "repeat_end",
        "group_id",
        "action",
    ):
        if name in event.get("fields", {}) and not (name == "gift_id" and "gift_id" in event):
            event[name] = event["fields"][name]
    return event


def decode_push(raw):
    """Return an optional protocol ACK and normalized events; never retain raw blobs."""
    if not isinstance(raw, bytes) or len(raw) > MAX_FRAME:
        raise WireError("wire_frame_limit")
    push = fields(raw)
    payload = first(push, 8, b"")
    if not isinstance(payload, bytes):
        raise WireError("wire_payload_invalid")
    if not payload:
        return None, []
    if payload.startswith(b"\x1f\x8b"):
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            payload = decoder.decompress(payload, MAX_PAYLOAD + 1)
        except zlib.error:
            raise WireError("wire_compression_invalid") from None
        if len(payload) > MAX_PAYLOAD or decoder.unconsumed_tail or not decoder.eof:
            raise WireError("wire_payload_limit")
    response = fields(payload)
    ack = None
    if first(response, 9, 0):
        extension = first(response, 5, b"")
        if not isinstance(extension, bytes):
            raise WireError("wire_ack_invalid")
        ack = integer(2, first(push, 2, 0)) + blob(7, b"ack") + blob(8, extension)
    events = []
    for raw_message in response.get(1, []):
        message = fields(raw_message)
        method = text(first(message, 1), 120)
        body = first(message, 2, b"")
        events.append(decode_event(method, body, first(message, 3, 0)))
    return ack, events

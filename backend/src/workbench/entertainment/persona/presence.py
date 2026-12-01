"""Non-works signals for streamers who only go live and post nothing.

Many customers have an empty homepage. What the public interfaces still give us, cookie-free:

- app profile (already read in the snapshot): signature, IP 属地, followers / following /
  likes received, public works count, whether the account is live right now, the room's
  current online count and whether it is in a 连麦/PK;
- web profile v4: the live room's display city and the 开播预告 text;
- room by id (only while live): room title, current online and this session's cumulative viewers;
- 播伴's own companion records: past room titles, how long and how often the streamer went live.

Every value keeps its source label. Nothing here is a model guess. What none of these can tell
(speaking style, talents, usual topics, audience make-up) is listed as 还不知道 and is filled by
the live portrait after the first companion session (persona.live_portrait).
"""

from __future__ import annotations

import json
from datetime import datetime

from ..brand import brand
from ..portrait.sources import SourceGap, _call, _inner

FEW_WORKS = 3
NO_WORKS_UNKNOWN = (
    "主页还没有公开作品：说话风格、才艺、常聊话题、观众构成还不知道。"
    "首次陪跑结束后会用直播内容自动补全。"
)
NO_WORKS_UNKNOWN_WITH_PANEL = (
    "主页还没有公开作品：说话风格、才艺、常聊话题、直播间里具体是哪些观众还不知道"
    "（平台只给了粉丝整体分布）。首次陪跑结束后会用直播内容自动补全。"
)


FEW_WORKS_MAX = 2


def few_works_note(count):
    return (
        f"主页只有{count}条作品，下面的人设主要来自这{count}条作品，可能和你直播时的样子不一样；"
        "首次陪跑结束后会用直播内容自动补全。"
    )


def no_works_unknown(panel):
    return NO_WORKS_UNKNOWN_WITH_PANEL if (panel or {}).get("distributions") else NO_WORKS_UNKNOWN


SOURCE_LABELS = {
    "public_profile": "主页资料",
    "live_user": "开播资料",
    "room": "开播信息",
    "companion": brand("播伴AI陪跑记录"),
}


def _int(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def profile_extras(user):
    """Extra app-profile fields kept with the snapshot (same response, no extra call)."""
    result = {}
    for field in ("following_count", "total_favorited"):
        value = _int(user.get(field))
        if value is not None:
            result[field] = value
    room_id = str(user.get("room_id_str") or user.get("room_id") or "")
    if user.get("live_status") == 1 and room_id not in ("", "0"):
        result["live_now"] = True
        result["room_id"] = room_id
        try:
            room = json.loads(user.get("room_data") or "{}")
        except (TypeError, ValueError):
            room = {}
        if isinstance(room, dict) and str(room.get("owner_user_id", "")) == str(user.get("uid")):
            online = _int(room.get("user_count"))
            if online is not None:
                result["room_online"] = online
            link_mic = room.get("link_mic")
            anchors = _int(
                link_mic.get("linkmic_anchor_count") if isinstance(link_mic, dict) else None
            )
            if anchors and anchors >= 2:
                result["room_linkmic_anchors"] = anchors
    return result


def parse_live_user(raw, uid):
    data = _inner(raw)
    if not isinstance(data, dict):
        raise SourceGap("empty")
    user, live = data.get("user") or {}, data.get("live_user") or {}
    ids = [str(v) for v in (user.get("uid"), live.get("id_str") or live.get("id")) if v]
    if not uid or not ids or any(i != str(uid) for i in ids):
        raise SourceGap("identity_mismatch")
    result = {}
    city = str(live.get("location_city") or "").strip()
    if city:
        result["live_city"] = city[:20]
    schedule = str((user.get("anchor_info") or {}).get("scheduled_time_text") or "").strip()
    if schedule:
        result["schedule"] = schedule[:40]
    if not result:
        raise SourceGap("empty")
    return result


def parse_room(raw, room_id, uid):
    data = _inner(raw)
    if isinstance(data, dict) and isinstance(data.get("data"), dict):
        data = data["data"]
    if not isinstance(data, dict) or str(data.get("id_str") or data.get("id")) != str(room_id):
        raise SourceGap("room_mismatch")
    if str((data.get("owner") or {}).get("id_str") or data.get("owner_user_id")) != str(uid):
        raise SourceGap("identity_mismatch")
    stats = data.get("stats") or {}
    result = {"room_id": str(room_id)}
    title = str(data.get("title") or "").strip()
    if title:
        result["title"] = title[:60]
    online = _int(data.get("user_count"))
    if online is not None:
        result["online"] = online
    total = _int(stats.get("total_user_str") or stats.get("total_user"))
    if total:
        result["total_viewers"] = total
    if len(result) == 1:
        raise SourceGap("empty")
    return result


def few_works(account, snapshot):
    public = ((snapshot or {}).get("sources") or {}).get("public_profile") or {}
    declared = (
        (public.get("data") or {}).get("aweme_count") if public.get("status") == "ok" else None
    )
    declared = declared if declared is not None else account.get("declared_works")
    try:
        return declared is None or int(declared) <= FEW_WORKS
    except (TypeError, ValueError):
        return True


async def collect(providers, owner, account, snapshot):
    """At most two cheap calls: web profile v4, and the room only while it is live."""
    uid, sec = str(account.get("uid") or ""), account.get("sec_uid")
    sources = {
        "live_user": await _call(
            providers,
            owner,
            "dy_pt_profile_backup",
            {"sec_user_id": sec},
            parse_live_user,
            uid,
        )
    }
    public = ((snapshot or {}).get("sources") or {}).get("public_profile") or {}
    room_id = (public.get("data") or {}).get("room_id") if public.get("status") == "ok" else None
    if room_id:
        sources["room"] = await _call(
            providers, owner, "dy_pt_room", {"room_id": room_id}, parse_room, room_id, uid
        )
    return {"version": 1, "fetched_at": datetime.now().astimezone().isoformat(), "sources": sources}


def companion_history(store, owner, key, limit=10):
    """播伴's own records of this account's past companion sessions (no external call)."""
    try:
        with store.connection() as db:
            rows = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND account_id=? "
                "ORDER BY rowid DESC LIMIT ?",
                (owner, key, limit),
            ).fetchall()
    except Exception:
        return []
    result = []
    for (payload,) in rows:
        value = json.loads(payload)
        try:
            start = datetime.fromisoformat(value["started_at"])
            end = datetime.fromisoformat(value.get("stopped_at") or value["started_at"])
            minutes = max(0, round((end - start).total_seconds() / 60))
        except (KeyError, TypeError, ValueError):
            continue
        if minutes < 5:
            continue
        if not value.get("id"):
            continue
        result.append(
            {
                "session_id": value["id"],
                "date": start.astimezone().strftime("%m-%d"),
                "hour": start.astimezone().hour,
                "minutes": minutes,
                "title": str((value.get("room") or {}).get("title") or "")[:60] or None,
            }
        )
    return list(reversed(result))


def entries(account, snapshot, presence, history):
    """Program-owned basic_info lines, each naming its source. Values are facts, not guesses."""
    rows = []
    public = ((snapshot or {}).get("sources") or {}).get("public_profile") or {}
    profile = public.get("data") or {} if public.get("status") == "ok" else {}

    def add(key, value, source):
        rows.append(
            {
                "id": "presence-" + key,
                "module": 1,
                "slot": "basic_info",
                "value": f"{value}（{SOURCE_LABELS[source]}）"[:600],
                "evidence_ids": ["presence:" + key],
                "origin": "data",
                "strength": "solid",
                "status": "draft",
                "form": "observed",
                "source": source,
            }
        )

    counts = []
    for field, label in (
        ("follower_count", "粉丝"),
        ("total_favorited", "获赞"),
        ("following_count", "关注"),
        ("aweme_count", "公开作品"),
    ):
        value = profile.get(field)
        if value is not None:
            counts.append(f"{label}{value}")
    if counts:
        add("counts", " · ".join(counts), "public_profile")
    sources = (presence or {}).get("sources") or {}
    live_user = sources.get("live_user") or {}
    if live_user.get("status") == "ok":
        data = live_user["data"]
        if data.get("live_city"):
            add(
                "live_city",
                "直播间显示城市：" + data["live_city"] + "（与IP属地可能不同）",
                "live_user",
            )
        if data.get("schedule"):
            add("schedule", "开播预告：" + data["schedule"], "live_user")
    room = sources.get("room") or {}
    if room.get("status") == "ok":
        data = room["data"]
        parts = []
        if data.get("title"):
            parts.append("直播间标题「" + data["title"] + "」")
        if data.get("online") is not None:
            parts.append(f"当时在线{data['online']}人")
        if data.get("total_viewers"):
            parts.append(f"本场累计观看{data['total_viewers']}人")
        if profile.get("room_linkmic_anchors"):
            parts.append("正在连麦/PK")
        if parts:
            stamp = str((presence or {}).get("fetched_at") or "")[5:16].replace("T", " ")
            add(
                "room",
                "读取时正在直播：" + "，".join(parts) + (f"（{stamp}）" if stamp else ""),
                "room",
            )
    elif profile.get("live_now"):
        add(
            "live_now",
            "读取时正在直播"
            + (
                f"，在线{profile['room_online']}人"
                if profile.get("room_online") is not None
                else ""
            ),
            "public_profile",
        )
    if history:
        titles = list(dict.fromkeys(h["title"] for h in history if h.get("title")))[-4:]
        minutes = sum(h["minutes"] for h in history)
        text = f"已陪跑{len(history)}场，共约{minutes}分钟"
        if titles:
            text += "；用过的直播间标题：" + "、".join("「" + t + "」" for t in titles)
        hours = sorted({h["hour"] for h in history})
        if hours:
            text += "；开播时段：" + "、".join(f"{h:02d}点" for h in hours[:4])
        add("companion", text, "companion")
    return rows

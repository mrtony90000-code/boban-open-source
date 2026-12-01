"""功能6：按粉丝结构判定账号阶段。

Stage is judged on live-fan structure and live stability, not on total followers:
- authorized creator data (optional, customer's choice) is the most precise source;
- companion statistics accumulate after the streamer goes live with 播伴;
- with public data only the stage is provisional until three accompanied sessions.

Numbers here are program-owned; the model never writes them.
"""

from statistics import mean, pstdev

from ..brand import brand

STAGES = ("冷启动期", "成长期", "成熟期")
# Shown as "阶段待看直播数据后判断"; policies treat it like 成长期.
PENDING = "待判断"
FOCUS = {
    "冷启动期": "拉关注、引导加入粉丝团、提升直播间停留，快速积累第一批直播核心粉",
    "成长期": "留存老直播粉、持续强化人设、拉高直播间停留时长",
    "成熟期": "维护核心直播用户、配合变现动作、维持直播间稳定氛围",
    PENDING: "先留住老粉、稳住人设，陪跑几场后按直播数据定阶段",
}
GOAL_RULES = {
    "涨粉": "回复里自然引导关注",
    "直播引流": "回复里自然提开播时间和内容，优先引导视频粉进入直播间",
    "变现": "配合商单、打赏调整回复重点",
}
# Thresholds turning the requirement's wording into testable rules. Tunable, documented.
GROWTH = {
    "sessions": 3,
    "live_fans": 20,
    "online_cv_max": 0.6,
    "returning_ratio": 0.2,
    "gift_session_ratio": 0.3,
    "fanclub_new_per_session": 1,
    "live_share": 0.002,
}
MATURE = {
    "sessions": 5,
    "live_fans": 50,
    "online_cv_max": 0.35,
    "returning_ratio": 0.4,
    "gift_session_ratio": 0.6,
    "fanclub_members": 30,
    "fanclub_new_per_session": 3,
    # A video-heavy account (特例一) needs a real live-fan base relative to its size.
    "live_share": 0.02,
}
MIN_SESSIONS = 3
# an account with 1万+ followers is never called 起步 / 冷启动期, even
# when its live room is still small (37万粉 was shown as 起步阶段).
COLD_MAX_FOLLOWERS = 10000


def _cv(values):
    values = [v for v in values if isinstance(v, (int, float)) and v >= 0]
    if len(values) < 2 or not mean(values):
        return None
    return pstdev(values) / mean(values)


def metrics(followers, live=None, creator=None):
    """Combine companion statistics and optional authorized data into one metric set."""
    live = live or {}
    creator = creator or {}
    sessions = live.get("sessions") or []
    c_sessions = creator.get("sessions") or []
    use_creator = len(c_sessions) >= len(sessions) and c_sessions
    if use_creator and len(sessions) >= MIN_SESSIONS:
        # Prefer complete companion statistics over creator data missing the core metrics.
        c_online = [r for r in c_sessions if r.get("avg_online") is not None]
        has_fans = creator.get("live_fans_estimate") is not None
        if len(c_online) < 2 or not has_fans:
            use_creator = False
    rows = c_sessions if use_creator else sessions
    online = [r.get("avg_online") for r in rows if r.get("avg_online") is not None]
    gift_rows = [
        r for r in rows if r.get("gifters") is not None or r.get("consume_users") is not None
    ]
    gifted = [
        r for r in gift_rows if (r.get("gifters") or 0) > 0 or (r.get("consume_users") or 0) > 0
    ]
    fanclub_new = [r.get("fanclub_new") for r in rows if r.get("fanclub_new") is not None]
    stays = [r.get("avg_stay_seconds") for r in rows if r.get("avg_stay_seconds") is not None]
    live_fans = live.get("live_fans")
    if use_creator and creator.get("live_fans_estimate") is not None:
        live_fans = max(live_fans or 0, creator["live_fans_estimate"])
    returning = live.get("returning_ratio")
    if use_creator and returning is None:
        # Creator data has no returning-viewer count; the share of viewers who already follow
        # (fansWatchUcnt / watchUcnt) is the closest authorized measure of an existing base.
        shares = [
            r["fans_viewers"] / r["viewers"]
            for r in rows
            if r.get("fans_viewers") is not None and r.get("viewers")
        ]
        returning = round(mean(shares), 3) if shares else None
    result = {
        "source": "authorized" if use_creator else "companion" if sessions else "public",
        "sessions": len(rows),
        "followers": followers if type(followers) is int else None,
        "live_fans": live_fans,
        "avg_online": round(mean(online), 1) if online else None,
        "online_cv": round(_cv(online), 2) if _cv(online) is not None else None,
        "returning_ratio": returning,
        "fanclub_members": live.get("fanclub_members"),
        "fanclub_new_per_session": round(mean(fanclub_new), 1) if fanclub_new else None,
        "gift_session_ratio": round(len(gifted) / len(gift_rows), 2) if gift_rows else None,
        "avg_stay_seconds": round(mean(stays)) if stays else None,
        "fan_ratio": creator.get("fan_ratio"),
    }
    return result


def _meets(m, rule, *, strict=False):
    """All conditions must hold. With authorized data, a metric the creator center does not
    provide (None) is skipped for the growth rule rather than failed (unknown is not zero);
    the mature rule (strict) treats unknown as not met."""
    skip_unknown = m["source"] == "authorized" and not strict

    def at_least(value, needed):
        if value is None:
            return None if skip_unknown else False
        return value >= needed

    needed = max(rule["live_fans"], (m["followers"] or 0) * rule["live_share"])
    cv = m["online_cv"]
    checks = [
        (m["sessions"] or 0) >= rule["sessions"],
        at_least(m["live_fans"], needed),
        (None if skip_unknown else False) if cv is None else cv <= rule["online_cv_max"],
        at_least(m["returning_ratio"], rule["returning_ratio"]),
    ]
    engaged = at_least(m["gift_session_ratio"], rule["gift_session_ratio"])
    club_options = [at_least(m["fanclub_new_per_session"], rule["fanclub_new_per_session"])]
    if "fanclub_members" in rule:
        # Either fan-club measure suffices; the creator center never reports member counts.
        club_options.append(at_least(m["fanclub_members"], rule["fanclub_members"]))
    known_club = [c for c in club_options if c is not None]
    club = any(known_club) if known_club else (None if skip_unknown else False)
    base = all(c for c in checks if c is not None)
    if "fanclub_members" in rule:
        return base and engaged is True and club is True
    either = [c for c in (engaged, club) if c is not None]
    return base and (any(either) if either else skip_unknown)


def _enough_authorized(m):
    """Authorized data must at least show the live-fan base and online stability."""
    return m["live_fans"] is not None and m["online_cv"] is not None


def judge(followers, live=None, creator=None, platform="douyin"):
    m = metrics(followers, live, creator)
    structure = fan_structure(m, platform)
    if (
        m["source"] == "public"
        or m["sessions"] < MIN_SESSIONS
        or (m["source"] == "authorized" and not _enough_authorized(m))
    ):
        # No live data yet: never mature (特例一). Corrected after three accompanied sessions.
        # A big homepage says nothing about the live room: 10万+ fans and no live data is
        # left undecided rather than called 成长期 (170万粉 judged 成长期).
        followers = m["followers"] or 0
        stage = "冷启动期" if followers < 1000 else PENDING if followers >= 100000 else "成长期"
        basis = f"还没有足够的直播数据（需要至少{MIN_SESSIONS}场），暂按公开粉丝数估计；" + (
            "开播陪跑满3场或连接抖音账号后会按直播粉结构自动校正。"
            if platform == "douyin"
            # Kuaishou accounts cannot be connected.
            else "开播陪跑满3场后会按直播粉结构自动校正。"
        )
        return {
            "stage": stage,
            "provisional": True,
            "basis": basis,
            "focus": FOCUS[stage],
            "metrics": m,
            "fan_structure": structure,
        }
    stage = (
        "成熟期"
        if _meets(m, MATURE, strict=True)
        else "成长期"
        if _meets(m, GROWTH)
        else "冷启动期"
    )
    floored = stage == "冷启动期" and (m["followers"] or 0) >= COLD_MAX_FOLLOWERS
    if floored:
        stage = "成长期"
    parts = [f"近{m['sessions']}场直播"]
    if m["live_fans"] is not None:
        parts.append(f"直播粉约{m['live_fans']}人")
    if m["avg_online"] is not None:
        parts.append(f"平均在线{m['avg_online']}")
    if m["online_cv"] is not None:
        parts.append(
            "在线"
            + (
                "稳定"
                if m["online_cv"] <= 0.35
                else "有波动"
                if m["online_cv"] <= 0.6
                else "不稳定"
            )
        )
    if m["gift_session_ratio"] is not None:
        parts.append(f"有打赏的场次占{round(m['gift_session_ratio'] * 100)}%")
    if m["fanclub_new_per_session"] is not None:
        parts.append(f"场均新增粉丝团{m['fanclub_new_per_session']}")
    source = "已授权的创作者数据" if m["source"] == "authorized" else brand("播伴AI陪跑统计")
    tail = (
        "粉丝已过1万，直播间人还不多，按成长期对待：先把视频粉带进直播间。"
        if floored
        else "不按总粉丝数判定。"
    )
    return {
        "stage": stage,
        "provisional": False,
        "basis": "，".join(parts) + f"（来源：{source}）。" + tail,
        "focus": FOCUS[stage],
        "metrics": m,
        "fan_structure": structure,
    }


def fan_structure(m, platform="douyin"):
    """视频粉占比 / 直播粉占比, written into the persona as two program labels."""
    followers, live_fans = m.get("followers"), m.get("live_fans")
    if not followers or live_fans is None:
        return {
            "video_share": None,
            "live_share": None,
            "note": "开播陪跑或连接抖音账号后统计" if platform == "douyin" else "开播陪跑后统计",
            "source": m.get("source"),
        }
    live_share = min(1.0, live_fans / followers)
    return {
        "video_share": round(1 - live_share, 3),
        "live_share": round(live_share, 3),
        "note": "直播粉=多场回访、粉丝团成员、送礼观众去重后的人数；视频粉=其余粉丝",
        "source": m.get("source"),
    }


def entries(result, followers):
    """Program entries for module 6 (stage) and module 4 (live-derived fan attributes)."""
    out = []
    stage = (
        "阶段待看直播数据后判断"
        if result["stage"] == PENDING
        else result["stage"] + ("（暂定）" if result["provisional"] else "")
    )
    out.append(_entry(6, "growth_stage", f"{stage}：{result['basis']}", ["program:stage"]))
    m = result["metrics"]
    if m.get("gift_session_ratio") is not None:
        out.append(
            _entry(
                4,
                "gift_capacity",
                f"近{m['sessions']}场里有打赏的场次占{round(m['gift_session_ratio'] * 100)}%",
                ["program:stage"],
            )
        )
    if m.get("fanclub_members") is not None and followers:
        out.append(
            _entry(
                4,
                "fanclub_share",
                f"陪跑中见到的粉丝团成员{m['fanclub_members']}人，"
                f"约占粉丝{round(m['fanclub_members'] / followers * 100, 1)}%",
                ["program:stage"],
            )
        )
    return out


def _entry(module, slot, value, refs):
    return {
        "id": f"program-{slot}",
        "module": module,
        "slot": slot,
        "value": value[:600],
        "evidence_ids": refs,
        "origin": "data",
        "strength": "solid",
        "status": "draft",
        "form": "observed",
    }

"""复盘改版（方案 A）：复盘页新增的程序整理部分（不调模型）。

- segments / moods：陪跑时每次现场理解记下的「在做什么、气氛」（advice_store.scene_log），
  按分钟切成话题段和热 / 冷时段；PK 时段以平台 PK 信号为准。旧场次没有记录 → None。
- scene_end：陪跑结束时最后一份实时总结里的观众对话线和主播打算。
- roster：新关注、加入粉丝团的观众名单。
- gift_timeline：礼物按话题段（没有话题段时按半小时）汇总。
- advice_marks：每张建议卡发出的时间、用没用上。
- health：这场数据全不全（语音识别、弹幕、中断、礼物价值、在线人数）。
- stats：关键数的原始数值，落库供「和上一场比」（review_stats.py）。
- focuses：上一场复盘带进播前准备的重点（由 ReviewController 读计划文档后传入）。

每一项缺数据时如实给 None / 空，页面写「这场没有记录」，不报错。
"""

from __future__ import annotations

from datetime import timedelta

EXTRAS_VERSION = 1
SEGMENT_MIN_MINUTES = 3
MOOD_MIN_MINUTES = 3
ROSTER_LIMIT = 30
STALE_SECONDS = 12 * 60
SCENE_ACTIVITIES = {"聊天", "唱歌", "念弹幕答谢", "表演", "PK", "其他"}
# 页面上的话题段名字（「念弹幕答谢」太长）。
ACTIVITY_NAMES = {"念弹幕答谢": "答谢", "其他": "其他"}


def _parse(value):
    from .review_digest import parse

    return parse(value)


def _clock(moment):
    from .review_digest import clock

    return clock(moment)


def scene_entries(advice_state):
    rows = []
    for item in (advice_state or {}).get("scene_log") or []:
        at = _parse(item.get("at"))
        if at:
            rows.append((at, item))
    rows.sort(key=lambda x: x[0])
    return rows


def minute_labels(d, rows, entries):
    """Per minute: (activity, mood). PK minutes come from the platform PK signal only: the model's
    own 「PK」 never makes a PK minute (outside a platform PK the last other activity holds)."""
    battles = [(r["start"], r["end"]) for r in d.pk_rounds()]
    labels = []
    k = 0
    seen_at = activity = mood = None
    for row in rows:
        at = _parse(row["at"])
        end = at + timedelta(minutes=1)
        while k < len(entries) and entries[k][0] < end:
            when, item = entries[k]
            k += 1
            seen_at, mood = when, item.get("mood")
            value = item.get("activity")
            if value != "PK":  # 模型自己说的「PK」不算，沿用上一种
                activity = value if value in SCENE_ACTIVITIES else None
        current, current_mood = activity, mood
        if seen_at is None or (at - seen_at).total_seconds() > STALE_SECONDS:
            # 超过 12 分钟没有新的现场理解（陪跑时每 5 分钟至少记一条）：这段算「没记录」，
            # 不把最后一种状态一直延续到下播。
            current = current_mood = None
        battle = sum(max(0.0, (min(end, b) - max(at, a)).total_seconds()) for a, b in battles)
        if battle >= 30:
            current = "PK"
        labels.append((current, current_mood))
    return labels


def _runs(values):
    """[(value, first_index, last_index)] of consecutive equal values."""
    runs = []
    for i, v in enumerate(values):
        if runs and runs[-1][0] == v:
            runs[-1][2] = i
        else:
            runs.append([v, i, i])
    return runs


def segments_of(rows, labels):
    runs = _runs([a for a, _ in labels])
    # 太短的段（不到 3 分钟）并进前面最近的一个长段；开头的短段并进后面第一个长段。
    # PK 段按平台信号来，再短也保留。都很短时以最长的一段为准。
    long = [i for i, r in enumerate(runs) if r[2] - r[1] + 1 >= SEGMENT_MIN_MINUTES or r[0] == "PK"]
    if not long:
        long = [max(range(len(runs)), key=lambda i: runs[i][2] - runs[i][1])]
    owner = []
    for i in range(len(runs)):
        before = [j for j in long if j <= i]
        owner.append(before[-1] if before else long[0])
    merged = []
    for i, (_value, lo, hi) in enumerate(runs):
        target = runs[owner[i]][0]
        if merged and merged[-1][0] == target:
            merged[-1][2] = hi
        else:
            merged.append([target, lo, hi])
    result = []
    for n, (value, lo, hi) in enumerate(merged, 1):
        start = _parse(rows[lo]["at"])
        end = _parse(rows[hi]["at"]) + timedelta(minutes=1)
        result.append(
            dict(
                id=f"S{n}",
                activity=value,
                label=ACTIVITY_NAMES.get(value, value) if value else "没记录",
                from_i=lo,
                to_i=hi,
                at=start.isoformat(),
                clock=f"{_clock(start)}–{_clock(end)}",
                minutes=hi - lo + 1,
            )
        )
    return result


def moods_of(rows, labels):
    result = []
    for value, lo, hi in _runs([m for _, m in labels]):
        if value not in ("热", "冷") or hi - lo + 1 < MOOD_MIN_MINUTES:
            continue
        start = _parse(rows[lo]["at"])
        end = _parse(rows[hi]["at"]) + timedelta(minutes=1)
        result.append(
            dict(
                mood=value,
                from_i=lo,
                to_i=hi,
                clock=f"{_clock(start)}–{_clock(end)}",
                minutes=hi - lo + 1,
            )
        )
    return result


def scene_end(d, advice_state, linked):
    scene = (advice_state or {}).get("scene") or {}
    if not scene:
        return None
    threads = [
        dict(
            viewer=str(t.get("viewer") or "").strip()[:30],
            story=str(t.get("story") or "").strip()[:160],
            waiting_reply=bool(t.get("waiting_reply")),
        )
        for t in (scene.get("threads") or [])[:8]
        if str(t.get("viewer") or "").strip() and str(t.get("story") or "").strip()
    ]
    # 连麦 / PK 时「主播打算」可能把对面主播的话算到她头上（F1），这时不显示。
    intent = "" if linked else str(scene.get("streamer_intent") or "").strip()[:120]
    if not threads and not intent:
        return None
    return dict(threads=threads, intent=intent or None, updated_at=scene.get("updated_at"))


def roster(d):
    """New follows and fan-club joins, in order, with whether the viewer also chatted / gifted."""
    chatted = {str(e.get("nickname") or "") for e in d.chats} - {""}
    gifted = {
        str(g.get("nickname") or "") for g in (d.gifts or {}).get("items", []) if g.get("nickname")
    }

    def names(events):
        seen, out = set(), []
        for e in events:
            name = str(e.get("nickname") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            at = _parse(e.get("received_at"))
            out.append(
                dict(
                    nickname=name,
                    clock=_clock(at) if at else "",
                    at=at.isoformat() if at else None,
                    chatted=name in chatted,
                    gifted=name in gifted,
                )
            )
        # 发过弹幕、送过礼的人排前面（下次更值得点名），其余按时间。
        out.sort(key=lambda x: (not (x["chatted"] or x["gifted"]), x["at"] or ""))
        return out

    follows = names(
        e for e in d.events if e.get("kind") == "social" and e.get("action") in (1, None)
    )
    joins = names(
        e for e in d.events if e.get("kind") == "fanclub" and e.get("fanclub_action") == "join"
    )
    if not follows and not joins:
        return None
    return dict(
        follows=follows[:ROSTER_LIMIT],
        follow_total=len(follows),
        joins=joins[:ROSTER_LIMIT],
        join_total=len(joins),
        masked=any("*" in x["nickname"] for x in follows + joins),
    )


def gift_timeline(d, rows, segments):
    items = (d.gifts or {}).get("items") or []
    if not items or not rows or not d.start:
        return None
    priced = all(type(g.get("diamonds")) in (int, float) for g in items)
    if segments:
        buckets = [
            dict(label=s["label"], clock=s["clock"], lo=s["from_i"], hi=s["to_i"]) for s in segments
        ]
    else:
        buckets = []
        for lo in range(0, len(rows), 30):
            hi = min(len(rows) - 1, lo + 29)
            start = _parse(rows[lo]["at"])
            end = _parse(rows[hi]["at"]) + timedelta(minutes=1)
            buckets.append(
                dict(
                    label=f"{_clock(start)} 起",
                    clock=f"{_clock(start)}–{_clock(end)}",
                    lo=lo,
                    hi=hi,
                )
            )
    for b in buckets:
        b.update(count=0, value=0)
    outside = 0
    for g in items:
        at = _parse(g.get("at"))
        if not at:
            outside += int(g.get("count") or 1)
            continue
        i = int((at - d.start).total_seconds() // 60)
        bucket = next((b for b in buckets if b["lo"] <= i <= b["hi"]), None)
        if bucket is None:
            outside += int(g.get("count") or 1)
            continue
        bucket["count"] += int(g.get("count") or 1)
        if priced:
            bucket["value"] += g["diamonds"]
    return dict(
        by=("segment" if segments else "half_hour"),
        priced=priced,
        unit=(d.gifts or {}).get("unit") or "钻",
        rows=[
            dict(
                label=b["label"],
                clock=b["clock"],
                count=b["count"],
                value=b["value"] if priced else None,
            )
            for b in buckets
        ],
        untimed=outside,
    )


def gift_kinds(d):
    items = (d.gifts or {}).get("items") or []
    if not items:
        return None
    count, value, priced = {}, {}, True
    for g in items:
        name = str(g.get("gift_name") or "礼物")
        count[name] = count.get(name, 0) + int(g.get("count") or 1)
        if type(g.get("diamonds")) in (int, float):
            value[name] = value.get(name, 0) + g["diamonds"]
        else:
            priced = False
    names = sorted(count, key=lambda n: (-(value.get(n) or 0), -count[n]))
    return [dict(name=n, count=count[n], value=value.get(n) if priced else None) for n in names[:8]]


def advice_marks(d, rows):
    if not rows or not d.start:
        return None
    adoption, _ = d.adoption_rows()
    marks = []
    for r in adoption:
        at = _parse(r.get("created_at"))
        if not at:
            continue
        i = int((at - d.start).total_seconds() // 60)
        if 0 <= i < len(rows):
            marks.append(dict(i=i, clock=_clock(at), used=bool(r.get("adopted"))))
    return marks or None


def health(d, rows, audio):
    """这场数据全不全：每项 level ok / warn / off，文字给页面直接显示（不出现服务商名）。"""
    items = []
    total = audio.get("total_minutes") or 0
    missing = audio.get("missing_minutes") or 0
    if audio.get("asr_off") == "no_audio":
        items.append(dict(key="asr", level="off", text="这场直播没有收到声音"))
    elif audio.get("asr_off"):
        items.append(dict(key="asr", level="off", text="这场没有语音识别"))
    elif total:
        share = round(100 * (total - missing) / total)
        items.append(
            dict(
                key="asr",
                level="ok" if share >= 90 else "warn",
                text=f"语音识别覆盖 {share}%"
                + (f"（{missing} 分钟没收到声音）" if missing else ""),
            )
        )
    events = (d.session.get("capabilities") or {}).get("events")
    if events == "not_connected" and not d.chats:
        items.append(dict(key="chat", level="off", text="这场没接上弹幕和礼物"))
    else:
        items.append(dict(key="chat", level="ok", text="弹幕已记录"))
    breaks = [
        e
        for e in d.events
        if e.get("kind") == "connection" and e.get("status") in ("reconnecting", "failed")
    ]
    if breaks:
        first = _parse(breaks[0].get("received_at"))
        items.append(
            dict(
                key="break",
                level="warn",
                text=f"陪跑中断 {len(breaks)} 次"
                + (f"（第一次 {_clock(first)}）" if first else ""),
            )
        )
    gifts = d.gifts or {}
    if gifts.get("items"):
        unknown = sum(1 for g in gifts["items"] if type(g.get("diamonds")) not in (int, float))
        reference = sum(1 for g in gifts["items"] if g.get("price_basis") == "reference_unofficial")
        if unknown:
            items.append(dict(key="gift", level="warn", text=f"{unknown} 次礼物价值未知"))
        elif reference:
            items.append(dict(key="gift", level="warn", text=f"{reference} 次礼物按参考价估算"))
        else:
            items.append(dict(key="gift", level="ok", text="礼物价值按标价估算"))
    observed = sum(1 for r in rows if r.get("online") is not None)
    if rows:
        share = round(100 * observed / len(rows))
        items.append(
            dict(
                key="online",
                level="ok" if share >= 80 else "warn",
                text=f"在线人数记录了 {share}% 的分钟",
            )
        )
    return items


def stats_of(d, adoption):
    """关键数的原始数值。没接上弹幕的场次不记弹幕、关注、礼物（0 会被当成真的 0 去比）。"""
    stats = dict(d.stats)
    connected = (d.session.get("capabilities") or {}).get("events") != "not_connected" or d.chats
    if not connected:
        for key in ("chat", "chatters", "like_taps", "follow", "fanclub"):
            stats.pop(key, None)
    items = (d.gifts or {}).get("items") or []
    if connected:
        stats.setdefault("like_taps", 0)  # 接上了弹幕却一个点赞都没有，是真的 0
        stats["gift_count"] = sum(int(g.get("count") or 1) for g in items)
        total = (d.gifts or {}).get("total_diamonds")
        if type(total) in (int, float) and items:
            stats["gift_value"] = total
        elif not items:
            stats["gift_value"] = 0
    if adoption and adoption.get("shown"):
        stats["advice_shown"] = adoption["shown"]
        stats["advice_adopted"] = adoption["adopted"]
        stats["advice_rate"] = adoption.get("rate")
    return stats


def build_extras(d, rows, advice_state, *, audio, adoption, linked, focuses=None):
    entries = scene_entries(advice_state)
    segments = moods = None
    if entries and rows:
        labels = minute_labels(d, rows, entries)
        segments = segments_of(rows, labels)
        if all(s["activity"] is None for s in segments):
            segments = None
        moods = moods_of(rows, labels) or None
    return dict(
        extras_version=EXTRAS_VERSION,
        segments=segments,
        moods=moods,
        scene_end=scene_end(d, advice_state, linked),
        roster=roster(d),
        gift_timeline=gift_timeline(d, rows, segments),
        gift_kinds=gift_kinds(d),
        advice_marks=advice_marks(d, rows),
        health=health(d, rows, audio),
        stats=stats_of(d, adoption),
        focuses=focuses or None,
    )


EXTRA_KEYS = (
    "extras_version",
    "segments",
    "moods",
    "scene_end",
    "roster",
    "gift_timeline",
    "gift_kinds",
    "advice_marks",
    "health",
    "stats",
    "focuses",
)

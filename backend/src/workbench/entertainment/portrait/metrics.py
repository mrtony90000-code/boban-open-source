"""Program-owned facts for the portrait. Pure functions; the model never counts.

Every fact has a stable ``m:`` id the model may cite, a human sentence whose
numbers are exact, and the dimension (1-20) it supports. Missing inputs yield
no fact rather than a guessed one.
"""

from __future__ import annotations

import statistics
from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
WEEKDAYS = "一二三四五六日"
DIMENSION_LABELS = {
    "gender": "性别",
    "age": "年龄",
    "province": "省份",
    "city": "城市",
    "city_tier": "城市等级",
    "interest": "兴趣",
    "device_brand": "手机品牌",
    "crowd": "人群类型",
    "active_time": "活跃时段",
}


def pct(value):
    return f"{round(value * 100)}%"


def _time(item):
    value = item.get("created_at")
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _likes(item):
    value = item.get("likes")
    return value if type(value) is int and value >= 0 else None


def _short(text, limit=24):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _fact(facts, fid, dimension, label, text, *, refs=(), value=None):
    facts.append(
        {
            "id": "m:" + fid,
            "dimension": dimension,
            "label": label,
            "text": text,
            "refs": list(refs),
            **({"value": value} if value is not None else {}),
        }
    )


def content_facts(works, now=None):
    facts = []
    now = now or datetime.now(UTC)
    if not works:
        return facts
    dated = sorted((t for t in (_time(w) for w in works) if t), reverse=True)
    first, last = (dated[-1], dated[0]) if dated else (None, None)
    span = (
        f"，时间跨度 {first.astimezone(TZ):%Y-%m-%d} 至 {last.astimezone(TZ):%Y-%m-%d}"
        if dated
        else ""
    )
    _fact(facts, "works_read", 1, "读到的作品", f"本次读到你的公开作品 {len(works)} 条{span}。")

    # Dimension 8: cadence and posting time.
    if len(dated) >= 3:
        last30 = sum(t >= now - timedelta(days=30) for t in dated)
        last90 = sum(t >= now - timedelta(days=90) for t in dated)
        gaps = [(a - b).total_seconds() / 86400 for a, b in zip(dated, dated[1:], strict=False)]
        recent_gaps = gaps[:20]
        median_gap = statistics.median(recent_gaps)
        local = [t.astimezone(TZ) for t in dated[:60]]
        weekday = Counter(t.weekday() for t in local).most_common(1)[0]
        hours = Counter(t.hour for t in local)
        band_start = max(
            range(24), key=lambda h: hours[h] + hours[(h + 1) % 24] + hours[(h + 2) % 24]
        )
        band_count = sum(hours[(band_start + i) % 24] for i in range(3))
        gap_text = (
            f"近期大约每 {median_gap:.1f} 天发一条" if median_gap >= 1 else "近期几乎每天都发"
        )
        _fact(
            facts,
            "cadence",
            8,
            "更新节奏",
            f"近30天发布 {last30} 条、近90天 {last90} 条，{gap_text}；"
            f"最常在周{WEEKDAYS[weekday[0]]}发，"
            f"{band_start}点到{(band_start + 3) % 24}点之间发得最多"
            f"（{band_count}/{len(local)} 条）。",
            value={
                "last30": last30,
                "last90": last90,
                "median_gap_days": round(median_gap, 1),
                "top_weekday": weekday[0],
                "hour_band_start": band_start,
            },
        )
        silence = (now - dated[0]).days
        if silence >= 30:
            _fact(
                facts,
                "silence",
                9,
                "最近一次更新",
                f"最近一条公开作品发布于 {silence} 天前。",
                value={"days": silence},
            )

    # Dimension 6: format, tags, collections.
    forms = Counter(w.get("form") or "视频" for w in works)
    if forms:
        parts = "、".join(f"{name} {count} 条" for name, count in forms.most_common())
        _fact(facts, "forms", 6, "内容形式", f"作品形式：{parts}。", value=dict(forms))
    tags = Counter(tag for w in works for tag in (w.get("video_tags") or [])[:2])
    if tags:
        top = tags.most_common(5)
        _fact(
            facts,
            "tags",
            1,
            "平台给作品打的标签",
            "平台对你作品的分类标签最多的是："
            + "、".join(f"{tag}（{count} 条）" for tag, count in top)
            + "。",
            value=dict(top),
        )
    hashtags = Counter(tag for w in works for tag in (w.get("hashtags") or []))
    if hashtags:
        top = hashtags.most_common(6)
        _fact(
            facts,
            "hashtags",
            1,
            "你常用的话题标签",
            "你最常带的话题标签：" + "、".join(f"#{t}（{c}次）" for t, c in top) + "。",
            value=dict(top),
        )
    mixes = Counter(w.get("mix_name") for w in works if w.get("mix_name"))
    if mixes:
        _fact(
            facts,
            "mixes",
            6,
            "合集",
            "你有在做的合集：" + "、".join(f"《{n}》" for n, _ in mixes.most_common(4)) + "。",
            value=dict(mixes),
        )

    # Dimension 7: length.
    durations = [w["duration_ms"] / 1000 for w in works if w.get("duration_ms")]
    if len(durations) >= 3:
        buckets = Counter(
            "30秒内"
            if d < 30
            else "30秒-1分钟"
            if d < 60
            else "1-3分钟"
            if d < 180
            else "3分钟以上"
            for d in durations
        )
        top_bucket, top_count = buckets.most_common(1)[0]
        _fact(
            facts,
            "duration",
            7,
            "视频时长",
            f"视频时长中位数约 {round(statistics.median(durations))} 秒，"
            f"{top_bucket}的最多（{top_count}/{len(durations)} 条）。",
            value={"median_seconds": round(statistics.median(durations)), **buckets},
        )

    # Dimensions 10/11: what does better, and what kind of reaction.
    liked = [(w, _likes(w)) for w in works if _likes(w) is not None]
    if len(liked) >= 5:
        median_likes = statistics.median(v for _, v in liked)
        standouts = sorted(
            [(w, v) for w, v in liked if median_likes > 0 and v >= 3 * median_likes],
            key=lambda pair: -pair[1],
        )[:5]
        _fact(
            facts,
            "likes_baseline",
            10,
            "作品点赞水平",
            f"你作品点赞的中位数是 {round(median_likes)}。",
            value={"median_likes": median_likes},
        )
        if standouts:
            _fact(
                facts,
                "standouts",
                10,
                "明显跑赢自己平均的作品",
                "点赞达到你自己中位数3倍以上的作品："
                + "；".join(
                    f"《{_short(w.get('text')) or '无文案'}》{v}赞（约{round(v / median_likes)}倍）"
                    for w, v in standouts
                )
                + "。",
                refs=[w["id"] for w, _ in standouts],
            )
        groups = {}
        for w, v in liked:
            for tag in (w.get("video_tags") or [])[1:2] or (w.get("video_tags") or [])[:1]:
                groups.setdefault(tag, []).append(v)
        ranked = [
            (tag, statistics.median(values), len(values))
            for tag, values in groups.items()
            if len(values) >= 3
        ]
        if len(ranked) >= 2 and median_likes > 0:
            ranked.sort(key=lambda row: -row[1])
            best = ranked[0]
            if best[1] >= 1.5 * median_likes:
                _fact(
                    facts,
                    "best_type",
                    10,
                    "表现更好的内容类型",
                    f"「{best[0]}」类作品（{best[2]} 条）点赞中位数 {round(best[1])}，"
                    f"约为你整体水平的 {best[1] / median_likes:.1f} 倍。",
                    value={"tag": best[0], "median": best[1], "works": best[2]},
                )
    totals = {"点赞": 0, "评论": 0, "分享": 0, "收藏": 0}
    counted = 0
    for w in works:
        stats = w.get("stats") or {}
        values = (_likes(w), stats.get("comments"), stats.get("shares"), stats.get("collects"))
        if any(v is None for v in values):
            continue
        counted += 1
        for name, value in zip(totals, values, strict=True):
            totals[name] += value
    whole = sum(totals.values())
    if counted >= 5 and whole > 0:
        _fact(
            facts,
            "interaction_mix",
            11,
            "观众给你的互动构成",
            f"在 {counted} 条作品里，观众的互动中点赞占 {pct(totals['点赞'] / whole)}、"
            f"评论 {pct(totals['评论'] / whole)}、分享 {pct(totals['分享'] / whole)}、"
            f"收藏 {pct(totals['收藏'] / whole)}。",
            value={**totals, "works": counted},
        )
    return facts


def discussion_facts(comments, replies, works):
    facts = []
    if not comments:
        return facts
    by_work = {w["work_id"]: w for w in works if w.get("work_id")}
    _fact(
        facts,
        "comments_read",
        12,
        "读到的评论",
        f"本次读到 {len(comments)} 条评论、{len(replies)} 条回复，"
        f"来自 {len({c.get('work_id') for c in comments})} 条作品。",
    )
    # Dimension 16: same people coming back across works (pseudonymous key only).
    seen = {}
    for item in comments + replies:
        key = item.get("commenter")
        if key and not item.get("by_author"):
            seen.setdefault(key, set()).add(item.get("work_id"))
    if seen:
        repeat = [works_set for works_set in seen.values() if len(works_set) >= 2]
        if repeat:
            _fact(
                facts,
                "repeat_commenters",
                16,
                "反复来评论的人",
                f"在读到的评论里，有 {len(repeat)} 位观众在 2 条以上不同作品下都留过言"
                f"（共 {len(seen)} 位不同评论者），"
                f"最多的一位出现在 {max(map(len, repeat))} 条作品下。",
                value={"repeat": len(repeat), "distinct": len(seen)},
            )
    # Dimension 15: how the creator answers.
    authored = [r for r in replies + comments if r.get("by_author")]
    threads = {r.get("root_comment_id") for r in replies if r.get("by_author")}
    liked = sum(1 for c in comments if c.get("author_liked"))
    if authored or liked:
        examples = [r for r in authored if (r.get("text") or "").strip()][:4]
        _fact(
            facts,
            "author_replies",
            15,
            "你在评论区的回应",
            f"读到你亲自回复 {len(authored)} 次（涉及 {len(threads)} 个评论串），"
            f"另外给 {liked} 条评论点了作者赞。",
            refs=[r["id"] for r in examples],
            value={"replies": len(authored), "threads": len(threads), "liked": liked},
        )
    regions = Counter(c.get("ip_label") for c in comments + replies if c.get("ip_label"))
    total = sum(regions.values())
    if total >= 20:
        top = regions.most_common(3)
        _fact(
            facts,
            "comment_regions",
            17,
            "评论区的观众来自哪里",
            "评论区按IP属地看，最多的是："
            + "、".join(f"{name}（{pct(count / total)}）" for name, count in top)
            + "。",
            value=dict(top),
        )
    hot = sorted(
        [c for c in comments if _likes(c) and (c.get("text") or "").strip()],
        key=lambda c: -_likes(c),
    )[:5]
    if hot:
        _fact(
            facts,
            "hot_comments",
            12,
            "点赞最多的观众评论",
            "点赞最多的几条观众评论："
            + "；".join(
                f"「{_short(c['text'], 30)}」{_likes(c)}赞"
                + (
                    f"（在《{_short(by_work[c['work_id']].get('text'), 12)}》下）"
                    if c.get("work_id") in by_work
                    else ""
                )
                for c in hot
            )
            + "。",
            refs=[c["id"] for c in hot],
        )
    return facts


def audience_facts(panel, word_clouds=None):
    facts = []
    panel = panel or {}
    for dimension, entry in (panel.get("distributions") or {}).items():
        rows = entry.get("rows") or []
        if not rows:
            continue
        label = DIMENSION_LABELS.get(dimension, dimension)
        count = 2 if dimension == "gender" else 3
        dim_id = 19 if dimension == "active_time" else 18 if dimension == "interest" else 17
        _fact(
            facts,
            "audience_" + dimension,
            dim_id,
            "粉丝" + label,
            f"粉丝{label}（{entry['source_label']}）："
            + "、".join(f"{row['name']} {pct(row['share'])}" for row in rows[:count])
            + "。",
            value=rows[:count],
        )
    topics = panel.get("interest_topics") or []
    if topics:
        _fact(
            facts,
            "fans_topics",
            18,
            "粉丝近3天关注的话题",
            "你的粉丝近3天在关注的话题有：" + "、".join(f"#{t['name']}" for t in topics[:8]) + "。",
        )
    words = panel.get("search_words") or []
    if words:
        _fact(
            facts,
            "fans_search",
            18,
            "粉丝近3天在搜什么",
            "你的粉丝近3天常搜的词有：" + "、".join(f"「{w['word']}」" for w in words[:10]) + "。",
        )
    authors = panel.get("interest_authors") or []
    if authors:
        _fact(
            facts,
            "fans_authors",
            18,
            "粉丝还在看的作者",
            "你的粉丝也常看这些作者：" + "、".join(a["nickname"] for a in authors[:8]) + "。",
        )
    growth = panel.get("growth")
    if growth and growth.get("new_fans") is not None:
        sign = "+" if growth["new_fans"] >= 0 else ""
        extra = "，".join(
            f"新增{name} {growth[key]}"
            for name, key in (
                ("获赞", "new_likes"),
                ("评论", "new_comments"),
                ("作品", "new_works"),
            )
            if growth.get(key) is not None
        )
        _fact(
            facts,
            "growth_7d",
            20,
            "近7天变化",
            f"近7天粉丝 {sign}{growth['new_fans']}" + (f"，{extra}" if extra else "") + "。",
            value=growth,
        )
    merged = Counter()
    for result in (word_clouds or {}).values():
        if (result or {}).get("status") == "ok":
            for row in result["data"][:15]:
                merged[row["word"]] += row["weight"]
    if merged:
        _fact(
            facts,
            "comment_words",
            12,
            "评论区高频词",
            "你热门作品评论区出现最多的词："
            + "、".join(word for word, _ in merged.most_common(12))
            + "。",
        )
    return facts


def build_facts(evidence, panel, word_clouds=None, now=None):
    works = [e for e in evidence if e.get("kind") == "work"]
    comments = [e for e in evidence if e.get("kind") == "comment"]
    replies = [e for e in evidence if e.get("kind") == "reply"]
    return (
        content_facts(works, now)
        + discussion_facts(comments, replies, works)
        + audience_facts(panel, word_clouds)
    )

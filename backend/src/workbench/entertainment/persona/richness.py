"""附加功能1：画像丰富度评分，以及附加功能2：同圈层用户关注方向参考.

The richness score only says how much data could be collected. It never judges the
streamer; low scores are always attributed to "数据少".
"""

import re

from . import taglib

BANDS = (
    (85, "账号数据充足，画像识别全面"),
    (60, "账号数据中等，画像基本可用，多发作品可以提升识别度"),
    (0, "读到的信息太少，画像维度有限，建议完善主页、多发作品"),
)
PEER_TITLE = "和你类似的主播，粉丝还爱看什么"
PEER_NOTE = "以上为通用数据参考，以自身账号定位为准"
PEER_HIDDEN = "数据不足，参考信息暂不可用"
FORBIDDEN = re.compile(
    r"更喜欢看别人|你缺少|缺少这个|建议你|你应该|你需要做|不如别人|单调|缺少幽默|不够有趣"
)
STYLE_DIRECTIONS = {
    "温柔妩媚型": ("氛围感", "翻唱", "治愈", "深夜情感", "穿搭"),
    "斯文沉稳型": ("冷知识", "人文历史", "国学", "书法", "技能教学"),
    "搞笑整活型": ("搞笑段子", "整活", "喜剧", "脱口秀", "变装"),
    "干货严肃型": ("技能教学", "冷知识", "职场", "科普教育", "数码测评"),
    "接地气乡土型": ("农村日常", "乡村美食", "田园生活", "市井生活", "赶海"),
    "高冷御姐型": ("御姐", "穿搭", "氛围感", "彩妆", "港风"),
    "活泼元气型": ("变装", "日常 vlog", "整活", "甜妹", "唱歌"),
    "成熟大叔型": ("人间清醒", "深夜情感", "钓鱼", "市井生活", "怀旧影视"),
}


def _band(score):
    return next(text for floor, text in BANDS if score >= floor)


def score(coverage, panel, tags, *, live_sessions=0, authorized=False, bio=False):
    """0–100 from data volume, plus three confidences (兴趣标签/粉丝画像/人设风格)."""
    coverage = coverage or {}
    dist = (panel or {}).get("distributions") or {}
    works = coverage.get("works") or 0
    speech = coverage.get("speech_works") or 0
    replies = coverage.get("author_replies") or 0
    comments = coverage.get("comments") or 0
    dims = sum(d in dist for d in ("gender", "age", "province", "interest"))
    from .tagging import independent_others

    cross = any(independent_others(entry) for entry in dist.values())
    fan_lists = bool((panel or {}).get("interest_topics") or (panel or {}).get("interest_authors"))
    parts = {
        "作品": min(works, 30) / 30 * 20,
        "口播": min(speech, 4) / 4 * 10,
        "本人回复": min(replies, 30) / 30 * 10,
        "评论": min(comments, 200) / 200 * 10,
        "主页简介": 5 if bio else 0,
        "粉丝画像": dims / 4 * 15 + (5 if cross else 0),
        "粉丝关注": 5 if fan_lists else 0,
        "创作者授权": 10 if authorized else 0,
        "陪跑直播": min(live_sessions, 3) / 3 * 10,
    }
    total = round(min(100, sum(parts.values())))

    def top(field):
        return [row["score"] for row in tags.get(field) or []]

    interest = top("content_interest") + top("fan_interest")
    interest_conf = (
        round(sum(interest) / len(interest) * min(1, len(interest) / 5)) if interest else 0
    )
    fan_conf = round(
        dims / 4 * 60 + (20 if cross else 0) + (20 if authorized or live_sessions >= 3 else 0)
    )
    styles = top("core_style")
    voice = min(1.0, (min(speech, 4) / 4 + min(replies, 20) / 20) / 2 + 0.5)
    style_conf = round(styles[0] * voice) if styles else 0
    return {
        "score": total,
        "text": _band(total),
        "parts": {k: round(v, 1) for k, v in parts.items()},
        "confidence": {
            "兴趣标签可信度": min(100, interest_conf),
            "粉丝画像可信度": min(100, fan_conf),
            "人设风格可信度": min(100, style_conf),
        },
        "note": "分数只代表能读到的资料够不够多，不评价主播本人。",
    }


OWN_CLASSES = {"works", "speech", "replies", "bio", "live"}
# Sub-clusters inside a broad library group: a guitarist's peers are singers, not dancers.
CLUSTERS = (
    ("唱歌", "流行歌", "翻唱", "对口型", "现场弹唱"),
    ("乐器", "古典乐", "现场弹唱", "翻唱"),
    ("街舞", "民族舞", "古典舞", "DJ"),
    ("搞笑段子", "整活", "脱口秀", "喜剧"),
    ("电影解说", "电视剧", "综艺", "明星", "娱乐圈", "怀旧影视"),
    ("篮球", "足球", "羽毛球", "跑步", "台球", "游泳"),
    ("健身", "力量训练", "瑜伽", "普拉提", "搏击", "健美"),
)
FEMALE_LEANING = {"颜值", "母婴亲子"}
MALE_LEANING = {"汽车"}


def neighbours(tag):
    for cluster in CLUSTERS:
        if tag in cluster:
            return cluster
    return taglib.INTEREST_GROUPS.get(taglib.GROUP_OF.get(tag), ())


def _gender_conflicts(panel):
    rows = ((((panel or {}).get("distributions") or {}).get("gender")) or {}).get("rows") or []
    share = {str(r.get("name")): r.get("share") or 0 for r in rows}
    male = share.get("男", share.get("男性", 0))
    female = share.get("女", share.get("女性", 0))
    return (FEMALE_LEANING if male >= 0.75 else set()) | (MALE_LEANING if female >= 0.75 else set())


def tag_group_ok(tag, conflict):
    return taglib.GROUP_OF.get(tag) not in conflict


def _rank_fan_directions(panel, tags, rejected):
    weights = {}
    reasons = {}

    def add(tag, weight, reason):
        if tag in taglib.INTEREST:
            weights[tag] = weights.get(tag, 0) + weight
            reasons.setdefault(tag, reason)

    for row in tags.get("fan_interest") or []:
        add(row["tag"], row["score"], "粉丝兴趣分布")
    # Platform interest rows only where these fans over-index (TGI ≥ 120), or a large share
    # when no TGI is reported: broad categories every audience has are not a direction.
    interest = ((panel or {}).get("distributions") or {}).get("interest") or {}
    for row in interest.get("rows") or []:
        share, tgi = row.get("share") or 0, row.get("tgi") or 0
        if (tgi and tgi >= 120 and share >= 0.03) or (not tgi and share >= 0.1):
            for tag in taglib.platform_tags(row.get("name")):
                add(tag, round(share * 100 + min(tgi, 300) / 10), "粉丝兴趣分布（偏好度高）")
    for topic in (panel or {}).get("interest_topics") or []:
        for tag in taglib.platform_tags(topic.get("name")):
            add(tag, 25, "粉丝近期关注的话题")
    for author in (panel or {}).get("interest_authors") or []:
        for tag in taglib.platform_tags(author.get("category")):
            add(tag, 20, "粉丝同时关注的账号")
    return weights, reasons


def peers(panel, tags, rejected, richness_score):
    """6 fan-circle directions (高/中关联) and 5 same-type content directions."""
    if richness_score < 60:
        return {"title": PEER_TITLE, "visible": False, "message": PEER_HIDDEN, "note": PEER_NOTE}
    own = {row["tag"] for f in ("content_interest", "supplementary") for row in tags.get(f) or []}
    weights, reasons = _rank_fan_directions(panel, tags, rejected)
    conflict = _gender_conflicts(panel)
    ranked = [
        t
        for t, _ in sorted(weights.items(), key=lambda kv: -kv[1])
        if t not in own and taglib.GROUP_OF.get(t) not in conflict
    ]
    # Fill from the same library groups as the strongest fan interests when data is thin.
    for tag in list(ranked):
        for sibling in taglib.INTEREST_GROUPS.get(taglib.GROUP_OF.get(tag), ()):
            if len(ranked) >= 6:
                break
            if sibling not in own and sibling not in ranked and tag_group_ok(sibling, conflict):
                ranked.append(sibling)
                reasons.setdefault(sibling, "同类兴趣")
    fan_dirs = [
        {"tag": tag, "relevance": "高关联" if i < 3 else "中关联", "basis": reasons.get(tag, "")}
        for i, tag in enumerate(ranked[:6])
    ]
    # Same-type accounts: neighbours of the streamer's own content first, style only fills gaps.
    content = []
    # Same type = neighbours of what the streamer actually performs: seeds are the strongest
    # content labels backed by their own material (not platform/meta categories from a few
    # mixed clips), and within music/dance only the matching sub-cluster.
    rows = sorted(tags.get("content_interest") or [], key=lambda r: -(r.get("score") or 0))
    own_material = [r for r in rows if OWN_CLASSES & set(r.get("sources") or [])]
    # Group heads ("音乐舞蹈""体育健身") are too broad to define a genre: they would pull in the
    # whole group (a guitarist next to street dance, a lip-sync uncle next to yoga).
    heads = set(taglib.INTEREST_GROUPS)
    specific = [r for r in (own_material or rows) if r["tag"] not in heads]
    seeds = [r["tag"] for r in specific[:2]]
    seeds += [r["tag"] for r in tags.get("supplementary") or [] if r["tag"] not in heads][:2]
    for tag in seeds:
        content.extend(neighbours(tag))
    for style in [row["tag"] for row in tags.get("core_style") or []]:
        content.extend(STYLE_DIRECTIONS.get(style, ()))
    same_type = [t for t in dict.fromkeys(content) if t not in own][:5]
    # Forbidden wording (附加2) drops the offending item instead of aborting the whole
    # synthesis; an assert would also vanish under python -O.
    fan_dirs = [d for d in fan_dirs if not FORBIDDEN.search(d["tag"] + d["basis"])]
    same_type = [t for t in same_type if not FORBIDDEN.search(t)]
    return {
        "title": PEER_TITLE,
        "visible": True,
        "fan_directions": fan_dirs,
        "same_type_directions": [{"tag": t} for t in same_type],
        "note": PEER_NOTE,
    }

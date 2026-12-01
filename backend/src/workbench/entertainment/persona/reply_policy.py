"""下游对接：把画像编译成陪跑AI的回复策略.

1. 定主播的说话风格，控制热梗能不能用、用多少；
2. 控制短剧梗的使用比例；
3. 匹配不同粉丝的标签，生成对应风格的回复。
"""

from . import stage as stage_rules
from . import taglib
from .store import flat_tags

HOT_CAPS = {"高": 0.5, "中": 0.3, "低": 0.1}
DRAMA_CAP = 0.2
DRAMA_CAP_ASKED = 0.5
CALM_DRAMA_CAP = 0.1
# Seconds between guidance cards per hook, by account stage (scaled by goal below).
QUOTA = {
    "冷启动期": {"follow": 180, "fanclub": 600, "gift": 900, "share": 900},
    "成长期": {"follow": 300, "fanclub": 420, "gift": 600, "share": 900},
    "成熟期": {"follow": 600, "fanclub": 600, "gift": 300, "share": 900},
}
GOAL_SCALE = {
    "涨粉": {"follow": 0.7, "share": 0.7},
    "直播引流": {"share": 0.6},
    "变现": {"gift": 0.6, "fanclub": 0.8},
}
YOUNG_BANDS = ("<18", "18-23", "24-30", "18-24", "25-30")
OLD_BANDS = ("41-50", "50-", "50+", ">50", "50以上")
LOW_TIERS = ("三线", "四线", "五线", "六线及以下")


def _age_shares(panel):
    rows = ((((panel or {}).get("distributions") or {}).get("age")) or {}).get("rows") or []
    young = sum(r.get("share") or 0 for r in rows if str(r.get("name")) in YOUNG_BANDS)
    old = sum(r.get("share") or 0 for r in rows if str(r.get("name")) in OLD_BANDS)
    return (young, old) if rows else (None, None)


def _tier_share(panel):
    rows = ((((panel or {}).get("distributions") or {}).get("city_tier")) or {}).get("rows") or []
    return (
        sum(r.get("share") or 0 for r in rows if str(r.get("name")) in LOW_TIERS) if rows else None
    )


def compile(persona, account=None):
    from .audience_gate import gate_persona

    # D9: a two-fan distribution is no reason to change the wording, neither directly nor
    # through the crowd labels worked out from it (only the streamer's own picks stay).
    persona = gate_persona(persona or {}, account)
    tags = flat_tags(persona)
    styles = tags.get("core_style") or []
    crowd = tags.get("crowd") or []
    panel = persona.get("audience_panel")
    young, old = _age_shares(panel)
    young_tags = {"00 后", "95 后", "20-25 岁", "26-30 岁", "学生党"}
    old_tags = {"41-50 岁", "50+", "60 后", "70 后"}
    if young is None:
        young = 0.6 if young_tags & set(crowd) else 0.0
        old = 0.5 if old_tags & set(crowd) else 0.0
    calm = taglib.CALM_STYLE in styles
    if calm:
        hot = "低"
    elif young >= 0.5:
        hot = "高"
    elif old >= 0.4:
        hot = "低"
    else:
        hot = "中"
    language = []
    if young >= 0.3 and old >= 0.3:
        # Bimodal fans: neither "young" nor "old" wording alone matches the age labels.
        language.append(
            "粉丝年龄两头多（年轻人和中老年都不少）：说大白话，梗点到为止、别用太新的缩写，"
            "两边都能听懂"
        )
    elif old >= 0.4:
        language.append(
            "中老年粉丝多：说大白话，少用新网络梗和英文缩写，节奏放慢，多用尊称和家常话"
        )
    elif young >= 0.5:
        language.append("年轻粉丝多：可以带流行说法和轻松调侃，句子短、节奏快")
    tier = _tier_share(panel)
    if tier is not None and tier >= 0.5:
        language.append("下沉城市粉丝多：措辞朴实接地气，少用书面词")
    if "短剧粉" in crowd:
        language.append("粉丝里有短剧爱好者：观众主动聊短剧时可以接梗")
    judged = persona.get("account_stage") or {}
    stage = judged.get("stage") or "冷启动期"
    if stage == "待判断":  # 10万+ fans without live data (stage.PENDING)
        stage = "成长期"
    goal = next(
        (
            e["value"]
            for e in persona.get("entries", [])
            if e.get("slot") == "goal" and e.get("status") == "confirmed"
        ),
        None,
    )
    quota = dict(QUOTA.get(stage, QUOTA["冷启动期"]))
    for hook, factor in GOAL_SCALE.get(goal, {}).items():
        quota[hook] = int(quota[hook] * factor)
    return {
        "styles": styles,
        "supplementary": tags.get("supplementary") or [],
        "traits": {
            taglib.ENUM_TITLES[k]: v
            for k, v in tags.items()
            if k in taglib.ENUM_TITLES and k not in ("fan_needs",) and v
        },
        "fans": {
            "crowd": crowd,
            "interest": tags.get("fan_interest") or [],
            "needs": tags.get("fan_needs") or [],
            "language": language,
        },
        "meme": {
            "hot_level": hot,
            "hot_cap": HOT_CAPS[hot],
            "drama_cap": CALM_DRAMA_CAP if calm else DRAMA_CAP,
            "drama_cap_asked": CALM_DRAMA_CAP * 2 if calm else DRAMA_CAP_ASKED,
            "calm": calm,
        },
        "stage": {
            "stage": stage,
            "provisional": bool(judged.get("provisional", True)),
            "focus": stage_rules.FOCUS.get(stage, ""),
        },
        "goal": {"goal": goal, "rule": stage_rules.GOAL_RULES.get(goal, "")},
        "quota_seconds": quota,
        "fan_structure": judged.get("fan_structure") or {},
    }


def render(policy):
    """Chinese text block placed at the top of the on-air persona card."""
    lines = []
    if policy["styles"]:
        lines.append("人设风格：" + "、".join(policy["styles"]))
    if policy["supplementary"]:
        lines.append("补充人设：" + "、".join(policy["supplementary"]))
    for title, values in policy["traits"].items():
        lines.append(f"{title}：" + "、".join(values))
    fans = policy["fans"]
    if fans["crowd"] or fans["interest"] or fans["needs"]:
        parts = []
        if fans["crowd"]:
            parts.append("人群 " + "、".join(fans["crowd"]))
        if fans["interest"]:
            parts.append("兴趣 " + "、".join(fans["interest"][:8]))
        if fans["needs"]:
            parts.append("来看 " + "、".join(fans["needs"]))
        lines.append("粉丝：" + "；".join(parts))
    lines.extend(fans["language"])
    meme = policy["meme"]
    if meme["calm"]:
        lines.append("梗：斯文沉稳型，大部分网络热梗和短剧梗都不用")
    else:
        hot_pct = round(meme["hot_cap"] * 100)
        lines.append(
            f"梗：热梗使用{meme['hot_level']}（不超过{hot_pct}%的回复带热梗）；"
            f"短剧梗不超过{round(meme['drama_cap'] * 100)}%，观众主动聊短剧/红果/重生/虐渣时最多"
            f"{round(meme['drama_cap_asked'] * 100)}%"
        )
    stage = policy["stage"]
    lines.append(
        f"账号阶段：{stage['stage']}"
        + ("（暂定）" if stage["provisional"] else "")
        + f"，侧重{stage['focus']}"
    )
    if policy["goal"]["goal"]:
        lines.append(f"运营目标：{policy['goal']['goal']}，{policy['goal']['rule']}")
    return "【回复策略】\n" + "\n".join(lines)

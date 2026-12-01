"""「人设档案」：画像卡下方按运营老师的五栏排版。

- 账号基础（昵称 · 粉丝 · IP 属地 · 总获赞）和粉丝运营里的数字：程序从已存的数据统计，
  不新增外部调用。粉丝群数量目前没有数据来源，如实写「没读到」（value=None）。
- 赛道定位、核心标签、私域沉淀、人设评测：画像第三步（pass C）顺带写出，每条带 evidence_ids；
  程序逐条核对依据、去掉数字和不合规的说法，没有依据的不写，前端显示「还不确定」。
- 一句话人设不动；下游（出卡引用人设）这一轮不读这里。
"""

import re

VERSION = 1
# Display caps per column (the schema accepts more so one long answer does not void the pass).
CAPS = {
    "track": (1, 30),
    "looks": (3, 12),
    "temperament": (3, 12),
    "content_forms": (3, 14),
    "fan_ops": (2, 60),
    "review": (1, 160),
    "pitch": (2, 60),
    "pk_style": (1, 60),
}
COLUMNS = tuple(CAPS)
# Words the model may draft in the streamer's voice (numbers like 扣1、666 are fine there).
DRAFTED = {"pitch"}
# 引导站外交易、私下转账（平台明确禁止）never enter the dossier.
# 拉进微信群、私信要vx、加V、进QQ群、转账都算。
OFF_PLATFORM = re.compile(
    r"微信|威信|薇信|v信|vx|wx|加[vV微]|q群|qq|扣扣|转账|私下(?:转|交易|联系|见|加)|站外|线下交易|手机号|电话号",
    re.I,
)
# 外形栏专门写外貌：凡是说胖、说肉的都不写（画像只禁负面体型词，这一栏从严）。
BODY = re.compile(r"胖|肉肉|肉嘟嘟|壮实|敦实|五大三粗")
# 档案的文字栏不写任何数字：引号里的也不行（话术栏的扣1、666 例外）。
NUMBER_OK = re.compile(r"\[[^\]]{1,8}\]|[一两](?=[个句串套段首下点种次条位口声把招])")
DIGIT = re.compile(r"\d")
PK_WORDS = re.compile(r"pk|连麦|打榜|对决|对战|battle", re.I)
NO_NICKNAME = {"未返回昵称"}
# 前端不露服务商：混进服务商、模型名的说法直接丢掉。
VENDOR = re.compile(
    r"deepseek|tikhub|doubao|豆包|火山引擎|火山方舟|volcengine|bytedance|字节跳动", re.I
)

INSTRUCTION = """dossier（人设档案，顶层字段，必填）：给运营看的人设总结。每栏都是数组，每条是{value, evidence_ids}；某栏没有依据就给空数组，不要凑、不要编。
- track 1条：赛道定位，写成"内容赛道 / 直播类型"，20字以内，例如"流行音乐翻唱 / 陪伴型娱乐直播"。
- looks 0-3条：外形气质，每条一个短词（2-8字），只写visual_observation里看到的中性描述（如长发、甜美风、戴眼镜）；没有画面观察就给空数组；不写负面的体型、外貌词。
- temperament 1-3条：性格调性，每条一个短词（如软萌爱撒娇、话少实在、会自嘲）。
- content_forms 1-3条：内容形式，每条一个短词（如弹唱翻唱、生活随拍、对口型、连麦聊天）。
- fan_ops 0-2条：粉丝运营观察，每条一句：他怎么称呼粉丝、有没有引导点灯牌/加粉丝团/粉丝群、固定的粉丝福利；只写材料里看得到的；不写引导站外加微信、私下交易。
- review 1条：人设评测，两三句、120字以内：人设亮点、适合走什么直播路线、怎么发挥；只说特点和可以发挥的地方，不做负面评价。
- pitch 1-2条：适配话术，用persona_card里的口吻写主播能直接念的一句。
- pk_style 0-1条：PK风格（PK、连麦、打榜时他怎么说、怎么拉票），只有材料里出现过PK/连麦/打榜才写，否则给空数组。
每条evidence_ids引用1-6条材料或facts id（pitch可只引用口吻依据），不写人数、比例、次数这类数字（数字程序会算）。"""  # noqa: E501


def _int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value >= 0:
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _public(snapshot):
    source = ((snapshot or {}).get("sources") or {}).get("public_profile") or {}
    return (source.get("data") or {}) if source.get("status") == "ok" else {}


def _fanclub(creator):
    """Sum of 新加粉丝团 over the authorized live history; None when the data has no such field."""
    sessions = (creator or {}).get("sessions")
    if not isinstance(sessions, list):
        return None
    counted = [_int(s.get("fanclub_new")) for s in sessions if isinstance(s, dict)]
    counted = [c for c in counted if c is not None]
    if not counted:
        return None
    return {"value": sum(counted), "sessions": len(counted)}


def program_part(account, snapshot=None, creator=None):
    """Numbers only. Every field is {value, source}; value None means 没读到 (never guessed)."""
    public = _public(snapshot)
    account = account or {}
    likes = _int(public.get("total_favorited"))
    fanclub = _fanclub(creator)
    nickname = str(account.get("nickname") or public.get("nickname") or "").strip()
    if nickname in NO_NICKNAME:
        nickname = ""
    ip = str(account.get("ip_location") or "").strip()
    return {
        "basics": {
            "nickname": {"value": nickname or None, "source": "public"},
            "followers": {"value": _int(account.get("followers")), "source": "public"},
            "ip_location": {"value": ip or None, "source": "public"},
            "total_likes": {"value": likes, "source": "public"},
        },
        "fan_ops": {
            "fanclub_new": {
                "value": fanclub["value"] if fanclub else None,
                "sessions": fanclub["sessions"] if fanclub else None,
                "source": "authorized" if fanclub else None,
                # 没连账号 vs 连了但没这项：前端说法不同。
                "connected": bool(creator and creator.get("sessions") is not None),
            },
            # 抖音公开资料不给粉丝群数量，目前没有来源。
            "fan_groups": {"value": None, "source": None},
        },
    }


def clean(proposal, allowed, *, talents=None, visual_ids=None, texts=None, gender=None):
    """Validate the model's dossier words claim by claim. Returns (columns, dropped)."""
    from . import gender as gender_rules
    from . import synthesis as s
    from .schema import NUMBER_CLAIM, strip_hedges, unknown_placeholder

    columns = {name: [] for name in COLUMNS}
    dropped = []
    if not isinstance(proposal, dict):
        return columns, dropped
    allowed = set(allowed)
    for name in COLUMNS:
        limit, size = CAPS[name]
        seen = set()
        for raw in proposal.get(name) or []:
            if not isinstance(raw, dict):
                continue
            original = str(raw.get("value") or "").strip()
            refs = [r for r in raw.get("evidence_ids") or [] if r in allowed]
            refs = list(dict.fromkeys(refs))
            value = strip_hedges(original).strip("。；;，, ")
            reason = None
            if not value or unknown_placeholder(value) or value in ("还不确定", "未知", "无"):
                reason = "unknown_placeholder"
            elif not refs:
                reason = "invalid_reference"
            elif s.PRIVATE.search(value) or s.PRIVATE_ASK.search(value):
                reason = "private_inference"
            elif s.PROFANITY.search(value) or OFF_PLATFORM.search(value) or VENDOR.search(value):
                reason = "unsafe_text"
            elif s.NEGATIVE_LOOK.search(value):
                reason = "negative_appearance"
            elif name == "looks" and BODY.search(value):
                reason = "negative_appearance"
            elif gender and gender_rules.contradicts(value, gender):
                reason = "gender_mismatch"
            elif (
                name == "pk_style"
                and texts is not None
                and not any(PK_WORDS.search(texts.get(r, "")) for r in refs)
            ):
                reason = "pk_not_evidenced"
            elif name == "looks" and visual_ids is not None and not set(refs) & set(visual_ids):
                # 外形只认画面观察，不认观众评论里的夸奖。
                reason = "no_visual_material"
            elif name in DRAFTED:
                numbers = set(re.findall(r"\d+(?:\.\d+)?", value)) - s.DRAFT_NUMBERS
                if numbers:
                    reason = "untraceable_number"
                elif s.PROMISE.search(value):
                    reason = "unverifiable_promise"
                elif s.drafted_banned(value):
                    reason = "banned_word"
                elif talents is not None and (
                    {t for t, word in s.TALENT_OFFERS.items() if word.search(value)} - talents
                ):
                    reason = "talent_not_evidenced"
            elif NUMBER_CLAIM.search(NUMBER_OK.sub("", value)) or DIGIT.search(value):
                reason = "untraceable_number"
            if not reason and value in seen:
                reason = "duplicate"
            if not reason and len(columns[name]) >= limit:
                reason = "over_limit"
            if reason:
                # Only the reason is kept: the persona reaches the page.
                dropped.append({"column": name, "reason": reason})
                continue
            seen.add(value)
            if len(value) > size:
                value = value[: size - 1].rstrip("，,、；; ") + "…"
            columns[name].append({"value": value, "evidence_ids": refs[:6]})
    return columns, dropped


def build(
    account,
    snapshot=None,
    creator=None,
    *,
    proposal=None,
    allowed=(),
    talents=None,
    visual_ids=None,
    texts=None,
    gender=None,
):
    """The stored 人设档案. ``ai_status`` says whether the word columns came from this run."""
    if proposal is None:
        columns, dropped, status = {name: [] for name in COLUMNS}, [], "missing"
    else:
        columns, dropped = clean(
            proposal, allowed, talents=talents, visual_ids=visual_ids, texts=texts, gender=gender
        )
        # Answered but nothing survived the checks: an earlier good version is kept (merged).
        status = "complete" if any(columns.values()) else "empty"
    return {
        "version": VERSION,
        **program_part(account, snapshot, creator),
        "words": columns,
        "ai_status": status,
        "dropped": dropped[:40],
    }


def remap(dossier, mapping):
    """Follow citation ids renamed when the persona was merged (persona.store)."""
    if not isinstance(dossier, dict) or not mapping:
        return dossier
    words = {
        name: [
            {**claim, "evidence_ids": [mapping.get(r, r) for r in claim.get("evidence_ids", [])]}
            for claim in claims
        ]
        for name, claims in (dossier.get("words") or {}).items()
    }
    return {**dossier, "words": words}


COLUMN_TITLES = {
    "track": "赛道定位",
    "looks": "外形气质",
    "temperament": "性格调性",
    "content_forms": "内容形式",
    "fan_ops": "私域沉淀",
    "review": "人设评测",
    "pitch": "适配话术",
    "pk_style": "PK 风格",
}


def well_formed(claim):
    return isinstance(claim, dict) and isinstance(claim.get("value"), str)


def streamer_columns(dossier):
    """Columns the streamer rewrote (through the assistant); a re-read never overwrites them."""
    if not isinstance(dossier, dict):
        return set()
    columns = dossier.get("streamer_columns")
    return {c for c in columns if c in COLUMNS} if isinstance(columns, list) else set()


def said_lines(dossier):
    """The streamer's own dossier columns as rows for re-analysis (model input only), so fresh
    AI columns do not contradict them."""
    words = dossier.get("words") if isinstance(dossier, dict) else None
    if not isinstance(words, dict):
        return []
    return [
        {
            "slot": "人设档案·" + COLUMN_TITLES[column],
            "value": "、".join(
                c["value"]
                for c in words.get(column) or []
                if isinstance(c, dict) and c.get("value")
            ),
            "origin": "streamer",
            "status": "confirmed",
        }
        for column in sorted(streamer_columns(dossier))
        if isinstance(words.get(column), list) and words.get(column)
    ]


def apply_edits(dossier, edits):
    """主播经助理改档案的一栏，整栏换成主播的说法（不再带依据）。"""
    if not edits:
        return dossier
    if not isinstance(dossier, dict):
        raise ValueError("persona_dossier_missing")
    stored = dossier.get("words") if isinstance(dossier.get("words"), dict) else {}
    words = {
        name: [c for c in stored.get(name) if well_formed(c)]
        if isinstance(stored.get(name), list)
        else []
        for name in COLUMNS
    }
    marked = streamer_columns(dossier)
    for raw in edits:
        edit = raw.model_dump() if hasattr(raw, "model_dump") else raw
        column = edit["column"]
        words[column] = [
            {"value": value, "evidence_ids": [], "origin": "streamer"} for value in edit["values"]
        ]
        marked.add(column)
    return {**dossier, "words": words, "streamer_columns": sorted(marked)}


def regendered(dossier, gender):
    """The streamer corrected the gender: words calling them the other gender are withdrawn.

    The streamer's own words stay (they said them)."""
    from . import gender as gender_rules

    if not isinstance(dossier, dict) or not gender or not isinstance(dossier.get("words"), dict):
        return dossier
    words = {
        name: [
            c
            for c in (claims if isinstance(claims, list) else [])
            if isinstance(c, dict)
            if c.get("origin") == "streamer" or not gender_rules.contradicts(c.get("value"), gender)
        ]
        for name, claims in dossier["words"].items()
    }
    return {**dossier, "words": words}


def merged(generated, previous):
    """A rerun whose third step failed keeps the earlier words (numbers stay fresh); columns the
    streamer rewrote are always kept (重新分析保护主播改过的内容)."""
    if not isinstance(generated, dict):
        return (previous or {}).get("dossier") if isinstance(previous, dict) else None
    old = (previous or {}).get("dossier") if isinstance(previous, dict) else None
    result = generated
    if generated.get("ai_status") in ("missing", "skipped", "empty") and isinstance(old, dict):
        if old.get("ai_status") in ("complete", "inherited") and old.get("words"):
            result = {**generated, "words": old["words"], "ai_status": "inherited"}
    kept = streamer_columns(old)
    if kept:
        words = {**(result.get("words") or {})}
        old_words = old.get("words") if isinstance(old.get("words"), dict) else {}
        for column in kept:
            rows = old_words.get(column)
            words[column] = [c for c in rows if well_formed(c)] if isinstance(rows, list) else []
        result = {**result, "words": words, "streamer_columns": sorted(kept)}
    return result


def claim_values(dossier, column):
    """The column's sentences, tolerant of malformed stored data."""
    words = dossier.get("words") if isinstance(dossier, dict) else None
    rows = words.get(column) if isinstance(words, dict) else None
    return [
        c["value"]
        for c in (rows if isinstance(rows, list) else [])
        if isinstance(c, dict) and isinstance(c.get("value"), str)
    ]


def describe(before, after):
    """Lines for the change note when the streamer rewrote dossier columns."""
    lines = []
    for column in COLUMNS:
        values = claim_values(after, column)
        if values != claim_values(before, column) and column in streamer_columns(after):
            lines.append(f"人设档案「{COLUMN_TITLES[column]}」改成：{'、'.join(values)[:60]}")
    return lines

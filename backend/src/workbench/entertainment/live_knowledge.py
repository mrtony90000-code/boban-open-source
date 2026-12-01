"""Live use of the knowledge library: topic hints from live signals, banned-word post-check.

Hints narrow which topics the model reads first (fewer directory/index round trips and chars);
they are suggestions, the model still decides. Matching goes through manifest keywords, so it
keeps working when topics are renumbered or rewritten.
"""

from __future__ import annotations

import copy
import json
import math
import re
import weakref
from datetime import UTC, date, datetime

# Signal → manifest keywords. Order = priority when several signals fire at once.
SIGNAL_KEYWORDS = (
    ("taboo", ("隐私", "越界")),
    ("pk", ("PK", "连麦")),
    ("gift", ("礼物", "答谢")),
    ("follow", ("关注", "粉丝团")),
    ("cold", ("冷场", "话题")),
    ("online_drop", ("留人", "新观众")),
    ("question", ("提问", "弹幕")),
    ("opening", ("开播", "暖场")),
)
PK_WORDS = re.compile(r"PK|pk|Pk|连麦|对面主播|拉票|对手|比分")
QUESTION = re.compile(r"[?？]|吗$|呢$|什么|怎么|为什么|几岁|哪里|哪儿|多少|能不能|会不会")
OPENING_SECONDS = 600
FOLLOW_SECONDS = 90
MAX_HINTS = 3


def signals(context, ledger=None, *, now=None):
    """Which live situations are present in this round's snapshot."""
    now = now or datetime.now(UTC)
    events = context.get("events") or []
    found = []
    chats = [e for e in events if e.get("kind") == "chat"]
    if any(e.get("taboo") for e in chats):
        found.append("taboo")
    speech = " ".join(str(t.get("text") or "") for t in context.get("transcripts") or [])
    if PK_WORDS.search(speech + " ".join(str(e.get("text") or "") for e in chats)):
        found.append("pk")
    if any(e.get("kind") == "gift" for e in events):
        found.append("gift")
    for item in (ledger or {}).get("rollcall") or []:
        try:
            age = (now - datetime.fromisoformat(item["at"])).total_seconds()
        except (KeyError, TypeError, ValueError):
            continue
        if item.get("reason") in {"关注", "加团"} and age <= FOLLOW_SECONDS:
            found.append("follow")
            break
    if any(e.get("kind") == "cold_room" for e in events):
        found.append("cold")
    if any(e.get("kind") == "online_drop" for e in events):
        found.append("online_drop")
    if any(QUESTION.search(str(e.get("text") or "")) for e in chats if not e.get("taboo")):
        found.append("question")
    try:
        started = datetime.fromisoformat((context.get("session") or {}).get("started_at"))
        if (now - started).total_seconds() <= OPENING_SECONDS:
            found.append("opening")
    except (TypeError, ValueError):
        pass
    return found


def topic_hints(reader, context, ledger=None, *, now=None):
    """Up to MAX_HINTS {id, title, signal} for the model to read first."""
    present = set(signals(context, ledger, now=now))
    out, seen = [], set()
    for signal, keywords in SIGNAL_KEYWORDS:
        if signal not in present:
            continue
        for row in reader.matching(keywords, limit=2):
            if row["id"] not in seen:
                seen.add(row["id"])
                out.append({**row, "signal": signal})
                break
        if len(out) >= MAX_HINTS:
            break
    return out


# -- banned words ---------------------------------------------------------------------------

# A negation right before the word ("不加微信""别加我微信"); single-character negators must touch
# the word ("不墨迹刷了" is an idiom, not a negation), longer ones allow two characters between.
NEGATION_BEFORE = re.compile(
    r"(?:[不别勿莫没]|(?:不要|不能|不会|不可以|禁止|拒绝|不许|不得|千万别)[^，,。！!？?、\s]{0,2})$"
)
# Explicit warning structures before the word ("千万不要在公屏发手机号""保护好自己的手机号").
WARNING_BEFORE = re.compile(
    r"(?:千万不要|不要|别|请勿|禁止)(?:在|往)?(?:公屏|直播间|评论区|这儿|这里)?(?:上|里)?"
    r"(?:发|报|留|说|写)(?:自己的?|你的)?$|保护好(?:自己的?|你的|个人)?$"
)
# Refusals that follow contact / meeting words ("微信号就不方便说啦""手机号保密").
REFUSAL_AFTER = re.compile(
    r"^[^，,。！!？?]{0,6}?(?:不方便|保密|就算了|算了|不提|免了|不合适|不太合适|"
    r"不能(?:说|给|加|留|发|报|公开)|不给|不留|不加|不发|不说|就不(?:说|给|加|留|发|报)|"
    r"不报|不公开)"
)
REFUSAL_CATEGORIES = {"站外引流", "线下见面"}
# A refusal that is conditional or a question is no refusal ("不行的话就私信""不行吗").
CONDITIONAL = re.compile(r"^(?:了)?(?:的话|吗|么|嘛|不|？|\?)")
# Any hint of moving the contact elsewhere keeps the line affirmative.
TRANSFER = re.compile(
    r"私信|私聊|主页|简介|单独|只给你|直接加|懂的都懂|加我|找我|后台|"
    r"线下|地址|加.{0,2}好友|群里|发群|聚一聚|聚聚|约个?时间|有空来"
)
# Product-owner policy : superstition and lucky words ("招财进宝""开光")
# only warn; medical-efficacy claims ("能降血压") are always blocked, except the streamer
# talking about their own treatment ("嗓子刚做完治疗").
SOFT_CATEGORIES = {"迷信用语"}
HARD_CATEGORIES = {"医疗功效"}
# Medical words that are also everyday words ("益智小游戏""发光发热""游戏换肤""在吃止咳药"):
# blocked only in an efficacy context. All other medical words always block.
AMBIGUOUS_MEDICAL = {
    "生发",
    "益智",
    "换肤",
    "瘦脸",
    "医疗",
    "药物",
    "药用",
    "复方",
    "药方",
    "止咳",
    "消炎",
    "治疗",
    "治愈",
    "活血",
    "解毒",
    "排毒",
    "抑菌",
    "除菌",
    "灭菌",
    "防菌",
    "抗炎",
    "增高",
    "美容养颜",
    "抗敏",
    "防敏",
    "脱敏",
}
# Everyday collocations of those words; anything else counts as an efficacy claim (fail closed).
EVERYDAY_MEDICAL = re.compile(
    r"益智(?:小?游戏|题|问答|玩具|节目|类)|(?:游戏|英雄|角色)\S{0,2}换肤|换肤(?:了|活动|游戏)|"
    r"治愈(?:系|的歌|歌|了我)|被治愈|好治愈|人生发光|发光发热|(?:美颜|滤镜|特效)\S{0,3}瘦脸|"
    r"医疗(?:行业|系统|保险|队|工作|费)|(?:去医院|就医|看医生|找医生)\S{0,3}治疗"
)
# Promotion anywhere in the line voids every exemption ("我在吃消炎药。推荐你们也买").
PROMO = re.compile(
    r"效果|不如|推荐|买|链接|好用|管用|好使|神器|试试|多喝|多吃|特别灵|很灵|挺灵|一绝|"
    r"比吃药|你们也|大家也|[喝吃用抹涂泡](?:这个|它|这款|一抹)|专治|包治|包好|保证"
)
# The streamer's own treatment, right before the word ("嗓子刚做完治疗""我在吃消炎药").
PERSONAL_BEFORE = re.compile(r"(?:刚做完|做完|在做|刚做|在吃|吃了点)$")


def _excepted(text, phrases, start, end):
    """An except phrase covers this occurrence when it contains it and does not begin inside
    the word itself ("不加微信" covers "加微信"; "微信就不" must not cover "加我微信就不怕…")."""
    for phrase in phrases:
        if not phrase:
            continue
        at = text.find(phrase)
        while at >= 0:
            if at <= start < at + len(phrase) or (at >= end and at - end <= 2):
                return True
            at = text.find(phrase, at + 1)
    return False


def _exempt(text, start, end, category):
    """Negated / refused occurrence; conservative: when unsure, it counts as affirmative."""
    before = text[max(0, start - 10) : start]
    if category in HARD_CATEGORIES:
        # Fail closed: a medical word is a claim unless it is a known everyday collocation, or
        # the streamer's own treatment / a negation, with no promotion anywhere in the line.
        if PROMO.search(text):
            return False
        if text[start:end] in AMBIGUOUS_MEDICAL and EVERYDAY_MEDICAL.search(
            text[max(0, start - 6) : end + 6]
        ):
            return True
        return bool(PERSONAL_BEFORE.search(before) or NEGATION_BEFORE.search(before[-4:]))
    if NEGATION_BEFORE.search(before[-4:]) or WARNING_BEFORE.search(before):
        return True
    if category not in REFUSAL_CATEGORIES:
        return False
    match = REFUSAL_AFTER.search(text[end:])
    if not match:
        return False
    rest = text[end + match.end() :]
    return not CONDITIONAL.search(rest) and not TRANSFER.search(text)


def banned_hits(text, entries):
    """Affirmative uses of banned words in what the streamer would say.

    Only the streamer's own affirmative statement counts: a hit is ignored when one of the
    entry's `except` phrases is present ("不加微信"), when a negation sits before the word in
    the same clause ("千万不要在公屏发手机号"), or a refusal follows it ("微信号就不方便说").
    Returns [{word, severity, category}]; rewrite words that are only promotional (scope 宣传)
    or idioms (迷信用语) are downgraded to warn for live chat.
    """
    lowered = str(text or "").lower()
    hits = []
    for row in entries:
        start = lowered.find(row["lower"])
        if start < 0:
            continue
        affirmative = False
        while start >= 0:
            end = start + len(row["lower"])
            excepted = _excepted(lowered, row["except"], start, end) and not (
                TRANSFER.search(lowered) or CONDITIONAL.search(lowered[end:].lstrip("，, "))
            )
            if not excepted and not _exempt(lowered, start, end, row["category"]):
                affirmative = True
                break
            start = lowered.find(row["lower"], start + 1)
        if affirmative:
            severity = row["severity"]
            if row["category"] in HARD_CATEGORIES:
                severity = "block"
            elif row["category"] in SOFT_CATEGORIES or (
                severity == "rewrite" and row["scope"] == "宣传"
            ):
                severity = "warn"
            hits.append({"word": row["word"], "severity": severity, "category": row["category"]})
    return hits


def banned_decision(text, entries):
    """("drop", hits) when a block/rewrite word is used affirmatively; ("keep", warn hits)."""
    hits = banned_hits(text, entries)
    serious = [h for h in hits if h["severity"] in {"block", "rewrite"}]
    if serious:
        return "drop", serious
    return "keep", [h for h in hits if h["severity"] == "warn"]


# -- technique cards: retrieval by live scene and by question ---------------------------------
#
# Data: `_后台/技巧卡.json` (distilled teacher material + official platform rules, see
# This module only selects cards; how a prompt uses them is
# the caller's business (live cards: advice_v2 owners; 播伴AI助理: assistant owners).

# Scene tags produced here; every tag must be declared in the data file's `scenes`.
PK_SCENES = (
    "linkmic",
    "pk_start",
    "pk_battle",
    "pk_zero",
    "pk_ahead",
    "pk_behind",
    "pk_close",
    "pk_final",
    "pk_double",
    "pk_punish",
    "pk_win",
    "pk_lose",
    "pk_draw",
    "pk_end",
    "pk_talk",
)
ROOM_SCENES = ("opening", "cold", "online_drop", "question", "gift", "follow", "taboo")
LIVE_SCENES = PK_SCENES + ROOM_SCENES
PK_START_SECONDS = 40
PK_FINAL_SECONDS = 40
PK_CLOSE_RATIO = 0.15
MAX_QUERY_CHARS = 500
# Tags that describe the PK moment weigh more than room signals while a PK is on.
SCENE_WEIGHT = {
    "pk_final": 7,
    "pk_double": 7,
    "pk_punish": 6,
    "pk_lose": 6,
    "pk_win": 6,
    "pk_draw": 5,
    "pk_behind": 5,
    "pk_zero": 5,
    "pk_start": 5,
    "pk_ahead": 4,
    "pk_close": 4,
    "pk_end": 4,
    "linkmic": 4,
    "pk_battle": 3,
    "pk_talk": 2,
    "taboo": 6,
}
CONFIDENCE_BONUS = {"high": 0.6, "medium": 0.3, "low": 0.0}
# A card written only for one side of these does not fit when the other side is the case
# (a "behind" card while ahead, a "lost" card after a win).
OPPOSITE = {
    "pk_ahead": "pk_behind",
    "pk_behind": "pk_ahead",
    "pk_win": "pk_lose",
    "pk_lose": "pk_win",
}


def _contradicts(card_scenes, tags):
    present = set(tags)
    return any(
        OPPOSITE[tag] in present and OPPOSITE[tag] not in card_scenes
        for tag in card_scenes
        if tag in OPPOSITE
    )


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def scene_tags(context, ledger=None, *, pk=None, trigger_type=None, now=None):
    """Scene tags for this moment, most specific first.

    `context` is the snapshot used by `signals()` ({events, transcripts, session});
    `pk` is `advice_v2.pk_view(events, now)` (or None); `trigger_type` the card trigger
    ("冷场" adds `cold`).
    """
    found = []
    pk = pk if isinstance(pk, dict) else {}
    phase = str(pk.get("phase") or "").strip().lower()
    if phase == "linkmic":
        found.append("linkmic")
    elif phase == "matching":
        found.append("pk_talk")
    elif phase in {"battle", "double"}:
        # the whole fight's age (platform start when known), not this phase's.
        since = pk.get("fight_seconds")
        if not _number(since):
            since = pk.get("since_seconds")
        if _number(since) and since < PK_START_SECONDS:
            found.append("pk_start")
        left = pk.get("seconds_left")
        if _number(left) and 0 < left <= PK_FINAL_SECONDS:
            found.append("pk_final")
        multiplier = pk.get("multiplier")
        if phase == "double" or (_number(multiplier) and multiplier >= 2):
            found.append("pk_double")
        ours, theirs = pk.get("ours"), pk.get("theirs")
        if type(ours) is int and type(theirs) is int:
            if ours == 0:
                found.append("pk_zero")
            if ours < theirs:
                found.append("pk_behind")
            elif ours > theirs:
                found.append("pk_ahead")
            if max(ours, theirs) and abs(ours - theirs) <= PK_CLOSE_RATIO * max(ours, theirs):
                found.append("pk_close")
        found.append("pk_battle")
    elif phase in {"punish", "ended"}:
        result = pk.get("result")
        if result in {"win", "lose", "draw"}:
            found.append("pk_" + result)
        found.append("pk_punish" if phase == "punish" else "pk_end")
    try:
        room = signals(context, ledger, now=now)
    except (AttributeError, TypeError, ValueError):  # malformed snapshot: PK tags still count
        room = {}
    if "pk" in room and not phase:
        found.append("pk_talk")
    if trigger_type == "冷场" and "cold" not in room:
        room.append("cold")
    for tag in ("taboo", "gift", "follow", "cold", "online_drop", "question", "opening"):
        if tag in room:
            found.append(tag)
    return list(dict.fromkeys(found))


_PREPARED = weakref.WeakKeyDictionary()  # reader -> (cards, search index)


def _cards(reader):
    """Cards with banned-word lines removed, or [] when the reader is missing or its card
    file changed after load. Prepared once per reader; treat the result as read-only."""
    return _prepared(reader)[0]


def _prepared(reader):
    if not reader:
        return [], None
    try:
        reader.technique_meta()  # refuses a card file changed after load
        hit = _PREPARED.get(reader)
        if hit is not None:
            return hit
        banned = reader.banned_words()
        cards = reader.techniques()
    except Exception:  # KnowledgeError: changed on disk; cards are optional knowledge
        return [], None
    for card in cards:
        card["lines"] = [x for x in card["lines"] if banned_decision(x, banned)[0] == "keep"]
    prepared = (cards, None)
    try:
        _PREPARED[reader] = prepared
    except TypeError:  # reader type without weak references: no cache
        pass
    return prepared


def _search_index(reader, cards):
    """Per-card bigrams and document frequencies for `search_techniques`, cached per reader."""
    hit = _PREPARED.get(reader) if reader is not None else None
    if hit is not None and hit[1] is not None and hit[0] is cards:
        return hit[1]
    df, texts = {}, []
    for card in cards:
        grams = _bigrams(_card_text(card))
        texts.append(grams)
        for g in grams:
            df[g] = df.get(g, 0) + 1
    index = (texts, df)
    if hit is not None and hit[0] is cards:
        try:
            _PREPARED[reader] = (cards, index)
        except TypeError:
            pass
    return index


def _clean_tags(tags):
    tags = [tags] if isinstance(tags, str) else (tags or ())
    try:
        return list(dict.fromkeys(t for t in tags if isinstance(t, str)))
    except TypeError:
        return []


def _limit(value, default):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


def _bigrams(text):
    text = re.sub(r"\s+", "", str(text or "").lower())
    return {text[i : i + 2] for i in range(len(text) - 1)}


def _card_text(card):
    return " ".join(
        [card["title"], card["when"], " ".join(card["keywords"]), " ".join(card["points"])]
    )


def _keyword_hits(card, query):
    q = str(query or "").lower()
    return [k for k in card["keywords"] if len(k) >= 2 and k.lower() in q]


# Scene → the categories whose cards are written for that moment. Distilled cards carry
# broad scene tags, so the category is the sharper signal for which card leads.
SCENE_CATEGORY = {
    "opening": {"开场暖场"},
    "cold": {"冷场救场"},
    "online_drop": {"冷场救场", "留人承接"},
    "new_viewer": {"进场欢迎", "留人承接"},
    "question": {"弹幕互动"},
    "gift": {"礼物答谢"},
    "no_gift": {"要礼物与邀请支持"},
    "big_fan": {"大哥关系维护", "谢榜与老粉维护"},
    "follow": {"关注与粉丝团"},
    "taboo": {"合规禁区"},
    "linkmic": {"连麦互动"},
    "pk_talk": {"PK准备与选对手", "PK规则玩法", "连麦互动"},
    "pk_start": {"PK开局", "PK规则玩法"},
    "pk_zero": {"PK开局", "PK拉票"},
    "pk_battle": {"PK拉票"},
    "pk_ahead": {"PK扛票与守塔"},
    "pk_behind": {"PK逆风与冲刺"},
    "pk_close": {"PK扛票与守塔", "PK逆风与冲刺"},
    "pk_final": {"PK扛票与守塔", "PK逆风与冲刺"},
    "pk_double": {"双倍与加成"},
    "pk_punish": {"PK惩罚"},
    "pk_win": {"PK结算与感谢"},
    "pk_lose": {"PK结算与感谢", "复仇局", "PK逆风与冲刺"},
    "pk_draw": {"PK结算与感谢"},
    "pk_end": {"PK结算与感谢", "复仇局"},
    "prelive": {"直播节奏与脚本", "人设与定位"},
    "review": {"下播收尾", "流量与数据"},
    "closing": {"下播收尾"},
}


# Categories that only make sense at a specific moment: in live retrieval they need one of
# these tags (a punishment card mid-battle or a closing card at the start is noise).
CATEGORY_NEEDS = {
    "PK惩罚": {"pk_punish", "pk_lose"},
    "复仇局": {"pk_lose", "pk_win", "pk_draw", "pk_end", "pk_talk"},
    "PK结算与感谢": {"pk_punish", "pk_lose", "pk_win", "pk_draw", "pk_end"},
    "下播收尾": {"closing", "review"},
}


def _category_bonus(category, tags):
    """2 when the card's category is made for the strongest tag, 1 for any other tag."""
    if not tags:
        return 0.0
    lead = max(tags, key=lambda t: (SCENE_WEIGHT.get(t, 2), -tags.index(t)))
    if category in SCENE_CATEGORY.get(lead, ()):
        return 2.0
    return 1.0 if any(category in SCENE_CATEGORY.get(t, ()) for t in tags) else 0.0


def compact_card(card, *, lines=2, points=3):
    """Prompt-sized view: no source details, just what the model needs to apply it."""
    out = {
        "id": card["id"],
        "category": card["category"],
        "title": card["title"],
        "when": card["when"],
        "points": card["points"][:points],
        "lines": card["lines"][:lines],
    }
    if card["avoid"]:
        out["avoid"] = card["avoid"][:1]
    if card.get("conflict"):
        out["conflict"] = card["conflict"][:90]
    out["source_label"] = source_label(card)
    return out


# -- source labels (T15): "平台官方规则", "运营老师经验" or "实战经验"; nobody is ever named ----

# The platform's own teaching account (official_account) gives tips, not rules: it counts as
# experience, the same as teachers, in both the label and the public source list.
# `field`: moves from your own practice, rewritten so they are no one's words —
# shown as 「实战经验」, not as a teacher's.
OFFICIAL_TYPES = {"official"}
FIELD_TYPES = {"field"}
RULE_CATEGORIES = {"平台玩法规则", "合规禁区"}
SOURCE_LABELS = ("平台官方规则", "运营老师经验", "实战经验")


def source_label(card):
    """ "平台官方规则" for a rule/compliance card backed by an official source, or a card whose
    every source is official; "实战经验" for a card whose every source is `field`; "运营老师经验"
    otherwise (teachers, streamers, operators)."""
    kinds = {s.get("type") for s in card.get("sources") or [] if isinstance(s, dict)}
    kinds.discard("secondary")
    official = bool(kinds & OFFICIAL_TYPES)
    if official and (kinds <= OFFICIAL_TYPES or card.get("category") in RULE_CATEGORIES):
        return SOURCE_LABELS[0]
    if kinds and kinds <= FIELD_TYPES:
        return SOURCE_LABELS[2]
    return SOURCE_LABELS[1]


def public_sources(sources):
    """Sources safe to show a streamer: official documents keep title/url; every teacher,
    streamer or operator source collapses to one unnamed "运营老师经验" entry and every `field`
    source to one unnamed "实战经验" entry."""
    out, teacher, field = [], False, False
    for s in sources or ():
        if not isinstance(s, dict):
            continue
        if s.get("type") == "official":
            row = {"type": "official", "label": SOURCE_LABELS[0], "title": s.get("title", "")}
            if s.get("url"):
                row["url"] = s["url"]
            if row not in out:
                out.append(row)
        elif s.get("type") in FIELD_TYPES:
            field = True
        elif s.get("type") != "secondary":
            teacher = True
    if teacher:
        out.append({"type": "teacher", "label": SOURCE_LABELS[1]})
    if field:
        out.append({"type": "field", "label": SOURCE_LABELS[2]})
    return out


def _excluded_now(stats, card):
    from .technique_stats import excluded_now

    try:
        return excluded_now(stats, card)
    except Exception:  # noqa: BLE001 - malformed stats never break card retrieval
        return False


def _stats_shift(stats, card, weight):
    from .technique_stats import effect_for

    try:
        shift = float(weight) * effect_for(stats, card)
    except (TypeError, ValueError, AttributeError, KeyError):
        return 0.0  # malformed stats never break card retrieval
    return shift if math.isfinite(shift) else 0.0


def _public_card(card):
    out = copy.deepcopy(card)
    out["sources"] = public_sources(card.get("sources"))
    out["source_label"] = source_label(card)
    return out


def technique_cards(
    reader,
    tags=(),
    *,
    query="",
    limit=3,
    max_chars=1500,
    platform=None,
    compact=True,
    stats=None,
    stats_weight=0.5,
):
    """Best technique cards for the scene `tags` (from `scene_tags`), boosted by `query`
    (recent chat/transcript text). At most one card per category among the first picks;
    trimmed to `max_chars` of JSON. Cards from another platform are skipped.

    `stats` (optional): `technique_stats.TechniqueStats.streamer(...)` for this streamer; each
    card's score moves by `stats_weight × effect` (effect in [-1, 1]: how much better or worse
    than average this streamer takes the card / its category). A card she marked 不合适 in
    this session is left out for the rest of it. Compliance cards never move down. Full
    cards (`compact=False`) carry only public sources (teachers unnamed)."""
    cards = _cards(reader)
    platform = _platform(platform)
    limit = _limit(limit, 3)
    if not cards or not limit:
        return []
    tags = _clean_tags(tags)
    query = str(query or "")[-MAX_QUERY_CHARS:]
    order = {tag: i for i, tag in enumerate(tags)}
    scored = []
    for i, card in enumerate(cards):
        if platform and card["platform"] not in ("通用", platform):
            continue
        if stats and _excluded_now(stats, card):
            continue  # she marked it 不合适 this session
        if _contradicts(card["scenes"], tags):
            continue
        needs = CATEGORY_NEEDS.get(card["category"])
        if needs and not needs & set(tags):
            continue
        hit = [t for t in card["scenes"] if t in order]
        words = _keyword_hits(card, query)
        if not hit and not words:
            continue
        if tags and not hit and len(words) < 2:
            continue  # off-scene cards need a strong textual cue
        weights = sorted((SCENE_WEIGHT.get(t, 2) - 0.2 * order[t] for t in hit), reverse=True)
        score = (weights[0] + 0.5 * sum(weights[1:])) if weights else 0.0
        score += 2.5 * len(words) + CONFIDENCE_BONUS[card["confidence"]]
        if hit:
            score += _category_bonus(card["category"], tags)
        if stats:
            score += _stats_shift(stats, card, stats_weight)
        scored.append((-score, i, card))
    scored.sort(key=lambda x: (x[0], x[1]))
    picked, categories = [], set()
    for pass_ in (0, 1):
        for _, _, card in scored:
            if len(picked) >= limit:
                break
            if card in picked or (pass_ == 0 and card["category"] in categories):
                continue
            picked.append(card)
            categories.add(card["category"])
    out = [compact_card(c) if compact else _public_card(c) for c in picked]
    max_chars = _limit(max_chars, 1500)
    while out and len(json.dumps(out, ensure_ascii=False)) > max_chars:
        out.pop()
    return out


# Question words every card shares; they would otherwise outweigh the topic ("怎么复盘").
QUESTION_FILLER = re.compile(
    r"怎么样|怎么办|怎么|如何|怎样|什么|是啥|啥是|为什么|有什么|有啥|意思|吗|呢|啊|[？?！!。，,]"
)


def search_techniques(reader, question, *, limit=5, platform=None, tags=()):
    """Cards answering a free-text question (播伴AI助理, QA). Full cards; `sources` are the
    public ones (official titles/urls, teachers and field sources unnamed) and `source_label`
    says which of the three labels (`SOURCE_LABELS`) to show.

    Keyword hits weigh most, then character-bigram overlap with title/when/keywords/points,
    then scene tags when the caller knows the moment."""
    cards = _cards(reader)
    platform = _platform(platform)
    question = str(question or "")[:MAX_QUERY_CHARS]
    limit = _limit(limit, 5)
    if not cards or not question.strip() or not limit:
        return []
    tags = _clean_tags(tags)
    q = _bigrams(QUESTION_FILLER.sub(" ", question)) or _bigrams(question)
    texts, df = _search_index(reader, cards)
    total = len(cards)
    scored = []
    for i, card in enumerate(cards):
        if platform and card["platform"] not in ("通用", platform):
            continue
        overlap = sum(math.log(1 + total / df[g]) for g in q & texts[i])
        words = _keyword_hits(card, question)
        title = len(q & _bigrams(card["title"]))
        score = overlap + 6 * len(words) + 1.5 * title
        score += 3 * len(set(tags or ()) & set(card["scenes"]))
        if score >= 4:
            scored.append((-score - CONFIDENCE_BONUS[card["confidence"]], i, card))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [_public_card(card) for _, _, card in scored[:limit]]


# -- platform rule facts (T11): `_后台/平台事实.json` ---------------------------------------------
#
# Each fact is stated as a definite rule. Where the platform publishes nothing, the teachers'
# rule stands  and the label says "运营老师经验". Rules a viewer makes up that
# neither a platform page nor a teacher mentions are not in this table, so callers can refuse
# to go along with them. A fact past its `review_by` date is still returned but marked
# `stale` and phrased "以直播间界面为准".

FACT_LABELS = {"official": SOURCE_LABELS[0], "teacher": SOURCE_LABELS[1]}


DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def _today(today):
    """YYYY-MM-DD for `today` (a date string or datetime); anything else means now."""
    if isinstance(today, str) and DAY.match(today):
        return today[:10]
    if isinstance(today, (datetime, date)):
        return today.strftime("%Y-%m-%d")
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _platform(value):
    return value if isinstance(value, str) and value else None


def _facts(reader):
    if not reader or not hasattr(reader, "facts"):
        return []
    try:
        return reader.facts()
    except Exception:  # KnowledgeError: changed on disk; facts are optional knowledge
        return []


def compact_fact(fact, *, today=None, override=None):
    text = override if isinstance(override, str) and override.strip() else fact["fact"]
    out = {
        "id": fact["id"],
        "topic": fact["topic"],
        "platform": fact["platform"],
        "fact": text.strip(),
        "source_label": FACT_LABELS[fact["source_type"]],
    }
    if isinstance(override, str) and override.strip():
        out["overridden"] = True  # operator's emergency text: no official page backs it
        return out
    if fact["source_type"] == "official" and fact["source"].get("url"):
        out["source_title"] = fact["source"]["title"]
        out["url"] = fact["source"]["url"]
    if _today(today) > fact["review_by"]:
        out["stale"] = True
        out["fact"] = out["fact"].rstrip("。") + "（待复核，以直播间界面为准）"
    return out


def _superseded(facts):
    """Ids a newer fact in the table replaces (`supersedes`): the old wording is not used."""
    return {f["supersedes"] for f in facts if f.get("supersedes")}


def _fact_usable(fact, platform, overrides, superseded=frozenset()):
    if fact["id"] in superseded:
        return False
    if platform and fact["platform"] not in ("通用", platform):
        return False
    return not (fact["id"] in overrides and overrides[fact["id"]] is None)


FACT_OVERRIDE_TEXT = 200  # an emergency correction is one sentence, like the facts (≤80 字)


def clean_overrides(value):
    """The settings "事实覆盖" value ({PF-xxx: 新说法 or None}) with anything malformed left
    out: a bad entry never breaks a card round, it is just not applied."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for key, text in value.items():
        if not (isinstance(key, str) and re.fullmatch(r"PF-\d{3,4}", key)):
            continue
        if text is None:
            out[key] = None
        elif isinstance(text, str) and text.strip() and len(text) <= FACT_OVERRIDE_TEXT:
            out[key] = text.strip()
    return out


# The card prompt's fixed "platform_facts" block: generated from the fact
# table, one global copy for every streamer and platform (prefix cache), ≤1,200 characters of
# JSON. Topics in this order; platform-specific facts say which platform they are about.
CARD_FACT_TOPICS = (
    "PK计分",
    "双倍与加成",
    "PK道具",
    "约定玩法",
    "PK术语",
    "PK惩罚",
    "PK段位",
    "展馆",
)
CARD_FACT_CHARS = 1200


STALE_MARK = "※"
STALE_NOTE = "带※的条目待复核，以直播间界面为准"


def card_fact_block(reader, *, today=None, overrides=None, max_chars=CARD_FACT_CHARS):
    """[text, …] for the card prompt's fixed block. Same reader, day and overrides → same
    list. Every topic keeps at least its first fact (table order); the rest fill the budget
    in topic order. A fact past its review date is marked ※ and one note at the end says
    what ※ means (a short mark, so stale facts do not crowd other topics out). Superseded
    facts and facts an override drops are left out."""
    facts = _facts(reader)
    if not facts:
        return []
    overrides = clean_overrides(overrides)
    superseded = _superseded(facts)
    day = _today(today)
    rank = {t: i for i, t in enumerate(CARD_FACT_TOPICS)}
    rows = []
    for i, fact in enumerate(facts):
        if fact["topic"] not in rank or not _fact_usable(fact, None, overrides, superseded):
            continue
        if fact.get("pending"):  # 待运营确认 never enters the shared fixed block
            continue
        override = overrides.get(fact["id"])
        text = override or fact["fact"]
        if fact["platform"] != "通用" and not text.startswith(fact["platform"]):
            text = f"{fact['platform']}：{text}"
        stale = not override and day > fact["review_by"]
        rows.append((rank[fact["topic"]], i, STALE_MARK + text if stale else text, stale))
    rows.sort()
    first = {}
    for row in rows:
        first.setdefault(row[0], row)
    note = len(json.dumps(STALE_NOTE, ensure_ascii=False)) + 2
    chosen, size, any_stale = set(), 2, False

    def fits(row):
        cost = len(json.dumps(row[2], ensure_ascii=False)) + (2 if chosen else 0)
        extra = note if row[3] and not any_stale else 0
        return size + cost + extra <= max_chars, cost

    for row in [*first.values(), *rows]:
        if row in chosen:
            continue
        ok, cost = fits(row)
        if not ok:
            continue
        if row[3] and not any_stale:
            size += note
            any_stale = True
        chosen.add(row)
        size += cost
    out = [row[2] for row in rows if row in chosen]
    return [*out, STALE_NOTE] if any_stale else out


def fact_texts(reader, *, overrides=None):
    """Every usable fact's text, all platforms (rule_echo: a rule found here is no echo).
    facts still 待运营确认 and the 票与支持 talk facts are not rules, so they never
    make a viewer's claimed rule look known (「唱完才算赢」 stays an echo)."""
    facts = _facts(reader)
    overrides = clean_overrides(overrides)
    superseded = _superseded(facts)
    return [
        overrides.get(f["id"]) or f["fact"]
        for f in facts
        if _fact_usable(f, None, overrides, superseded)
        and not f.get("pending")
        and f["topic"] not in NOT_RULE_TOPICS
    ]


NOT_RULE_TOPICS = {"票与支持"}


def platform_facts(
    reader,
    *,
    platform=None,
    tags=(),
    query="",
    limit=8,
    max_chars=1200,
    today=None,
    overrides=None,
):
    """Rule facts for a live prompt: facts whose scenes match `tags` or whose keywords appear
    in `query`; with neither, every fact for `platform`. Official facts first.

    `overrides` ({fact_id: replacement text, or None to drop}) is the emergency "事实覆盖"
    settings value: it wins over the file until the next reviewed release."""
    facts = _facts(reader)
    platform = _platform(platform)
    limit = _limit(limit, 8)
    if not facts or not limit:
        return []
    overrides = clean_overrides(overrides)
    superseded = _superseded(facts)
    tags = set(_clean_tags(tags))
    query = str(query or "")[-MAX_QUERY_CHARS:].lower()
    scored = []
    for i, fact in enumerate(facts):
        if not _fact_usable(fact, platform, overrides, superseded):
            continue
        scene = len(tags & set(fact["scenes"]))
        words = sum(1 for k in fact["keywords"] if len(k) >= 2 and k.lower() in query)
        if (tags or query.strip()) and not scene and not words:
            continue
        score = 2 * scene + 3 * words + (1 if fact["source_type"] == "official" else 0)
        if scene:
            score += 2 / len(fact["scenes"])  # a fact written for few moments is more specific
        scored.append((-score, i, fact))
    scored.sort(key=lambda x: (x[0], x[1]))
    out = [compact_fact(f, today=today, override=overrides.get(f["id"])) for _, _, f in scored][
        :limit
    ]
    max_chars = _limit(max_chars, 1500)
    while out and len(json.dumps(out, ensure_ascii=False)) > max_chars:
        out.pop()
    return out


def search_facts(reader, question, *, limit=5, platform=None, today=None, overrides=None):
    """Rule facts answering a free-text question (播伴AI助理): keyword hits, then bigram
    overlap with topic/fact text. [] for chit-chat."""
    facts = _facts(reader)
    platform = _platform(platform)
    question = str(question or "")[:MAX_QUERY_CHARS]
    limit = _limit(limit, 5)
    if not facts or not question.strip() or not limit:
        return []
    overrides = clean_overrides(overrides)
    superseded = _superseded(facts)
    q = _bigrams(QUESTION_FILLER.sub(" ", question)) or _bigrams(question)
    low = question.lower()
    scored = []
    for i, fact in enumerate(facts):
        if not _fact_usable(fact, platform, overrides, superseded):
            continue
        words = sum(1 for k in fact["keywords"] if len(k) >= 2 and k.lower() in low)
        overlap = len(q & _bigrams(fact["topic"] + fact["fact"]))
        score = 6 * words + overlap
        if score >= 4:
            scored.append((-score, i, fact))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [
        compact_fact(f, today=today, override=overrides.get(f["id"])) for _, _, f in scored[:limit]
    ]

"""Session plan: knowledge selection, program post-checks and mapping to legacy plan fields."""

from __future__ import annotations

import re
from copy import deepcopy

from .planning import ROLE_TITLES
from .prelive_ops import (
    GIVE_WORD,
    PERFORM_WORD,
    chinese_digits,
    clock_minutes,
    low_mood,
    negative,
    no_giveaway,
    no_performance,
    parse_minutes,
    performing,
    planned_minutes,
    positive,
)

PLACEHOLDER = re.compile(r"\{[^}]{0,20}\}|｛[^｝]{0,20}｝|XXX|xxx|某某|〔[^〕]{0,20}〕")


def chat_only(slots):
    """No talent block tonight: nothing said, "没有才艺", or only chat items ("聊天为主")."""
    return not performing(slots)


DAY = 24 * 60


def clock_text(minutes):
    minutes %= 24 * 60
    return f"{minutes // 60}:{minutes % 60:02d}"


def taboo_key(value):
    return re.sub(
        r"^(?:别聊|不聊|不要聊|不提|别提|避开|不想聊|少提|别问|不问)", "", str(value)
    ).strip("的了 ")


BASE_TOPICS = ("KB2-029", "KB2-001", "KB2-026")
KNOWLEDGE_CHARS = 2600
KNOWLEDGE_TOTAL = 11000
ROLE_TO_LEGACY = {
    "welcome": "welcome",
    "chat": "chat",
    "topic": "topic",
    "performance": "performance",
    "pk": "chat",
    "guest": "chat",
    "giveaway": "chat",
    "closing": "closing",
}
SCRIPT_KINDS = ("opening", "hooks", "guide_follow_gift", "pk_vote", "closing")
SPLIT = re.compile(r"[、，,；;/／\s]+|和|还有|以及")
TABOO_NONE = re.compile(
    r"^(?:没有|无|没|都行|随便|不用|都可以|无所谓|没什么|没啥|都没有|没有要避开的)$"
)


def knowledge_topics(slots):
    ids = list(BASE_TOPICS)
    if positive(slots.get("pk")):
        ids += ["KB2-017", "KB2-018", "KB2-019"]
    if positive(slots.get("guests")):
        ids.append("KB2-020")
    if low_mood(slots):
        ids.append("KB2-035")
    return list(dict.fromkeys(ids))


def knowledge_context(reader, slots):
    """[{id,title,text}] trimmed to the per-topic and total budgets; [] without a library."""
    if reader is None:
        return []
    result, total = [], 0
    for topic_id in knowledge_topics(slots):
        try:
            topic = reader.topic(topic_id)
        except Exception:
            continue
        text = topic["text"][:KNOWLEDGE_CHARS]
        if total + len(text) > KNOWLEDGE_TOTAL:
            text = text[: max(0, KNOWLEDGE_TOTAL - total)]
        if not text:
            break
        total += len(text)
        result.append({"id": topic_id, "title": topic.get("title", ""), "text": text})
    return result


def taboo_terms(values):
    terms = []
    for value in values or []:
        for part in SPLIT.split(str(value)):
            part = re.sub(
                r"^(?:也|还|再|就)?(?:别聊|不聊|不要聊|不提|别提|不要提|避开|不想聊|不想提|别问|不想问|别再提)",
                "",
                part.strip(),
            )
            part = part.strip("的了")
            if len(part) >= 2 and not TABOO_NONE.match(part):
                terms.append(part)
    return list(dict.fromkeys(terms))


def slot_taboos(slots):
    value = slots.get("taboos")
    if not value or negative(value):
        return []
    return [value]


# ------------------------------------------------------------ hard constraints
# What the streamer said "no" to is a hard constraint: the chat stops asking about it, the plan
# never contains it, and the confirmed record carries it for live advice
# (documents kind='plan' → session_plan.constraints).

CONSTRAINTS_VERSION = 1
PERFORMANCE_TERMS = ("唱", "歌", "点歌", "表演", "才艺", "跳舞", "舞蹈", "演奏", "乐器", "喊麦")
GIVEAWAY_TERMS = ("福袋", "抽奖", "福利", "红包", "宠粉")
PK_TERMS = ("PK", "对战")
GUEST_TERMS = ("连麦", "嘉宾")
AVOID_SAID = re.compile(
    r"(?:别|不想|不要|不许|别再)(?:聊|提(?![前醒示供高升交])|问(?!大家|观众|你们))(?:到|起)?(?:我的|我)?([^\s，。,！!？?、；;]{2,8})"
)
NOTES = {
    "no_performance": "主播说今晚没有才艺：不安排唱歌、表演、点歌",
    "no_giveaway": "主播说今晚不发福利：不提福袋、福利、红包、抽奖",
    "no_pk": "今晚没有 PK：不提 PK",
    "no_guest": "今晚没有连麦或嘉宾：不提连麦、嘉宾",
}


NOT_A_TOPIC = re.compile(r"^(?:天|太|了|啥|什么|这|那|很|多|你|我|他|她)")


def avoid_topics(slots, transcript=""):
    said = [
        m.group(1)
        for m in AVOID_SAID.finditer(str(transcript or ""))
        if not NOT_A_TOPIC.match(m.group(1))
    ]
    values = slot_taboos(slots) + said
    return taboo_terms(values)[:10]


def plan_constraints(slots, transcript=""):
    """Structured hard constraints from the slots (and the streamer's own words)."""
    # A blanket "没有特别安排" is looked back on once (activity_confirm) before it counts.
    looking_back = bool(slots.get("activity_blanket")) and not slots.get("activity_confirm")
    flags = {
        "no_performance": no_performance(slots, transcript),
        "no_giveaway": no_giveaway(slots, transcript) and not looking_back,
        "no_pk": negative(slots.get("pk")) and not looking_back,
        "no_guest": negative(slots.get("guests")) and not looking_back,
    }
    # The streamer's own words may use a term ("聊聊最近听的歌", PK 赌注"输了唱一首"): allowed.
    own = " ".join(
        str(slots.get(k) or "")
        for k in ("topics", "highlights", "new_content", "pk_stakes", "pk_opponent")
    )
    guest_terms = GUEST_TERMS
    if positive(slots.get("pk")):
        guest_terms = tuple(w for w in GUEST_TERMS if w != "连麦")  # 抖音 PK 本身就是连麦PK
    terms = []
    for flag, words in (
        ("no_performance", PERFORMANCE_TERMS),
        ("no_giveaway", GIVEAWAY_TERMS),
        ("no_pk", PK_TERMS),
        ("no_guest", guest_terms),
    ):
        if flags[flag]:
            terms += [w for w in words if w not in own]
    topics = avoid_topics(slots, transcript)
    notes = [NOTES[k] for k, on in flags.items() if on]
    if topics:
        notes.append("主播不想聊：" + "、".join(topics))
    return {
        "version": CONSTRAINTS_VERSION,
        **flags,
        "avoid_topics": topics,
        "blocked_terms": list(dict.fromkeys(terms + topics)),
        "notes": notes,
    }


def constraint_hit(text, constraints, allowed=""):
    """The first blocked term in text (terms present in `allowed` are ignored), or None."""
    text = str(text or "")
    lowered = text.lower()
    for term in (constraints or {}).get("blocked_terms") or []:
        if term in allowed:
            continue
        if (term.lower() in lowered) if term.isascii() else (term in text):
            return term
    return None


NEGATED = re.compile(
    r"(?:没有|没|不用|不会|不想|不要|不|别|无需|也不|也别)(?:什么|啥|要|想|再|准备|安排|发|搞)?"
    r"(?:才艺|唱歌|唱了|唱|表演|节目|福袋|福利|红包|抽奖|PK|pk|连麦|嘉宾|聊|提|问)"
    r"[^\s，。,！!？?、～~]{0,6}"
)


def strip_negations(text):
    """Drop the "没才艺 / 不发福利 / 不聊X" parts: echoing a "no" is fine, asking again is not."""
    return NEGATED.sub("", str(text or ""))


def lift_constraints(slots, text):
    """A revision that asks for a show / a 福袋 ("加个唱歌环节") lifts that "no"."""
    result = dict(slots)
    request = strip_negations(text)
    if PERFORM_WORD.search(request) and not performing(result):
        result["talents"] = str(text).strip()[:100]
    if GIVE_WORD.search(request) and not positive(result.get("giveaway")):
        result["giveaway"] = str(text).strip()[:100]
    return result


def plan_strings(plan, blocks=None):
    """Every text in the plan (or in the given provenance blocks)."""
    out = []

    def walk(value):
        if isinstance(value, str):
            out.append(value)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    if blocks is None:
        walk(plan)
    else:
        for name in blocks:
            walk(get_block(plan, name))
    return out


FALLBACK_LINES = {
    "opening": ["欢迎刚进来的朋友，今晚就陪大家好好聊聊天，想聊什么直接打在公屏上～"],
    "hooks": ["今天过得怎么样？在公屏扣个1，我挨个回你们～"],
    "closing": ["今晚就先到这儿啦，谢谢大家陪我聊天，下次开播见～"],
}
CHAT_TITLE = "聊天互动"


def enforce_constraints(plan, constraints, keep=()):
    """Remove everything that breaks a hard constraint. Returns issues.

    Pinned activity blocks / nodes (times the streamer said) are never removed, and `keep`
    holds texts the streamer wrote by hand: those stay too.
    """
    from .prelive_ops_facts import ACTIVITIES

    issues = []
    if not (constraints or {}).get("blocked_terms"):
        return issues
    keep = set(keep or ())

    def hit(text, where):
        if text in keep:
            return None
        term = constraint_hit(text, constraints)
        if term:
            issues.append({"kind": "constraint", "where": where, "term": term})
        return term

    scripts = plan.setdefault("scripts", {})
    for kind in SCRIPT_KINDS:
        lines = list(scripts.get(kind) or [])
        kept = [x for x in lines if not hit(x, f"scripts.{kind}")]
        if lines and not kept and kind in FALLBACK_LINES:
            kept = list(FALLBACK_LINES[kind])
        scripts[kind] = kept
    for item in plan.get("rhythm") or []:
        if item.get("pinned"):
            continue
        if (item["role"] == "performance" and constraints.get("no_performance")) or (
            item["role"] == "giveaway" and constraints.get("no_giveaway") and not item.get("pinned")
        ):
            issues.append({"kind": "constraint", "where": item.get("title"), "fix": "role_chat"})
            item["role"] = "chat"
        if hit(item.get("title"), "rhythm.title"):
            item["title"] = CHAT_TITLE
        item["actions"] = [a for a in item.get("actions") or [] if not hit(a, "rhythm")]
        if hit(item.get("goal"), "rhythm.goal"):
            item["goal"] = item["title"]
    reminders = plan.setdefault("reminders", {"key_users": [], "taboos": [], "nodes": []})
    reminders["key_users"] = [
        {**u, "how": ""} if hit(u.get("how"), "key_users") else u
        for u in reminders.get("key_users") or []
    ]
    pinned = {r["role"] for r in plan.get("rhythm") or [] if r.get("pinned")}
    nodes = []
    for node in reminders.get("nodes") or []:
        if not hit(node.get("text"), "nodes"):
            nodes.append(node)
        elif node.get("kind") in pinned:
            nodes.append({**node, "text": ACTIVITIES[node["kind"]][4]})  # time stays, text plain
    reminders["nodes"] = nodes
    mindset = plan.setdefault("mindset", {"mode": "steady", "advice": [], "relief_lines": []})
    for key in ("advice", "relief_lines"):
        mindset[key] = [x for x in mindset.get(key) or [] if not hit(x, f"mindset.{key}")]
    if hit(plan.get("summary"), "summary"):
        plan["summary"] = "；".join(
            f"{r['title']}（{r['start_min']}–{r['end_min']}分钟）" for r in plan["rhythm"][:4]
        )
    return issues


def _said(name, transcript):
    name = str(name or "").strip()
    return len(name) >= 1 and name.lower() in transcript.lower()


def post_check(plan, slots, transcript, banned_entries, keep=()):
    """Program checks after generation. Returns (clean plan dict, issues list).

    - banned words (existing live judgement) remove the offending line;
    - rhythm is sorted, clipped to the planned duration and made non-overlapping;
    - key users / PK opponent must come from the conversation;
    - script lines must not touch today's taboo topics.
    """
    from .live_knowledge import banned_decision

    plan = deepcopy(plan)
    issues = []
    duration = planned_minutes(slots)
    reminders = plan.setdefault("reminders", {"key_users": [], "taboos": [], "nodes": []})
    taboos = list(dict.fromkeys([*(reminders.get("taboos") or []), *slot_taboos(slots)]))
    seen_taboos, unique = set(), []
    for taboo in taboos:
        key = taboo_key(taboo)
        if key and key not in seen_taboos:
            seen_taboos.add(key)
            unique.append(taboo)
    reminders["taboos"] = unique[:10]
    terms = taboo_terms(reminders["taboos"])

    def acceptable(text, where):
        if PLACEHOLDER.search(str(text)):
            issues.append({"kind": "placeholder", "where": where})
            return False
        if banned_entries:
            decision, hits = banned_decision(text, banned_entries)
            if decision == "drop":
                issues.append(
                    {"kind": "banned", "where": where, "words": [h["word"] for h in hits]}
                )
                return False
        hit = next((t for t in terms if t in text), None)
        if hit:
            issues.append({"kind": "taboo", "where": where, "term": hit})
            return False
        return True

    scripts = plan.setdefault("scripts", {})
    for kind in SCRIPT_KINDS:
        lines = [str(x).strip() for x in scripts.get(kind) or [] if str(x).strip()]
        scripts[kind] = [x for x in lines if acceptable(x, f"scripts.{kind}")][:5]
    if not positive(slots.get("pk")):
        scripts["pk_vote"] = []

    rhythm = sorted(plan.get("rhythm") or [], key=lambda r: (r["start_min"], r["end_min"]))
    cleaned, cursor = [], 0
    for item in rhythm:
        start = max(item["start_min"], cursor)
        end = min(item["end_min"], duration)
        if end <= start:
            issues.append({"kind": "rhythm", "where": item.get("title"), "fix": "dropped"})
            continue
        if (start, end) != (item["start_min"], item["end_min"]):
            issues.append({"kind": "rhythm", "where": item.get("title"), "fix": "clipped"})
        item = {**item, "start_min": start, "end_min": end}
        item["actions"] = [a for a in item.get("actions") or [] if acceptable(a, "rhythm")]
        if item.get("goal") and not acceptable(item["goal"], "rhythm.goal"):
            item["goal"] = ""
        cleaned.append(item)
        cursor = end
    for item in cleaned:
        if item["role"] == "performance" and chat_only(slots):
            item["role"] = "chat"  # "聊天为主": no performance block
            issues.append({"kind": "rhythm", "where": item.get("title"), "fix": "chat_only"})
        if not item.get("goal"):
            item["goal"] = item.get("title", "")
    plan["rhythm"] = cleaned

    kept = []
    for user in reminders.get("key_users") or []:
        if _said(user.get("nickname"), transcript):
            if user.get("how") and not acceptable(user["how"], "key_users"):
                user = {**user, "how": ""}
            kept.append(user)
        else:
            issues.append({"kind": "invented", "where": "key_users", "name": user.get("nickname")})
    reminders["key_users"] = kept

    nodes = []
    for node in reminders.get("nodes") or []:
        if node["at_min"] > duration:
            issues.append({"kind": "rhythm", "where": node.get("text"), "fix": "node_dropped"})
            continue
        if not acceptable(node["text"], "nodes"):
            continue
        nodes.append(node)
    reminders["nodes"] = sorted(nodes, key=lambda n: n["at_min"])
    # Program-guaranteed facts: activity blocks/nodes at the stated times, goal, no invention.
    from . import prelive_ops_facts

    issues += prelive_ops_facts.apply(plan, slots, transcript, keep)
    start = clock_minutes(slots.get("start_time"))
    if start is not None:
        for node in reminders["nodes"]:
            node["clock"] = clock_text(start + node["at_min"])

    opponent = slots.get("pk_opponent")
    if opponent and not negative(opponent) and not _said(opponent, transcript):
        issues.append({"kind": "invented", "where": "pk_opponent", "name": opponent})

    mindset = plan.setdefault("mindset", {"mode": "steady", "advice": [], "relief_lines": []})
    if low_mood(slots) and mindset.get("mode") == "push":
        mindset["mode"] = "soothe"
        issues.append({"kind": "mindset", "fix": "push_to_soothe"})
    for key in ("advice", "relief_lines"):
        mindset[key] = [x for x in mindset.get(key) or [] if acceptable(x, f"mindset.{key}")]
    if not plan.get("summary") or not acceptable(plan["summary"], "summary"):
        plan["summary"] = "；".join(
            f"{r['title']}（{r['start_min']}–{r['end_min']}分钟）" for r in plan["rhythm"][:4]
        )
    issues += comply(plan)
    # Last: nothing the streamer ruled out survives (also lines the program itself added),
    # then compliance again (a removed line may have carried the minors reminder).
    issues += enforce_constraints(plan, plan_constraints(slots, transcript), keep)
    issues += comply(plan)
    # P-1: every start / end time the streamer reads comes from the program's one length.
    issues += enforce_times(plan, slots, keep)
    # A removed timed / off-platform line may have been a support line: top them up, re-check.
    issues += comply(plan)
    issues += prelive_ops_facts.enforce_goal(plan, slots, keep)
    issues += comply(plan)
    for problem in prelive_ops_facts.timeline_check(plan, slots):
        issues.append({"kind": "timeline", "where": problem})  # should never happen
    plan["duration_minutes"] = duration
    return plan, issues


# ------------------------------------------------------------------ time facts (P-1)
# The model used to write its own "10点50分收尾" into the summary while the rhythm ran on
# another length. Now the program writes the times line of the summary, and every clock or
# stream length the model wrote elsewhere is checked against the planned start and length.

PERIOD = r"(?:凌晨|半夜|晚上|下午|上午|早上|中午)"
ARABIC_CLOCK = re.compile(
    rf"(?<![\d.第]){PERIOD}?\s*\d{{1,2}}\s*(?:[:：]\s*\d{{2}}|点(?:\s*(?:\d{{1,2}}\s*分?|半|钟))?)"
)
CN_HOUR = r"(?:十[一二]?|[一二两三四五六七八九])"
CN_MINUTE = r"(?:半|钟|[一二三四五]十[一二三四五六七八九]?分?|\d{1,2}分?)"
# Chinese clocks need a sign they are clocks: "一点 / 两点建议 / 三点小技巧" are not times.
CN_CLOCK = re.compile(
    rf"(?<!第){PERIOD}\s*{CN_HOUR}点{CN_MINUTE}?"
    rf"|(?<![第一二两三四五六七八九十]){CN_HOUR}点{CN_MINUTE}"
    rf"|(?<![第一二两三四五六七八九十]){CN_HOUR}点(?=\s*(?:开|下播|PK|pk|收尾|结束|准时|左右|整|见|发|上麦|前|后|以后|之前|就))"
)
# "3点建议" / "第2点" / "100点人气" are counts, not clocks.
NOT_CLOCK_AFTER = re.compile(
    r"\s*(?:建议|技巧|注意|小|要|心得|理由|好处|原因|内容|亮|赞|经验|想法)"
)
STREAM_LENGTH = re.compile(
    r"(?:\d+(?:\.\d+)?|[一二两三四五六七八九十]+)\s*个?\s*多?\s*半?\s*个?\s*(?:小时|钟头)"
    r"(?:\s*\d{1,2}\s*分钟?)?"
)
TIME_SPLIT = re.compile(r"(?<=[。；;，,！!？?])")


def length_text(minutes):
    hours, rest = divmod(int(minutes), 60)
    if not hours:
        return f"{rest} 分钟"
    return f"{hours} 小时" + (f" {rest} 分钟" if rest else "")


def clock_mentions(text):
    """[(matched text, minutes after midnight)] for each clock in the text."""
    text = str(text or "")
    found = []
    for pattern in (ARABIC_CLOCK, CN_CLOCK):
        for match in pattern.finditer(text):
            if any(match.start() < end and start < match.end() for start, end, *_ in found):
                continue
            if NOT_CLOCK_AFTER.match(text, match.end()):
                continue
            value = clock_minutes(chinese_digits(match.group(0)))
            if value is not None:
                found.append((match.start(), match.end(), match.group(0), value))
    return [(word, value) for _s, _e, word, value in sorted(found)]


WHOLE_BEFORE = re.compile(r"(?:播|陪大家|陪你们|陪你|直播|整场|一共|总共)\s*$")
NOT_WHOLE_BEFORE = re.compile(r"已经|了|前|第|后|再|每|开播")
NOT_WHOLE_AFTER = re.compile(r"^\s*(?:后|以后|之后|左右开|的时候|前)")


def length_mentions(text, whole_only=False):
    """Hour lengths in a text ("播3个小时" → 180); whole_only: only ones that are the stream's
    own length ("今晚播3个小时"), not "已经直播一个小时" / "前一个小时先聊天"."""
    text = str(text or "")
    out = []
    for match in STREAM_LENGTH.finditer(text):
        minutes = parse_minutes(match.group(0))
        if not minutes:
            continue
        before = text[max(0, match.start() - 6) : match.start()]
        whole = (
            bool(WHOLE_BEFORE.search(before))
            and not NOT_WHOLE_BEFORE.search(before)
            and not NOT_WHOLE_AFTER.search(text[match.end() :])
        )
        if whole or not whole_only:
            out.append(minutes)
    return out


def stream_offset(clock, start, duration):
    """Minutes after the start a said clock means (12点 may be noon or midnight); None outside."""
    for shift in (0, 720, -720):
        offset = (clock + shift - start) % DAY
        if offset <= duration:
            return offset
    return None


def near(word, text, words):
    """The clock is said together with one of words ("11点下播" / "播到11点")."""
    w = re.escape(word)
    return bool(
        re.search(rf"{w}[^，,。；;]{{0,4}}(?:{words})", text)
        or re.search(rf"(?:{words})[^，,。；;]{{0,4}}{w}", text)
    )


def time_problem(text, start, duration, window=None, closing_at=None, tolerance=5):
    """Why a text's times do not fit the program's timeline, or None when they fit."""
    text = str(text or "")
    for minutes in length_mentions(text, whole_only=True):
        if minutes != duration:
            return f"length_{minutes}_not_{duration}"
    clocks = clock_mentions(text)
    if not clocks:
        return None
    if start is None:
        return "clock_without_start"  # no start time said: the model cannot know any clock
    low, high = window if window else (0, duration)
    for word, clock in clocks:
        offset = stream_offset(clock, start, duration)
        if offset is None or not (low - tolerance <= offset <= high + tolerance):
            return f"clock_{word}_outside"
        if near(word, text, "下播|播到|结束|散场|说晚安") and abs(offset - duration) > tolerance:
            return f"end_{word}_not_{duration}"
        if (
            closing_at is not None
            and near(word, text, "收尾")
            and abs(offset - closing_at) > tolerance
            and abs(offset - duration) > tolerance
        ):
            return f"closing_{word}_not_{closing_at}"
    return None


def times_line(plan, slots):
    """The summary's first sentence, written by the program from start + length + rhythm."""
    duration = planned_minutes(slots)
    start = clock_minutes(slots.get("start_time"))
    closing = next(
        (b for b in reversed(plan.get("rhythm") or []) if b.get("role") == "closing"), None
    )
    parts = []
    if start is not None:
        parts.append(f"{clock_text(start)} 开播")
    parts.append(f"播 {length_text(duration)}")
    if start is not None:
        names = {"pk": "PK", "guest": "嘉宾连麦", "giveaway": "发福袋"}
        parts += [
            f"{clock_text(start + b['start_min'])} {names[b['role']]}"
            for b in plan.get("rhythm") or []
            if b.get("pinned") and b.get("role") in names
        ]
    if closing and closing["start_min"] > 0:
        at = closing["start_min"]
        parts.append(
            f"{clock_text(start + at)} 开始收尾"
            if start is not None
            else f"最后 {duration - at} 分钟收尾"
        )
    if start is not None:
        parts.append(f"{clock_text(start + duration)} 下播")
    return "今晚" + "，".join(parts) + "。"


TIMES_LINE = re.compile(r"^今晚(?:\d{1,2}:\d{2} 开播，)?播 [^。]*。")


def enforce_times(plan, slots, keep=()):
    """Program times in the summary; model clocks / lengths that disagree are removed."""
    issues = []
    keep = set(keep or ())
    duration = planned_minutes(slots)
    start = clock_minutes(slots.get("start_time"))
    rhythm = plan.get("rhythm") or []
    closing = next((b for b in reversed(rhythm) if b.get("role") == "closing"), None)
    closing_at = closing["start_min"] if closing else None

    def fits(text, where, window=None):
        if text in keep:
            return True
        problem = time_problem(text, start, duration, window, closing_at)
        if problem:
            issues.append({"kind": "time", "where": where, "fix": problem})
        return problem is None

    for block in rhythm:
        title = str(block.get("title") or "")
        if title not in keep and (clock_mentions(title) or length_mentions(title, whole_only=True)):
            for word, _clock in clock_mentions(title):
                title = title.replace(word, "")
            title = title.strip(" ：:·-—（）()")
            issues.append({"kind": "time", "where": "rhythm.title", "fix": "times_removed"})
            block["title"] = (
                title
                if len(title) >= 2 and not time_problem(title, start, duration)
                else CHAT_TITLE
            )
        # Goal and actions may look ahead ("预告一下：10点PK"): checked against the whole stream.
        if block.get("goal") and not fits(block["goal"], "rhythm.goal"):
            block["goal"] = block["title"]
        block["actions"] = [a for a in block.get("actions") or [] if fits(a, "rhythm")]
    summary = str(plan.get("summary") or "")
    if summary and summary in keep:
        # The streamer's own words stay; only the program's times line is brought up to date.
        if TIMES_LINE.match(summary):
            plan["summary"] = TIMES_LINE.sub(times_line(plan, slots), summary, count=1)[:300]
    else:
        body = TIMES_LINE.sub("", summary.strip())
        clauses = [c for c in TIME_SPLIT.split(body) if c.strip()]
        kept = [
            c
            for c in clauses
            if not clock_mentions(c)
            and not length_mentions(c)
            and not re.search(r"\d+\s*[–-]\s*\d+\s*分钟", c)
        ]
        if len(kept) != len(clauses):
            issues.append({"kind": "time", "where": "summary", "fix": "model_times_removed"})
        rest = "".join(kept).strip().lstrip("，,；;。")
        if rest and rest[-1] in "，,；;":
            rest = rest[:-1] + "。"
        if not rest:
            rest = "→".join(b.get("title", "") for b in rhythm[:5] if b.get("title"))
            rest = rest + "。" if rest else ""
        plan["summary"] = (times_line(plan, slots) + rest)[:300]
    scripts = plan.get("scripts") or {}
    for kind in SCRIPT_KINDS:
        lines = list(scripts.get(kind) or [])
        kept_lines = [x for x in lines if fits(x, f"scripts.{kind}")]
        if lines and not kept_lines and kind in FALLBACK_LINES:
            kept_lines = list(FALLBACK_LINES[kind])
        scripts[kind] = kept_lines
    reminders = plan.get("reminders") or {}
    for node in reminders.get("nodes") or []:
        at = node.get("at_min", 0)
        if node.get("text") and not fits(node["text"], "nodes", (at, at)):
            text = node["text"]
            for word, _clock in clock_mentions(text):
                text = text.replace(word, "")
            node["text"] = STREAM_LENGTH.sub("", text).strip(" ，,：:") or "到点提醒"
    reminders["key_users"] = [
        {**u, "how": ""} if u.get("how") and not fits(u["how"], "key_users") else u
        for u in reminders.get("key_users") or []
    ]
    # Mindset advice is about the streamer, not the timeline ("一点半前睡"): left alone.
    return issues


def needs_repair(plan):
    scripts = plan.get("scripts") or {}
    return not plan.get("rhythm") or not scripts.get("opening") or not scripts.get("closing")


def legacy_fields(plan, slots, current):
    """Map a confirmed session plan back onto the legacy plan fields readers still use."""
    talents_text = "、".join(performing(slots))
    has_talent = bool(talents_text)
    segments = []
    for item in plan.get("rhythm") or []:
        role = ROLE_TO_LEGACY[item["role"]]
        if role == "performance" and not has_talent:
            role = "chat"
        minutes = max(1, min(180, item["end_min"] - item["start_min"]))
        if segments and segments[-1]["role"] == role:
            segments[-1]["minutes"] = min(180, segments[-1]["minutes"] + minutes)
        else:
            segments.append({"role": role, "title": ROLE_TITLES[role], "minutes": minutes})
    lines = [plan.get("summary") or ""]
    for item in plan.get("rhythm") or []:
        lines.append(
            f"{item['start_min']}–{item['end_min']}分钟 {item['title']}：{item.get('goal', '')}"
        )
    tonight = "\n".join(x for x in lines if x).strip()[:10000] or "按本场执行方案进行"
    return {
        "has_talent": has_talent,
        "talents": ["其他"] if has_talent else [],
        "other_talent": talents_text[:100] if has_talent else "",
        "tonight": tonight,
        "boundaries": "；".join((plan.get("reminders") or {}).get("taboos") or [])[:2000],
        "tone": current.get("tone") or "自然聊天",
        "topic_ids": list(current.get("topic_ids") or []),
        "segments": segments[:12]
        or [
            {**seg, "role": "chat", "title": ROLE_TITLES["chat"]}
            if seg.get("role") == "performance" and not has_talent
            else seg
            for seg in deepcopy(current.get("segments") or [])
        ],
    }


# ------------------------------------------------------------- block provenance

BLOCKS = {
    "summary": "一句话概括",
    "rhythm": "节奏表",
    "scripts.opening": "开场话术",
    "scripts.hooks": "互动钩子",
    "scripts.guide_follow_gift": "引导关注和打赏",
    "scripts.pk_vote": "PK 拉票",
    "scripts.closing": "收尾预告",
    "reminders.key_users": "重点用户接待",
    "reminders.taboos": "禁聊话题",
    "reminders.nodes": "提醒节点",
    "mindset": "心态建议",
}


def get_block(plan, name):
    value = plan
    for part in name.split("."):
        value = (value or {}).get(part)
    return deepcopy(value)


def set_block(plan, name, value):
    *parents, last = name.split(".")
    target = plan
    for part in parents:
        target = target.setdefault(part, {})
    target[last] = deepcopy(value)


def initial_meta(at):
    return {name: {"origin": "ai", "at": at} for name in BLOCKS}


def mark_manual(old, new, meta, at):
    """Blocks the streamer edited by hand become origin=manual (chat revisions keep them)."""
    meta = deepcopy(meta or initial_meta(at))
    changed = [name for name in BLOCKS if get_block(old, name) != get_block(new, name)]
    for name in changed:
        meta[name] = {"origin": "manual", "at": at}
    return meta, changed


def merge_revision(old, revised, meta, at):
    """Apply a chat revision; hand-edited blocks are never overwritten.

    Returns (plan, meta, change).
    """
    meta = deepcopy(meta or initial_meta(at))
    plan = deepcopy(revised)
    kept = []
    for name in BLOCKS:
        if meta.get(name, {}).get("origin") == "manual":
            if get_block(revised, name) != get_block(old, name):
                kept.append(name)
            set_block(plan, name, get_block(old, name))
    changed = [name for name in BLOCKS if get_block(old, name) != get_block(plan, name)]
    for name in changed:
        meta[name] = {"origin": "chat", "at": at}
    untouched = [name for name in BLOCKS if name not in changed]
    labels = [BLOCKS[n] for n in changed]
    summary = ("改了：" + "、".join(labels) + "。") if labels else "这次没有需要改的地方。"
    if kept:
        summary += "你亲手改过的" + "、".join(BLOCKS[n] for n in kept) + "保持不变。"
    if labels and untouched:
        summary += "其它部分没动。"
    return plan, meta, {"changed": changed, "kept_manual": kept, "summary": summary, "at": at}


# ------------------------------------------------------------------ compliance

# Platform red line (抖音/快手): no moving viewers or money off the platform.
OFFSITE = re.compile(
    r"微信|威信|v信|(?<![a-z])(?:vx|wx|qq)(?![a-z])|支付宝|二维码|私下|转账|站外|线下交易|加我(?:好友|v)",
    re.I,
)
MEDICAL = re.compile(r"吃药|用药|药物|药片|服用|治疗|诊断|处方|偏方|打针|输液|消炎|含片|润喉药")
MINOR_LINE = "未成年的宝宝不要送礼物哦，陪着聊天我就很开心啦～"
MINOR = re.compile(r"未成年")


def comply(plan):
    """Program compliance: 平台福袋 wording, minors reminder, no medical advice."""
    issues = []

    def fix(text):
        return str(text).replace("抽奖", "福袋").replace("福袋福袋", "福袋")

    scripts = plan.get("scripts") or {}
    for kind in SCRIPT_KINDS:
        lines = [fix(x) for x in scripts.get(kind) or []]
        kept = [x for x in lines if not MEDICAL.search(x)]
        if len(kept) != len(lines):
            issues.append({"kind": "medical", "where": f"scripts.{kind}"})
        clean = [x for x in kept if not OFFSITE.search(x)]
        if len(clean) != len(kept):
            issues.append({"kind": "offsite", "where": f"scripts.{kind}"})
        scripts[kind] = clean
    gifts = scripts.get("guide_follow_gift") or []
    if gifts and not any(MINOR.search(x) for x in gifts):
        scripts["guide_follow_gift"] = [*gifts[:4], MINOR_LINE]
        issues.append({"kind": "compliance", "fix": "minor_reminder_added"})
    for item in plan.get("rhythm") or []:
        item["title"] = fix(item.get("title", ""))
        item["goal"] = fix(item.get("goal", ""))
        item["actions"] = [
            fix(a)
            for a in item.get("actions") or []
            if not MEDICAL.search(a) and not OFFSITE.search(a)
        ]
    for node in (plan.get("reminders") or {}).get("nodes") or []:
        node["text"] = fix(node["text"])
    mindset = plan.get("mindset") or {}
    for key in ("advice", "relief_lines"):
        lines = mindset.get(key) or []
        kept = [x for x in lines if not MEDICAL.search(x)]
        if len(kept) != len(lines):
            issues.append({"kind": "medical", "where": f"mindset.{key}"})
        mindset[key] = kept
    if plan.get("summary"):
        plan["summary"] = fix(plan["summary"])
    return issues

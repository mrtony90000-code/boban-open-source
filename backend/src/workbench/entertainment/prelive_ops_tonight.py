# ruff: noqa: E501  (Chinese prompt text)
"""Prelive ops 「今晚卡」 (chose design A): rows, prefill, defaults, hearing.

The card replaces the question-by-question chat as the default way to prepare a show:

- it opens prefilled from the last confirmed plan and the portrait, each value marked with
  where it came from (上一场 / 画像); what changes every night (状态, PK/连麦, 福袋) is never
  carried over and is flagged for one tap;
- rows open and close on the page as the streamer taps (no model call);
- "说一句" lets the AI split one sentence into the card (one model call, same relevance
  backstop as the chat: prelive_ops_answer.grounded);
- 「就这样，出方案」 fills what is still empty with the defaults written under the button;
  what has no default stays 待定 in the plan;
- a live started without any plan gets one made from the same card in the background.

The old chat stays as the fallback: settings ``prelive_ops_mode`` = "card" (default) | "chat".
No I/O here.
"""

from __future__ import annotations

import re

from pydantic import Field

from .prelive_ops import (
    DEFAULT_OPTIONS,
    PERSONA_RULES,
    SLOT_NAMES,
    SLOTS,
    StrictModel,
    negative,
    positive,
)

MODE_KEY = "prelive_ops_mode"
MODES = ("card", "chat")


def mode_from(settings):
    value = (settings or {}).get(MODE_KEY, "card")
    return value if value in MODES else "card"


# Never carried over from the last show: they are asked every night (tap once to confirm).
CHANGES_EACH_NIGHT = ("mood", "pk", "guests", "giveaway")
# Carried over from the last confirmed plan when it said them.
CARRIED = (
    "start_time",
    "duration_minutes",
    "end_time",
    "talents",
    "highlights",
    "goal",
    "key_users",
    "taboos",
)
# What 「就这样，出方案」 uses for an item nobody filled (said under the button).
# Nightly items nobody touched are "not mentioned": the plan arranges none, but it is never a
# "no" the streamer said (no hard constraint, nothing blocked during the live).
NOT_MENTIONED = "今晚未提"
DEFAULTS = {
    "mood": "还行",
    "pk": NOT_MENTIONED,
    "guests": NOT_MENTIONED,
    "giveaway": NOT_MENTIONED,
    "start_time": "现在就播",
    "duration_minutes": "2小时",
    "goal": "唠嗑放松",
}
DEFAULT_NOTES = {
    "mood": "状态按「还行」",
    # "not arranged", not "no": nothing is ruled out during the live
    "pk": "今晚不安排 PK",
    "guests": "不安排连麦",
    "giveaway": "不安排福袋",
    "start_time": "现在就播",
    "duration_minutes": "播 2 小时",
    "goal": "目标唠嗑放松",
}

RANDOM = "随机匹配"
# The 「PK 或连麦」 row: what each option writes into the pk / guests slots.
ACTIVITY_WRITES = {
    "没有": {"pk": "没有PK", "guests": "没有连麦"},
    "有PK": {"pk": "有PK"},
    "有连麦/嘉宾": {"guests": "有连麦"},
    "还没定": {"pk": "还没定", "guests": "还没定"},
}


def _row(slot, label, options=None, **extra):
    return {
        "slot": slot,
        "label": label,
        "options": list(options if options is not None else DEFAULT_OPTIONS.get(slot, [])),
        "multi": False,
        "optional": False,
        "changes": slot in CHANGES_EACH_NIGHT,
        "custom": None,
        "show_if": None,
        "group": "main",
        "writes": None,
        **extra,
    }


# One row = one question with its own options (#9: no merged questions). show_if names
# the row a follow-up hangs off; the page opens and closes them as the streamer taps.
ROWS = [
    _row("mood", "今天状态", ["状态很好", "还行", "有点累", "心情不太好"]),
    _row("start_time", "几点开播", ["8点", "9点", "10点", "现在就播"], custom="写个时间…"),
    _row("duration_minutes", "播多久", ["2小时", "3小时", "4小时", "播完再说"]),
    _row(
        "talents",
        "今晚播什么",
        ["唱歌", "聊天为主", "跳舞", "游戏", "没有才艺"],
        multi=True,
        custom="其他…",
    ),
    _row(
        "highlights",
        "想唱的歌 / 想聊的话题",
        [],
        multi=True,
        optional=True,
        custom="加一个…",
        show_if="talents",
    ),
    # PK and 连麦 on one row (one tap tells both); the page writes the pk / guests slots.
    _row(
        "activity",
        "今晚有 PK 或连麦吗",
        list(ACTIVITY_WRITES),
        multi=True,
        changes=True,
        writes=ACTIVITY_WRITES,
    ),
    _row("pk_opponent", "PK 对手", [RANDOM, "还没定"], custom="写名字…", show_if="pk"),
    _row("pk_time", "几点开打", ["开播1小时后", "10点", "11点", "还没定"], show_if="pk"),
    _row(
        "pk_stakes",
        "惩罚或福利",
        ["有惩罚", "赢了发福袋", "都没有", "还没定"],
        optional=True,
        custom="写一下…",
        show_if="pk_not_random",
    ),
    _row("pk_backers", "大哥助阵", ["有大哥来", "就自己上"], optional=True, show_if="pk"),
    _row(
        "guest_who",
        "嘉宾是谁",
        ["同公会主播", "老朋友", "还没定"],
        custom="写名字…",
        show_if="guests",
    ),
    _row("guest_time", "嘉宾几点上", ["9点半", "10点", "还没定"], show_if="guests"),
    _row("giveaway", "发福袋吗", ["不发", "发福袋", "还没定"]),
    _row("giveaway_time", "福袋几点发", ["开场", "中段", "快下播时"], show_if="giveaway"),
    _row("goal", "本场目标", ["唠嗑放松", "涨粉", "冲打赏", "冲人气"], multi=True),
    _row(
        "key_users",
        "重点接待",
        ["没有特别的"],
        multi=True,
        optional=True,
        custom="写昵称…",
        group="more",
    ),
    _row(
        "taboos",
        "不想聊的",
        ["没有", "别聊感情", "别聊收入"],
        multi=True,
        optional=True,
        custom="写一下…",
        group="more",
    ),
]
# Slots the card may write: its rows, plus pk / guests behind the 「PK 或连麦」 row.
ROW_SLOTS = (*(r["slot"] for r in ROWS if r["slot"] in SLOTS), "pk", "guests", "end_time")


# What the "说一句" model is told each slot's options are (pk / guests behind 「PK 或连麦」).
CARD_OPTIONS = {
    **{r["slot"]: r["options"] for r in ROWS if r["slot"] in SLOTS},
    "pk": ["有PK", "没有PK", "还没定"],
    "guests": ["有连麦", "有嘉宾", "没有连麦", "还没定"],
}


def row_open(row, slots):
    """Whether a follow-up row shows for these values (the page uses the same rule)."""
    cond = row.get("show_if")
    if not cond:
        return True
    if cond == "talents":
        return bool(str(slots.get("talents") or "").strip()) and not negative(slots.get("talents"))
    if cond == "pk_not_random":
        return positive(slots.get("pk")) and RANDOM not in str(slots.get("pk_opponent") or "")
    return positive(slots.get(cond))


def _items(value):
    return [x for x in re.split(r"[、,，]", str(value or "")) if x.strip()]


def _short(value, limit=16):
    text = str(value or "").strip()
    return text if len(text) <= limit else ""


TALENT_HINTS = (
    (re.compile(r"唱|歌"), "唱歌"),
    (re.compile(r"舞|跳"), "跳舞"),
    (re.compile(r"聊|唠|陪伴|情感"), "聊天为主"),
    (re.compile(r"游戏|王者|吃鸡|蛋仔"), "游戏"),
)


def prefill(previous_slots, persona_entries, previous_defaulted=()):
    """Tonight's card before any tap: (slots, sources, hints).

    sources[slot] is "上一场" or "画像"; hints are extra options (last opponent / stakes) that
    are offered but not chosen, since a PK is decided again every night.
    """
    slots, sources = {}, {}
    previous = previous_slots or {}
    skipped = set(previous_defaulted or ())  # last show's defaults were never said
    for slot in CARRIED:
        if slot in skipped:
            continue
        value = str(previous.get(slot) or "").strip()
        if value and not (slot in {"key_users", "taboos"} and negative(value) and len(value) > 8):
            slots[slot] = value[:300]
            sources[slot] = "上一场"
    if not slots.get("talents"):
        found = []
        for entry in persona_entries or []:
            if entry.get("slot") not in {"talent", "topic"}:
                continue
            for pattern, option in TALENT_HINTS:
                if pattern.search(str(entry.get("value") or "")) and option not in found:
                    found.append(option)
        if found:
            slots["talents"] = "、".join(found[:3])
            sources["talents"] = "画像"
    hints = {}
    for slot in ("pk_opponent", "pk_stakes", "guest_who"):
        value = _short(previous.get(slot))
        if value and not negative(value) and value not in {RANDOM, "还没定"}:
            hints[slot] = [f"还是{value}" if slot != "pk_stakes" else value]
    for slot in ("key_users", "taboos"):
        extra = [x for x in _items(previous.get(slot)) if _short(x, 10) and not negative(x)]
        if extra:
            hints[slot] = extra[:4]
    return slots, sources, hints


def with_defaults(slots):
    """「就这样，出方案」: empty items that have a default get it. Returns (slots, defaulted)."""
    result, defaulted = dict(slots), []
    for slot, value in DEFAULTS.items():
        if not str(result.get(slot) or "").strip():
            if slot == "end_time" or (slot == "duration_minutes" and result.get("end_time")):
                continue
            result[slot] = value
            defaulted.append(slot)
    return result, defaulted


# A follow-up row closes when its parent says no: its old values must not ride along.
CHILDREN = {
    "pk": ("pk_opponent", "pk_time", "pk_stakes", "pk_backers"),
    "guests": ("guest_who", "guest_time"),
    "giveaway": ("giveaway_time",),
}


def drop_closed_children(slots):
    """Values behind a closed row are dropped (the page hides the row, the plan must not use
    it): every follow-up of a parent that is not a yes, and the stakes of a random match."""
    result = dict(slots)
    for parent, children in CHILDREN.items():
        if result.get(parent) and not positive(result.get(parent)):
            for child in children:
                result[child] = None
    if RANDOM in str(result.get("pk_opponent") or ""):
        result["pk_stakes"] = None
    return result


def unpicked_defaults(slots):
    """What the button note says: the defaults that would be used right now."""
    return [
        DEFAULT_NOTES[slot]
        for slot in DEFAULTS
        if not str(slots.get(slot) or "").strip()
        and not (slot == "duration_minutes" and slots.get("end_time"))
    ]


def clean_card_slots(values):
    """Values the page sends for the card: known rows only, trimmed strings or None."""
    result = {}
    for slot, value in (values or {}).items():
        if slot not in SLOTS or slot not in ROW_SLOTS:
            continue
        text = str(value).strip()[:300] if value is not None else ""
        result[slot] = text or None
    return result


class CardSlotsRequest(StrictModel):
    expected_version: int = Field(ge=0)
    slots: dict[str, str | None] = Field(max_length=len(SLOT_NAMES))


class HearRequest(StrictModel):
    expected_version: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=500)
    via: str = Field(default="text", pattern="^(text|voice)$")


HEAR_RULES = """主播在「播前准备」页上直接说了一句今晚的安排。只做一件事：把这句话里能对上的信息拆进卡片的槽位，不追问。
1. slot_updates 只写这句话里明确说到的；slot 只能用 card_slots 里的名字。value 尽量照 card_options 里的选项写
   （选项里有的就用选项原话，如 mood=有点累、giveaway=发福袋、giveaway_time=中段、pk_opponent=随机匹配），
   没有合适选项再用主播原意的简短中文（如 pk_stakes=输了做俯卧撑、key_users=老周）。
   一句话里带了多个信息就全部拆出来，例：
   “今晚10点和小雨PK，输了做俯卧撑”→ pk=有PK、pk_time=10点、pk_opponent=小雨、pk_stakes=输了做俯卧撑；
   “有点累，播两个小时就下”→ mood=有点累、duration_minutes=2小时；
   “中段发个福袋，老周今天会来”→ giveaway=发福袋、giveaway_time=中段、key_users=老周；
   “外面下雨了，心情还行”→ mood=还行（夹带闲聊也照样拆出心情）；
   “随机匹配打一场”→ pk=有PK、pk_opponent=随机匹配；“唱几首新歌”→ talents=唱歌。
   没说到的不写，不要猜，不要用 known 里的旧信息补。“还没定/到时再说”照原话记进对应槽位。
   说“没有PK/不发福袋/没有连麦”也要记下（pk=没有PK、guests=没有连麦）。
2. answer_relevant：这句话里有任何一条今晚的安排或状态就填 true；整句只是闲聊（天气、吃饭）、反问（“什么东西”）
   或听不懂时填 false，此时 slot_updates 留空。
3. reply：一句不超过30字的口语回应，说清你记下了什么（如“记下啦：10点和小雨PK，输了做俯卧撑”）；
   没听出安排时说“这句我没听出今晚的安排，可以直接在卡片上点”。不承诺效果，不出现违禁或导流内容。
4. options 留空，asking_slot 填 null，can_finish 填 false，evidence_ids 填这句话的消息 id。"""

HEAR_INSTRUCTION = PERSONA_RULES + HEAR_RULES

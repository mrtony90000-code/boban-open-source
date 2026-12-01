"""Guided questions when the portrait has too little to go on.

A white account (no works, no comments) or a thin one gets an almost empty portrait, and the
advice cards cannot sound like the streamer. Instead of waiting for her to tell the assistant,
the profile page asks: one style-tag step, then up to four questions, then a two-sentence persona
draft she can edit. Every question can be tapped, typed or skipped, and takes about a minute.

This module only decides *whether* to ask and *what* is still open; answers are written through
the normal persona save (``PersonaPatch``: ``operations`` + ``tag_overrides``), the same path as
「我来说」 and 「自己改」, so they land as the streamer's own entries (``origin="streamer"``).
Going live keeps filling the portrait as before; live entries never overwrite these.

Thresholds (written down for):

* insufficient material — fewer than ``MIN_WORKS`` public works (white accounts included), or a
  richness score under ``MIN_RICHNESS``, or ``MIN_MISSING`` or more of the key fields empty;
* only questions whose field is still open are asked, and nothing is asked when fewer than
  ``MIN_OPEN`` steps are open;
* never for 试看 accounts (they are someone else) and never without a portrait document.
"""

from . import presence, style_tags
from .schema import SLOT_TITLES, SLOTS

MIN_WORKS = presence.FEW_WORKS  # 3: same line the collector uses for "few works"
MIN_RICHNESS = 60  # richness.BANDS: below 60 reads 「读到的信息太少」
MIN_MISSING = 3  # of the five key fields below
MIN_OPEN = 2
# only ask what is really missing and useful for the advice, at
# most this many steps (the style step counts); the 两句人设 draft is not offered when a
# tone line already exists.
MAX_STEPS = 3
TONE_MAX = 100  # two sentences: 定位 + 风格 + 招牌内容

STYLE_STEP = "style"
TONE_STEP = "tone"
# What counts as known: the streamer said it, the program counted it, it came from a live
# session, or the model is sure (``strength="solid"``). A hint alone is still open.
KNOWN_ORIGINS = {"streamer", "data", "live_session"}

QUESTIONS = (
    {
        "key": "content",
        "title": "你直播主要播什么？",
        "why": "决定建议卡往哪类内容上接话",
        "slot": "talent",
        "prefix": "主要播：",
        "options": [
            "唱歌",
            "跳舞",
            "聊天唠嗑",
            "乐器弹唱",
            "情感电台",
            "游戏",
            "户外/探店",
            "才艺表演",
        ],
        "multi": 3,
        "skip": "",
        "placeholder": "比如：唱粤语老歌",
    },
    {
        "key": "audience",
        "title": "来看你的多是哪些人？",
        "why": "知道是谁在看，欢迎和答谢才说得对",
        "slot": "demographics",
        "prefix": "来看的多是：",
        "options": [
            "年轻男生居多",
            "年轻女生居多",
            "上班族",
            "学生党",
            "30 岁以上的大哥大姐",
            "同城老乡",
        ],
        "multi": 2,
        "skip": "还不清楚",
        "placeholder": "比如：夜班下班的人",
    },
    {
        "key": "signature",
        "title": "你有招牌节目吗？",
        "why": "冷场时，建议卡会优先把你拉回招牌节目",
        "slot": "interaction_game",
        "prefix": "招牌节目：",
        "options": ["点歌接唱", "连麦 PK", "福袋抽奖/小游戏", "夜聊读留言", "才艺挑战", "跳舞接力"],
        "multi": 1,
        "skip": "还没有固定的",
        "placeholder": "比如：每晚 11 点唱一首晚安歌",
    },
    {
        "key": "voice",
        "title": "希望建议卡怎么帮你说话？",
        "why": "照着念也像你自己说的",
        "slot": "speech_do",
        "prefix": "建议卡说话：",
        "options": ["甜一点、会撒娇", "搞笑、会接梗", "干脆利落", "温柔走心", "接地气，像唠嗑"],
        "multi": 1,
        "skip": "跟我平时一样就行",
        "placeholder": "比如：多用河南话",
    },
)
KEY_SLOTS = ("tone", "talent", "demographics", "speech_do")
_MODULE = {slot: module for module, slots in SLOTS.items() for slot in slots}


def _dict(value):
    return value if isinstance(value, dict) else {}


def _known(persona, slot, *, any_text=False):
    """Known = the streamer said it, the program counted it, it came from a live session, it is
    confirmed, or the model is sure. With ``any_text`` (material is not thin) a model hint also
    counts, so a well-read account is not nagged about fields the model already filled."""
    for e in _dict(persona).get("entries") or []:
        if not isinstance(e, dict):
            continue
        if e.get("slot") != slot or e.get("status") == "rejected":
            continue
        if not str(e.get("value") or "").strip():
            continue
        if (
            any_text
            or e.get("origin") in KNOWN_ORIGINS
            or e.get("status") == "confirmed"
            or e.get("strength") == "solid"
        ):
            return True
    return False


def _work_count(persona):
    """Works read, or the count the homepage declares when that is larger (reading samples)."""
    coverage = _dict(_dict(persona).get("coverage"))
    counts = [coverage.get(k) for k in ("works", "declared_works")]
    counts = [c for c in counts if isinstance(c, int) and not isinstance(c, bool)]
    return max(counts) if counts else None


def reasons(persona):
    """Why the material is thin; empty when it is not."""
    out = []
    basis = _dict(persona).get("material_basis")
    works = _work_count(persona)
    if basis in ("no_works", "few_works") or (works is not None and works < MIN_WORKS):
        out.append("few_works")
    score = _dict(_dict(persona).get("richness")).get("score")
    if isinstance(score, (int, float)) and not isinstance(score, bool) and score < MIN_RICHNESS:
        out.append("low_richness")
    thin = bool(out)
    # Style counts only when the library loaded (otherwise the step is never offered); with
    # enough material a model hint counts as filled.
    missing = sum(not _known(persona, slot, any_text=not thin) for slot in KEY_SLOTS) + (
        bool(style_tags.TAGS) and not style_tags.picks(persona)
    )
    if missing >= MIN_MISSING:
        out.append("missing_fields")
    return out


def questions():
    """Question definitions for the page (the same for every account)."""
    return [
        {
            **q,
            "module": _MODULE[q["slot"]],
            "slot_title": SLOT_TITLES[q["slot"]],
        }
        for q in QUESTIONS
    ]


def view(persona, account=None, *, running=False):
    """{needed, reasons, open_steps, questions, style, tone_max} for the profile page.

    While the analysis is still running nothing pops up: the deep read may fill the same fields
    a moment later. A white account's basic portrait finishes quickly, then asks.
    """
    persona = persona if isinstance(persona, dict) else None
    style_open = bool(style_tags.TAGS) and not style_tags.picks(persona)
    # Really missing = nothing at all in the slot (any origin, model hints included): a field
    # the works already filled is not asked again, on Douyin and Kuaishou alike. Questions
    # keep their order (most useful first) and the whole guide is capped at MAX_STEPS.
    tone_open = not any(
        e.get("slot") == "tone"
        and e.get("status") != "rejected"
        and str(e.get("value") or "").strip()
        for e in (persona or {}).get("entries") or []
        if isinstance(e, dict)
    )
    # The page adds one last page after these (the 两句人设 draft, or 「看一眼就保存」 when a
    # tone line exists), so the whole guide stays within MAX_STEPS pages.
    open_steps = (
        ([STYLE_STEP] if style_open else [])
        + [q["key"] for q in QUESTIONS if not _known(persona, q["slot"], any_text=True)]
    )[: MAX_STEPS - 1]
    why = reasons(persona) if persona else []
    needed = bool(why) and len(open_steps) >= MIN_OPEN and not running
    return {
        "needed": needed,
        "reasons": why,
        "open_steps": open_steps,
        "tone_open": tone_open,
        "tone_max": TONE_MAX,
        "questions": questions(),
        "style": {"field": style_tags.FIELD, **style_tags.library_view()},
    }

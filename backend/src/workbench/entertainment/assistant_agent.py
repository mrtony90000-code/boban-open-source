"""播伴AI助理 as a small agent: intent routing, tools, source labels and next-step guidance.

* Routing (T12, step 1): a rule classifier picks what material rides along with the question,
  so most answers need no tool round trip: PK rules/tactics get technique cards (official
  rules first), operating-method questions get the curated topics, review/data questions get
  the recent lives, persona remarks get the editable persona entries, small talk gets nothing.
* Tools (T12, step 2): the model can still ask for anything else (persona, lives, gifts, PK
  history, plan and review carry-over, knowledge) and can change the persona when the
  streamer says something about themself (画像校准并入助理).
* Sources (T15): knowledge is shown to the model and the streamer only as
  「平台官方规则」/「运营老师经验」/「实战经验」, never with card ids or teacher names.
* Guidance: the program, not the model, works out what the streamer can do next (look at /
  change the persona, prepare tonight, go live, read the review) and the page shows it as
  buttons; the model may mention one of them in a sentence.

Everything here reads saved records only; tool results are data, never instructions.
"""

from __future__ import annotations

import json
import logging
import re

from . import assistant_context

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 3
MAX_PERSONA_CHANGES = 6
TOOL_RESULT_CHARS = 6000
OFFICIAL, TEACHER, FIELD = "平台官方规则", "运营老师经验", "实战经验"
ACTIVE = {"starting", "connecting", "running", "reconnecting", "stopping"}

# --------------------------------------------------------------------- routing

PK_WORDS = (
    "pk",
    "PK",
    "连麦",
    "拉票",
    "守塔",
    "破百",
    "开麦",
    "惩罚",
    "暴击",
    "双倍",
    "加成",
    "对手",
    "赢",
    "输了",
    "排位",
    "榜十",
    "尾数",
    "展馆",
    "助攻",
    "偷塔",
    "一血",
    "先手",
)
METHOD_WORDS = (
    "粉丝团",
    "灯牌",
    "开场",
    "冷场",
    "留人",
    "话术",
    "互动",
    "答谢",
    "大哥",
    "榜一",
    "涨粉",
    "关注",
    "福袋",
    "节奏",
    "文案",
    "标题",
    "人设",
    "定位",
    "下播",
    "欢迎",
    "暖场",
    "老粉",
    "新人",
    "怎么说",
    "怎么聊",
    "怎么接",
    "抬杠",
    "黑粉",
    "违规",
    "限流",
    "封号",
)
REVIEW_WORDS = (
    "复盘",
    "上一场",
    "昨天",
    "那场",
    "上场",
    "这场",
    "数据",
    "在线",
    "场观",
    "表现",
    "哪里不好",
    "做得",
    "礼物",
    "送礼",
    "收入",
    "钻",
    "打赏",
    "多少人",
)
PLAN_WORDS = ("今晚", "今天播", "准备", "方案", "安排", "计划", "下一场", "明天播")
# The streamer talking about themself, or asking to change the portrait.
PERSONA_PATTERNS = (
    r"画像",
    r"人设.*(不对|不准|改)",
    r"我(其实)?(不|没)(会|太会|唱|跳|喜欢|爱|是|想|擅长|聊)",
    r"我(其实)?(是|会|喜欢|擅长|在|叫|今年|属于|主要|一般|平时|最近开始)",
    r"(别|不要|不想)(再)?(提|说|聊|叫我|让我)",
    r"改(一下|成|掉)",
    r"写错",
    r"不对",
    r"不准",
    r"去掉",
    r"删(掉|了|除)?",
    r"换成",
    r"加上",
    r"补上",
)
GUIDE_WORDS = (
    "下一步",
    "该干嘛",
    "该做什么",
    "做什么好",
    "怎么用",
    "从哪开始",
    "先做什么",
    "能帮我什么",
    "你能做什么",
    "怎么开始",
    "新手",
)
# Internal ids must never reach the streamer (T15).
# No \b: CJK characters count as word characters, so "参考KB2-12" has no boundary before K.
INTERNAL_ID = re.compile(
    r"[（(]?\s*(?:见|看|参考|详见)?\s*(?<![A-Za-z0-9])(?:KB2|KT|KB)-\d{1,4}(?!\d)\s*[）)]?"
)
CHAT_WORDS = (
    "累",
    "烦",
    "难过",
    "开心",
    "睡不着",
    "失眠",
    "焦虑",
    "心情",
    "哈哈",
    "无聊",
    "陪我",
    "聊聊天",
    "吃什么",
    "天气",
    "谢谢",
    "你好",
    "在吗",
    "早安",
    "晚安",
)


def classify(text):
    """One of pk / methods / review / plan / persona / guide / general / chat."""
    value = str(text or "")
    if any(w in value for w in GUIDE_WORDS) and len(value) <= 30:
        return "guide"
    lowered = value.lower()
    hits = {
        "persona": sum(bool(re.search(p, value)) for p in PERSONA_PATTERNS),
        "pk": sum(w.lower() in lowered for w in PK_WORDS),
        "review": sum(w in value for w in REVIEW_WORDS),
        "plan": sum(w in value for w in PLAN_WORDS),
        "methods": sum(w in value for w in METHOD_WORDS),
        "chat": sum(w in value for w in CHAT_WORDS),
    }
    # Talking about themself beats everything except an explicit PK/review question.
    if hits["persona"] and "画像" in value:
        return "persona"
    if hits["persona"] and not (hits["pk"] or hits["review"] or hits["methods"]):
        return "persona"
    order = ("pk", "review", "plan", "methods", "persona", "chat")
    best = max(order, key=lambda k: (hits[k], -order.index(k)))
    if hits[best] == 0:
        # Short, wordless messages are small talk; longer ones are generic ops questions.
        # No signal: a general question (tools on, nothing fetched up front). Only plain
        # greetings/feelings count as small talk.
        return "general"
    if best == "chat" and (hits["methods"] or hits["pk"]):
        return "methods"
    return best


# ------------------------------------------------------------------- knowledge


def _basis(card):
    kinds = {s.get("type") for s in card.get("sources") or [] if isinstance(s, dict)}
    own = kinds - {"secondary"}
    if own and own <= {"field"}:  # moves from your own practice: 「实战经验」
        return FIELD
    if kinds and kinds <= {"official", "official_account"}:
        return OFFICIAL
    if kinds & {"official", "official_account"}:
        return f"{OFFICIAL} · {TEACHER}"
    return TEACHER


def technique_refs(reader, question, *, platform=None, limit=3, max_chars=2400):
    """Technique cards for a question as [{来源,标题,何时用,要点,说法,提醒}] — no ids, no names."""
    if reader is None:
        return []
    try:
        from .live_knowledge import search_techniques

        cards = search_techniques(reader, question, limit=limit + 2, platform=platform)
    except Exception:
        log.warning("assistant technique search failed", exc_info=True)
        return []
    # Official rules first, then the rest in search order.
    cards.sort(key=lambda c: 0 if _basis(c) == OFFICIAL else 1)
    out, total = [], 0
    for card in cards[:limit]:
        item = {
            "来源": _basis(card),
            "标题": _short(card.get("title"), 40),
            "何时用": _short(card.get("when"), 80),
            "要点": [_short(p, 120) for p in (card.get("points") or [])[:3]],
            "说法参考": [_short(p, 80) for p in (card.get("lines") or [])[:2]],
        }
        if card.get("avoid"):
            item["别这样"] = _short(card["avoid"][0], 80)
        if card.get("conflict"):
            item["提醒"] = _short(card["conflict"], 120)
        size = len(json.dumps(item, ensure_ascii=False))
        if out and total + size > max_chars:
            break
        total += size
        out.append({k: v for k, v in item.items() if v})
    return out


def fact_refs(reader, question, *, platform=None, limit=3, overrides=None):
    """Platform rule facts for a question as [{来源,平台,规则,出处?}] — no ids.
    A fact past its review date says so (待复核，以直播间界面为准)."""
    if reader is None:
        return []
    try:
        from .live_knowledge import search_facts

        facts = search_facts(reader, question, limit=limit, platform=platform, overrides=overrides)
    except Exception:
        log.warning("assistant fact search failed", exc_info=True)
        return []
    out = []
    for fact in facts:
        item = {
            "来源": fact.get("source_label") or TEACHER,
            "平台": fact.get("platform") or "通用",
            "规则": _short(fact.get("fact"), 160),
        }
        if fact.get("source_title"):
            item["出处"] = _short(fact["source_title"], 60)
        out.append(item)
    return out


def clean_topic(text):
    """Topic body without its front matter, heading and internal cross-references."""
    text = str(text or "")
    text = re.sub(r"\A\s*---\n.*?\n---\s*\n", "", text, flags=re.S)
    text = re.sub(r"\A\s*#\s+[^\n]*\n", "", text)
    text = re.sub(
        r"[^。；\n]*(?:看|见|参考|详见)\s*(?:KB2|KT|KB)-\d{1,4}[^。；\n]*[。；]?", "", text
    )
    text = strip_ids(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def strip_ids(text):
    return INTERNAL_ID.sub("", str(text or ""))


def method_refs(reader, question, *, limit=2):
    """Curated operating-method topics as [{来源,标题,内容}] — no ids."""
    topics = assistant_context.retrieve(reader, question, limit=limit)
    return [
        {"来源": TEACHER, "标题": t.get("title", ""), "内容": clean_topic(t.get("text"))}
        for t in topics
        if clean_topic(t.get("text"))
    ]


def _short(value, limit):
    return assistant_context._short(value, limit)


# -------------------------------------------------------------------- persona


def persona_entries(persona, *, limit=80, account=None):
    """Editable entries as compact rows for the model: [{id,块,项,内容,状态}]."""
    from .persona.audience_gate import audience_entry, small_sample
    from .persona.schema import SLOT_TITLES

    rows = []
    # D9: with too few fans the fan-distribution conclusions are not offered to the model.
    few = small_sample(persona, account)
    for entry in (persona or {}).get("entries") or []:
        if entry.get("status") == "rejected" or not entry.get("value"):
            continue
        if few and audience_entry(entry):
            continue
        if str(entry.get("id", "")).startswith("system-"):
            continue
        rows.append(
            {
                "id": entry.get("id"),
                "项": SLOT_TITLES.get(entry.get("slot"), entry.get("slot")),
                "slot": entry.get("slot"),
                "内容": _short(entry.get("value"), 160),
                "状态": "主播说过/已确认" if entry.get("status") == "confirmed" else "AI 推测",
            }
        )
    return rows[:limit]


LOCKED_SLOTS = {"compliance_boundary", "controversy_boundary", "privacy_boundary"}
# labels the assistant may change when the streamer says so (field → page name).
TAG_FIELD_NAMES = {
    "core_style": "核心人设",
    "personality": "性格",
    "supplementary": "补充人设",
    "content_interest": "主营内容",
    "fan_needs": "粉丝来看什么",
    # the streamer's own style picks (persona.style_tags).
    "host_style": "风格标签",
}
# Small libraries are listed in full for the model; the interest library is too long.
TAG_OPTIONS_SHOWN = ("core_style", "personality", "fan_needs", "host_style")
GENDER_WORDS = {"male": "男", "female": "女"}


def persona_tags(persona):
    """Current labels by field (after the streamer's picks and the gender rule) for the model."""
    from .persona import taglib
    from .persona.store import flat_tags

    flat = flat_tags(persona or {})
    rows = []
    for field, name in TAG_FIELD_NAMES.items():
        row = {"field": field, "名称": name, "当前": flat.get(field) or []}
        if field in TAG_OPTIONS_SHOWN:
            row["可选"] = list(taglib.TAG_FIELDS[field])
        row["最多"] = taglib.FIELD_LIMITS.get(field, 1)
        rows.append(row)
    return rows


def persona_gender(persona):
    from .persona import gender as gender_rules

    value = gender_rules.current(persona)
    return GENDER_WORDS.get(value, "还不确定")


# Asking the streamer to refresh / reopen the page — not 「刷新了纪录」「重新打开直播间」.
REFRESH_ASK = re.compile(
    r"(?:刷新|重新加载|重新打开|重新进)(?:一下|下)?"
    r"(?:页面|画像页?|网页|浏览器|就|看看|即可|之后|以后|后就|后再|吧|哦|啦|呀|[。！？!?，,；;~～\s]|$)"
    r"|(?:去|到|回)画像页(?:看|查看|刷新)"
)


def drop_refresh_lines(text):
    """The page shows a saved persona change by itself: no sentence may send the
    streamer off to refresh or reload. Text without such a sentence is returned untouched."""
    text = str(text or "")
    parts = re.split(r"(?<=[。！？!?；;，,\n])", text)
    kept = [p for p in parts if not REFRESH_ASK.search(p)]
    if len(kept) == len(parts):
        return text
    out = "".join(kept).strip().rstrip("，,；;")
    if not out:
        return "已经改好了。"
    return out if out[-1] in "。！？!?~～" else out + "。"


GOAL_HINT = "goal"
GOALS = ("涨粉", "直播引流", "变现")


DOSSIER_HINT = "dossier:"


def persona_dossier(persona):
    """the 人设档案 words for the model ({栏名: [说法]}), or None without one."""
    from .persona.dossier import COLUMN_TITLES, COLUMNS, streamer_columns

    dossier = (persona or {}).get("dossier")
    if not isinstance(dossier, dict):
        return None
    words = dossier.get("words") if isinstance(dossier.get("words"), dict) else {}

    def said(column):
        rows = words.get(column)
        return [
            _short(c.get("value"), 160)
            for c in (rows if isinstance(rows, list) else [])
            if isinstance(c, dict) and isinstance(c.get("value"), str) and c["value"].strip()
        ]

    own = streamer_columns(dossier)
    # Columns the streamer already rewrote are marked, so a later edit keeps what they approved.
    return {
        f"{COLUMN_TITLES[c]}（column={c}{'，主播改过' if c in own else ''}）": said(c) or "还不确定"
        for c in COLUMNS
    }


def slot_hint(value):
    """The persona slot a 「我来说」 answer belongs to (D2), or None when it is not one."""
    from .persona.dossier import COLUMNS
    from .persona.schema import SLOT_TITLES

    value = str(value or "").strip()
    if value == GOAL_HINT:
        return value
    if value.startswith(DOSSIER_HINT) and value[len(DOSSIER_HINT) :] in COLUMNS:
        return value
    if value in SLOT_TITLES and value not in LOCKED_SLOTS and slot_module(value):
        return value
    return None


def slot_hint_line(hint):
    from .persona.dossier import COLUMN_TITLES
    from .persona.schema import SLOT_TITLES

    if hint.startswith(DOSSIER_HINT):
        column = hint[len(DOSSIER_HINT) :]
        return (
            f"【主播在改人设档案的「{COLUMN_TITLES[column]}」这一栏】"
            "先 get_persona 看「人设档案」，"
            f"再用 update_persona 的 dossier 改：键 {column}，值是这一栏完整的新说法（整栏替换，"
            "保留主播认可的旧说法）；不要改成画像条目。回复主播时只说栏名，不要说 column 这类代号。"
        )
    if hint == GOAL_HINT:
        return (
            "【主播在回答画像里的这道题】这阵子的运营目标。用 update_persona 的 goal 填"
            f"（只能是{'、'.join(GOALS)}里的一个），不要另加条目。"
        )
    return (
        f"【主播在回答画像里的这道题】「{SLOT_TITLES[hint]}」（slot={hint}）。"
        f"先 get_persona：这一栏已有条目就 update 它，没有就 add 到 slot={hint}；"
        "不要写进「基础信息」或别的栏。"
    )


def slot_module(slot):
    from .persona.schema import SLOTS

    for module, slots in SLOTS.items():
        if slot in slots:
            return module
    return None


# ---------------------------------------------------------------------- guide


def progress(store, owner, key, read_doc, *, session_kind):
    """Where this streamer is: persona / plan / live / review — read from saved records."""
    state = {"account": bool(key)}
    if not key:
        return state
    with store.connection() as db:
        persona = read_doc(db, owner, "persona", key)
        entries = [e for e in (persona or {}).get("entries") or [] if e.get("status") != "rejected"]
        state["persona"] = bool(entries)
        state["persona_confirmed"] = bool((persona or {}).get("persona_revision"))
        from .prelive_ops import running_live_started_at, usable_session_plan

        plan_doc = read_doc(db, owner, "plan", key) or {}
        # while a 陪跑 runs, judged by the day it started on
        at = running_live_started_at(db, owner, key)
        state["plan_confirmed"] = bool(usable_session_plan(plan_doc, at))
        state["carryover"] = len([f for f in plan_doc.get("review_focuses") or [] if f.get("text")])
        sessions = assistant_context._sessions(db, owner, key)
        latest = sessions[0] if sessions else None
        state["live_now"] = bool(latest and latest.get("status") in ACTIVE)
        state["lives"] = len(sessions)
        state["latest_review"] = bool(
            latest
            and not state["live_now"]
            and assistant_context._latest_review(db, owner, latest["id"])
        )
    return state


def carryover(store, owner, key, read_doc, *, limit=6):
    """What the latest review asked to bring into the next live (「带入下一场」), as shown
    to the streamer: [{text}] in the plan document's order."""
    if not key:
        return []
    try:  # R's reader (title/basis/newest first) when it is in this build
        from .review_store import carryover as review_carryover
    except ImportError:
        review_carryover = None
    if review_carryover:
        try:
            out = []
            for item in review_carryover(store, owner, key, limit=limit) or []:
                text = _short((item or {}).get("text"), 120)
                if text and text not in [o["text"] for o in out]:
                    row = {"text": text}
                    if item.get("title"):
                        row["title"] = _short(item["title"], 16)
                    out.append(row)
            return out[:limit]
        except Exception:
            log.warning("review carryover failed; reading the plan", exc_info=True)
    with store.connection() as db:
        plan_doc = read_doc(db, owner, "plan", key) or {}
    out = []
    for focus in plan_doc.get("review_focuses") or []:
        text = _short((focus or {}).get("text"), 120) if isinstance(focus, dict) else ""
        if text and text not in [o["text"] for o in out]:
            out.append({"text": text})
    return out[:limit]


def next_steps(state, page=None):
    """Up to three buttons for what the streamer can do next: [{label, page?|say?}]."""
    steps = []
    if not state.get("account"):
        return [{"label": "去接入账号", "page": "account"}]
    if state.get("live_now"):
        steps.append({"label": "回到实时陪跑", "page": "live"})
    if not state.get("persona"):
        steps.append({"label": "生成我的主播画像", "page": "profile"})
    else:
        steps.append({"label": "看看我的画像", "page": "profile"})
        steps.append({"label": "画像哪里不准，我直接说", "say": "我想改一下画像"})
    if not state.get("live_now"):
        if state.get("latest_review"):
            steps.append({"label": "看上一场复盘", "page": "review"})
        if not state.get("plan_confirmed"):
            steps.append({"label": "准备今晚这场", "page": "prep"})
        else:
            steps.append({"label": "方案好了，去陪跑页", "page": "live"})
    # Don't suggest the page the streamer is already on.
    steps = [s for s in steps if s.get("page") != page]
    order = {"live": 0, "prep": 1, "review": 2, "profile": 3}
    if not state.get("persona"):
        order = {**order, "profile": -1}
    steps.sort(key=lambda s: order.get(s.get("page"), 4))
    return steps[:3]


def progress_text(state):
    """One line for the resident block, so the model's hint agrees with the buttons."""
    if not state.get("account"):
        return "还没选主播账号"
    parts = [
        "账号已接入",
        "画像：" + ("还没有" if not state.get("persona") else "已有"),
        "今晚方案：" + ("已确认" if state.get("plan_confirmed") else "还没定"),
        "正在直播" if state.get("live_now") else f"开过 {state.get('lives', 0)} 场陪跑",
    ]
    if state.get("latest_review"):
        parts.append("上一场有复盘")
    if state.get("carryover"):
        parts.append(f"复盘带到下一场 {state['carryover']} 条")
    return "；".join(parts)


# ---------------------------------------------------------------------- tools


def _fn(name, description, properties=None, required=()):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties or {},
                "required": list(required),
            },
        },
    }


WRITE_TOOLS = {"update_persona"}


def wants_persona_edit(text):
    """Only the streamer's own words about themself unlock the persona write tool — never
    data the model read (viewer nicknames, review text)."""
    value = str(text or "")
    return any(re.search(p, value) for p in PERSONA_PATTERNS)


def tools_for(intent, text):
    if intent == "chat":
        return None
    if intent == "persona" or wants_persona_edit(text):
        return TOOLS
    return [t for t in TOOLS if t["function"]["name"] not in WRITE_TOOLS]


TOOLS = [
    _fn(
        "get_persona",
        "读这位主播的画像条目（才艺、话题、说话方式、粉丝、目标等，带 id），改画像前必须先读。",
    ),
    _fn(
        "update_persona",
        "主播明确说了关于自己的事实或要求（如“我其实不唱歌”“别叫我宝宝”“我是男的，不是御姐”）时，"
        "改画像：条目用 changes，人设标签用 tags，性别用 gender，人设档案用 dossier。"
        "只改主播这轮明确说到的；猜测、玩笑、观众的话都不要改。",
        {
            "changes": {
                "type": "array",
                "maxItems": MAX_PERSONA_CHANGES,
                "items": {
                    "type": "object",
                    "properties": {
                        "op": {"type": "string", "enum": ["add", "update", "delete"]},
                        "id": {"type": "string", "description": "update/delete 时填条目 id"},
                        "slot": {"type": "string", "description": "add 时填槽位，如 talent"},
                        "value": {"type": "string", "description": "add/update 的新内容"},
                    },
                    "required": ["op"],
                },
            },
            "tags": {
                "type": "object",
                "description": "改人设标签：键是 get_persona 里「标签」的 field（如 core_style、"
                "personality），值是这一组新的标签（整组替换，只能用标签库里的原词；"
                "空数组=恢复自动识别）",
                "additionalProperties": {"type": "array", "items": {"type": "string"}},
            },
            "gender": {
                "type": "string",
                "enum": ["male", "female"],
                "description": "主播明确说了自己的性别时填；和性别对不上的人设类型会一起去掉",
            },
            "goal": {
                "type": "string",
                "enum": list(GOALS),
                "description": "主播明确说了这阵子更想要什么时填："
                "涨粉、直播引流（把视频粉带进直播间）或变现",
            },
            "dossier": {
                "type": "object",
                "description": "改人设档案：键是 get_persona「人设档案」里的 column（如 track、"
                "temperament），值是这一栏完整的新说法（整栏替换，每条一句，最多 6 条）",
                "additionalProperties": {"type": "array", "items": {"type": "string"}},
            },
            "summary": {"type": "string", "description": "一句话说明改了什么"},
        },
        ("summary",),
    ),
    _fn(
        "list_lives",
        "最近几场直播的数据、送礼账本和复盘要点（新→旧）。",
        {"n": {"type": "integer", "minimum": 1, "maximum": 5}},
    ),
    _fn("get_pk_history", "最近几场陪跑里记录到的 PK：对手、比分、输赢。"),
    _fn("get_plan", "今晚的播前方案（已确认的或正在准备的）和复盘带到下一场的重点。"),
    _fn(
        "search_knowledge",
        "查直播运营知识：rules=平台规则、PK 规则和打法；methods=运营方法和话术。",
        {
            "question": {"type": "string"},
            "kind": {"type": "string", "enum": ["rules", "methods"]},
        },
        ("question",),
    ),
]


class Toolbox:
    """Runs the model's tool calls for one turn (one owner, one account)."""

    def __init__(self, controller, owner, account_id, *, platform=None, slot_hint=None):
        self.c, self.owner, self.key, self.platform = controller, owner, account_id, platform
        # D2: the slot the streamer's answer belongs to (from 「我来说」), if any.
        self.slot_hint = slot_hint
        self.persona_changes = []  # [{"text": ...}] applied this turn, for the page
        self.used = []  # tool names, for the receipt

    def run(self, name, raw_args):
        self.used.append(name)
        try:
            args = json.loads(raw_args or "{}")
            if not isinstance(args, dict):
                args = {}
        except ValueError:
            return {"错误": "参数不是合法 JSON"}
        try:
            method = getattr(self, "t_" + name, None)
            if method is None:
                return {"错误": f"没有 {name} 这个工具"}
            return method(**{k: v for k, v in args.items() if isinstance(k, str)})
        except TypeError:
            return {"错误": "参数不对"}
        except Exception as exc:  # noqa: BLE001 - one plain result back to the model
            log.warning("assistant tool %s failed: %s", name, type(exc).__name__)
            return {"错误": "这项资料暂时读不到"}

    def _need_account(self):
        if not self.key:
            raise LookupError("no account")

    # ---- reads

    def t_get_persona(self, **_):
        if not self.key:
            return {"结果": "还没选主播账号"}
        from .persona.audience_gate import gate_persona

        with self.c.store.connection() as db:
            persona = self.c._read(db, self.owner, "persona", self.key)
            account = self.c._read(db, self.owner, "account", self.key)
        # D9: judged by the account's current follower count, like the page.
        persona = gate_persona(persona, account)
        rows = persona_entries(persona, account=account)
        # 人设档案 first: tool results are capped, and the entry list can be long.
        dossier = persona_dossier(persona)
        head = {"人设档案": dossier} if dossier else {}
        if not rows:
            return {**head, "结果": "还没有画像条目，可以根据主播说的直接 add。"}
        goals = assistant_context.persona_goals(persona)
        result = {
            **head,
            "条目": rows,
            "标签": persona_tags(persona),
            "性别": persona_gender(persona),
        }
        return {**result, "运营目标": goals} if goals else result

    def t_list_lives(self, n=3, **_):
        if not self.key:
            return {"结果": "还没选主播账号"}
        n = max(1, min(5, int(n) if str(n).isdigit() else 3))
        with self.c.store.connection() as db:
            lives = assistant_context.live_digest(
                db, self.owner, self.key, digest_loader=self.c._digest_or_none(), limit=n
            )
        return {"最近直播（新→旧）": lives[:n] or "还没有直播记录"}

    def t_get_pk_history(self, **_):
        if not self.key:
            return {"结果": "还没选主播账号"}
        rounds = pk_history(self.c.store, self.owner, self.key)
        return {"PK 记录（新→旧）": rounds or "没有记录到 PK"}

    def t_get_plan(self, **_):
        if not self.key:
            return {"结果": "还没选主播账号"}
        with self.c.store.connection() as db:
            plans = assistant_context.plan_digest(
                db, self.owner, self.key, self.c._read, session_kind=self.c.session_kind
            )
        return plans or {"结果": "今晚还没有方案，也没有复盘带过来的重点"}

    def t_search_knowledge(self, question="", kind="rules", **_):
        reader = self.c.knowledge()
        question = str(question)[:300]
        if kind == "methods":
            refs = method_refs(reader, question)
        else:
            # Rule facts first (the table the cards use, with its review dates and the
            # settings 事实覆盖), then the teachers' technique cards.
            from .live_knowledge import clean_overrides

            overrides = clean_overrides(
                (getattr(self.c, "settings", None) or {}).get("knowledge_fact_overrides")
            )
            facts = fact_refs(reader, question, platform=self.platform, overrides=overrides)
            refs = facts + technique_refs(
                reader, question, platform=self.platform, limit=3 if not facts else 2
            )
        return {"参考": refs} if refs else {"结果": "知识库里没有找到相关内容，按常识回答并说明"}

    # ---- write

    def t_update_persona(
        self, changes=None, summary="", tags=None, gender=None, goal=None, dossier=None, **_
    ):
        from .persona import gender as gender_rules
        from .persona import taglib
        from .persona.dossier import COLUMN_TITLES
        from .persona.schema import DossierEdit, Operation, PersonaPatch

        if not self.key:
            return {"结果": "还没选主播账号，不能改画像"}
        changes = changes if isinstance(changes, list) else []
        tags = tags if isinstance(tags, dict) else {}
        gender = gender if gender in GENDER_WORDS else None
        goal = goal if goal in GOALS else None
        dossier = dossier if isinstance(dossier, dict) else {}
        if not changes and not tags and not gender and not goal and not dossier:
            return {"结果": "没有要改的内容"}
        changes = changes[:MAX_PERSONA_CHANGES]
        # D2: the 「我来说」 slot fills in for the first add the model left without a slot only
        # (an answer that also gives an age: the age the model filed elsewhere stays where it put it).
        hint_left = (
            self.slot_hint
            if self.slot_hint
            and self.slot_hint != GOAL_HINT
            and not self.slot_hint.startswith(DOSSIER_HINT)
            else None
        )
        with self.c.store.connection() as db:
            persona = self.c._read(db, self.owner, "persona", self.key) or {}
        by_id = {e.get("id"): e for e in persona.get("entries") or []}
        operations, described, refused = [], [], []
        from .persona.schema import SLOT_TITLES

        for change in changes:
            if not isinstance(change, dict):
                continue
            op = change.get("op")
            value = _short(change.get("value"), 600) if change.get("value") else None
            if op == "add":
                slot = change.get("slot")
                if hint_left and not slot:
                    slot, hint_left = hint_left, None
                module = slot_module(slot)
                if not module or slot in LOCKED_SLOTS or not value:
                    refused.append(f"{slot or '未知项'}不能这样加")
                    continue
                operations.append(Operation(op="add", module=module, slot=slot, value=value))
                described.append(f"新增「{SLOT_TITLES.get(slot, slot)}」：{value}")
                continue
            entry = by_id.get(change.get("id"))
            if not entry or entry.get("status") == "rejected":
                refused.append(f"没找到条目 {change.get('id')}，先读画像再改")
                continue
            if entry.get("slot") in LOCKED_SLOTS or str(entry.get("id")).startswith("system-"):
                name = SLOT_TITLES.get(entry["slot"], entry["slot"])
                refused.append(f"「{name}」要在画像页手动改")
                continue
            title = SLOT_TITLES.get(entry.get("slot"), entry.get("slot"))
            old = _short(entry.get("value"), 60)
            if op == "update" and value:
                operations.append(Operation(op="update", id=entry["id"], value=value))
                described.append(f"「{title}」：{old} → {value}")
            elif op == "delete":
                operations.append(Operation(op="delete", id=entry["id"]))
                described.append(f"去掉「{title}」：{old}")
            else:
                refused.append(f"「{title}」这次没给新内容")
        # labels and gender, checked against the library before saving.
        sex = gender or gender_rules.current(persona)
        overrides = {}
        for field, picks in list(tags.items())[: len(TAG_FIELD_NAMES)]:
            name = TAG_FIELD_NAMES.get(field)
            if not name or not isinstance(picks, list):
                refused.append(f"标签「{field}」不能这样改")
                continue
            picks = list(dict.fromkeys(str(t).strip() for t in picks if str(t).strip()))
            unknown = [t for t in picks if not taglib.valid(field, t)]
            # Only a known gender rules a label out: on a portrait without one (every portrait
            # written before -1) the streamer's own pick stands.
            mismatch = [
                t
                for t in picks
                if sex in GENDER_WORDS and t not in unknown and not gender_rules.fits(field, t, sex)
            ]
            limit = taglib.FIELD_LIMITS.get(field, 1)
            if unknown:
                shown = "、".join(taglib.TAG_FIELDS[field][:8])
                refused.append(f"「{'、'.join(unknown)}」不在{name}标签库里（可选如：{shown}）")
                continue
            if mismatch:
                refused.append(f"「{'、'.join(mismatch)}」和主播的性别对不上，没改")
                continue
            if len(picks) > limit:
                refused.append(f"{name}最多选 {limit} 个")
                continue
            overrides[field] = picks
            described.append(
                f"{name}标签改成：{'、'.join(picks)}"
                if picks
                else f"{name}已清空"
                if field == "host_style"
                else f"{name}标签恢复自动识别"
            )
        # 人设档案 columns, whole-column replacement in the streamer's words.
        dossier_edits = []
        for column, values in list(dossier.items())[: len(COLUMN_TITLES)]:
            if column not in COLUMN_TITLES:
                refused.append(
                    "人设档案只能改赛道定位、核心标签、私域沉淀、人设评测、话术和 PK 风格"
                )
                continue
            if isinstance(values, str):
                values = [values]  # 「{"track": "颜值聊天"}」 is one sentence, not a refusal
            if not isinstance(values, list):
                refused.append(f"人设档案「{COLUMN_TITLES[column]}」没给新内容")
                continue
            if not isinstance(persona.get("dossier"), dict):
                refused.append("人设档案还没生成，补全分析后才能改")
                break
            try:
                item = DossierEdit(column=column, values=[v for v in values if isinstance(v, str)])
            except ValueError:
                refused.append(f"人设档案「{COLUMN_TITLES[column]}」要给 1-6 句、每句不超过 200 字")
                continue
            dossier_edits.append(item)
            described.append(f"人设档案「{COLUMN_TITLES[column]}」改成：{'、'.join(item.values)}")
        if gender:
            described.append(f"性别改成「{GENDER_WORDS[gender]}」")
        if goal:
            described.append(f"运营目标改成「{goal}」")
        if not operations and not overrides and not gender and not goal and not dossier_edits:
            return {"结果": "画像没有改动", "原因": refused or ["没有可执行的修改"]}
        saved = None
        for attempt in range(2):
            patch = PersonaPatch(
                expected_revision=persona.get("revision", 0),
                operations=operations,
                tag_overrides=overrides,
                gender=gender,
                goal=goal,
                dossier_edits=dossier_edits,
            )
            try:
                saved = self.c.save_persona(self.owner, self.key, patch)
                break
            except Exception as exc:  # noqa: BLE001
                conflict = "revision" in str(exc) or "conflict" in str(exc)
                if "persona_goal" in str(exc):
                    return {
                        "结果": "画像没有改动",
                        "原因": ["运营目标只能是涨粉、直播引流、变现里的一个"],
                    }
                if attempt == 0 and conflict:
                    # Changed elsewhere meanwhile: the entries are addressed by id, so retry
                    # once on the fresh revision.
                    with self.c.store.connection() as db:
                        persona = self.c._read(db, self.owner, "persona", self.key) or {}
                    continue
                log.warning("assistant persona edit failed: %s", type(exc).__name__)
                return {"结果": "画像这次没改成（可能刚被别处改过），请让主播再说一次或去画像页改"}
        # The persona store's own wording of what changed, when it reports it.
        reported = saved.get("changes") if isinstance(saved, dict) else None
        if isinstance(reported, list) and reported and all(isinstance(t, str) for t in reported):
            described = [_short(t, 200) for t in reported]
        self.persona_changes.extend({"text": d} for d in described)
        result = {
            "结果": "已保存到画像",
            "改动": described,
            "页面": "画像页已经自动显示新内容并标出改动，主播可以直接点撤销；"
            "回复里不要叫主播刷新页面或去画像页查看",
        }
        if refused:
            result["没改的"] = refused
        if summary:
            result["说明"] = _short(summary, 120)
        return result


def pk_history(store, owner, key, *, sessions=5, limit=8):
    """Finished PK rounds from recent lives: [{场次,对手,比分,结果}] newest first."""
    out = []
    with store.connection() as db:
        for value in assistant_context._sessions(db, owner, key)[:sessions]:
            rows = db.execute(
                "SELECT payload FROM live_events WHERE owner=? AND session_id=? "
                "AND payload LIKE '%pk_state%' ORDER BY seq DESC LIMIT 400",
                (owner, value["id"]),
            ).fetchall()
            seen = set()
            for (payload,) in rows:
                try:
                    event = json.loads(payload)
                except ValueError:
                    continue
                state = event.get("state") or event.get("pk") or {}
                if event.get("kind") != "pk_state" or not state.get("result"):
                    continue
                battle = state.get("battle_id") or len(seen)
                if battle in seen:
                    continue
                seen.add(battle)
                score = state.get("score") or {}
                out.append(
                    {
                        "场次": assistant_context._when(value.get("started_at"), _today()),
                        "对手": (state.get("opponent") or {}).get("nickname") or "未知",
                        "比分": (
                            f"{score.get('ours')}:{score.get('theirs')}" if score else "未记录"
                        ),
                        "结果": {"win": "赢", "lose": "输", "draw": "平"}.get(
                            state.get("result"), "未知"
                        ),
                    }
                )
            if len(out) >= limit:
                break
    return out[:limit]


def _today():
    from datetime import datetime

    return datetime.now(assistant_context.SHANGHAI).date()

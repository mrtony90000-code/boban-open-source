"""Single persona contract. Unconfirmed material is never used on air."""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

NUMBER_CLAIM = re.compile(
    r"\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百千万亿]+(?=[岁元人名位条个次万亿段句首套场秒分时粉成%％])|(?:百分之|千分之)[零〇一二两三四五六七八九十百千万亿]+"
)

MODULE_TITLES = {
    1: "基本身份与人设定位",
    2: "说话风格和常用语",
    3: "能聊和不能聊的话题",
    4: "粉丝群体与分层回复",
    5: "和粉丝的互动习惯",
    6: "账号阶段与运营目标",
}
# Text items per module (功能1–6). Labels (人设风格、兴趣标签、性格等) live in persona["tags"],
# chosen from persona.taglib and scored by persona.tagging, never in entries.
SLOTS = {
    1: ("basic_info", "real_identity", "dialect_region", "tone"),
    2: (
        "speech_do",
        "speech_dont",
        "dialect_words",
        "particles",
        "catchphrase",
        "sentence_pattern",
        "memes",
        "punctuation",
        "emoji",
        "multilingual",
    ),
    3: (
        "talent",
        "topic",
        "interaction_game",
        "persona_boundary",
        "privacy_boundary",
        "compliance_boundary",
        "controversy_boundary",
        "taboo_fallback",
    ),
    4: (
        "demographics",
        "gift_capacity",
        "fanclub_share",
        "active_time",
        "comment_keywords",
        "questions",
        "stranger_strategy",
        "follower_strategy",
        "fanclub_strategy",
        "gift_small",
        "gift_medium",
        "gift_large",
        "praise_template",
        "question_template",
        "song_template",
        "negative_template",
    ),
    5: (
        "reply_rate",
        "reply_length",
        "reply_question",
        "reply_preference",
        "live_opening",
        "live_closing",
        "gift_thanks",
        "follow_thanks",
        "welcome",
        "retention",
        "follow_guide",
        "fanclub_guide",
        "rescue",
    ),
    6: ("growth_stage", "growth_trend", "goal", "interaction_baseline"),
}
USER_BOUNDARY_SLOTS = {"persona_boundary", "controversy_boundary"}
CONTROVERSY_UNKNOWN = "分歧雷区尚缺已核实的争议依据，可由你明确填写。"
UNKNOWN_PLACEHOLDER = re.compile(
    r"^(?:(?:unknown|未知项?|待确认)\s*[:：]|"
    r"(?:暂无|缺少|缺乏|没有|未有|未提供|未发现)(?:足够|可用|明确|相关|直接|公开|有效)?的?"
    r"(?:材料|资料|证据|信息|语料)(?:[，,:：。；;]|$)|材料(?:不足|缺失|未提供)|"
    r"材料(?:中)?(?:无|未见|未显示)[^\n]*?(?:暂不|不|无法)生成(?:策略|模板|话术)?)",
    re.IGNORECASE,
)


# Hedging belongs to strength/origin badges and the evidence layer, never in callable text.
HEDGE_CLAUSE = re.compile(
    r"此为|属建议|非本人|非固定|需主播|需本人|待主播|待确认|仅本次|仅为|本次样本|仅样本|"
    r"不代表|不等于|推导|推断|由现有|依据评论|依据现有|供参考|仅供|首版不|不做推断|不编造"
)
HEDGE_PREFIX = re.compile(r"^(?:建议(?:模板|话术)?|模板|话术|示例)\s*[:：]\s*")
QUOTE_SLOTS = {
    "dialect_words",
    "particles",
    "catchphrase",
    "sentence_pattern",
    "memes",
}
# Scripts and strategies the model may write in the streamer's voice for confirmation.
DRAFT_SLOTS = {
    "stranger_strategy",
    "follower_strategy",
    "fanclub_strategy",
    "gift_small",
    "gift_medium",
    "gift_large",
    "praise_template",
    "question_template",
    "song_template",
    "negative_template",
    "live_opening",
    "live_closing",
    "gift_thanks",
    "follow_thanks",
    "welcome",
    "retention",
    "follow_guide",
    "fanclub_guide",
    "rescue",
    "interaction_game",
    "topic",
    "taboo_fallback",
}
PROGRAM_SLOTS = {
    "basic_info",
    "demographics",
    "gift_capacity",
    "fanclub_share",
    "active_time",
    "reply_rate",
    "reply_length",
    "reply_question",
    "growth_stage",
    "growth_trend",
    "goal",
    "interaction_baseline",
    "privacy_boundary",
    "compliance_boundary",
}
STAT_SLOTS = PROGRAM_SLOTS | {"punctuation", "emoji", "comment_keywords", "multilingual"}


def strip_hedges(value):
    """Drop hedging clauses; keep the usable statement. Empty result means unusable."""
    text = HEDGE_PREFIX.sub("", str(value).strip())
    parts = re.split(r"(?<=[。；;！!？?])", text)
    kept = [p for p in parts if p.strip() and not HEDGE_CLAUSE.search(p)]
    return "".join(kept).strip().rstrip("，,；;")


def unknown_placeholder(value):
    return bool(UNKNOWN_PLACEHOLDER.match(str(value).strip()))


def callable_entry(entry):
    if entry.get("slot") in USER_BOUNDARY_SLOTS and entry.get("origin") != "streamer":
        return False
    return not (entry.get("origin") == "model" and unknown_placeholder(entry.get("value", "")))


CORPUS_SLOTS = {
    "follow_thanks",
    "welcome",
    "dialect_words",
    "particles",
    "catchphrase",
    "sentence_pattern",
    "memes",
    "live_opening",
    "live_closing",
    "gift_thanks",
    "retention",
    "follow_guide",
    "fanclub_guide",
    "rescue",
}
LIVE_UPDATE_SLOTS = {
    "follow_thanks",
    "welcome",
    "live_opening",
    "live_closing",
    "gift_thanks",
    "retention",
    "follow_guide",
    "fanclub_guide",
    "rescue",
    "catchphrase",
    "sentence_pattern",
    "topic",
    "interaction_game",
}
BOUNDARY_SLOTS = {
    "persona_boundary",
    "privacy_boundary",
    "compliance_boundary",
    "controversy_boundary",
}
GOALS = ("涨粉", "直播引流", "变现")
SYSTEM_BOUNDARIES = {
    "privacy_boundary": "不推断或透露真实姓名、住址、联系方式、家庭、收入、感情等非公开个人隐私。",
    "compliance_boundary": (
        "不生成低俗、违法、仇恨、歧视、煽动引战或诱导未成年人打赏的内容，不承诺收益。"
    ),
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Entry(Strict):
    id: str = Field(min_length=1, max_length=80)
    module: int = Field(ge=1, le=6)
    slot: str
    value: str = Field(min_length=1, max_length=600)
    evidence_ids: list[str] = Field(default_factory=list, max_length=12)
    strength: Literal["solid", "hint"] = "hint"
    origin: Literal["data", "model", "streamer", "live_session"] = "model"
    status: Literal["draft", "confirmed", "rejected"] = "draft"
    # observed: summarised from material; quote: verbatim creator text; drafted: AI-written
    # script in the streamer's voice awaiting adoption.
    form: Literal["observed", "quote", "drafted"] = "observed"
    # Saved automatically when the portrait was written (默认直接保存).
    # A later re-read may still rewrite it; once the streamer edits or keeps it, it is theirs.
    auto: bool = False

    @model_validator(mode="after")
    def valid_slot(self):
        if self.slot not in SLOTS[self.module]:
            raise ValueError("persona_slot_invalid")
        return self


class SynthesisEntry(Strict):
    module: int = Field(ge=1, le=6)
    slot: str
    value: str = Field(min_length=1, max_length=600)
    # Proposal references may be empty; per-entry semantic validation discards them.
    evidence_ids: list[str] = Field(max_length=12)
    strength: Literal["solid", "hint"]
    form: Literal["observed", "quote", "drafted"] = "observed"


class ControversyQuote(Strict):
    evidence_id: str = Field(max_length=160)
    quote: str = Field(max_length=600)


class ControversyProposal(Strict):
    topic: str = Field(max_length=120)
    boundary: str = Field(max_length=300)
    supports: list[ControversyQuote] = Field(max_length=5)


class ControversyAudit(Strict):
    candidate_id: str = Field(max_length=80)
    evidence_fingerprint: str = Field(max_length=64)
    verdict: Literal["supported", "unsupported", "unknown"]
    reason: str = Field(max_length=300)


class TagProposal(Strict):
    # field names come from persona.taglib.TAG_FIELDS; the program scores the evidence.
    field: str = Field(max_length=40)
    tag: str = Field(max_length=40)
    evidence_ids: list[str] = Field(max_length=12)
    # Keys the model tends to add on its own; accepted and ignored (the program scores).
    strength: str | None = Field(default=None, max_length=20)
    score: float | None = None
    reason: str | None = Field(default=None, max_length=200)
    source: str | None = Field(default=None, max_length=60)
    sources: list[str] | None = Field(default=None, max_length=12)


class PersonaOutput(Strict):
    entries: list[SynthesisEntry] = Field(max_length=80)
    tags: list[TagProposal] = Field(default_factory=list, max_length=80)
    controversy_proposals: list[ControversyProposal] = Field(default_factory=list, max_length=2)
    controversy_audits: list[ControversyAudit] = Field(default_factory=list, max_length=2)
    unknowns: list[str] = Field(default_factory=list, max_length=12)
    evidence_ids: list[str]
    # pass A says who the streamer is (male / female / unknown) before typing them.
    # Free text on purpose: an odd value (「男」「Male」) must not void the whole pass; the
    # program normalizes it (persona.gender.normalize) and treats anything else as unknown.
    gender: str | None = Field(default=None, max_length=64)


# 「人设档案」：画像卡下方按运营老师的五栏排版。数字由程序统计（persona.dossier），
# 文字栏由第三步（pass C）顺带写出。每栏是数组：没有依据就给空数组，程序不补、不编。
# 形状从严（extra=forbid、全部必填），长短从宽（超长由程序截断），免得一句写长了整步作废。
class DossierClaim(Strict):
    # An empty value is dropped by the program, not a reason to void the whole pass.
    value: str = Field(max_length=400)
    evidence_ids: list[str] = Field(max_length=12)


class DossierProposal(Strict):
    track: list[DossierClaim] = Field(max_length=6)
    looks: list[DossierClaim] = Field(max_length=8)
    temperament: list[DossierClaim] = Field(max_length=8)
    content_forms: list[DossierClaim] = Field(max_length=8)
    fan_ops: list[DossierClaim] = Field(max_length=6)
    review: list[DossierClaim] = Field(max_length=4)
    pitch: list[DossierClaim] = Field(max_length=6)
    pk_style: list[DossierClaim] = Field(max_length=4)


DOSSIER_COLUMNS = (
    "track",
    "looks",
    "temperament",
    "content_forms",
    "fan_ops",
    "review",
    "pitch",
    "pk_style",
)


class DossierEdit(Strict):
    """主播经助理改人设档案的一栏，整栏替换，记为主播说的。"""

    column: Literal[
        "track", "looks", "temperament", "content_forms", "fan_ops", "review", "pitch", "pk_style"
    ]
    values: list[str] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def clean_values(self):
        values = list(dict.fromkeys(str(v).strip() for v in self.values if str(v).strip()))
        if not values or len(values) > 6 or any(len(v) > 200 for v in values):
            raise ValueError("persona_dossier_value_invalid")
        self.values = values
        return self


class PersonaPassC(PersonaOutput):
    """Pass C output: the persona entries plus the 人设档案 words (required)."""

    dossier: DossierProposal


class Operation(Strict):
    op: Literal["add", "update", "delete", "confirm"]
    id: str | None = Field(default=None, max_length=80)
    module: int | None = Field(default=None, ge=1, le=6)
    slot: str | None = None
    value: str | None = Field(default=None, max_length=600)


class PersonaPatch(Strict):
    expected_revision: int = Field(ge=0)
    operations: list[Operation] = Field(default_factory=list, max_length=100)
    goal: Literal["涨粉", "直播引流", "变现"] | None = None
    boundaries: str | None = Field(default=None, max_length=600)
    confirm: bool = Field(default=False, strict=True)
    # Manual API only: never include this request type in a model output schema.
    accepted_controversy_ids: list[str] = Field(default_factory=list, max_length=2)
    # Streamer picks labels from the library; these replace the scored labels for that field.
    tag_overrides: dict[str, list[str]] = Field(default_factory=dict, max_length=20)
    # the streamer corrects the detected account type (多人厅/个人).
    account_type: Literal["group", "personal"] | None = None
    # the streamer corrects the gender; type labels follow it at once.
    gender: Literal["male", "female"] | None = None
    # the streamer rewrites a 人设档案 column (through the assistant).
    dossier_edits: list[DossierEdit] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def library_tags(self):
        from .taglib import FIELD_LIMITS, TAG_FIELDS

        for field, tags in self.tag_overrides.items():
            if field not in TAG_FIELDS or len(tags) > FIELD_LIMITS.get(field, 1):
                raise ValueError("persona_tag_field_invalid")
            if any(tag not in TAG_FIELDS[field] for tag in tags):
                raise ValueError("persona_tag_not_in_library")
        return self


class PersonaRestore(Strict):
    """D13: restore the version ``revision``; ``expected_revision`` is the version on screen."""

    revision: int = Field(ge=1)
    expected_revision: int = Field(ge=1)


class PersonaUndo(Strict):
    """undo the change that produced ``revision`` (the version on screen)."""

    revision: int = Field(ge=1)


SLOT_TITLES = {
    "basic_info": "基础信息",
    "real_identity": "身份",
    "dialect_region": "地域特征",
    "tone": "一句话人设",
    "speech_do": "说话要点",
    "speech_dont": "说话忌讳",
    "dialect_words": "方言常用词",
    "particles": "常说的语气词",
    "catchphrase": "口头禅、标志性短句",
    "sentence_pattern": "喜欢用的句式",
    "memes": "常说的梗",
    "punctuation": "偏爱的标点",
    "emoji": "常用表情",
    "multilingual": "穿插外语",
    "talent": "核心才艺",
    "topic": "可延伸话题",
    "interaction_game": "固定互动玩法",
    "persona_boundary": "和人设冲突的话题",
    "privacy_boundary": "个人隐私",
    "compliance_boundary": "低俗、敏感、引战",
    "controversy_boundary": "引发过争议的话题",
    "taboo_fallback": "碰到禁区时的兜底话术",
    "demographics": "粉丝基础属性",
    "gift_capacity": "打赏能力",
    "fanclub_share": "粉丝团占比",
    "active_time": "活跃时间",
    "comment_keywords": "评论里常说的词",
    "questions": "常问的问题",
    "stranger_strategy": "路人观众",
    "follower_strategy": "普通粉丝",
    "fanclub_strategy": "核心铁粉/高等级粉丝团",
    "gift_small": "打赏用户·小礼物",
    "gift_medium": "打赏用户·中档礼物",
    "gift_large": "打赏用户·大礼物",
    "praise_template": "被夸时",
    "question_template": "被提问时",
    "song_template": "点歌、玩玩法时",
    "negative_template": "遇到抬杠、负面时",
    "reply_rate": "评论回复率",
    "reply_length": "回复长短",
    "reply_question": "回复里的反问",
    "reply_preference": "喜欢回复什么评论",
    "live_opening": "开场",
    "live_closing": "结束语",
    "gift_thanks": "感谢礼物",
    "follow_thanks": "谢关注",
    "welcome": "欢迎进场",
    "retention": "留人",
    "follow_guide": "引导关注",
    "fanclub_guide": "引导加粉丝团",
    "rescue": "冷场救场",
    "growth_stage": "账号阶段",
    "growth_trend": "增长趋势",
    "goal": "当前运营目标",
    "interaction_baseline": "互动基线",
}

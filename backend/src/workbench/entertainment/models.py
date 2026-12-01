from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ResolveRequest(StrictModel):
    platform: Literal["douyin", "kuaishou"]
    query: str = Field(min_length=1, max_length=1000)


class ConfirmRequest(StrictModel):
    candidate_id: str
    confirmed: bool = Field(strict=True)
    platform: Literal["douyin", "kuaishou"] | None = None
    # 新用户引导：试看别人正在直播的主播，不是本人账号。
    trial: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def confirmation_required(self):
        if self.confirmed is not True:
            raise ValueError("confirmation_required")
        return self


class TrialStart(StrictModel):
    room_id: str = Field(min_length=1, max_length=40)


class TrialLookup(StrictModel):
    query: str = Field(min_length=1, max_length=500)


class OnboardingProgress(StrictModel):
    welcome_seen: bool | None = Field(default=None, strict=True)
    tour_done: bool | None = Field(default=None, strict=True)
    tips_seen: list[str] = Field(default_factory=list, max_length=16)


class Trait(StrictModel):
    category: Literal["定位", "表达风格", "观众兴趣", "常用话题"]
    text: str
    evidence_ids: list[str] = Field(min_length=1, max_length=10)


class Topic(StrictModel):
    id: str
    title: str
    opening: str
    outline: list[str]
    question: str
    evidence_ids: list[str] = Field(min_length=1, max_length=10)


class ProfileOutput(StrictModel):
    summary: str
    traits: list[Trait]
    topics: list[Topic]
    unknowns: list[str]
    evidence_ids: list[str]


class Segment(StrictModel):
    role: Literal["welcome", "chat", "topic", "performance", "closing"] | None = None
    title: str = Field(min_length=1, max_length=60)
    minutes: int = Field(ge=1, le=180)


class PlanPatch(StrictModel):
    expected_revision: int = Field(ge=0)
    has_talent: bool = False
    talents: list[str] = Field(default_factory=list, max_length=10)
    other_talent: str = Field(default="", max_length=100)
    tonight: str = Field(default="", max_length=10000)
    tonight_intent: Literal["unchanged", "user_edit", "user_clear", "suggestion_apply"] | None = (
        None
    )
    suggestion_id: str | None = Field(default=None, max_length=100)
    suggestion_version: int | None = Field(default=None, ge=1)
    suggestion_input_token: str | None = Field(default=None, max_length=128)
    boundaries: str = Field(default="", max_length=2000)
    tone: Literal[
        "温柔陪伴",
        "活泼俏皮",
        "自然聊天",
        "真诚走心",
        "温柔自然",
        "活泼开朗",
        "知性治愈",
        "沉浸文艺",
    ] = "自然聊天"
    topic_ids: list[str] = Field(default_factory=list, max_length=30)
    segments: list[Segment] = Field(default_factory=list, max_length=12)
    review_focuses: list["ReviewFocusEdit"] | None = Field(default=None, max_length=30)


class ReviewFocusEdit(StrictModel):
    id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=1200)


class ReadyRequest(StrictModel):
    expected_profile_revision: int = Field(ge=1, strict=True)
    expected_revision: int = Field(ge=0)
    identity_confirmed: Literal[True]
    talent_confirmed: Literal[True]
    plan_confirmed: Literal[True]


class WorkObservation(StrictModel):
    observation: str
    expression: str
    audience_topics: list[str]
    limitations: list[str]
    evidence_ids: list[str]


class Opening(StrictModel):
    text: str = Field(max_length=1000)
    evidence_ids: list[str]

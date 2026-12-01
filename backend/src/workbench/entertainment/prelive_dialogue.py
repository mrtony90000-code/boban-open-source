"""Pure, bounded contracts for a single preparation's text dialogue.

Tokens bind inputs, not authority. Callers must also enforce the signed owner,
the captured workspace lease, and the current versions inside their transaction.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .models import PlanPatch
from .planning import normalize_segments

FIELDS = ("tonight", "boundaries", "has_talent", "talents", "other_talent", "tone", "segments")
FieldName = Literal[
    "tonight", "boundaries", "has_talent", "talents", "other_talent", "tone", "segments"
]
REQUEST_ID = r"^[a-zA-Z0-9_-]+$"
INPUT_TOKEN = r"^prelive-input-v1:[a-f0-9]{64}$"
PROPOSAL_TOKEN = r"^prelive-proposal-v1:[a-f0-9]{64}$"


class DialogueError(ValueError):
    def __init__(self, code, message=None, status=409):
        self.code = code
        self.message = message or "本次整理暂未完成；你的输入已保留，请核对后继续。"
        self.status = status
        super().__init__(code)


def canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def token(purpose, owner, epoch, value):
    if purpose not in {"input", "proposal"}:
        raise ValueError("unknown_prelive_token_purpose")
    return f"prelive-{purpose}-v1:" + digest({"owner": owner, "epoch": epoch, "value": value})


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CreateRequest(Strict):
    request_id: str = Field(min_length=1, max_length=100, pattern=REQUEST_ID)
    expected_plan_revision: int = Field(ge=1)
    expected_profile_revision: int = Field(ge=1)
    expected_input_token: str = Field(pattern=INPUT_TOKEN)
    mode: Literal["new", "reconfirm"] = "new"
    timezone: str | None = Field(default=None, max_length=100)


class VersionRequest(Strict):
    request_id: str = Field(min_length=1, max_length=100, pattern=REQUEST_ID)
    expected_session_revision: int = Field(ge=1)


class ResumeRequest(VersionRequest):
    expected_plan_revision: int = Field(ge=1)
    expected_profile_revision: int = Field(ge=1)
    expected_input_token: str = Field(pattern=INPUT_TOKEN)


class MessageRequest(ResumeRequest):
    text: str = Field(max_length=4000)
    answer_kind: Literal["text", "skip"] = "text"

    @model_validator(mode="after")
    def nonempty(self):
        if self.answer_kind == "text" and not self.text.strip():
            raise ValueError("prelive_message_required")
        return self


class CancelRequest(Strict):
    request_id: str = Field(min_length=1, max_length=100, pattern=REQUEST_ID)
    round_id: str = Field(min_length=1, max_length=100, pattern=REQUEST_ID)


class Question(Strict):
    field: FieldName
    text: str = Field(min_length=1, max_length=200)


class ProposedChange(Strict):
    field: FieldName
    proposed_value: Any
    source_ids: list[str] = Field(min_length=1, max_length=16)
    uncertainty_ids: list[str] = Field(max_length=8)
    reason: str = Field(min_length=1, max_length=300)


class Uncertainty(Strict):
    id: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=300)


class DialogueOutput(Strict):
    status: Literal["question", "review"]
    question: Question | None
    changes: list[ProposedChange] = Field(max_length=7)
    uncertainties: list[Uncertainty] = Field(max_length=8)
    evidence_ids: list[str] = Field(max_length=48)


class ConfirmedItem(Strict):
    change_id: str = Field(min_length=1, max_length=100)
    field: FieldName
    mode: Literal["accept", "user_edit"]
    value: Any
    confirmed: bool

    @model_validator(mode="after")
    def explicit_confirmation(self):
        if self.confirmed is not True:
            raise ValueError("prelive_confirmation_required")
        return self


class CommitRequest(ResumeRequest):
    proposal_version: int = Field(ge=0)
    proposal_token: str = Field(pattern=PROPOSAL_TOKEN)
    items: list[ConfirmedItem] = Field(min_length=1, max_length=7)


DEFAULTS = {
    "timeout_seconds": 45,
    "max_output_tokens": 2400,
    "max_input_chars": 24000,
    "max_message_chars": 2000,
    "max_total_message_chars": 6000,
    "max_evidence": 8,
    "max_requests": 3,
    "max_questions": 2,
}
RANGES = {
    "timeout_seconds": (1, 90),
    "max_output_tokens": (256, 3000),
    "max_input_chars": (4000, 32000),
    "max_message_chars": (200, 4000),
    "max_total_message_chars": (200, 6000),
    "max_evidence": (0, 8),
    "max_requests": (1, 3),
    "max_questions": (0, 2),
}


def limits_from(settings):
    result = {}
    for name, default in DEFAULTS.items():
        value = settings.get("prelive_dialogue_" + name, default)
        low, high = RANGES[name]
        if type(value) is not int or not low <= value <= high:
            raise ValueError("invalid_prelive_dialogue_setting:" + name)
        result[name] = value
    return result


def timezone_hint(value):
    if value is None:
        return None
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise DialogueError(
            "prelive_timezone_invalid", "时区信息无效，请刷新后继续。", 422
        ) from None
    return value


@dataclass(frozen=True)
class DialogueInput:
    context: dict
    sources: dict
    binding: dict
    dependencies: dict
    input_token: str
    unavailable_sources: list | None = None


def _evidence_body(item):
    return {
        key: item[key]
        for key in (
            "id",
            "account_id",
            "kind",
            "text",
            "transcript",
            "visual_observation",
            "expression_observation",
            "media_status",
            "asr_status",
            "audio_complete",
            "media_limitations",
            "created_at",
            "create_time",
        )
        if key in item
    }


def build_input(owner, epoch, snapshot, limits):
    """Select once. Dependencies include only actually supplied observations."""
    account, profile, plan = (snapshot.get(name) or {} for name in ("account", "profile", "plan"))
    key = account.get("id")
    if not key or plan.get("account_id", key) != key:
        raise DialogueError("account_not_found", "没有找到当前账号。", 404)
    if not profile.get("persona_revision"):
        raise DialogueError("profile_required", "请先保存已确认的主播画像。")
    if not plan.get("id") or not plan.get("revision"):
        raise DialogueError("plan_required", "请先打开并保存今晚方案。")
    sources, dependencies, unavailable = {}, {"evidence": []}, []
    base_values = {field: deepcopy(plan.get(field)) for field in FIELDS}
    context = {
        "current_plan": base_values,
        "confirmed_profile": __import__(
            "workbench.entertainment.planning", fromlist=["persona_inputs"]
        ).persona_inputs(profile),
        "sources": [],
        "scope_notice": "只整理本次准备；自述、观察、未来建议各自标源，不证明身份或经历。",
        "omitted_source_entries": 0,
    }

    def add(kind, text, metadata=None, *, required=False):
        if not isinstance(text, str) or not text.strip():
            return None
        ref = "source-" + str(len(sources) + 1)
        source = {"id": ref, "kind": kind, "text": text, **(metadata or {})}
        candidate = {**context, "sources": [*context["sources"], source]}
        if len(canonical(candidate)) > limits["max_input_chars"]:
            if required:
                raise DialogueError(
                    "prelive_input_limit", "已保存资料过长，请先精简今晚方案。", 422
                )
            context["omitted_source_entries"] += 1
            unavailable.append({"kind": kind, "reason": "input_budget"})
            return None
        sources[ref] = source
        context["sources"].append(source)
        return ref

    for field, value in context["confirmed_profile"].items():
        add(
            "confirmed_profile",
            value,
            {"field": field, "revision": profile["revision"]},
            required=True,
        )
    add(
        "saved_plan",
        canonical(base_values),
        {
            "revision": plan["revision"],
            "provenance": deepcopy(plan.get("tonight_provenance")),
            "prior_preparation": {
                key: deepcopy((plan.get("prelive_context") or {}).get(key))
                for key in (
                    "preparation_scope_id",
                    "anchored_at",
                    "timezone",
                    *(
                        ("field_origins", "origin_sources", "legacy_unscoped_origin_ids")
                        if (plan.get("prelive_context") or {}).get("version") == 2
                        else ("confirmed_statements", "reconfirmed_from")
                    ),
                )
            }
            if plan.get("prelive_context")
            else None,
        },
        required=True,
    )
    if len(canonical(context)) > limits["max_input_chars"]:
        raise DialogueError("prelive_input_limit", "已保存资料过长，请先精简今晚方案。", 422)
    bio_ref = add(
        "public_observation",
        account.get("bio"),
        {"label": "公开简介，不证明亲历", "source_origin": "account_bio"},
    )
    if bio_ref:
        dependencies["account_bio"] = digest(account.get("bio"))
    analysis = snapshot.get("analysis") or {}
    analysis_used = False
    snapshots = snapshot.get("snapshots") or {}
    evidence_seen = set()
    if analysis.get("account_id", key) == key:
        for topic in analysis.get("topics", [])[:3]:
            if not isinstance(topic, dict) or not topic.get("evidence_ids"):
                continue
            sid = topic.get("evidence_snapshot_id") or analysis.get("evidence_snapshot_id")
            frozen = snapshots.get(sid) or {}
            if frozen.get("account_id") != key:
                continue
            originals = {
                item.get("id"): item for item in frozen.get("items", []) if isinstance(item, dict)
            }
            refs = []
            for evidence_id in topic["evidence_ids"]:
                item = originals.get(evidence_id)
                if not item or item.get("account_id", key) != key:
                    refs = []
                    break
                prior = next(
                    (
                        s["id"]
                        for s in sources.values()
                        if s.get("evidence_snapshot_id") == sid
                        and s.get("evidence_id") == evidence_id
                    ),
                    None,
                )
                if prior:
                    refs.append(prior)
                    continue
                if len(evidence_seen) >= limits["max_evidence"]:
                    refs = []
                    break
                body = _evidence_body(item)
                ref = add(
                    "public_observation",
                    canonical(body),
                    {
                        "evidence_snapshot_id": sid,
                        "evidence_id": evidence_id,
                    },
                )
                if not ref:
                    refs = []
                    break
                refs.append(ref)
                evidence_seen.add((sid, evidence_id))
                dependencies["evidence"].append(
                    {"snapshot_id": sid, "id": evidence_id, "digest": digest(body)}
                )
            if refs and add(
                "model_observation",
                canonical(
                    {k: topic[k] for k in ("id", "title", "outline", "question") if k in topic}
                ),
                {"original_source_ids": refs, "analysis_revision": analysis.get("revision", 0)},
            ):
                analysis_used = True
    if analysis_used:
        dependencies["analysis_revision"] = analysis.get("revision", 0)
    suggestion = snapshot.get("i9") or {}
    if (
        suggestion.get("status") == "ready"
        and suggestion.get("account_id") == key
        and suggestion.get("owner_epoch") == epoch
        and suggestion.get("plan_id") == plan["id"]
        and (suggestion.get("input_binding") or {}).get("plan_revision") == plan["revision"]
        and (suggestion.get("input_binding") or {}).get("profile_revision") == profile["revision"]
    ):
        result = suggestion.get("result") or {}
        if add(
            "i9_suggestion",
            result.get("tonight"),
            {
                "suggestion_id": suggestion.get("id"),
                "suggestion_version": suggestion.get("revision"),
                "input_token": suggestion.get("input_token"),
                "original_sources": result.get("sources", {}),
            },
        ):
            dependencies["i9"] = {
                "id": suggestion.get("id"),
                "revision": suggestion.get("revision"),
            }
    binding = {
        "owner_epoch": epoch,
        "account_id": key,
        "plan_id": plan["id"],
        "plan_revision": plan["revision"],
        "profile_revision": profile["revision"],
        "source_fingerprint": digest(sources),
    }
    return DialogueInput(
        deepcopy(context),
        deepcopy(sources),
        binding,
        dependencies,
        token("input", owner, epoch, {**binding, "dependencies": dependencies}),
        unavailable,
    )


def inputs_match(frozen, snapshot):
    """Do not reselect evidence: unrelated newly collected items are irrelevant."""
    binding, deps = frozen["binding"], frozen["dependencies"]
    account, plan, profile = (snapshot.get(n) or {} for n in ("account", "plan", "profile"))
    if (
        account.get("id") != binding["account_id"]
        or plan.get("account_id", account.get("id")) != binding["account_id"]
        or plan.get("id") != binding["plan_id"]
        or plan.get("revision") != binding["plan_revision"]
        or profile.get("revision") != binding["profile_revision"]
    ):
        return False
    if "account_bio" in deps and digest(account.get("bio")) != deps["account_bio"]:
        return False
    analysis = snapshot.get("analysis") or {}
    if "analysis_revision" in deps and (
        analysis.get("account_id", account.get("id")) != account.get("id")
        or analysis.get("revision", 0) != deps["analysis_revision"]
    ):
        return False
    for dependency in deps["evidence"]:
        frozen_snapshot = (snapshot.get("snapshots") or {}).get(dependency["snapshot_id"]) or {}
        if frozen_snapshot.get("account_id") != account.get("id"):
            return False
        item = next(
            (i for i in frozen_snapshot.get("items", []) if i.get("id") == dependency["id"]), None
        )
        if item is None or digest(_evidence_body(item)) != dependency["digest"]:
            return False
    if "i9" in deps:
        i9 = snapshot.get("i9") or {}
        if any(i9.get(k) != v for k, v in deps["i9"].items()):
            return False
    return True


def selected_dependencies(frozen, sources):
    """Only material present in this round can invalidate its result."""
    original = frozen.get("dependencies") or {}
    evidence = {(s.get("evidence_snapshot_id"), s.get("evidence_id")) for s in sources.values()}
    selected = {
        "evidence": [
            deepcopy(item)
            for item in original.get("evidence", [])
            if (item["snapshot_id"], item["id"]) in evidence
        ]
    }
    if any(s.get("source_origin") == "account_bio" for s in sources.values()):
        if "account_bio" in original:
            selected["account_bio"] = original["account_bio"]
    if any(s["kind"] == "model_observation" for s in sources.values()):
        if "analysis_revision" in original:
            selected["analysis_revision"] = original["analysis_revision"]
    if any(s["kind"] == "i9_suggestion" for s in sources.values()) and "i9" in original:
        selected["i9"] = deepcopy(original["i9"])
    return selected


def select_round_input(
    frozen, messages, scope, round_number, questions_asked, limits, *, clarifications=()
):
    if (
        len(messages) > limits["max_requests"]
        or any(len(m["text"]) > limits["max_message_chars"] for m in messages)
        or sum(len(m["text"]) for m in messages) > limits["max_total_message_chars"]
    ):
        raise DialogueError("prelive_input_limit", "本次说明过长，请精简后再发送。", 422)
    context = deepcopy(frozen["context"])
    sources = {
        ref: deepcopy(s)
        for ref, s in frozen["sources"].items()
        if s["kind"] in {"confirmed_profile", "saved_plan"}
    }
    optional = [(ref, source) for ref, source in frozen["sources"].items() if ref not in sources]
    context["sources"] = list(sources.values())
    context["dialogue"] = []
    if len(clarifications) > limits["max_questions"]:
        raise DialogueError("prelive_question_limit")
    for message in messages:
        ref = "user-" + message["id"]
        source = {
            "id": ref,
            "kind": "user_statement",
            "text": message["text"],
            "message_id": message["id"],
            "created_at": message["created_at"],
            "answer_kind": message["answer_kind"],
        }
        sources[ref] = source
        context["sources"].append(source)
        user_turn = {"role": "user", "message_id": message["id"], "source_id": ref}
        if message.get("in_reply_to_round_id"):
            user_turn["in_reply_to_round_id"] = message["in_reply_to_round_id"]
        context["dialogue"].append(user_turn)
        for question in clarifications:
            if question["after_message_id"] == message["id"]:
                context["dialogue"].append(
                    {
                        "role": "assistant",
                        "kind": "assistant_clarification",
                        "round_id": question["round_id"],
                        "field": question["field"],
                        "text": question["text"],
                    }
                )
    context.update(
        scope=deepcopy(scope),
        round_number=round_number,
        questions_asked=questions_asked,
        max_questions=limits["max_questions"],
        final_round=round_number >= limits["max_requests"],
    )
    initial_omitted = context["omitted_source_entries"]
    context["omitted_source_entries"] = initial_omitted + len(optional)
    if len(canonical(context)) > limits["max_input_chars"]:
        raise DialogueError(
            "prelive_input_limit", "本次说明与必要上下文超过整理容量，请精简后再发送。", 422
        )
    omitted = []
    for ref, source in optional:
        if not set(source.get("original_source_ids", [])).issubset(sources):
            omitted.append({"source_id": ref, "reason": "dependency_omitted"})
            continue
        candidate = {
            **context,
            "sources": [*context["sources"], deepcopy(source)],
            "omitted_source_entries": context["omitted_source_entries"] - 1,
        }
        if len(canonical(candidate)) > limits["max_input_chars"]:
            omitted.append({"source_id": ref, "reason": "input_budget"})
            continue
        context = candidate
        sources[ref] = deepcopy(source)
    selection = {
        "used_source_ids": list(sources),
        "omitted_sources": omitted,
        "unavailable_source_entries": initial_omitted,
        "unavailable_sources": deepcopy(frozen.get("unavailable_sources") or []),
        "dependencies": selected_dependencies(frozen, sources),
    }
    return context, sources, selection


def round_input(
    frozen, messages, scope, round_number, questions_asked, limits, *, clarifications=()
):
    context, sources, _ = select_round_input(
        frozen,
        messages,
        scope,
        round_number,
        questions_asked,
        limits,
        clarifications=clarifications,
    )
    return context, sources


def _validated_values(values, *, exact_fields=None):
    for field in ("tonight", "boundaries", "other_talent", "tone"):
        if field in values and type(values[field]) is not str:
            raise DialogueError("prelive_value_invalid", status=422)
    if "has_talent" in values and type(values["has_talent"]) is not bool:
        raise DialogueError("prelive_value_invalid", status=422)
    if "talents" in values and (
        type(values["talents"]) is not list
        or any(type(t) is not str for t in values["talents"])
        or len(values["talents"]) != len(set(values["talents"]))
    ):
        raise DialogueError("prelive_value_invalid", status=422)
    if "segments" in values:
        for segment in values["segments"] if type(values["segments"]) is list else [None]:
            if (
                not isinstance(segment, dict)
                or set(segment) - {"role", "title", "minutes"}
                or type(segment.get("minutes")) is not int
            ):
                raise DialogueError("prelive_value_invalid", status=422)
    try:
        checked = PlanPatch(expected_revision=1, **values).model_dump()
        if "segments" in values:
            normalized = normalize_segments(checked["segments"], has_talent=checked["has_talent"])
            # Unselected legacy segments may have canonical titles without a
            # stored role. Validate their interpreted meaning but never persist
            # that projection. Explicitly selected values must already be exact.
            if (exact_fields is None or "segments" in exact_fields) and normalized != values[
                "segments"
            ]:
                raise ValueError("prelive_hidden_normalization")
        return {field: checked[field] for field in values}
    except (ValidationError, ValueError, TypeError):
        raise DialogueError(
            "prelive_value_invalid", "请核对才艺与本场环节，所有改动都需明确确认。", 422
        ) from None


def validate_output(
    value, sources, base_plan, *, final_round=False, questions_asked=0, max_questions=2
):
    try:
        output = DialogueOutput.model_validate(value).model_dump()
    except ValidationError:
        raise DialogueError("prelive_output_invalid") from None
    used = output["evidence_ids"]
    if len(set(used)) != len(used) or not set(used).issubset(sources):
        raise DialogueError("prelive_references_invalid")
    if (output["status"] == "question") != (output["question"] is not None):
        raise DialogueError("prelive_output_invalid")
    if output["status"] == "question" and output["changes"]:
        raise DialogueError("prelive_output_invalid")
    if output["question"] and (
        final_round or questions_asked >= max_questions or not output["question"]["text"].strip()
    ):
        raise DialogueError("prelive_question_limit")
    uncertainties = output["uncertainties"]
    ids = {item["id"] for item in uncertainties}
    if len(ids) != len(uncertainties) or any(not item["text"].strip() for item in uncertainties):
        raise DialogueError("prelive_output_invalid")
    changes, fields, union = [], set(), set()
    for change in output["changes"]:
        field, refs = change["field"], change["source_ids"]
        if (
            field in fields
            or not set(refs).issubset(sources)
            or not set(change["uncertainty_ids"]).issubset(ids)
        ):
            raise DialogueError("prelive_references_invalid")
        if not change["reason"].strip():
            raise DialogueError("prelive_output_invalid")
        fields.add(field)
        union.update(refs)
        proposed = change["proposed_value"]
        # Joint dependencies are checked on the exact chosen subset at commit.
        if field != "segments":
            _validated_values({field: proposed})
        else:
            _validated_values({"segments": proposed, "has_talent": True})
        if field in {"talents", "other_talent", "segments"} or (field == "has_talent" and proposed):
            if not any(sources[r]["kind"] in {"user_statement", "user_correction"} for r in refs):
                raise DialogueError("prelive_user_basis_required")
        if canonical(proposed) != canonical(base_plan.get(field)):
            changes.append(
                {
                    **change,
                    "change_id": "change-" + field,
                    "old_value": deepcopy(base_plan.get(field)),
                }
            )
    if union != set(used):
        raise DialogueError("prelive_references_invalid")
    return {**output, "changes": changes}


def reconfirm_proposal(base_plan, sources):
    ref = next(ref for ref, source in sources.items() if source["kind"] == "saved_plan")
    proposed = deepcopy(base_plan)
    try:
        proposed["segments"] = normalize_segments(
            base_plan.get("segments"), has_talent=base_plan.get("has_talent")
        )
    except (TypeError, ValueError):
        raise DialogueError("prelive_value_invalid", "请先核对已保存的本场环节。", 422) from None
    legacy_segments = proposed["segments"] != base_plan.get("segments")
    return {
        "status": "review",
        "question": None,
        "uncertainties": [],
        "evidence_ids": [ref],
        "changes": [
            {
                "change_id": "change-" + field,
                "field": field,
                "old_value": deepcopy(base_plan.get(field)),
                "proposed_value": deepcopy(proposed.get(field)),
                "source_ids": [ref],
                "uncertainty_ids": [],
                "reason": "已整理上次的节目安排，请逐项核对；确认后才会保存。"
                if field == "segments" and legacy_segments
                else "复核此项是否仍适用于新一场。",
            }
            for field in FIELDS
        ],
    }


def build_confirmed_patch(base_plan, proposal, items, sources, *, reconfirm=False):
    proposed = {item["change_id"]: item for item in proposal["changes"]}
    patch, confirmed, result_sources = {}, [], deepcopy(sources)
    for raw in items:
        try:
            item = ConfirmedItem.model_validate(raw).model_dump()
        except ValidationError:
            raise DialogueError("prelive_confirmation_required", status=422) from None
        field = item["field"]
        if field in patch:
            raise DialogueError("prelive_confirmation_invalid", status=422)
        original = proposed.get(item["change_id"])
        if item["mode"] == "accept":
            if (
                not original
                or original["field"] != field
                or canonical(original["proposed_value"]) != canonical(item["value"])
            ):
                raise DialogueError("prelive_proposal_changed")
            refs = original["source_ids"]
        else:
            if (
                not (original and original["field"] == field)
                and item["change_id"] != "manual:" + field
            ):
                raise DialogueError("prelive_confirmation_invalid", status=422)
            ref = "edit-" + field
            result_sources[ref] = {
                "id": ref,
                "kind": "user_correction",
                "field": field,
                "text": canonical(item["value"]),
            }
            refs = [ref]
        patch[field] = deepcopy(item["value"])
        confirmed.append(
            {
                "field": field,
                "old_value": deepcopy(base_plan.get(field)),
                "value": deepcopy(item["value"]),
                "source_ids": refs,
                "edited_by_user": item["mode"] == "user_edit",
            }
        )
    if not patch or (reconfirm and set(patch) != set(FIELDS)):
        raise DialogueError("prelive_confirmation_required", "请逐项看一遍今晚方案。", 422)
    final = {field: deepcopy(base_plan.get(field)) for field in FIELDS}
    final.update(patch)
    _validated_values(final, exact_fields=set(patch))
    if final["has_talent"]:
        if not final["talents"] or (
            "其他" in final["talents"] and not final["other_talent"].strip()
        ):
            raise DialogueError("prelive_talent_required", status=422)
    elif final["talents"] or final["other_talent"]:
        raise DialogueError(
            "prelive_talent_dependencies", "关闭才艺时，请同时确认才艺项目与表演环节的修改。", 422
        )
    return patch, confirmed, result_sources


def _origin_record(source, anchor, recorded_at):
    allowed = {
        "id",
        "kind",
        "field",
        "text",
        "created_at",
        "message_id",
        "revision",
        "evidence_id",
        "evidence_snapshot_id",
        "suggestion_id",
        "suggestion_version",
        "origin_preparation_scope_id",
        "origin_anchored_at",
        "origin_timezone",
    }
    record = {key: deepcopy(value) for key, value in source.items() if key in allowed}
    record.setdefault("origin_preparation_scope_id", anchor.get("preparation_scope_id"))
    record.setdefault("origin_anchored_at", anchor.get("anchored_at"))
    record.setdefault("origin_timezone", anchor.get("timezone"))
    if record.get("kind") == "user_correction":
        record.setdefault("created_at", recorded_at)
    if len(str(record.get("text", ""))) > 32000:
        raise DialogueError("prelive_provenance_limit", "来源记录过长，请核对本场说明。", 422)
    return record


def _prior_origins(prior, base_plan):
    """Normalize current field provenance; never grow a linked list of chats."""
    records, fields = {}, {}
    old_records = prior.get("origin_sources") or {}
    for field, entry in (prior.get("field_origins") or {}).items():
        if field not in (*FIELDS, "topic_ids", "review_focuses") or entry.get(
            "value_fingerprint"
        ) != digest(base_plan.get(field)):
            continue
        refs = entry.get("source_ids", [])
        if len(refs) > 16 or any(ref not in old_records for ref in refs):
            raise DialogueError("prelive_provenance_invalid")
        fields[field] = deepcopy(entry)
        records.update({ref: deepcopy(old_records[ref]) for ref in refs})
    legacy_sources = {
        source["id"]: source
        for source in [*prior.get("source_refs", []), *prior.get("confirmed_statements", [])]
        if source.get("id")
    }
    for change in prior.get("field_changes", []):
        field = change.get("field")
        if field in fields or field not in FIELDS or change.get("value") != base_plan.get(field):
            continue
        refs = []
        for ref in change.get("source_ids", []):
            if ref in legacy_sources:
                record = _origin_record(legacy_sources[ref], prior, prior.get("confirmed_at"))
                identifier = "origin-" + digest(record)
                records[identifier] = record
                refs.append(identifier)
        if refs:
            fields[field] = {
                "value_fingerprint": digest(base_plan.get(field)),
                "source_ids": refs,
                "applicability": {
                    "preparation_scope_id": prior.get("preparation_scope_id"),
                    "confirmed_at": prior.get("confirmed_at"),
                },
            }
    # Old one-hop reconfirm records lost the field mapping. Preserve them as
    # explicitly unscoped legacy provenance, never invent which field they prove.
    legacy_unscoped = list(prior.get("legacy_unscoped_origin_ids") or [])
    if any(ref not in old_records for ref in legacy_unscoped):
        raise DialogueError("prelive_provenance_invalid")
    records.update({ref: deepcopy(old_records[ref]) for ref in legacy_unscoped})
    if not prior.get("origin_sources"):
        for source in (prior.get("reconfirmed_from") or {}).get("confirmed_statements", []):
            record = _origin_record(
                source, prior.get("reconfirmed_from") or prior, prior.get("confirmed_at")
            )
            identifier = "origin-" + digest(record)
            records[identifier] = record
            legacy_unscoped.append(identifier)
    return records, fields, legacy_unscoped


def context_for_plan(session, confirmed, sources, confirmed_at):
    used = {ref for item in confirmed for ref in item["source_ids"]}
    base_plan = session["frozen"].get("base_plan", {})
    prior = base_plan.get("prelive_context") or {}
    records, field_origins, unscoped = _prior_origins(prior, base_plan)
    for item in confirmed:
        field, value = item["field"], item["value"]
        previous = field_origins.get(field)
        carry = (
            session["mode"] == "reconfirm"
            and not item["edited_by_user"]
            and previous
            and previous["value_fingerprint"] == digest(value)
        )
        refs = list(previous["source_ids"]) if carry else []
        if not carry:
            for ref in item["source_ids"]:
                record = _origin_record(sources[ref], session["scope"], confirmed_at)
                identifier = "origin-" + digest(record)
                records[identifier] = record
                refs.append(identifier)
        field_origins[field] = {
            "value_fingerprint": digest(value),
            "source_ids": list(dict.fromkeys(refs)),
            "applicability": {
                "preparation_scope_id": session["scope"]["preparation_scope_id"],
                "confirmed_at": confirmed_at,
            },
        }
    referenced = set(unscoped)
    for entry in field_origins.values():
        if len(entry["source_ids"]) > 16:
            raise DialogueError("prelive_provenance_limit")
        referenced.update(entry["source_ids"])
    if len(referenced) > 112:
        raise DialogueError("prelive_provenance_limit")
    records = {ref: records[ref] for ref in sorted(referenced)}
    statements = [
        deepcopy(source)
        for ref, source in records.items()
        if ref not in unscoped and source.get("kind") in {"user_statement", "user_correction"}
    ]
    metadata = {
        "version": 2,
        "preparation_scope_id": session["scope"]["preparation_scope_id"],
        "dialogue_session_id": session["id"],
        "used_live_session_id": None,
        "anchored_at": session["scope"]["anchored_at"],
        "timezone": session["scope"]["timezone"],
        "source_session_revision": session["revision"],
        "confirmed_at": confirmed_at,
        "confirmed_statements": statements,
        "origin_sources": records,
        "field_origins": field_origins,
        "legacy_unscoped_origin_ids": unscoped,
        "field_changes": confirmed,
        "source_refs": [
            {
                key: value
                for key, value in sources[ref].items()
                if key
                in {
                    "id",
                    "kind",
                    "field",
                    "revision",
                    "message_id",
                    "evidence_id",
                    "evidence_snapshot_id",
                    "suggestion_id",
                    "suggestion_version",
                }
            }
            for ref in sorted(used)
        ],
        "uncertainties": deepcopy(session["proposal"]["uncertainties"]),
        "origin_binding": deepcopy(session.get("current_input", session["frozen"])["binding"]),
        "status": "active",
    }
    if session["mode"] == "reconfirm":
        metadata["reconfirmed_from"] = {
            "preparation_scope_id": prior.get("preparation_scope_id"),
            "anchored_at": prior.get("anchored_at"),
            "timezone": prior.get("timezone"),
            "confirmed_statements": statements,
        }
    return metadata

"""Evidence-bound preparation proposals. Reading never generates or saves a plan."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from dataclasses import dataclass
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .planning import effective_prelive_context
from .prelive_dialogue_controller import assistance_view, claim_assistance, release_assistance
from .profile_view import has_count_claim
from .provenance import input_provenance
from .store import encode, now
from .workspace_reset import WorkspaceResetError, check_lease, current_lease

JOB_KIND = "preparation-suggestion"
CONTROL_KIND = "preparation-suggestion-control"
ACTIVE = {"running"}
INTENTS = {"unchanged", "user_edit", "user_clear", "suggestion_apply"}


class SuggestionError(ValueError):
    def __init__(self, code, message="今晚内容建议暂时不可用，请稍后重试。", status=409):
        self.code, self.message, self.status = code, message, status
        super().__init__(code)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SuggestionRequest(Strict):
    request_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    mode: str = Field(pattern=r"^(ensure|refresh)$")
    expected_profile_revision: int = Field(ge=1)
    expected_plan_revision: int = Field(ge=1)
    expected_input_token: str = Field(pattern=r"^[a-f0-9]{64}$")


class SuggestedPart(Strict):
    text: str = Field(min_length=1, max_length=600)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)


class SuggestionOutput(Strict):
    status: str = Field(pattern=r"^(ready|needs_info)$")
    goal: SuggestedPart | None
    talking_points: list[SuggestedPart] = Field(max_length=3)
    followup_question: str | None = Field(max_length=200)
    limitations: list[str] = Field(max_length=6)
    evidence_ids: list[str] = Field(max_length=24)


DEFAULTS = {
    "timeout_seconds": 45,
    "max_output_tokens": 1600,
    "max_input_chars": 16000,
    "max_evidence": 8,
}
RANGES = {
    "timeout_seconds": (1, 90),
    "max_output_tokens": (128, 3000),
    "max_input_chars": (2000, 32000),
    "max_evidence": (1, 8),
}


def limits_from(settings):
    limits = {}
    for name, default in DEFAULTS.items():
        value = settings.get("preparation_suggestion_" + name, default)
        lo, hi = RANGES[name]
        if type(value) is not int or not math.isfinite(value) or not lo <= value <= hi:
            raise ValueError("invalid_preparation_suggestion_setting:" + name)
        limits[name] = value
    return limits


def fingerprint(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def tonight_intent(plan):
    """A full PUT carrying an unchanged empty value is not a deliberate clear."""
    value = plan.get("tonight_intent")
    if value in {"user_edit", "user_clear", "suggestion_apply"}:
        return value
    if str(plan.get("tonight") or "").strip():
        return "user_edit"
    if value == "unset":
        return value
    # Only the original default draft is safe to initialize automatically.
    if (
        plan.get("revision") == 1
        and not plan.get("has_talent")
        and not plan.get("talents")
        and not plan.get("other_talent")
        and not plan.get("boundaries")
        and not plan.get("topic_ids")
        and not plan.get("review_focuses")
        and plan.get("tone") == "自然聊天"
    ):
        return "unset"
    return "user_clear"


def _read(db, owner, kind, key):
    row = db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?", (owner, kind, key)
    ).fetchone()
    return json.loads(row[0]) if row else None


def _put(db, owner, kind, key, value):
    previous = _read(db, owner, kind, key) or {}
    value = {**value, "revision": previous.get("revision", 0) + 1, "updated_at": now()}
    db.execute(
        "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
        "DO UPDATE SET payload=excluded.payload",
        (owner, kind, key, encode(value)),
    )
    db.execute(
        "INSERT INTO revisions VALUES(?,?,?,?,?)",
        (owner, kind, key, value["revision"], encode(value)),
    )
    return value


@dataclass(frozen=True)
class SuggestionInput:
    context: dict
    sources: dict
    binding: dict
    token: str
    eligible: bool
    reason: str
    intent: str


def build_input(owner, epoch, account, profile, plan, analysis, snapshots, limits):
    """Freeze whole source entries; do not invent or truncate autobiographical facts."""
    profile, analysis = profile or {}, analysis or {}
    source_analysis = (
        analysis if analysis.get("account_id", account.get("id")) == account.get("id") else {}
    )
    sources = {}
    context = {
        "sources": [],
        "constraints": {
            key: plan.get(key)
            for key in ("has_talent", "talents", "other_talent", "boundaries", "tone")
        },
        "input_provenance": input_provenance(account, profile, plan),
        "scope_notice": "仅使用所列已保存资料；所有输出都是待用户确认的计划建议。",
        "omitted_source_entries": 0,
    }
    effective = effective_prelive_context(plan)
    if effective is not None:
        context["prelive_context"] = effective
    omitted = 0

    def add(kind, label, text, **metadata):
        nonlocal omitted
        if not isinstance(text, str) or not text.strip():
            return None
        ref = "source-" + str(len(sources) + 1)
        item = {"id": ref, "kind": kind, "label": label, "text": text.strip(), **metadata}
        candidate = {**context, "sources": [*context["sources"], item]}
        if len(encode(candidate)) > limits["max_input_chars"]:
            omitted += 1
            return None
        sources[ref] = item
        context["sources"].append(item)
        return ref

    from .persona.projections import for_preparation

    if profile.get("persona_revision"):
        add(
            "user_confirmed",
            "已确认人设话题与玩法",
            for_preparation(profile),
            profile_revision=profile["revision"],
        )
    add("public_observation", "公开简介（不证明真实经历）", account.get("bio"))
    if plan.get("tonight"):
        add("user_plan", "已保存的今晚计划意图（不证明真实经历）", plan["tonight"])
    for focus in plan.get("review_focuses", [])[:3]:
        add("user_confirmed", "用户采纳的复盘改进重点", focus.get("text"), focus_id=focus.get("id"))

    topic_by_id = {
        t["id"]: t
        for t in source_analysis.get("topics", [])
        if isinstance(t, dict) and t.get("id") and not has_count_claim(t)
    }
    topic_by_id.update(
        {
            t["id"]: t
            for t in plan.get("topics_snapshot", [])
            if t.get("id") and not has_count_claim(t)
        }
    )
    for index, trait in enumerate(source_analysis.get("traits", [])):
        if (
            isinstance(trait.get("text"), str)
            and trait["text"].strip()
            and not has_count_claim(trait)
        ):
            topic_by_id.setdefault(
                "trait-" + str(index),
                {
                    "title": trait["text"],
                    "evidence_ids": trait.get("evidence_ids", []),
                    "evidence_snapshot_id": source_analysis.get("evidence_snapshot_id"),
                },
            )
    ordered = list(dict.fromkeys([*plan.get("topic_ids", []), *topic_by_id]))
    evidence_refs = {}
    topic_count = 0
    for topic_id in ordered:
        if topic_count >= 3:
            break
        topic = topic_by_id.get(topic_id, {})
        snapshot_id = topic.get("evidence_snapshot_id") or source_analysis.get(
            "evidence_snapshot_id"
        )
        snapshot = snapshots.get(snapshot_id) or {}
        if snapshot.get("account_id") != account.get("id"):
            continue
        originals = {
            item["id"]: item
            for item in snapshot.get("items", [])
            if item.get("id") and item.get("account_id", account.get("id")) == account.get("id")
        }
        refs = topic.get("evidence_ids") or []
        if not refs or any(ref not in originals for ref in refs):
            continue
        linked = []
        for original_id in refs:
            evidence_key = (snapshot_id, original_id)
            ref = evidence_refs.get(evidence_key)
            if not ref and len(evidence_refs) < limits["max_evidence"]:
                item = originals[original_id]
                body = {
                    key: item[key]
                    for key in (
                        "text",
                        "transcript",
                        "visual_observation",
                        "expression_observation",
                        "media_status",
                        "asr_status",
                        "audio_complete",
                        "media_limitations",
                    )
                    if key in item
                }
                if any(
                    body.get(key)
                    for key in (
                        "text",
                        "transcript",
                        "visual_observation",
                        "expression_observation",
                    )
                ):
                    ref = add(
                        "public_observation",
                        "已保存的作品/评论样本",
                        encode(body),
                        evidence_id=original_id,
                        evidence_snapshot_id=snapshot_id,
                        evidence_kind=item.get("kind"),
                    )
                    if ref:
                        evidence_refs[evidence_key] = ref
            if ref:
                linked.append(ref)
        # Do not include a model topic when any of its cited original input was omitted.
        if len(linked) != len(refs):
            continue
        text = encode({key: topic[key] for key in ("title", "outline", "question") if key in topic})
        if add(
            "model_observation",
            "已有有据话题（不等于用户意愿）",
            text,
            topic_id=topic_id,
            original_source_ids=linked,
        ):
            topic_count += 1
    context["omitted_source_entries"] = omitted
    meaningful = any(
        source["kind"] != "user_confirmed" or source["label"] != "用户确认的边界"
        for source in sources.values()
    )
    eligible = bool(bool(profile.get("persona_revision")) and meaningful)
    reason = (
        "ready"
        if eligible
        else ("profile_required" if not profile.get("revision", 0) else "sources_required")
    )
    binding = {
        "owner_epoch": epoch,
        "account_id": account.get("id"),
        "account_revision": account.get("revision", 0),
        "plan_id": plan.get("id"),
        "profile_revision": profile.get("revision", 0),
        "plan_revision": plan.get("revision", 0),
        "analysis_revision": analysis.get("revision", 0),
        "context_fingerprint": fingerprint(context),
    }
    token = fingerprint({"owner": owner, **binding})
    return SuggestionInput(context, sources, binding, token, eligible, reason, tonight_intent(plan))


def validate_output(value, sources):
    output = SuggestionOutput.model_validate(value).model_dump()
    parts = ([output["goal"]] if output["goal"] else []) + output["talking_points"]
    used = set(output["evidence_ids"])
    if not used.issubset(sources) or any(
        not part["text"].strip() or not set(part["evidence_ids"]).issubset(used) for part in parts
    ):
        raise SuggestionError("suggestion_evidence_invalid")
    if output["status"] == "ready":
        if not output["goal"] or not output["talking_points"]:
            raise SuggestionError("suggestion_output_incomplete")
    elif parts or not str(output["followup_question"] or "").strip():
        raise SuggestionError("suggestion_question_required")
    if any(not limitation.strip() or len(limitation) > 200 for limitation in output["limitations"]):
        raise SuggestionError("suggestion_limitations_invalid")
    lines = []
    if output["goal"]:
        lines.extend(["本场目标（建议）", output["goal"]["text"].strip()])
    if output["talking_points"]:
        lines.extend(
            [
                "可聊内容（建议）",
                *[
                    str(index + 1) + ". " + part["text"].strip()
                    for index, part in enumerate(output["talking_points"])
                ],
            ]
        )
    return {**output, "tonight": "\n".join(lines), "sources": sources}


class PreparationSuggestions:
    def __init__(self, store, providers, settings, registry, engine=None):
        from .preparation_suggestion_engine import SuggestionEngine

        self.store, self.providers, self.registry = store, providers, registry
        self.settings, self.limits = settings, limits_from(settings)
        self.engine = engine or SuggestionEngine(store, providers, self.limits)
        self.tasks = {}

    def _lease(self, owner):
        lease = current_lease()
        if lease is None or lease.owner != owner:
            raise WorkspaceResetError("workspace_lease_required")
        check_lease(self.store, lease)
        return lease

    def _input(self, db, owner, key, lease):
        account = _read(db, owner, "account", key)
        plan = _read(db, owner, "plan", key)
        if not account:
            raise SuggestionError(
                "account_not_found",
                "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                404,
            )
        if not plan:
            raise SuggestionError("plan_required", "请先打开播前准备。")
        if account.get("id") != key or plan.get("account_id", key) != key:
            raise SuggestionError("suggestion_account_mismatch", "账号资料不匹配，请刷新。")
        profile = _read(db, owner, "persona", key)
        analysis = {
            "topics": __import__(
                "workbench.entertainment.persona.projections", fromlist=["topics"]
            ).topics(profile)
        } or {}
        topics = [*analysis.get("topics", []), *plan.get("topics_snapshot", [])]
        ids = {topic.get("evidence_snapshot_id") for topic in topics}
        ids.add(analysis.get("evidence_snapshot_id"))
        snapshots = {sid: _read(db, owner, "evidence-snapshot:" + key, sid) for sid in ids if sid}
        return build_input(
            owner, lease.epoch, account, profile, plan, analysis, snapshots, self.limits
        )

    def _job_view(self, job, current):
        if not job:
            return None, None
        status = job["status"]
        matches = job.get("input_token") == current.token
        if status in {"ready", "needs_info"} and not matches:
            status = "stale"
        view = {
            key: job.get(key)
            for key in (
                "id",
                "account_id",
                "owner_epoch",
                "revision",
                "created_at",
                "updated_at",
                "error_code",
                "mode",
            )
        }
        view.update(status=status, input_token=job["input_token"], input_current=matches)
        result = job.get("result") if status in {"ready", "needs_info"} else None
        if result:
            result = {
                **result,
                "suggestion_id": job["id"],
                "suggestion_version": job["revision"],
                "suggestion_input_token": job["input_token"],
            }
        return view, result

    def view(self, owner, key):
        lease = self._lease(owner)
        with self.store.connection() as db:
            current = self._input(db, owner, key, lease)
            control = _read(db, owner, CONTROL_KIND, key) or {}
            same_plan = control.get("plan_id") == current.binding["plan_id"]
            same_epoch = control.get("owner_epoch") == lease.epoch
            job = (
                _read(db, owner, JOB_KIND, control.get("latest_job_id", ""))
                if (same_plan and same_epoch)
                else None
            )
            shared = assistance_view(db, owner, key, lease.epoch, current.binding["plan_id"])
            releasable = getattr(self, "stale_idle_releasable", None)
            stale_idle = bool(releasable and releasable(db, owner, key, lease))
        job_view, result = self._job_view(job, current)
        auto_available = not control.get("auto_job_id") if same_plan and same_epoch else True
        available = self.settings.get("external_ai_enabled", False) and self.settings.get(
            "preparation_suggestions_enabled", True
        )
        return {
            "account_id": key,
            "owner_epoch": lease.epoch,
            "eligible": current.eligible
            and available
            and (shared.get("holder_kind") != "r6" or stale_idle),
            "reason": "preparation_assistance_busy"
            if shared.get("holder_kind") == "r6" and not stale_idle
            else current.reason
            if available
            else "suggestion_disabled",
            "assistance": shared,
            "stale_holder_releasable": stale_idle,
            "input_token": current.token,
            **current.binding,
            "has_user_tonight": current.intent != "unset",
            "tonight_intent": current.intent,
            "auto_available": auto_available
            and not stale_idle
            and current.intent == "unset"
            and shared.get("holder_kind") != "r6",
            "job": job_view,
            "result": result,
        }

    async def ensure(self, owner, key, request):
        lease = self._lease(owner)
        request = (
            request if isinstance(request, SuggestionRequest) else SuggestionRequest(**request)
        )
        created = None
        with self.store.connection(True) as db:
            current = self._input(db, owner, key, lease)
            control = _read(db, owner, CONTROL_KIND, key) or {}
            if (control.get("plan_id"), control.get("owner_epoch")) != (
                current.binding["plan_id"],
                lease.epoch,
            ):
                control = {"plan_id": current.binding["plan_id"], "owner_epoch": lease.epoch}
            prior = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind=?", (owner, JOB_KIND)
                )
            ]
            replay = next(
                (
                    job
                    for job in prior
                    if job.get("request_id") == request.request_id
                    and job.get("owner_epoch") == lease.epoch
                ),
                None,
            )
            if replay:
                if replay.get("request_fingerprint") != fingerprint(request.model_dump()):
                    raise SuggestionError("suggestion_request_conflict")
                if replay.get("account_id") != key:
                    raise SuggestionError("suggestion_request_conflict")
                return self._view_for_job(current, replay, control, lease)
            active = _read(db, owner, JOB_KIND, control.get("latest_job_id", ""))
            if active and active.get("status") in ACTIVE:
                return self._view_for_job(current, active, control, lease)
            if request.mode == "ensure" and control.get("auto_job_id"):
                cached = _read(db, owner, JOB_KIND, control["auto_job_id"])
                return self._view_for_job(current, cached, control, lease)
            if not current.eligible:
                raise SuggestionError(current.reason, "请先确认画像或补充一点可聊的资料。")
            if request.mode == "ensure" and current.intent != "unset":
                raise SuggestionError(
                    "suggestion_existing_tonight", "已有你的计划，重新建议需由你发起。"
                )
            if (
                request.expected_input_token != current.token
                or request.expected_profile_revision != current.binding["profile_revision"]
                or request.expected_plan_revision != current.binding["plan_revision"]
            ):
                raise SuggestionError(
                    "suggestion_inputs_changed", "资料已更新，请刷新后再生成建议。"
                )
            if not (
                self.settings.get("external_ai_enabled", False)
                and self.settings.get("preparation_suggestions_enabled", True)
            ):
                raise SuggestionError("suggestion_disabled", "内容建议暂未启用。")
            created = {
                "id": uuid4().hex,
                "account_id": key,
                "owner_epoch": lease.epoch,
                "plan_id": current.binding["plan_id"],
                "status": "running",
                "request_id": request.request_id,
                "request_fingerprint": fingerprint(request.model_dump()),
                "input_binding": current.binding,
                "input_token": current.token,
                "input_context": current.context,
                "sources": current.sources,
                "created_at": now(),
                "mode": request.mode,
                "request_limit": 1,
                "usage_unknown": True,
            }
            retire = getattr(self, "retire_stale_idle", None)
            if retire is not None:
                retire(db, owner, key, lease)
            claim_assistance(
                db, owner, key, lease.epoch, current.binding["plan_id"], "i9", created["id"]
            )
            created = _put(db, owner, JOB_KIND, created["id"], created)
            control.update(latest_job_id=created["id"])
            if request.mode == "ensure":
                control["auto_job_id"] = created["id"]
            _put(db, owner, CONTROL_KIND, key, control)
        task = asyncio.create_task(self._run(owner, key, created["id"], lease))
        try:
            self.registry.track_task(task, lease=lease, kind="tonight_suggestion")
        except BaseException:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._finish(owner, key, created["id"], lease, "cancelled")
            try:
                check_lease(self.store, lease)
                with self.store.connection(True) as db:
                    release_assistance(db, owner, key, lease.epoch, "i9", created["id"])
            except WorkspaceResetError:
                pass
            raise
        self.tasks[(owner, key, created["id"])] = task

        def settled(done):
            self.tasks.pop((owner, key, created["id"]), None)
            try:
                check_lease(self.store, lease)
                with self.store.connection(True) as db:
                    release_assistance(db, owner, key, lease.epoch, "i9", created["id"])
            except WorkspaceResetError:
                pass
            if not done.cancelled():
                done.exception()

        task.add_done_callback(settled)
        return self.view(owner, key)

    def _view_for_job(self, current, job, control, lease):
        job_view, result = self._job_view(job, current)
        available = self.settings.get("external_ai_enabled", False) and self.settings.get(
            "preparation_suggestions_enabled", True
        )
        return {
            "account_id": current.binding["account_id"],
            "owner_epoch": lease.epoch,
            "eligible": current.eligible and available,
            "reason": current.reason if available else "suggestion_disabled",
            **current.binding,
            "input_token": current.token,
            "tonight_intent": current.intent,
            "has_user_tonight": current.intent != "unset",
            "auto_available": not control.get("auto_job_id") and current.intent == "unset",
            "job": job_view,
            "result": result,
        }

    async def _run(self, owner, key, job_id, lease):
        telemetry = None
        try:
            check_lease(self.store, lease)
            job = self.store.get(owner, JOB_KIND, job_id)
            if not job or job["status"] != "running":
                return
            telemetry = await self.engine.generate(
                owner, job["input_context"], job["sources"], lease
            )
            result = validate_output(telemetry["output"], job["sources"])
            self._finish(owner, key, job_id, lease, result["status"], result, telemetry)
        except asyncio.CancelledError:
            self._finish(owner, key, job_id, lease, "cancelled")
            raise
        except WorkspaceResetError:
            # Reset permanently invalidated the captured lease; even a terminal write is forbidden.
            return
        except Exception as error:
            code = error.code if isinstance(error, SuggestionError) else "suggestion_failed"
            self._finish(
                owner,
                key,
                job_id,
                lease,
                "failed",
                error_code=code,
                telemetry=getattr(error, "telemetry", None) or telemetry,
            )

    def _finish(
        self, owner, key, job_id, lease, status, result=None, telemetry=None, error_code=None
    ):
        try:
            check_lease(self.store, lease)
            with self.store.connection(True) as db:
                job = _read(db, owner, JOB_KIND, job_id)
                if not job or job["status"] != "running":
                    return
                control = _read(db, owner, CONTROL_KIND, key) or {}
                current = self._input(db, owner, key, lease)
                if control.get("latest_job_id") != job_id or current.token != job["input_token"]:
                    status, result, error_code = "stale", None, "suggestion_inputs_changed"
                completed = {**job, "status": status, "completed_at": now()}
                if result:
                    completed["result"] = result
                if error_code:
                    completed["error_code"] = error_code
                if telemetry:
                    completed["usage"] = telemetry.get("usage")
                    completed["usage_unknown"] = telemetry.get("usage_unknown", True)
                    completed["actual_requests"] = telemetry.get("actual_requests", 0)
                    db.execute(
                        "INSERT INTO calls VALUES(?,?,?)",
                        (
                            uuid4().hex,
                            owner,
                            encode(
                                {
                                    "provider": "deepseek",
                                    "model": "deepseek-flash",
                                    "operation": "preparation_suggestion",
                                    "job_id": job_id,
                                    "attempts": telemetry.get("actual_requests", 0),
                                    "usage": telemetry.get("usage"),
                                    "usage_unknown": telemetry.get("usage_unknown", True),
                                    "status": status,
                                }
                            ),
                        ),
                    )
                _put(db, owner, JOB_KIND, job_id, completed)
        except WorkspaceResetError:
            return

    async def cancel(self, owner, key, job_id):
        lease = self._lease(owner)
        with self.store.connection(True) as db:
            job = _read(db, owner, JOB_KIND, job_id)
            if not job or job.get("account_id") != key or job.get("owner_epoch") != lease.epoch:
                raise SuggestionError("suggestion_not_found", "找不到本次建议。", 404)
            if job["status"] == "running":
                _put(db, owner, JOB_KIND, job_id, {**job, "status": "cancelled"})
        task = self.tasks.get((owner, key, job_id))
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        with self.store.connection(True) as db:
            release_assistance(db, owner, key, lease.epoch, "i9", job_id)
        return self.view(owner, key)

    def plan_provenance(
        self,
        db,
        owner,
        key,
        *,
        intent,
        tonight,
        suggestion_id=None,
        suggestion_version=None,
        suggestion_input_token=None,
    ):
        """Call INSIDE the caller's guarded plan write transaction, before updating plan."""
        lease = self._lease(owner)
        if intent not in INTENTS:
            raise SuggestionError("tonight_intent_invalid")
        plan = _read(db, owner, "plan", key) or {}
        if intent == "unchanged":
            if tonight != plan.get("tonight", ""):
                raise SuggestionError("tonight_intent_required", "请明确确认今晚内容的修改。")
            return {
                "tonight_intent": tonight_intent(plan),
                "tonight_provenance": plan.get("tonight_provenance"),
            }
        if intent == "user_clear":
            if str(tonight).strip():
                raise SuggestionError("tonight_intent_invalid")
            return {"tonight_intent": "user_clear", "tonight_provenance": {"kind": "user_cleared"}}
        if intent == "user_edit":
            return {"tonight_intent": "user_edit", "tonight_provenance": {"kind": "user_entered"}}
        job = _read(db, owner, JOB_KIND, suggestion_id or "")
        current = self._input(db, owner, key, lease)
        if (
            not job
            or job.get("account_id") != key
            or job.get("owner_epoch") != lease.epoch
            or job.get("status") != "ready"
            or job.get("revision") != suggestion_version
            or job.get("input_token") != suggestion_input_token
            or current.token != job.get("input_token")
        ):
            raise SuggestionError(
                "suggestion_inputs_changed", "建议或资料已更新，请刷新后再看一遍。"
            )
        return {
            "tonight_intent": "suggestion_apply",
            "tonight_provenance": {
                "kind": "ai_assisted_user_saved",
                "suggestion_id": job["id"],
                "suggestion_version": job["revision"],
                "input_binding": job["input_binding"],
                "edited": tonight != job["result"]["tonight"],
                "notice": "此内容是用户采纳的计划意图，不证明主播有过相应经历。",
            },
        }

    async def stop_owner(self, owner):
        tasks = [
            task for (who, _, _), task in self.tasks.items() if who == owner and not task.done()
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def recover(self, owner):
        """Startup only, under the supplied owner's lease; never resume model calls."""
        lease = self._lease(owner)
        with self.store.connection(True) as db:
            prior = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind=?", (owner, JOB_KIND)
                )
            ]
            for job in prior:
                if job.get("owner_epoch") == lease.epoch and job.get("status") == "running":
                    _put(
                        db,
                        owner,
                        JOB_KIND,
                        job["id"],
                        {
                            **job,
                            "status": "failed",
                            "error_code": "suggestion_service_restarted",
                        },
                    )
                if job.get("owner_epoch") == lease.epoch:
                    release_assistance(db, owner, job["account_id"], lease.epoch, "i9", job["id"])

    async def shutdown(self):
        tasks = [task for task in self.tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

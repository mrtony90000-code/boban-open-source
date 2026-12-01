"""Owned, durable dialogue state. No route or shared-plan mutation is installed here.

The injected plan_committer must validate/write the plan using the supplied
transaction, and return the saved plan. It must never open another transaction.
"""

from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from uuid import uuid4

from .prelive_dialogue import (
    CancelRequest,
    CommitRequest,
    CreateRequest,
    DialogueError,
    MessageRequest,
    ResumeRequest,
    VersionRequest,
    build_confirmed_patch,
    build_input,
    canonical,
    context_for_plan,
    digest,
    inputs_match,
    limits_from,
    reconfirm_proposal,
    select_round_input,
    selected_dependencies,
    timezone_hint,
    token,
    validate_output,
)
from .store import now
from .workspace_reset import WorkspaceResetError, check_lease, current_lease

SESSION_KIND = "prelive-dialogue-session"
REQUEST_KIND = "prelive-dialogue-request"
CONTROL_KIND = "preparation-assistance-control"
CYCLE_KIND = "prelive-preparation-cycle"
EDITABLE = {"collecting", "awaiting_answer", "review_ready", "failed"}


def read_document(db, owner, kind, key):
    kind = "persona" if kind == "profile" else kind
    row = db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?", (owner, kind, key)
    ).fetchone()
    return json.loads(row[0]) if row else None


def write_document(db, owner, kind, key, value):
    previous = read_document(db, owner, kind, key) or {}
    value = {**value, "revision": previous.get("revision", 0) + 1, "updated_at": now()}
    db.execute(
        "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
        "DO UPDATE SET payload=excluded.payload",
        (owner, kind, key, canonical(value)),
    )
    db.execute(
        "INSERT INTO revisions VALUES(?,?,?,?,?)",
        (owner, kind, key, value["revision"], canonical(value)),
    )
    return value


def record_receipt(db, owner, epoch, session_id, rnd):
    if not rnd["reservation_id"] or rnd.get("receipt_recorded"):
        return
    db.execute(
        "INSERT INTO calls VALUES(?,?,?)",
        (
            uuid4().hex,
            owner,
            canonical(
                {
                    "provider": "deepseek",
                    "model": "deepseek-flash",
                    "operation": "prelive_dialogue",
                    "dialogue_session_id": session_id,
                    "round_id": rnd["id"],
                    "owner_epoch": epoch,
                    "reservation_id": rnd["reservation_id"],
                    "actual_requests": rnd.get("actual_requests"),
                    "usage": rnd.get("usage"),
                    "usage_unknown": rnd.get("usage_unknown", True),
                    "send_outcome_unknown": rnd.get("send_outcome_unknown", False),
                    "status": rnd["status"],
                }
            ),
        ),
    )
    rnd["receipt_recorded"] = True


def assistance_view(db, owner, key, epoch, plan_id):
    control = read_document(db, owner, CONTROL_KIND, key) or {}
    # A plan edit must not hide an in-flight account-level holder.
    if control.get("owner_epoch") != epoch or (
        control.get("plan_id") != plan_id and not control.get("holder_kind")
    ):
        return {"owner_epoch": epoch, "plan_id": plan_id, "holder_kind": None, "holder_id": None}
    return control


def claim_assistance(db, owner, key, epoch, plan_id, kind, holder_id):
    """I9 and R6 call this within their own guarded creation transaction."""
    if kind not in {"i9", "r6", "agent_v2"}:
        raise ValueError("invalid_preparation_holder")
    control = assistance_view(db, owner, key, epoch, plan_id)
    held = (control.get("holder_kind"), control.get("holder_id"))
    if held[0] and held != (kind, holder_id):
        raise DialogueError(
            "preparation_assistance_busy", "本场另一项内容整理尚未结束，请先暂停或等待。"
        )
    # Older running I9 jobs predate the shared control; never cancel or steal them.
    for row in db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=?", (owner, "preparation-suggestion")
    ):
        job = json.loads(row[0])
        if (
            job.get("account_id") == key
            and job.get("owner_epoch") == epoch
            and job.get("status") == "running"
            and (kind, holder_id) != ("i9", job.get("id"))
        ):
            raise DialogueError(
                "preparation_assistance_busy", "内容建议正在整理，请等待或明确停止该次生成。"
            )
    for session_kind, holder_kind in (
        (SESSION_KIND, "r6"),
        ("prelive-agent-session-v2", "agent_v2"),
    ):
        for row in db.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind=?", (owner, session_kind)
        ):
            session = json.loads(row[0])
            if (
                session.get("account_id") == key
                and session.get("owner_epoch") == epoch
                and (
                    session.get("active_round_id")
                    or session.get("stopping")
                    or session.get("status") == "running"
                )
                and (kind, holder_id) != (holder_kind, session.get("id"))
            ):
                raise DialogueError("preparation_assistance_busy")
    control.update(
        owner_epoch=epoch, plan_id=plan_id, holder_kind=kind, holder_id=holder_id, phase="active"
    )
    if kind == "r6":
        control["latest_r6_session_id"] = holder_id
    return write_document(db, owner, CONTROL_KIND, key, control)


def release_assistance(db, owner, key, epoch, kind, holder_id):
    control = read_document(db, owner, CONTROL_KIND, key) or {}
    if (control.get("owner_epoch"), control.get("holder_kind"), control.get("holder_id")) != (
        epoch,
        kind,
        holder_id,
    ):
        return False
    control.update(holder_kind=None, holder_id=None, phase="idle")
    write_document(db, owner, CONTROL_KIND, key, control)
    return True


def bind_cycle_ready(db, owner, key, epoch, scope_id, ready_session_id):
    cycle = read_document(db, owner, CYCLE_KIND, scope_id)
    if not cycle or (cycle.get("account_id"), cycle.get("owner_epoch")) != (key, epoch):
        raise DialogueError("prelive_scope_not_found")
    if cycle["status"] in {"used", "superseded"}:
        raise DialogueError(
            "prelive_scope_consumed", "这份说明已用于前一场，请复核后再用于新一场。"
        )
    if cycle["status"] == "draft":
        raise DialogueError("prelive_confirmation_required")
    if cycle.get("ready_session_id") == ready_session_id:
        return cycle
    return write_document(
        db,
        owner,
        CYCLE_KIND,
        scope_id,
        {**cycle, "status": "ready", "ready_session_id": ready_session_id},
    )


def consume_cycle(db, owner, key, epoch, scope_id, ready_session_id, live_session_id):
    """Call in the same transaction that inserts the actual live_session."""
    cycle = read_document(db, owner, CYCLE_KIND, scope_id)
    if not cycle or (cycle.get("account_id"), cycle.get("owner_epoch")) != (key, epoch):
        raise DialogueError("prelive_scope_not_found")
    if (
        cycle.get("status") == "used"
        and cycle.get("ready_session_id") == ready_session_id
        and cycle.get("used_live_session_id") == live_session_id
    ):
        return cycle
    if cycle.get("status") != "ready" or cycle.get("ready_session_id") != ready_session_id:
        raise DialogueError("prelive_scope_consumed", "请复核这份说明后再准备新一场。")
    return write_document(
        db,
        owner,
        CYCLE_KIND,
        scope_id,
        {**cycle, "status": "used", "used_live_session_id": live_session_id},
    )


def load_snapshot(db, owner, key, lease):
    """Default adapter reads saved material only; no plan creation or collection."""
    del lease
    snapshot = {
        kind: read_document(db, owner, kind, key) for kind in ("account", "profile", "plan")
    }
    if not snapshot["account"]:
        raise DialogueError(
            "account_not_found",
            "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
            404,
        )
    from .persona.projections import topics

    analysis = {
        "topics": topics(snapshot["profile"]),
        "evidence_snapshot_id": (snapshot["profile"] or {}).get("evidence_snapshot_id"),
    }
    snapshot["analysis"] = analysis
    ids = {
        topic.get("evidence_snapshot_id")
        for topic in analysis.get("topics", [])
        if isinstance(topic, dict)
    }
    ids.add(analysis.get("evidence_snapshot_id"))
    snapshot["snapshots"] = {
        sid: read_document(db, owner, "evidence-snapshot:" + key, sid) for sid in ids if sid
    }
    control = read_document(db, owner, "preparation-suggestion-control", key) or {}
    snapshot["i9"] = read_document(
        db, owner, "preparation-suggestion", control.get("latest_job_id", "")
    )
    return snapshot


class PreliveDialogue:
    def __init__(
        self,
        store,
        providers,
        settings,
        registry,
        plan_committer,
        snapshot_loader=None,
        engine=None,
    ):
        self.store, self.settings, self.registry = store, settings, registry
        self.plan_committer = plan_committer
        self.snapshot_loader = snapshot_loader or load_snapshot
        self.limits, self.tasks = limits_from(settings), {}
        if engine is None:
            from .prelive_dialogue_engine import DialogueEngine

            engine = DialogueEngine(store, providers, self.limits)
        self.engine = engine

    def _lease(self, owner):
        lease = current_lease()
        if lease is None or lease.owner != owner:
            raise WorkspaceResetError("workspace_lease_required")
        check_lease(self.store, lease)
        return lease

    def _enabled(self):
        if not (
            self.settings.get("external_ai_enabled", False)
            and self.settings.get("prelive_dialogue_enabled", False)
        ):
            raise DialogueError("prelive_disabled", "本场对话暂未启用，已有计划仍可编辑。")

    def _snapshot(self, db, owner, key, lease, session=None):
        value = self.snapshot_loader(db, owner, key, lease)
        if session and self.snapshot_loader is load_snapshot:
            # A newly selected analysis must not make a used old snapshot vanish.
            for item in session["frozen"]["dependencies"]["evidence"]:
                sid = item["snapshot_id"]
                value["snapshots"].setdefault(
                    sid, read_document(db, owner, "evidence-snapshot:" + key, sid)
                )
            previous = session["frozen"]["dependencies"].get("i9")
            if previous:
                value["i9"] = read_document(db, owner, "preparation-suggestion", previous["id"])
        return value

    def _session(self, db, owner, key, session_id, lease):
        session = read_document(db, owner, SESSION_KIND, session_id)
        if not session or (session.get("account_id"), session.get("owner_epoch")) != (
            key,
            lease.epoch,
        ):
            raise DialogueError("prelive_session_not_found", "没有找到本次整理。", 404)
        return session

    @staticmethod
    def _body(body, model):
        return body if isinstance(body, model) else model.model_validate(body)

    def _replay(self, db, owner, lease, operation, key, session_id, body):
        previous = read_document(db, owner, REQUEST_KIND, body.request_id)
        fingerprint = digest(
            {
                "operation": operation,
                "account_id": key,
                "dialogue_session_id": session_id,
                "body": body.model_dump(),
            }
        )
        if previous and previous.get("owner_epoch") == lease.epoch:
            if previous.get("fingerprint") != fingerprint:
                raise DialogueError("prelive_request_conflict")
            return previous, fingerprint
        return None, fingerprint

    @staticmethod
    def _record(db, owner, lease, request_id, fingerprint, session_id, result=None):
        write_document(
            db,
            owner,
            REQUEST_KIND,
            request_id,
            {
                "owner_epoch": lease.epoch,
                "fingerprint": fingerprint,
                "dialogue_session_id": session_id,
                "result": result,
            },
        )

    def _check_current(self, db, owner, key, lease, session, body=None):
        snapshot = self._snapshot(db, owner, key, lease, session)
        if not inputs_match(self._effective_input(session), snapshot):
            raise DialogueError(
                "prelive_inputs_changed", "资料或方案已修改，旧草稿仍保留，请刷新后再看一遍。"
            )
        if body is not None and (
            body.expected_session_revision != session["revision"]
            or body.expected_plan_revision != session["frozen"]["binding"]["plan_revision"]
            or body.expected_profile_revision != session["frozen"]["binding"]["profile_revision"]
            or body.expected_input_token != session["frozen"]["input_token"]
        ):
            raise DialogueError("prelive_session_changed")
        return snapshot

    @staticmethod
    def _effective_input(session):
        if session["status"] == "running" and session.get("active_input"):
            return session["active_input"]
        return session.get("current_input", session["frozen"])

    @staticmethod
    def _proposal_token(owner, session):
        return token(
            "proposal",
            owner,
            session["owner_epoch"],
            {
                "dialogue_session_id": session["id"],
                "proposal_version": session["proposal_version"],
                "proposal": session["proposal"],
                "binding": session["frozen"]["binding"],
                "actual_input": session.get("current_input"),
            },
        )

    def _public(self, session, current):
        return {
            **{
                key: deepcopy(session[key])
                for key in (
                    "id",
                    "account_id",
                    "owner_epoch",
                    "revision",
                    "status",
                    "scope",
                    "mode",
                    "messages",
                    "proposal_version",
                    "proposal_token",
                    "proposal",
                    "sources",
                    "reserved_requests",
                    "questions_asked",
                    "active_round_id",
                    "created_at",
                )
            },
            "status": session["status"]
            if current or session["status"] in {"saved", "abandoned"}
            else "stale",
            "input_current": current,
            "stopping": session.get("stopping", False),
            "input_token": session["frozen"]["input_token"],
            "plan_revision": session["frozen"]["binding"]["plan_revision"],
            "profile_revision": session["frozen"]["binding"]["profile_revision"],
            "requests_remaining": max(
                0, self.limits["max_requests"] - session["reserved_requests"]
            ),
            "rounds": [
                {
                    key: value
                    for key, value in rnd.items()
                    if key not in {"input_context", "sources"}
                }
                for rnd in session["rounds"]
            ],
            "saved_plan_revision": session.get("saved_plan_revision"),
        }

    def view(self, owner, key, session_id=None):
        lease = self._lease(owner)
        with self.store.connection() as db:
            snapshot = self._snapshot(db, owner, key, lease)
            current = build_input(owner, lease.epoch, snapshot, self.limits)
            control = assistance_view(db, owner, key, lease.epoch, current.binding["plan_id"])
            selected = session_id or control.get("latest_r6_session_id")
            session = self._session(db, owner, key, selected, lease) if selected else None
            matches = session and inputs_match(
                self._effective_input(session),
                self._snapshot(db, owner, key, lease, session),
            )
            public_session = self._public(session, matches) if session else None
            if public_session is not None:
                cycle = read_document(
                    db, owner, CYCLE_KIND, session["scope"]["preparation_scope_id"]
                )
                public_session["cycle"] = (
                    {
                        field: cycle.get(field)
                        for field in ("id", "status", "ready_session_id", "used_live_session_id")
                    }
                    if cycle
                    else None
                )
            return {
                "account_id": key,
                "owner_epoch": lease.epoch,
                **current.binding,
                "input_token": current.input_token,
                "known_context": current.context,
                "enabled": bool(
                    self.settings.get("external_ai_enabled", False)
                    and self.settings.get("prelive_dialogue_enabled", False)
                ),
                "assistance": control,
                "session": public_session,
            }

    def _stale_idle_session(self, db, owner, key, lease):
        """Release only an actually stale, drained holder inside a shared write transaction.

        GET never mutates. Accepted rounds prevent release even before task
        registration; registry resources prevent it after a round's DB terminal write.
        Every successor claim is serialized by the caller's same SQLite transaction.
        """
        if lease is None or lease.owner != owner:
            raise WorkspaceResetError("workspace_lease_required")
        control = read_document(db, owner, CONTROL_KIND, key) or {}
        if control.get("owner_epoch") != lease.epoch or control.get("holder_kind") != "r6":
            return False
        sid = control.get("holder_id")
        session = read_document(db, owner, SESSION_KIND, sid) if sid else None
        if (
            not session
            or (session.get("account_id"), session.get("owner_epoch")) != (key, lease.epoch)
            or session["frozen"]["binding"]["plan_id"] != control.get("plan_id")
        ):
            return False
        if (
            session.get("status") not in EDITABLE | {"paused", "stale"}
            or session.get("active_round_id")
            or session.get("stopping")
            or any(r.get("status") in {"accepted", "sending"} for r in session["rounds"])
        ):
            return False
        if any(
            not task.done()
            for task_key, task in self.tasks.items()
            if task_key[:3] == (owner, key, sid)
        ):
            return False
        # The current HTTP request is not a background operation to drain.
        if any(resource.kind != "request" for resource in self.registry.pending(owner)):
            return False
        if inputs_match(
            self._effective_input(session), self._snapshot(db, owner, key, lease, session)
        ):
            return False
        return session

    def stale_idle_releasable(self, db, owner, key, lease):
        """Read-only eligibility; a later explicit write must recheck it."""
        return bool(self._stale_idle_session(db, owner, key, lease))

    def retire_stale_idle(self, db, owner, key, lease):
        session = self._stale_idle_session(db, owner, key, lease)
        if not session:
            return False
        sid = session["id"]
        if session["status"] != "stale":
            session["status"] = "stale"
            write_document(db, owner, SESSION_KIND, sid, session)
        return release_assistance(db, owner, key, lease.epoch, "r6", sid)

    def create(self, owner, key, body):
        lease, body = self._lease(owner), self._body(body, CreateRequest)
        self._enabled()
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, lease, "create", key, None, body)
            if replay:
                session_id = replay["dialogue_session_id"]
            else:
                snapshot = self._snapshot(db, owner, key, lease)
                current = build_input(owner, lease.epoch, snapshot, self.limits)
                if (
                    body.expected_plan_revision != current.binding["plan_revision"]
                    or body.expected_profile_revision != current.binding["profile_revision"]
                    or body.expected_input_token != current.input_token
                ):
                    raise DialogueError("prelive_inputs_changed")
                self.retire_stale_idle(db, owner, key, lease)
                session_id, scope_id = uuid4().hex, uuid4().hex
                claim_assistance(
                    db, owner, key, lease.epoch, current.binding["plan_id"], "r6", session_id
                )
                created_at = now()
                proposal = {
                    "status": "review",
                    "question": None,
                    "changes": [],
                    "uncertainties": [],
                    "evidence_ids": [],
                }
                if body.mode == "reconfirm":
                    proposal = reconfirm_proposal(snapshot["plan"], current.sources)
                session = {
                    "id": session_id,
                    "account_id": key,
                    "owner_epoch": lease.epoch,
                    "mode": body.mode,
                    "status": "review_ready" if body.mode == "reconfirm" else "collecting",
                    "created_at": created_at,
                    "scope": {
                        "preparation_scope_id": scope_id,
                        "anchored_at": created_at,
                        "timezone": timezone_hint(body.timezone),
                    },
                    "frozen": {
                        "context": current.context,
                        "sources": current.sources,
                        "binding": current.binding,
                        "dependencies": current.dependencies,
                        "input_token": current.input_token,
                        "base_plan": deepcopy(snapshot["plan"]),
                        "unavailable_sources": current.unavailable_sources,
                    },
                    "messages": [],
                    "clarifications": [],
                    "rounds": [],
                    "reserved_requests": 0,
                    "questions_asked": 0,
                    "active_round_id": None,
                    "stopping": False,
                    "sources": current.sources,
                    "proposal": proposal,
                    "proposal_version": int(body.mode == "reconfirm"),
                }
                core_sources = {
                    ref: s
                    for ref, s in current.sources.items()
                    if s["kind"] in {"confirmed_profile", "saved_plan"}
                }
                session["current_input"] = {
                    "binding": {**current.binding, "source_fingerprint": digest(core_sources)},
                    "dependencies": selected_dependencies(session["frozen"], core_sources),
                }
                session["proposal_token"] = self._proposal_token(owner, session)
                write_document(db, owner, SESSION_KIND, session_id, session)
                write_document(
                    db,
                    owner,
                    CYCLE_KIND,
                    scope_id,
                    {
                        "id": scope_id,
                        "account_id": key,
                        "owner_epoch": lease.epoch,
                        "plan_id": current.binding["plan_id"],
                        "dialogue_session_id": session_id,
                        "status": "draft",
                        "ready_session_id": None,
                        "used_live_session_id": None,
                    },
                )
                self._record(db, owner, lease, body.request_id, fp, session_id)
        return self.view(owner, key, session_id)

    async def submit(self, owner, key, session_id, body):
        lease, body = self._lease(owner), self._body(body, MessageRequest)
        self._enabled()
        created = None
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, lease, "message", key, session_id, body)
            session = self._session(db, owner, key, session_id, lease)
            if not replay:
                self._check_current(db, owner, key, lease, session, body)
                if session["status"] == "running" or session.get("stopping"):
                    raise DialogueError("prelive_round_in_flight")
                if session["status"] not in EDITABLE:
                    raise DialogueError("prelive_session_not_active")
                if session["reserved_requests"] >= self.limits["max_requests"]:
                    raise DialogueError(
                        "prelive_budget_exhausted", "本次整理已到上限，可继续手动编辑并保存。"
                    )
                claim_assistance(
                    db,
                    owner,
                    key,
                    lease.epoch,
                    session["frozen"]["binding"]["plan_id"],
                    "r6",
                    session_id,
                )
                message = {
                    "id": uuid4().hex,
                    "text": body.text.strip(),
                    "answer_kind": body.answer_kind,
                    "created_at": now(),
                }
                questions = session.get("clarifications", [])
                if questions and not any(
                    m.get("in_reply_to_round_id") == questions[-1]["round_id"]
                    for m in session["messages"]
                ):
                    message["in_reply_to_round_id"] = questions[-1]["round_id"]
                retrying_same_input = (
                    session["rounds"]
                    and session["rounds"][-1]["status"] in {"failed", "cancelled"}
                    and session["messages"]
                    and session["messages"][-1]["text"] == message["text"]
                    and session["messages"][-1]["answer_kind"] == message["answer_kind"]
                )
                messages = (
                    session["messages"] if retrying_same_input else [*session["messages"], message]
                )
                context, sources, selection = select_round_input(
                    session["frozen"],
                    messages,
                    session["scope"],
                    session["reserved_requests"] + 1,
                    session["questions_asked"],
                    self.limits,
                    clarifications=questions,
                )
                actual_input = {
                    "binding": {
                        **session["frozen"]["binding"],
                        "source_fingerprint": digest(sources),
                    },
                    "dependencies": selection["dependencies"],
                    "context_fingerprint": digest(context),
                }
                actual_input["input_token"] = token("input", owner, lease.epoch, actual_input)
                if not inputs_match(actual_input, self._snapshot(db, owner, key, lease, session)):
                    raise DialogueError("prelive_inputs_changed")
                created = {
                    "id": uuid4().hex,
                    "request_id": body.request_id,
                    "status": "accepted",
                    "input_context": context,
                    "sources": sources,
                    "created_at": now(),
                    "reservation_id": None,
                    "actual_requests": 0,
                    "usage_unknown": True,
                    "message_id": messages[-1]["id"],
                    "actual_input": actual_input,
                    "source_selection": selection,
                }
                session.update(
                    messages=messages,
                    rounds=[*session["rounds"], created],
                    status="running",
                    active_round_id=created["id"],
                    active_input=actual_input,
                )
                write_document(db, owner, SESSION_KIND, session_id, session)
                self._record(db, owner, lease, body.request_id, fp, session_id)
        if created:
            task = asyncio.create_task(self._run(owner, key, session_id, created["id"], lease))
            try:
                self.registry.track_task(task, lease=lease, kind="prelive_dialogue")
            except BaseException:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                self._finish(
                    owner,
                    key,
                    session_id,
                    created["id"],
                    lease,
                    "failed",
                    error_code="prelive_registration_failed",
                )
                raise
            task_key = (owner, key, session_id, created["id"])
            self.tasks[task_key] = task

            def settled(done):
                self.tasks.pop(task_key, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(settled)
        return self.view(owner, key, session_id)

    def _reserve(self, owner, key, session_id, round_id, lease):
        check_lease(self.store, lease)
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, session_id, lease)
            self._check_current(db, owner, key, lease, session)
            if session["status"] != "running" or session["active_round_id"] != round_id:
                raise DialogueError("prelive_round_cancelled")
            control = assistance_view(
                db, owner, key, lease.epoch, session["frozen"]["binding"]["plan_id"]
            )
            if (control.get("holder_kind"), control.get("holder_id")) != ("r6", session_id):
                raise DialogueError("preparation_assistance_busy")
            rnd = next(r for r in session["rounds"] if r["id"] == round_id)
            if rnd["reservation_id"] is not None:
                raise DialogueError("prelive_send_already_reserved")
            if session["reserved_requests"] >= self.limits["max_requests"]:
                raise DialogueError("prelive_budget_exhausted")
            reservation_id = uuid4().hex
            rnd.update(
                status="sending",
                reservation_id=reservation_id,
                reserved_at=now(),
                actual_requests=None,
                send_outcome_unknown=True,
            )
            session["reserved_requests"] += 1
            write_document(db, owner, SESSION_KIND, session_id, session)
            return reservation_id

    async def _run(self, owner, key, session_id, round_id, lease):
        telemetry = None
        try:
            check_lease(self.store, lease)
            session = self.store.get(owner, SESSION_KIND, session_id)
            rnd = next(r for r in session["rounds"] if r["id"] == round_id)
            telemetry = await self.engine.generate(
                owner,
                rnd["input_context"],
                rnd["sources"],
                lease,
                lambda: self._reserve(owner, key, session_id, round_id, lease),
            )
            output = validate_output(
                telemetry["output"],
                rnd["sources"],
                session["frozen"]["base_plan"],
                final_round=rnd["input_context"]["final_round"],
                questions_asked=session["questions_asked"],
                max_questions=self.limits["max_questions"],
            )
            self._finish(owner, key, session_id, round_id, lease, "completed", output, telemetry)
        except asyncio.CancelledError as error:
            self._finish(
                owner,
                key,
                session_id,
                round_id,
                lease,
                "cancelled",
                telemetry=getattr(error, "telemetry", telemetry),
            )
            raise
        except WorkspaceResetError:
            return  # A new epoch forbids even a terminal receipt from this task.
        except Exception as error:
            self._finish(
                owner,
                key,
                session_id,
                round_id,
                lease,
                "failed",
                telemetry=getattr(error, "telemetry", None) or telemetry,
                error_code=error.code if isinstance(error, DialogueError) else "prelive_failed",
            )

    def _finish(
        self,
        owner,
        key,
        session_id,
        round_id,
        lease,
        state,
        output=None,
        telemetry=None,
        error_code=None,
    ):
        try:
            check_lease(self.store, lease)
            with self.store.connection(True) as db:
                session = self._session(db, owner, key, session_id, lease)
                rnd = next(r for r in session["rounds"] if r["id"] == round_id)
                active = session["status"] == "running" and session["active_round_id"] == round_id
                if active:
                    try:
                        self._check_current(db, owner, key, lease, session)
                    except DialogueError:
                        state, output, error_code = "stale", None, "prelive_inputs_changed"
                    if state == "completed" and not rnd["reservation_id"]:
                        state, output, error_code = "failed", None, "prelive_send_not_reserved"
                    rnd.update(status=state, completed_at=now())
                    session["active_round_id"] = None
                    session["active_input"] = None
                    if output:
                        session.update(
                            proposal=output,
                            proposal_version=session["proposal_version"] + 1,
                            sources=rnd["sources"],
                            status="awaiting_answer"
                            if output["status"] == "question"
                            else "review_ready",
                            current_input=rnd["actual_input"],
                        )
                        session["questions_asked"] += int(output["status"] == "question")
                        if output["status"] == "question":
                            session.setdefault("clarifications", []).append(
                                {
                                    **output["question"],
                                    "round_id": round_id,
                                    "after_message_id": rnd["message_id"],
                                }
                            )
                        session["proposal_token"] = self._proposal_token(owner, session)
                    else:
                        session["status"] = "stale" if state == "stale" else "failed"
                if error_code:
                    rnd["error_code"] = error_code
                if telemetry:
                    rnd.update(
                        {
                            name: telemetry.get(name)
                            for name in (
                                "actual_requests",
                                "usage",
                                "usage_unknown",
                                "elapsed_ms",
                                "send_outcome_unknown",
                            )
                        }
                    )
                if rnd["reservation_id"] and not rnd.get("receipt_recorded"):
                    db.execute(
                        "INSERT INTO calls VALUES(?,?,?)",
                        (
                            uuid4().hex,
                            owner,
                            canonical(
                                {
                                    "provider": "deepseek",
                                    "model": "deepseek-flash",
                                    "operation": "prelive_dialogue",
                                    "dialogue_session_id": session_id,
                                    "round_id": round_id,
                                    "owner_epoch": lease.epoch,
                                    "reservation_id": rnd["reservation_id"],
                                    "actual_requests": rnd.get("actual_requests"),
                                    "usage": rnd.get("usage"),
                                    "usage_unknown": rnd.get("usage_unknown", True),
                                    "send_outcome_unknown": rnd.get("send_outcome_unknown", False),
                                    "status": rnd["status"],
                                }
                            ),
                        ),
                    )
                    rnd["receipt_recorded"] = True
                write_document(db, owner, SESSION_KIND, session_id, session)
                if session["status"] == "stale":
                    release_assistance(db, owner, key, lease.epoch, "r6", session_id)
        except WorkspaceResetError:
            return

    async def _stop(self, owner, key, session_id, body, operation):
        lease = self._lease(owner)
        body = self._body(body, CancelRequest if operation == "cancel" else VersionRequest)
        stopped_round = None
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, lease, operation, key, session_id, body)
            session = self._session(db, owner, key, session_id, lease)
            if not replay:
                if operation != "cancel" and body.expected_session_revision != session["revision"]:
                    raise DialogueError("prelive_session_changed")
                if session["status"] in {"saved", "abandoned"}:
                    raise DialogueError("prelive_session_closed")
                if session.get("stopping"):
                    raise DialogueError("prelive_stop_in_progress")
                stopped_round = session["active_round_id"]
                if operation == "cancel" and body.round_id != stopped_round:
                    # An old stop is harmless and cannot cancel a newer request.
                    stopped_round = None
                else:
                    if stopped_round:
                        rnd = next(r for r in session["rounds"] if r["id"] == stopped_round)
                        rnd.update(status="cancelled", completed_at=now())
                    session["active_round_id"] = None
                    session["active_input"] = None
                    session["stopping"] = bool(stopped_round)
                    session["stop_request_id"] = body.request_id
                    session["status"] = (
                        "paused"
                        if operation == "pause"
                        else "abandoned"
                        if operation == "abandon"
                        else "review_ready"
                        if session["proposal"]["changes"]
                        else "collecting"
                    )
                    write_document(db, owner, SESSION_KIND, session_id, session)
                self._record(
                    db,
                    owner,
                    lease,
                    body.request_id,
                    fp,
                    session_id,
                    {"stopped_round_id": stopped_round},
                )
            else:
                # A disconnected caller may replay while cancellation is still draining.
                stopped_round = (replay.get("result") or {}).get("stopped_round_id")
        tasks = [
            task
            for task_key, task in self.tasks.items()
            if task_key[:3] == (owner, key, session_id) and task_key[3] == stopped_round
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        check_lease(self.store, lease)
        with self.store.connection(True) as db:
            current = self._session(db, owner, key, session_id, lease)
            # Replaying an old pause cannot stop/release a newer resumed round.
            owns_stop = current.get("stop_request_id") == body.request_id
            if owns_stop:
                current.update(stopping=False, stop_request_id=None)
                write_document(db, owner, SESSION_KIND, session_id, current)
            if (
                owns_stop
                and operation != "cancel"
                and current.get("status") in {"paused", "abandoned"}
            ):
                release_assistance(db, owner, key, lease.epoch, "r6", session_id)
        return self.view(owner, key, session_id)

    async def cancel(self, owner, key, session_id, body):
        return await self._stop(owner, key, session_id, body, "cancel")

    async def pause(self, owner, key, session_id, body):
        return await self._stop(owner, key, session_id, body, "pause")

    async def abandon(self, owner, key, session_id, body):
        return await self._stop(owner, key, session_id, body, "abandon")

    def resume(self, owner, key, session_id, body):
        lease, body = self._lease(owner), self._body(body, ResumeRequest)
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, lease, "resume", key, session_id, body)
            session = self._session(db, owner, key, session_id, lease)
            if not replay:
                self._enabled()
                self._check_current(db, owner, key, lease, session, body)
                if session["status"] != "paused" or session.get("stopping"):
                    raise DialogueError("prelive_session_not_paused")
                claim_assistance(
                    db,
                    owner,
                    key,
                    lease.epoch,
                    session["frozen"]["binding"]["plan_id"],
                    "r6",
                    session_id,
                )
                session["status"] = (
                    "review_ready" if session["proposal"]["changes"] else "collecting"
                )
                write_document(db, owner, SESSION_KIND, session_id, session)
                self._record(db, owner, lease, body.request_id, fp, session_id)
        return self.view(owner, key, session_id)

    def commit(self, owner, key, session_id, body):
        lease, body = self._lease(owner), self._body(body, CommitRequest)
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, lease, "commit", key, session_id, body)
            if replay:
                return replay["result"]
            session = self._session(db, owner, key, session_id, lease)
            snapshot = self._check_current(db, owner, key, lease, session, body)
            if session["status"] not in EDITABLE | {"paused"} or session.get("stopping"):
                raise DialogueError("prelive_session_not_active")
            if (
                body.proposal_version != session["proposal_version"]
                or body.proposal_token != session["proposal_token"]
            ):
                raise DialogueError("prelive_proposal_changed")
            patch, confirmed, sources = build_confirmed_patch(
                snapshot["plan"],
                session["proposal"],
                [item.model_dump() for item in body.items],
                session["sources"],
                reconfirm=session["mode"] == "reconfirm",
            )
            # A paused proposal may settle without reopening generation, but
            # the write must still acquire the same account/plan control atomically.
            claim_assistance(
                db,
                owner,
                key,
                lease.epoch,
                session["frozen"]["binding"]["plan_id"],
                "r6",
                session_id,
            )
            metadata = context_for_plan(session, confirmed, sources, now())
            saved = self.plan_committer(
                db,
                owner,
                key,
                expected_plan_revision=body.expected_plan_revision,
                expected_profile_revision=body.expected_profile_revision,
                patch=patch,
                prelive_context=metadata,
            )
            if saved.get("revision") != body.expected_plan_revision + 1:
                raise DialogueError("prelive_plan_commit_invalid")
            scope_id = session["scope"]["preparation_scope_id"]
            cycle = read_document(db, owner, CYCLE_KIND, scope_id)
            write_document(
                db,
                owner,
                CYCLE_KIND,
                scope_id,
                {**cycle, "status": "confirmed", "saved_plan_revision": saved["revision"]},
            )
            session.update(status="saved", saved_plan_revision=saved["revision"], saved_at=now())
            write_document(db, owner, SESSION_KIND, session_id, session)
            release_assistance(db, owner, key, lease.epoch, "r6", session_id)
            result = {
                "dialogue_session_id": session_id,
                "preparation_scope_id": scope_id,
                "saved_plan": saved,
                "status": "saved",
                "owner_epoch": lease.epoch,
            }
            self._record(db, owner, lease, body.request_id, fp, session_id, result)
            return result

    async def stop_owner(self, owner):
        tasks = [task for key, task in self.tasks.items() if key[0] == owner]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def recover(self, owner):
        """Startup-only, under that owner's fixed lease; never resumes sends."""
        lease = self._lease(owner)
        if self.registry.pending(owner) or any(
            key[0] == owner and not task.done() for key, task in self.tasks.items()
        ):
            raise DialogueError("prelive_recovery_active")
        with self.store.connection(True) as db:
            sessions = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind=?", (owner, SESSION_KIND)
                )
            ]
            for session in sessions:
                if session.get("owner_epoch") != lease.epoch:
                    continue
                before = canonical(session)
                for rnd in session["rounds"]:
                    if rnd["status"] in {"accepted", "sending"}:
                        rnd.update(
                            status="interrupted",
                            actual_requests=None,
                            usage_unknown=True,
                            send_outcome_unknown=bool(rnd["reservation_id"]),
                            completed_at=now(),
                        )
                    record_receipt(db, owner, lease.epoch, session["id"], rnd)
                if session["status"] not in {"saved", "abandoned", "stale"}:
                    session["status"] = "paused"
                session.update(
                    active_round_id=None, active_input=None, stopping=False, stop_request_id=None
                )
                if canonical(session) != before:
                    write_document(db, owner, SESSION_KIND, session["id"], session)
                release_assistance(
                    db, owner, session["account_id"], lease.epoch, "r6", session["id"]
                )

    async def shutdown(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

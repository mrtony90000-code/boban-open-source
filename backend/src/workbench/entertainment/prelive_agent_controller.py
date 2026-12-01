"""Durable V2 sessions, with shared application capabilities explicitly injected.

No routes/default business adapters are installed here. The committer, loader,
assistance and scope guard MUST share the supplied guarded SQLite connection.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from copy import deepcopy
from uuid import uuid4

from .prelive_agent import (
    PLAN_FIELDS,
    AgentError,
    CancelRequest,
    CommitRequest,
    CreateRequest,
    MessageRequest,
    PreviewRequest,
    ResumeRequest,
    VersionRequest,
    build_input,
    build_preview,
    canonical,
    dependencies_match,
    digest,
    limits_from,
    round_input,
    source_records,
    token,
    validate_output,
)
from .store import now
from .workspace_reset import WorkspaceResetError, check_lease, current_lease

SESSION_KIND = "prelive-agent-session-v2"
REQUEST_KIND = "prelive-agent-request-v2"
EDITABLE = {"idle", "awaiting_answer", "review_ready", "failed", "paused", "stale"}
SCOPE_KEYS = ("preparation_scope_id", "anchored_at", "timezone")


def read_document(db, owner, kind, key):
    kind = "persona" if kind == "profile" else kind
    row = db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?", (owner, kind, key)
    ).fetchone()
    return json.loads(row[0]) if row else None


def write_document(db, owner, kind, key, value):
    kind = "persona" if kind == "profile" else kind
    old = read_document(db, owner, kind, key) or {}
    value = {**deepcopy(value), "revision": old.get("revision", 0) + 1, "updated_at": now()}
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


def sync_call(fn, *args):
    result = fn(*args)
    if inspect.isawaitable(result):
        if inspect.iscoroutine(result):
            result.close()
        raise AgentError("agent_adapter_must_be_synchronous")
    return result


class PreliveAgent:
    def __init__(
        self,
        store,
        settings,
        registry,
        *,
        snapshot_loader,
        committer,
        assistance,
        scope_guard,
        engine,
    ):
        self.store, self.settings, self.registry = store, settings, registry
        self.snapshot_loader, self.committer = snapshot_loader, committer
        self.assistance, self.scope_guard, self.engine = assistance, scope_guard, engine
        self.limits, self.tasks = limits_from(settings), {}

    def _lease(self, owner):
        lease = current_lease()
        if lease is None or lease.owner != owner:
            raise WorkspaceResetError("workspace_lease_required")
        check_lease(self.store, lease)
        return lease

    def _enabled(self):
        if not (
            self.settings.get("external_ai_enabled", False)
            and self.settings.get("prelive_agent_enabled", False)
        ):
            raise AgentError("agent_disabled", "新对话暂未启用，已保存资料仍可查看。")

    def _snapshot(self, db, owner, key, lease):
        if not db.in_transaction:
            db.execute("BEGIN")  # Pin all subsequent loader reads to one snapshot.
        value = sync_call(self.snapshot_loader, db, owner, key, lease)
        if not isinstance(value, dict) or (value.get("account") or {}).get("id") != key:
            raise AgentError("account_not_found", status=404)
        return value

    def _session(self, db, owner, key, session_id, lease):
        session = read_document(db, owner, SESSION_KIND, session_id)
        if not session or (session.get("account_id"), session.get("owner_epoch")) != (
            key,
            lease.epoch,
        ):
            raise AgentError("agent_session_not_found", status=404)
        return session

    @staticmethod
    def _body(body, cls):
        return body if isinstance(body, cls) else cls.model_validate(body)

    def _scope(self, db, owner, key, lease, session, stage, bundle=None):
        result = sync_call(
            self.scope_guard, db, owner, key, lease, deepcopy(session), stage, deepcopy(bundle)
        )
        if (
            not isinstance(result, dict)
            or not result.get("preparation_scope_id")
            or not result.get("anchored_at")
            or type(result.get("requires_reconfirmation")) is not bool
        ):
            raise AgentError("agent_scope_adapter_invalid")
        if stage != "create" and any(
            result.get(k) != session["scope"].get(k)
            for k in (*SCOPE_KEYS, "requires_reconfirmation")
        ):
            raise AgentError("agent_scope_changed")
        return result

    def _claim(self, db, owner, key, lease, session):
        sync_call(
            self.assistance.claim,
            db,
            owner,
            key,
            lease,
            session["id"],
            session["frozen"]["binding"]["plan_id"],
        )

    def _release(self, db, owner, key, lease, session_id):
        return sync_call(self.assistance.release, db, owner, key, lease, session_id)

    def _replay(self, db, owner, key, lease, operation, sid, body):
        fp = digest(
            {
                "operation": operation,
                "account_id": key,
                "session_id": sid,
                "body": body.model_dump(),
            }
        )
        existing = read_document(db, owner, REQUEST_KIND, body.request_id)
        if existing and existing.get("owner_epoch") == lease.epoch:
            if existing["fingerprint"] != fp:
                raise AgentError("agent_request_conflict")
            return existing, fp
        return None, fp

    @staticmethod
    def _record(db, owner, key, lease, body, fingerprint, sid, result=None):
        return write_document(
            db,
            owner,
            REQUEST_KIND,
            body.request_id,
            {
                "account_id": key,
                "owner_epoch": lease.epoch,
                "session_id": sid,
                "fingerprint": fingerprint,
                "result": deepcopy(result),
            },
        )

    @staticmethod
    def _proposal_token(owner, session):
        return token(
            "proposal",
            owner,
            session["owner_epoch"],
            {
                "session_id": session["id"],
                "version": session["proposal_version"],
                "proposal": session["proposal"],
                "binding": session["frozen"]["binding"],
                "dependencies": session.get("proposal_dependencies", {}),
            },
        )

    @staticmethod
    def _public_preview(bundle, revision):
        return {
            "selection_token": bundle["selection_token"],
            "session_revision": revision,
            **{
                k: deepcopy(bundle[k])
                for k in (
                    "diff",
                    "impacts",
                    "items",
                    "initial_profile_confirmation",
                    "initial_plan_confirmation",
                )
            },
            "source_details": deepcopy(bundle["sources"]),
        }

    @staticmethod
    def _public_session(session):
        if session is None:
            return None
        fields = (
            "id",
            "account_id",
            "owner_epoch",
            "revision",
            "status",
            "scope",
            "mode",
            "messages",
            "clarifications",
            "proposal",
            "proposal_version",
            "proposal_token",
            "active_round_id",
            "stopping",
            "requests_used",
            "questions_asked",
            "last_receipt",
            "latest_preview",
            "updated_at",
        )
        result = {k: deepcopy(session[k]) for k in fields if k in session}
        result["context_token"] = session["frozen"]["context_token"]
        result["rounds"] = [
            {
                k: deepcopy(r[k])
                for k in (
                    "id",
                    "status",
                    "error_code",
                    "reservation_id",
                    "actual_requests",
                    "usage",
                    "usage_unknown",
                    "send_outcome_unknown",
                    "created_at",
                    "finished_at",
                )
                if k in r
            }
            for r in session["rounds"]
        ]
        result["sources"] = deepcopy(session["sources"])
        return result

    def _recovery_reason(self, db, owner, key, lease, session, snapshot):
        if session.get("status") == "abandoned":
            return "session_ended"
        if session.get("status") not in EDITABLE | {"running"}:
            return "session_historical"
        scope_id = session.get("scope", {}).get("preparation_scope_id")
        if not scope_id:
            return "scope_unknown"
        cycle = read_document(db, owner, "prelive-preparation-cycle", scope_id)
        if cycle:
            if (cycle.get("account_id"), cycle.get("owner_epoch")) != (key, lease.epoch):
                return "scope_unavailable"
            if cycle.get("status") in {"used", "superseded"}:
                return "scope_historical"
        current = snapshot.get("cycle") or {}
        if current.get("id") == scope_id and current.get("status") in {"used", "superseded"}:
            return "scope_historical"
        if (
            current.get("id")
            and current["id"] != scope_id
            and (cycle or session.get("mode") not in {"next", "reconfirm"})
        ):
            return "scope_historical"
        try:
            # Read-only eligibility only; no resume, claim, cycle or model operation.
            self._scope(db, owner, key, lease, session, "discover")
        except AgentError:
            return "scope_unavailable"
        return None

    def _discover(self, db, owner, key, lease, snapshot):
        rows = db.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind=? "
            "AND json_extract(payload,'$.account_id')=? "
            "AND json_extract(payload,'$.owner_epoch')=? "
            "ORDER BY json_extract(payload,'$.created_at') DESC,id DESC LIMIT 21",
            (owner, SESSION_KIND, key, lease.epoch),
        )
        sessions = [json.loads(row[0]) for row in rows]
        if not sessions:
            return None, {"state": "none", "session_id": None, "reason": None}, []
        latest = sessions[0]
        reason = self._recovery_reason(db, owner, key, lease, latest, snapshot)
        selected = latest if reason is None else None
        # Never fall back to an older chat after the latest chat ended or scope was used.
        history = [
            {
                "session_id": s["id"],
                "status": s["status"],
                "scope_id": s.get("scope", {}).get("preparation_scope_id"),
                "read_only": True,
            }
            for s in sessions
            if not selected or s["id"] != selected["id"]
        ][:20]
        return (
            selected,
            {
                "state": "restored" if selected else "history_only",
                "session_id": selected["id"] if selected else None,
                "reason": reason,
            },
            history,
        )

    def view(self, owner, key, session_id=None):
        lease = self._lease(owner)
        with self.store.connection() as db:
            db.execute("PRAGMA query_only=ON")
            snapshot = self._snapshot(db, owner, key, lease)
            current = build_input(owner, lease.epoch, snapshot, self.limits)
            if session_id:
                session = self._session(db, owner, key, session_id, lease)
                reason = self._recovery_reason(db, owner, key, lease, session, snapshot)
                recovery = {
                    "state": "explicit_history" if reason else "explicit",
                    "session_id": session_id,
                    "reason": reason,
                }
                history = []
            else:
                session, recovery, history = self._discover(db, owner, key, lease, snapshot)
            public = self._public_session(session)
            if public is not None:
                public["inputs_stale"] = not dependencies_match(session["frozen"], snapshot, [])
                public["read_only"] = recovery["state"] == "explicit_history"
            return {
                "account_id": key,
                "owner_epoch": lease.epoch,
                "context_token": current.context_token,
                "context": current.context,
                "enabled": bool(
                    self.settings.get("external_ai_enabled", False)
                    and self.settings.get("prelive_agent_enabled", False)
                ),
                "limits": dict(self.limits),
                "session": public,
                "recovery": recovery,
                "history": history,
            }

    def create(self, owner, key, body):
        lease, body = self._lease(owner), self._body(body, CreateRequest)
        self._enabled()
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, key, lease, "create", None, body)
            if replay:
                sid = replay["session_id"]
            else:
                current = build_input(
                    owner, lease.epoch, self._snapshot(db, owner, key, lease), self.limits
                )
                if body.context_token != current.context_token:
                    raise AgentError("agent_inputs_changed")
                sid, created_at = uuid4().hex, now()
                session = {
                    "id": sid,
                    "account_id": key,
                    "owner_epoch": lease.epoch,
                    "mode": body.mode,
                    "status": "idle",
                    "created_at": created_at,
                    "scope": {
                        "preparation_scope_id": uuid4().hex,
                        "anchored_at": created_at,
                        "timezone": body.timezone,
                        "requires_reconfirmation": False,
                    },
                    "frozen": current.dump(),
                    "messages": [],
                    "clarifications": [],
                    "rounds": [],
                    "requests_used": 0,
                    "questions_asked": 0,
                    "active_round_id": None,
                    "stopping": False,
                    "sources": current.sources,
                    "proposal_version": 0,
                    "proposal": {
                        "intent": "guide",
                        "message": "可核对现有资料或说明本次要调整的内容。",
                        "question": None,
                        "actions": [],
                        "uncertainties": [],
                        "evidence_ids": [],
                    },
                    "proposal_dependencies": {},
                    "selection_nonce": None,
                    "latest_preview": None,
                    "last_receipt": None,
                }
                session["scope"] = self._scope(db, owner, key, lease, session, "create")
                # Explicit creation checks the shared account lock, without keeping an idle lock.
                self._claim(db, owner, key, lease, session)
                self._release(db, owner, key, lease, sid)
                session["proposal_token"] = self._proposal_token(owner, session)
                write_document(db, owner, SESSION_KIND, sid, session)
                self._record(db, owner, key, lease, body, fp, sid)
        return self.view(owner, key, sid)

    def _check(self, db, owner, key, lease, session, body=None):
        if session["status"] not in EDITABLE or session.get("stopping"):
            raise AgentError("agent_session_not_editable")
        if body is not None and body.expected_session_revision != session["revision"]:
            raise AgentError("agent_session_changed")
        snapshot = self._snapshot(db, owner, key, lease)
        if self._recovery_reason(db, owner, key, lease, session, snapshot) == "scope_historical":
            raise AgentError("agent_scope_historical", "这段对话仅供查看，请明确准备新一场。")
        if not dependencies_match(session["frozen"], snapshot, []):
            raise AgentError("agent_inputs_changed", "资料已修改，原草稿保留，请刷新后再看一遍。")
        if body is not None and body.context_token != session["frozen"]["context_token"]:
            raise AgentError("agent_inputs_changed")
        return snapshot

    @staticmethod
    def _check_proposal(session, body):
        if (
            body.proposal_version != session["proposal_version"]
            or body.proposal_token != session["proposal_token"]
        ):
            raise AgentError("agent_proposal_changed")

    @staticmethod
    def _check_selected_sources(session, snapshot, items):
        originals = {a["action_id"]: a for a in session["proposal"]["actions"]}
        refs = {
            ref
            for item in items
            if item.mode == "accept"
            for ref in (originals.get(item.action_id) or {}).get("source_ids", [])
        }
        records = source_records(snapshot)
        for ref in refs:
            source = session["sources"].get(ref)
            if source is None:
                raise AgentError("agent_source_invalid")
            key = source["key"]
            expected = session.get("proposal_dependencies", {}).get(key)
            if expected is not None and (key not in records or digest(records[key]) != expected):
                raise AgentError("agent_source_changed", "引用资料已变化，请核对原提案或明确修改。")
        current_topics = {topic["id"]: topic for topic in snapshot.get("available_topics", [])}
        frozen_topics = session["frozen"]["available_topics"]
        for item in items:
            if item.target == "plan" and item.field == "topic_ids":
                for topic_id in item.value:
                    if topic_id not in frozen_topics:
                        continue  # The pure whitelist returns the precise unknown-ID error.
                    if topic_id not in current_topics or (
                        current_topics[topic_id] != frozen_topics.get(topic_id)
                    ):
                        raise AgentError(
                            "agent_topic_source_changed", "话题依据已变化，请刷新后再看一遍。"
                        )

    async def submit(self, owner, key, session_id, body):
        lease, body = self._lease(owner), self._body(body, MessageRequest)
        self._enabled()
        created = None
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, key, lease, "message", session_id, body)
            session = self._session(db, owner, key, session_id, lease)
            if not replay:
                self._check(db, owner, key, lease, session, body)
                if session["requests_used"] >= self.limits["max_requests"]:
                    raise AgentError("agent_budget_exhausted", "本段已到上限，可手动编辑并确认。")
                session["scope"] = self._scope(db, owner, key, lease, session, "message")
                self._claim(db, owner, key, lease, session)
                message = {
                    "id": uuid4().hex,
                    "text": body.text,
                    "answer_kind": body.answer_kind,
                    "created_at": now(),
                }
                messages = [*session["messages"], message]
                context, sources = round_input(
                    session["frozen"],
                    messages,
                    session["clarifications"],
                    session["scope"],
                    session["requests_used"] + 1,
                    session["questions_asked"],
                    self.limits,
                )
                created = {
                    "id": uuid4().hex,
                    "request_id": body.request_id,
                    "status": "accepted",
                    "context": context,
                    "sources": sources,
                    "number": session["requests_used"] + 1,
                    "created_at": now(),
                    "reservation_id": None,
                    "actual_requests": 0,
                    "usage_unknown": True,
                    "send_outcome_unknown": False,
                }
                session.update(
                    messages=messages,
                    rounds=[*session["rounds"], created],
                    requests_used=session["requests_used"] + 1,
                    status="running",
                    active_round_id=created["id"],
                    latest_preview=None,
                    selection_nonce=None,
                )
                write_document(db, owner, SESSION_KIND, session_id, session)
                self._record(db, owner, key, lease, body, fp, session_id)
        if created:
            task = asyncio.create_task(self._run(owner, key, session_id, created["id"], lease))
            task_key = (owner, key, session_id, created["id"])
            try:
                self.registry.track_task(task, lease=lease, kind="prelive_agent")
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
                    error_code="agent_registration_failed",
                )
                raise
            self.tasks[task_key] = task

            def settled(done):
                if self.tasks.get(task_key) is done:
                    self.tasks.pop(task_key, None)
                if not done.cancelled():
                    done.exception()

            task.add_done_callback(settled)
        return self.view(owner, key, session_id)

    def _reserve(self, owner, key, sid, rid, lease):
        check_lease(self.store, lease)
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, sid, lease)
            if session["status"] != "running" or session.get("active_round_id") != rid:
                raise AgentError("agent_round_cancelled")
            snapshot = self._snapshot(db, owner, key, lease)
            if not dependencies_match(session["frozen"], snapshot, []):
                raise AgentError("agent_inputs_changed")
            self._scope(db, owner, key, lease, session, "reserve")
            self._claim(db, owner, key, lease, session)
            rnd = next(r for r in session["rounds"] if r["id"] == rid)
            if rnd["reservation_id"] is not None:
                raise AgentError("agent_send_already_reserved")
            reservation = uuid4().hex
            rnd.update(
                reservation_id=reservation,
                status="sending",
                actual_requests=None,
                send_outcome_unknown=True,
                reserved_at=now(),
            )
            write_document(db, owner, SESSION_KIND, sid, session)
            return reservation

    async def _run(self, owner, key, sid, rid, lease):
        telemetry = None
        try:
            check_lease(self.store, lease)
            with self.store.connection() as db:
                session = self._session(db, owner, key, sid, lease)
            rnd = next(r for r in session["rounds"] if r["id"] == rid)
            telemetry = await self.engine.generate(
                owner,
                rnd["context"],
                rnd["sources"],
                lease,
                lambda: self._reserve(owner, key, sid, rid, lease),
            )
            output = validate_output(
                telemetry["output"],
                session["frozen"],
                rnd["sources"],
                questions=session["questions_asked"],
                number=rnd["number"],
                limits=self.limits,
            )
            self._finish(owner, key, sid, rid, lease, "completed", output, telemetry)
        except asyncio.CancelledError as error:
            self._finish(
                owner,
                key,
                sid,
                rid,
                lease,
                "cancelled",
                telemetry=getattr(error, "telemetry", None) or telemetry,
            )
            raise
        except WorkspaceResetError:
            return  # Original epoch no longer owns any write, including finally/usage.
        except Exception as error:
            self._finish(
                owner,
                key,
                sid,
                rid,
                lease,
                "failed",
                telemetry=getattr(error, "telemetry", None) or telemetry,
                error_code=error.code if isinstance(error, AgentError) else "agent_failed",
            )

    @staticmethod
    def _call_receipt(db, owner, lease, sid, rnd):
        if rnd.get("receipt_recorded"):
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
                        "operation": "prelive_agent",
                        "agent_session_id": sid,
                        "round_id": rnd["id"],
                        "owner_epoch": lease.epoch,
                        **{
                            k: rnd.get(k)
                            for k in (
                                "reservation_id",
                                "actual_requests",
                                "usage",
                                "usage_unknown",
                                "send_outcome_unknown",
                                "status",
                            )
                        },
                    }
                ),
            ),
        )
        rnd["receipt_recorded"] = True

    def _finish(
        self, owner, key, sid, rid, lease, state, output=None, telemetry=None, error_code=None
    ):
        try:
            check_lease(self.store, lease)
            with self.store.connection(True) as db:
                session = self._session(db, owner, key, sid, lease)
                rnd = next(r for r in session["rounds"] if r["id"] == rid)
                active = session.get("active_round_id") == rid and session["status"] == "running"
                if active and output:
                    snapshot = self._snapshot(db, owner, key, lease)
                    if not dependencies_match(session["frozen"], snapshot, output["evidence_ids"]):
                        state, output, error_code = "stale", None, "agent_inputs_changed"
                    else:
                        try:
                            self._scope(db, owner, key, lease, session, "complete")
                        except AgentError:
                            state, output, error_code = "stale", None, "agent_scope_changed"
                    if not rnd["reservation_id"]:
                        state, output, error_code = "failed", None, "agent_send_not_reserved"
                if telemetry:
                    rnd.update(
                        {
                            k: deepcopy(telemetry[k])
                            for k in (
                                "actual_requests",
                                "usage",
                                "usage_unknown",
                                "elapsed_ms",
                                "send_outcome_unknown",
                            )
                            if k in telemetry
                        }
                    )
                if active:
                    rnd.update(status=state, finished_at=now())
                    session.update(active_round_id=None, latest_preview=None, selection_nonce=None)
                    if output:
                        session.update(
                            proposal=output,
                            sources=deepcopy(rnd["sources"]),
                            proposal_version=session["proposal_version"] + 1,
                            proposal_dependencies=deepcopy(session["frozen"]["dependencies"]),
                            status="awaiting_answer"
                            if output["intent"] == "clarify"
                            else "review_ready"
                            if output["actions"]
                            else "idle",
                        )
                        if output["intent"] == "clarify":
                            session["questions_asked"] += 1
                            session["clarifications"].append(
                                {**output["question"], "round_id": rid}
                            )
                        session["proposal_token"] = self._proposal_token(owner, session)
                    else:
                        session["status"] = "stale" if state == "stale" else "failed"
                if error_code:
                    rnd["error_code"] = error_code
                self._call_receipt(db, owner, lease, sid, rnd)
                write_document(db, owner, SESSION_KIND, sid, session)
                if active:
                    self._release(db, owner, key, lease, sid)
        except WorkspaceResetError:
            return

    def preview(self, owner, key, session_id, body):
        lease, body = self._lease(owner), self._body(body, PreviewRequest)
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, session_id, lease)
            snapshot = self._check(db, owner, key, lease, session, body)
            self._check_proposal(session, body)
            self._check_selected_sources(session, snapshot, body.items)
            # This new durable nonce invalidates every earlier selection, even same values.
            session["selection_nonce"] = uuid4().hex
            session["selection_created_at"] = now()
            session["revision"] += 1  # Token binds the revision write_document will persist.
            bundle = build_preview(
                owner, lease.epoch, session, [item.model_dump() for item in body.items]
            )
            session["scope"] = self._scope(db, owner, key, lease, session, "preview", bundle)
            session["latest_preview"] = self._public_preview(bundle, session["revision"])
            saved = write_document(db, owner, SESSION_KIND, session_id, session)
            return {
                **session["latest_preview"],
                "context_token": session["frozen"]["context_token"],
                "session_revision": saved["revision"],
            }

    def commit(self, owner, key, session_id, body):
        lease, body = self._lease(owner), self._body(body, CommitRequest)
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, key, lease, "commit", session_id, body)
            if replay:
                # The stored fingerprint has proved this exact request and body.
                # Legacy receipts may lack this field; GET never invents it.
                return {**deepcopy(replay["result"]), "request_id": body.request_id}
            session = self._session(db, owner, key, session_id, lease)
            snapshot = self._check(db, owner, key, lease, session, body)
            self._check_proposal(session, body)
            self._check_selected_sources(session, snapshot, body.items)
            if not session.get("selection_nonce") or not session.get("latest_preview"):
                raise AgentError("agent_preview_required")
            bundle = build_preview(
                owner, lease.epoch, session, [item.model_dump() for item in body.items]
            )
            if body.selection_token != bundle["selection_token"] or (
                body.selection_token != session["latest_preview"]["selection_token"]
            ):
                raise AgentError("agent_selection_changed")
            session["scope"] = self._scope(db, owner, key, lease, session, "commit", bundle)
            self._claim(db, owner, key, lease, session)
            result = sync_call(self.committer, db, owner, key, lease, deepcopy(bundle))
            if (
                not isinstance(result, dict)
                or not isinstance(result.get("resulting_revisions"), dict)
                or "preparation_state" not in result
            ):
                raise AgentError("agent_commit_adapter_invalid")
            current = build_input(
                owner, lease.epoch, self._snapshot(db, owner, key, lease), self.limits
            )
            if bundle["profile_patch"] and (
                current.base_profile.get("entries") != bundle["final_profile"].get("entries")
                or not current.binding["profile_revision"]
                or not current.base_profile.get("persona_revision")
            ):
                raise AgentError("agent_commit_result_mismatch")
            for field, value in bundle["plan_patch"].items():
                if current.base_plan.get(field) != value or not current.binding["plan_revision"]:
                    raise AgentError("agent_commit_result_mismatch")
            if bundle["opening"] is not None:
                expected_text = bundle["opening"]["text"]
                saved_text = (current.base_plan.get("opening") or {}).get("text", "")
                if saved_text != expected_text:
                    raise AgentError("agent_commit_result_mismatch")
            # Preserve unselected original actions/dependencies; never endorse them by rebasing.
            selected = {(item.target, item.field) for item in body.items}
            pending = [
                a
                for a in session["proposal"]["actions"]
                if (a["target"], a["field"]) not in selected
            ]
            session["proposal"]["actions"] = pending
            session["proposal"]["evidence_ids"] = sorted(
                {ref for a in pending for ref in a["source_ids"]}
            )
            session["proposal"]["question"] = None
            session["proposal"]["intent"] = "propose" if pending else "guide"
            session["proposal_version"] += 1
            session["frozen"] = current.dump()
            if set(PLAN_FIELDS).issubset(bundle["plan_patch"]):
                session["scope"]["requires_reconfirmation"] = False
            session.update(status="idle", selection_nonce=None, latest_preview=None)
            receipt = {
                **deepcopy(result),
                "account_id": key,
                "owner_epoch": lease.epoch,
                "session_id": session_id,
                "request_id": body.request_id,
                "commit_id": uuid4().hex,
                "status": "saved",
                "applied_items": deepcopy(bundle["items"]),
            }
            session["last_receipt"] = receipt
            session["proposal_token"] = self._proposal_token(owner, session)
            write_document(db, owner, SESSION_KIND, session_id, session)
            self._record(db, owner, key, lease, body, fp, session_id, receipt)
            self._release(db, owner, key, lease, session_id)
            return receipt

    async def _stop(self, owner, key, sid, body, operation):
        lease = self._lease(owner)
        body = self._body(body, CancelRequest if operation == "cancel" else VersionRequest)
        stopped = None
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, key, lease, operation, sid, body)
            session = self._session(db, owner, key, sid, lease)
            if replay:
                stopped = (replay.get("result") or {}).get("stopped_round_id")
            else:
                if operation != "cancel" and body.expected_session_revision != session["revision"]:
                    raise AgentError("agent_session_changed")
                if session["status"] == "abandoned" or session.get("stopping"):
                    raise AgentError("agent_session_not_editable")
                stopped = session.get("active_round_id")
                if operation == "cancel" and stopped != body.round_id:
                    stopped = None  # An old cancellation never touches the new active round.
                else:
                    if stopped:
                        rnd = next(r for r in session["rounds"] if r["id"] == stopped)
                        rnd.update(status="cancelled", finished_at=now())
                    session.update(
                        active_round_id=None,
                        stopping=bool(stopped),
                        stop_request_id=body.request_id,
                        status="paused"
                        if operation == "pause"
                        else "abandoned"
                        if operation == "abandon"
                        else "review_ready"
                        if session["proposal"]["actions"]
                        else "idle",
                    )
                    write_document(db, owner, SESSION_KIND, sid, session)
                self._record(db, owner, key, lease, body, fp, sid, {"stopped_round_id": stopped})
        tasks = [t for k, t in self.tasks.items() if k == (owner, key, sid, stopped)]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        check_lease(self.store, lease)
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, sid, lease)
            if session.get("stop_request_id") == body.request_id:
                if stopped:
                    rnd = next(r for r in session["rounds"] if r["id"] == stopped)
                    self._call_receipt(db, owner, lease, sid, rnd)
                session.update(stopping=False, stop_request_id=None)
                write_document(db, owner, SESSION_KIND, sid, session)
                self._release(db, owner, key, lease, sid)
        return self.view(owner, key, sid)

    async def cancel(self, owner, key, sid, body):
        return await self._stop(owner, key, sid, body, "cancel")

    async def pause(self, owner, key, sid, body):
        return await self._stop(owner, key, sid, body, "pause")

    async def abandon(self, owner, key, sid, body):
        return await self._stop(owner, key, sid, body, "abandon")

    def resume(self, owner, key, sid, body):
        lease, body = self._lease(owner), self._body(body, ResumeRequest)
        with self.store.connection(True) as db:
            replay, fp = self._replay(db, owner, key, lease, "resume", sid, body)
            session = self._session(db, owner, key, sid, lease)
            if not replay:
                if (
                    session["status"] not in EDITABLE
                    or session.get("stopping")
                    or body.expected_session_revision != session["revision"]
                ):
                    raise AgentError("agent_session_changed")
                snapshot = self._snapshot(db, owner, key, lease)
                if (
                    self._recovery_reason(db, owner, key, lease, session, snapshot)
                    == "scope_historical"
                ):
                    raise AgentError(
                        "agent_scope_historical", "这段对话仅供查看，请明确准备新一场。"
                    )
                current = build_input(owner, lease.epoch, snapshot, self.limits)
                if body.context_token != current.context_token:
                    raise AgentError("agent_inputs_changed")
                session["scope"] = self._scope(db, owner, key, lease, session, "resume")
                session.update(
                    frozen=current.dump(), status="idle", latest_preview=None, selection_nonce=None
                )
                session["proposal_version"] += 1
                session["proposal_token"] = self._proposal_token(owner, session)
                write_document(db, owner, SESSION_KIND, sid, session)
                self._record(db, owner, key, lease, body, fp, sid)
        return self.view(owner, key, sid)

    def recover(self, owner):
        """Startup-only under the original owner lease; never restart a send."""
        lease = self._lease(owner)
        if self.registry.pending(owner) or any(
            k[0] == owner and not t.done() for k, t in self.tasks.items()
        ):
            raise AgentError("agent_recovery_active")
        with self.store.connection(True) as db:
            sessions = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind=?", (owner, SESSION_KIND)
                )
            ]
            for session in sessions:
                if session.get("owner_epoch") != lease.epoch:
                    continue
                for rnd in session["rounds"]:
                    if rnd["status"] in {"accepted", "sending"}:
                        rnd.update(
                            status="interrupted",
                            finished_at=now(),
                            actual_requests=None if rnd["reservation_id"] else 0,
                            usage_unknown=True,
                            send_outcome_unknown=bool(rnd["reservation_id"]),
                        )
                    if rnd["status"] in {
                        "interrupted",
                        "cancelled",
                        "failed",
                        "completed",
                        "stale",
                    }:
                        self._call_receipt(db, owner, lease, session["id"], rnd)
                if session["status"] != "abandoned":
                    session["status"] = "paused"
                session.update(
                    active_round_id=None,
                    stopping=False,
                    stop_request_id=None,
                    latest_preview=None,
                    selection_nonce=None,
                )
                write_document(db, owner, SESSION_KIND, session["id"], session)
                self._release(db, owner, session["account_id"], lease, session["id"])

    async def shutdown(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

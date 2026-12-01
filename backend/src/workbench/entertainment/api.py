"""Loopback entertainment entry; random per-device subjects and subject-bound object access."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .brand import brand
from . import (
    client_errors,
    feedback,
    live_workers,
    persona_refresh,
    release_maintenance,
)
from .account_removal import AccountRemoval
from .account_removal import recover_interrupted as recover_interrupted_removals
from .assistant import AssistantError
from .assistant import CreateRequest as AssistantCreate
from .assistant import MessageRequest as AssistantMessage
from .assistant import enabled as assistant_enabled
from .assistant_controller import SSE_HEADERS as ASSISTANT_SSE_HEADERS
from .assistant_controller import ClosingStream as AssistantStream
from .errors.render import ErrorExitMiddleware, note_cause, validation_fields
from .errors.response import PublicJSONResponse as JSONResponse
from .evidence_cursor import EvidenceCursorError, paginate_evidence
from .evidence_metadata import sort_key
from .http_compression import JsonCompressionMiddleware
from .identity.errors import MESSAGES as IDENTITY_MESSAGES
from .identity.errors import IdentityError
from .identity.http import (
    SESSION_COOKIE,
    identity_error_response,
    install_identity_routes,
    revocable_stream,
)
from .identity.admin_api import install_admin_routes
from .identity.service import IdentityService
from .live import LiveController
from .live_operator import OperatorAction
from .models import (
    ConfirmRequest,
    OnboardingProgress,
    PlanPatch,
    ReadyRequest,
    ResolveRequest,
    TrialLookup,
    TrialStart,
)
from .persona.schema import PersonaPatch, PersonaRestore, PersonaUndo
from .persona.store import history_changes as persona_history_changes
from .platform_connection_api import install_routes as install_connection_routes
from .platform_connection_service import ConnectionService
from .prelive_agent import (
    AgentError,
)
from .prelive_agent import (
    CancelRequest as AgentCancel,
)
from .prelive_agent import (
    CommitRequest as AgentCommit,
)
from .prelive_agent import (
    CreateRequest as AgentCreate,
)
from .prelive_agent import (
    MessageRequest as AgentMessage,
)
from .prelive_agent import (
    PreviewRequest as AgentPreview,
)
from .prelive_agent import (
    ResumeRequest as AgentResume,
)
from .prelive_agent import (
    VersionRequest as AgentVersion,
)
from .prelive_dialogue import CancelRequest as PreliveCancel
from .prelive_dialogue import CommitRequest as PreliveCommit
from .prelive_dialogue import CreateRequest as PreliveCreate
from .prelive_dialogue import DialogueError
from .prelive_dialogue import MessageRequest as PreliveMessage
from .prelive_dialogue import ResumeRequest as PreliveResume
from .prelive_dialogue import VersionRequest as PreliveVersion
from .prelive_ops import AskRequest as OpsAsk
from .prelive_ops import MessageRequest as OpsMessage
from .prelive_ops import OpsError
from .prelive_ops import PlanEditRequest as OpsPlanEdit
from .prelive_ops import SlotEditRequest as OpsSlotEdit
from .prelive_ops import VersionRequest as OpsVersion
from .prelive_ops import enabled as ops_enabled
from .prelive_ops_tonight import CardSlotsRequest as OpsCardSlots
from .prelive_ops_tonight import HearRequest as OpsHear
from .preparation_suggestions import SuggestionError, SuggestionRequest
from .profile_calibration import Begin as CalibrationBegin
from .profile_calibration import Message as CalibrationMessage
from .profile_calibration import ProfileCalibration
from .profile_calibration import Version as CalibrationVersion
from .profile_payload import REQUEST_HEADER as PROFILE_PAYLOAD_HEADER
from .profile_payload import compact_profile, profile_static
from .provenance import input_provenance
from .providers import ProviderError, Providers
from .review import ReviewApply, ReviewCancel, ReviewController, ReviewProfileApply, ReviewStart
from .service import Service, ServiceError
from .static_assets import static_response
from .store import Store
from .trial import TrialController
from .workspace_reset import (
    WorkspaceResetError,
    WorkspaceResetManager,
    acquire_runtime_lock,
    bind_lease,
    capture_lease,
    current_lease,
    recovery_owners,
)


class InsiderMark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    author_id: str = Field(min_length=1, max_length=24, pattern=r"^[0-9]{1,24}$")
    nickname: str | None = Field(default=None, max_length=80)
    insider: bool


class AdviceStyle(BaseModel):
    """the streamer's 建议风格 note (e.g. 「多节目效果、多互怼、少煽情」)."""

    model_config = ConfigDict(extra="forbid")
    style: str = Field(default="", max_length=200)


class RollcallClear(BaseModel):
    model_config = ConfigDict(extra="forbid")
    through_seq: int = Field(ge=0)


class AdviceDensity(BaseModel):
    """建议多一点 / 标准 / 少一点 for this live ."""

    model_config = ConfigDict(extra="forbid")
    density: Literal["more", "standard", "less"]


class LiveStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    continuous: bool = Field(default=False, strict=True)
    duration_seconds: int = Field(default=180, ge=30, le=1800, strict=True)
    asr_enabled: bool = True
    ready_session_id: str | None = None
    advice_enabled: bool | None = None
    # 「继续陪跑」 after the two hours names the session it continues, so the
    # plan clock carries on instead of starting again at the first segment.
    continue_from: str | None = Field(default=None, max_length=64)
    # only the streamer's view is left. An older page may still send
    # viewer_role; it is accepted and ignored (never a 422).
    viewer_role: Any = None
    client_start_attempt_id: str | None = Field(
        default=None,
        pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$",
    )
    client_click_at: AwareDatetime | None = None


class PlaybackFallback(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    epoch: int = Field(ge=1)
    reason: str = Field(default="other", max_length=32)
    # 线 statistics (optional; older pages send neither).
    browser: str | None = Field(default=None, max_length=32)
    engine: str | None = Field(default=None, max_length=16)
    elapsed_ms: int | None = Field(default=None, ge=0, le=86_400_000)


class PlaybackReport(BaseModel):
    """The page showed the first frame of the direct picture (statistics only)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    epoch: int = Field(ge=1)
    first_frame_ms: int | None = Field(default=None, ge=0, le=600_000)
    browser: str | None = Field(default=None, max_length=32)
    engine: str | None = Field(default=None, max_length=16)


class LiveDiagnosticBatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    events: list[dict] = Field(min_length=1, max_length=16)
    omitted_count: int = Field(default=0, ge=0, le=1000000)


class WorkspaceResetConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(min_length=1, max_length=200)
    request_id: str = Field(min_length=1, max_length=100)
    confirmed: bool


class WorkspaceEmpty(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def provider_fallback_message(code: str, path: str) -> str:
    """Plain-language fallback for a ProviderError without a hand-written message.

    Says what happened and that saved data is kept, without guessing a cause or naming any
    service (the old shared fallback blamed「AI 分析」even for room or media checks).
    """
    if code.endswith("_disabled"):
        return "这项功能目前没有开启；已有资料都保留。"
    if code.endswith(("_budget_exceeded", "_quota_exhausted")):
        return (
            "这次要分析的内容超出了单次用量，没有完成；已有资料都保留。"
            "一直这样可以在「问题反馈」里告诉我们。"
        )
    if code.startswith(("model_", "ai_", "knowledge_")):
        return "AI 分析这次没完成，请稍后再试；已有资料都保留。"
    if code.startswith(("asr_", "live_asr_")):
        return "语音识别这次没完成，请稍后再试；已有资料都保留。"
    if code == "live_account_identity_missing":
        # The account record lacks its platform ids: nothing the streamer does on air fixes it.
        return (
            "这个账号的资料还不完整，暂时没法核对直播间；已有资料都保留。"
            "请重新查询这个账号，一直这样可以在「问题反馈」里告诉我们。"
        )
    if code in {
        "live_room_identity_mismatch",
        "live_status_identity_mismatch",
        "live_room_identity_unverified",
    } or code.endswith("_ambiguous"):
        # Found a room but could not tie it to this account: do not suggest the streamer is offline.
        found = "这次没能确认是这个账号的直播间，已有资料都保留。"
        return found + "一直这样可以在「问题反馈」里告诉我们。"
    if code.startswith(("live_room_", "live_status_")):
        return "这次没能核对到正在开播的直播间。确认已经开播后再点开始；已有资料都保留。"
    if code.startswith(("media_", "decoded_")):
        return "这次没能处理公开作品的画面和声音，请稍后再试；已有资料都保留。"
    if path.rstrip("/").endswith("/resolve") and "/live/" not in path:
        return "这次没能读取账号的公开资料，请稍后再查一次。这不代表账号不存在，已有资料都保留。"
    if "/live/" in path or code.startswith("live_"):
        return "这次没能连上直播间的数据，请稍后再试；已有资料都保留。"
    return "这次没能读取公开资料，请稍后再试；已有资料都保留。"


# Business routes that do not need a workspace; they check the user session themselves.
AUTH_EXEMPT = frozenset(
    {
        "/api/entertainment/session",
        "/api/entertainment/health",
        "/api/entertainment/workspace/claim-check",
        "/api/entertainment/workspace/claim",
        "/api/entertainment/workspace/create",
    }
)


# P2 (live workers): session runtime routes the controller forwards to the session's worker.
FORWARD_SESSION_PATH = re.compile(
    r"/api/entertainment/live/([0-9a-f]{32})"
    r"(?:/(playback(?:/fallback|/report)?|operator-actions|advice/(?:pause|resume|density)"
    r"|rollcall/clear))?"
)
FORWARD_CURRENT_PATH = re.compile(r"/api/entertainment/accounts/([^/]+)/live")
# What a worker answers besides /internal/ (media is served by the controller in step 1).
WORKER_PAGE_PATH = re.compile(
    r"/api/entertainment/(?:live/[0-9a-f]{32}"
    r"(?:/(?:playback(?:/fallback|/report)?|operator-actions|advice/(?:pause|resume|density)"
    r"|rollcall/clear|media/[^/]+))?|accounts/[^/]+/live)"
)


def install_live_internal_routes(app, store, live, maintenance, worker_role, online=None):
    """P2 internal interface (signature checked by InternalGateMiddleware)."""
    if not worker_role:
        if live.workers is None:
            return

        @app.post("/internal/workers/heartbeat", include_in_schema=False)
        async def worker_heartbeat(request: Request):
            info = await request.json()
            if not isinstance(info, dict):
                raise ValueError("heartbeat_invalid")
            # Off the event loop: a busy database must not stall the controller (review #1).
            lost, _release, reply = await asyncio.to_thread(
                live.workers.heartbeat,
                info,
                gate_active=bool(maintenance and maintenance.active()),
            )
            if lost:
                if live_workers.takeover_enabled(live.settings):
                    # Moving takes a room lookup per session: never inside the heartbeat.
                    live.workers.spawn(live.workers.settle_lost(lost))
                else:
                    await live.workers.settle_lost(lost)
            return reply

        return

    def owner_of(request):
        owner = request.scope.get("state", {}).get("internal_owner")
        if not owner:
            raise ValueError("internal_owner_required")
        return owner

    def lease_for(owner, expected=None):
        lease = capture_lease(store, owner)
        if expected is not None and lease.epoch != expected:
            raise WorkspaceResetError(
                "workspace_epoch_expired",
                "这里的资料刚被清空或换过，刚才那一步没有执行。请刷新页面后再来一次。",
            )
        return lease

    async def payload(request):
        body = await request.json()
        if not isinstance(body, dict) or not isinstance(body.get("sid", ""), str):
            raise ValueError("internal_payload_invalid")
        return body

    @app.post("/internal/live/start", include_in_schema=False)
    async def internal_start(request: Request):
        owner, body = owner_of(request), await payload(request)
        with bind_lease(lease_for(owner, body.get("workspace_epoch"))):
            return await live.worker_start(
                owner,
                body["sid"],
                body.get("term"),
                body.get("room") or {},
                room_age=body.get("room_age") or 0.0,
                advice_enabled=body.get("advice_enabled"),
            )

    @app.post("/internal/live/takeover", include_in_schema=False)
    async def internal_takeover(request: Request):
        owner, body = owner_of(request), await payload(request)
        room = body.get("room") if isinstance(body.get("room"), dict) else None
        with bind_lease(lease_for(owner)):
            return await live.worker_takeover(
                owner,
                body["sid"],
                body.get("term"),
                room=room,
                room_age=body.get("room_age"),
                trusted=body.get("room_trusted") is True,
                handover=body.get("handover") is True,
                need_events=body.get("need_events") is not False,
            )

    # P2 rolling handover: the old worker's room, then the new worker's prepared handshake.
    @app.post("/internal/live/handover-room", include_in_schema=False)
    async def internal_handover_room(request: Request):
        owner, body = owner_of(request), await payload(request)
        with bind_lease(lease_for(owner)):
            return live.handover_room(owner, body["sid"], body.get("term"))

    @app.post("/internal/live/prepare", include_in_schema=False)
    async def internal_prepare(request: Request):
        owner, body = owner_of(request), await payload(request)
        with bind_lease(lease_for(owner)):
            return await live.worker_prepare(
                owner,
                body["sid"],
                body.get("room"),
                drop=body.get("drop") is True,
                prepared_id=body.get("prepared_id")
                if isinstance(body.get("prepared_id"), str)
                else None,
            )

    @app.post("/internal/live/stop", include_in_schema=False)
    async def internal_stop(request: Request):
        owner, body = owner_of(request), await payload(request)
        reason = body.get("reason")
        if not isinstance(reason, str) or not re.fullmatch(r"[a-z_]{1,48}", reason):
            raise ValueError("internal_payload_invalid")
        with bind_lease(lease_for(owner)):
            return await live.worker_stop(owner, body["sid"], body.get("term"), reason)

    @app.post("/internal/live/reconnect", include_in_schema=False)
    async def internal_reconnect(request: Request):
        owner, body = owner_of(request), await payload(request)
        with bind_lease(lease_for(owner)):
            return await live.worker_reconnect(owner, body["sid"], body.get("term"))

    @app.post("/internal/live/release", include_in_schema=False)
    async def internal_release(request: Request):
        owner, body = owner_of(request), await payload(request)
        key = owner, body["sid"]
        if body.get("term") is None or live.worker_terms.get(key) in (None, body.get("term")):
            await live.release_local(owner, body["sid"])
        return {"released": True}

    @app.post("/internal/owners/quiesce", include_in_schema=False)
    async def internal_quiesce(request: Request):
        await live.worker_quiesce_owner(owner_of(request))
        return {"quiesced": True}

    @app.post("/internal/owners/login-disconnected", include_in_schema=False)
    async def internal_login_disconnected(request: Request):
        owner, body = owner_of(request), await request.json()
        live.owner_disconnected(owner, str((body or {}).get("account_id") or ""))
        return {"ok": True}

    @app.post("/internal/owners/voiceprint-forget", include_in_schema=False)
    async def internal_voiceprint_forget(request: Request):
        owner, body = owner_of(request), await request.json()
        account = str((body or {}).get("account_id") or "")
        with live.voiceprint_lock(owner, account):
            live.forget_running_voiceprints(owner, account)
        return {"ok": True}

    @app.post("/internal/owners/insiders-changed", include_in_schema=False)
    async def internal_insiders_changed(request: Request):
        owner, body = owner_of(request), await request.json()
        live.insider_cache.pop((owner, str((body or {}).get("account_id") or "")), None)
        return {"ok": True}

    @app.post("/internal/status", include_in_schema=False)
    async def internal_status():
        return {**live.worker.stats(), "sessions": len(live.worker.sessions())}

    @app.post("/internal/online", include_in_schema=False)
    async def internal_online():
        """在线情况报送：这个工作进程记下的直连请求（内存，1 小时内），中控汇总后发。"""
        if online is None:
            return {"devices": [], "live": []}
        return online.export()


def create_app(
    data_root: Path,
    *,
    port=8898,
    frontend_root: Path | None = None,
    settings=None,
    provider_factory=Providers,
    live_provider_factory=None,
    prelive_engine=None,
    prelive_agent_engine=None,
    prelive_ops_engine=None,
    assistant_engine=None,
    connection_identity=None,
    profile_calibration_engine=None,
    public_origin: str | None = None,
    role: str = "controller",
    worker_id: str | None = None,
    controller_url: str | None = None,
):
    """``role="worker"`` builds a live worker process: same code, only the
    session runtime routes (signed by the controller) and the internal interface."""
    if role not in {"controller", "worker"}:
        raise ValueError("role_invalid")
    if public_origin is not None:
        parsed = urlsplit(public_origin)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.netloc != parsed.hostname
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("public_origin_must_be_exact_https_origin")
    # Here, not only in the launch scripts: a release replaces backend/src but keeps the previous
    # scripts/run_entertainment.py, so a call there alone would never reach the server.
    from .errors.logging_setup import configure_logging

    configure_logging()
    runtime_lock = (
        live_workers.WorkerLock(data_root, worker_id)
        if role == "worker"
        else acquire_runtime_lock(data_root)
    )
    try:
        return _create_app_locked(
            data_root,
            runtime_lock=runtime_lock,
            port=port,
            frontend_root=frontend_root,
            settings=settings,
            provider_factory=provider_factory,
            live_provider_factory=live_provider_factory,
            prelive_engine=prelive_engine,
            prelive_agent_engine=prelive_agent_engine,
            prelive_ops_engine=prelive_ops_engine,
            assistant_engine=assistant_engine,
            connection_identity=connection_identity,
            profile_calibration_engine=profile_calibration_engine,
            public_origin=public_origin,
            role=role,
            worker_id=worker_id,
            controller_url=controller_url,
        )
    except BaseException:
        runtime_lock.close()
        raise


def _create_app_locked(
    data_root: Path,
    *,
    runtime_lock,
    port=8898,
    frontend_root: Path | None = None,
    settings=None,
    provider_factory=Providers,
    live_provider_factory=None,
    prelive_engine=None,
    prelive_agent_engine=None,
    prelive_ops_engine=None,
    assistant_engine=None,
    connection_identity=None,
    profile_calibration_engine=None,
    public_origin: str | None = None,
    role: str = "controller",
    worker_id: str | None = None,
    controller_url: str | None = None,
):
    store = Store(data_root)
    registry = store.registry
    worker_role = role == "worker"

    async def quiesce_owner(owner, *, shutdown=False):
        # P2: sessions held by live worker processes. A reset / identity change stops them
        # there first; the controller's own exit leaves them running (they are not ours).
        kept = set()
        if live.workers is not None:
            if shutdown:
                kept = live.workers.running_sids(owner)
            else:
                await live.workers.quiesce_owner(owner)
        # Signal first; never hold a SQLite/controller lock while awaiting workers.
        for mapping in (live.stops, live.cancel_requests):
            for key, event in list(mapping.items()):
                if key[0] == owner:
                    event.set()
        owned_tasks = []
        for mapping in (
            service.tasks,
            service.suggestions.tasks,
            service.prelive.tasks,
            service.agent.tasks,
            service.connections.tasks,
            service.calibration.tasks,
            live.tasks,
            live.advice.tasks,
            review.tasks,
        ):
            for key, task in list(mapping.items()):
                if key[0] == owner and task is not asyncio.current_task():
                    task.cancel()
                    owned_tasks.append(task)
        await asyncio.gather(*owned_tasks, return_exceptions=True)
        # Host voiceprints in memory (a cancelled run() may not reach its own cleanup).
        for key in list(live.speakers):
            if key[0] == owner:
                live.speakers.pop(key).forget()
        # Manager supplies the restricted reset scope. Normal shutdown supplies
        # one fixed owner lease. Old worker finally blocks never gain this scope.
        with store.connection() as db:
            sessions = [
                json.loads(row[0])
                for row in db.execute("SELECT payload FROM live_sessions WHERE owner=?", (owner,))
            ]
            reviews = [
                json.loads(row[0])
                for row in db.execute("SELECT payload FROM live_reviews WHERE owner=?", (owner,))
            ]
        for value in sessions:
            if value.get("id") in kept:
                continue
            if value.get("status") in {
                "starting",
                "connecting",
                "running",
                "reconnecting",
                "stopping",
            }:
                live.finish(owner, value["id"], "stopped", "workspace_stopped")
        for value in reviews:
            if value.get("status") in {"pending", "running"}:
                review.store.cancel(owner, value["session_id"], value["id"], "workspace_stopped")
        for mapping in (
            service.tasks,
            service.suggestions.tasks,
            service.prelive.tasks,
            service.agent.tasks,
            service.connections.tasks,
            service.calibration.tasks,
            live.tasks,
            live.stops,
            live.cancel_requests,
            live.resolved,
            live.advice.tasks,
            review.tasks,
        ):
            for key in list(mapping):
                if key[0] == owner:
                    mapping.pop(key, None)
        live.locks.pop(owner, None)
        for key in list(review.locks):
            if key[0] == owner:
                review.locks.pop(key, None)

    # Acquire exclusive runtime ownership before any per-owner recovery.
    resets = (
        None
        if worker_role
        else WorkspaceResetManager(
            store,
            registry,
            quiesce_owner=quiesce_owner,
            runtime_lock=runtime_lock,
            # 默认归档旧工作区、不删除。`settings` is
            # bound just below and read late, at preview and before rows leave the workspace.
            archive=lambda: (settings or {}).get("workspace_reset_archive_enabled", True),
        )
    )
    settings_path = store.root / "settings.json"
    if settings is None:
        settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    # Users above workspaces; auth_mode defaults to off.
    identity_service = IdentityService(store.root, settings, store.path, public=bool(public_origin))

    async def quiesce_for_identity(owner):
        try:
            lease = capture_lease(store, owner)
        except WorkspaceResetError:
            await registry.stop_and_drain(owner)
            return
        with bind_lease(lease):
            await quiesce_owner(owner)

    identity_service.quiesce = quiesce_for_identity
    providers = provider_factory(store, settings)
    service = Service(
        store,
        providers,
        settings,
        prelive_engine=prelive_engine,
        prelive_agent_engine=prelive_agent_engine,
        prelive_ops_engine=prelive_ops_engine,
        assistant_engine=assistant_engine,
    )
    service.registry = registry
    service.connections = ConnectionService(
        store, settings, public_origin=public_origin, port=port, identity=connection_identity
    )
    service.calibration = ProfileCalibration(service, engine=profile_calibration_engine)
    live = LiveController(
        service,
        provider=live_provider_factory(settings, store.root) if live_provider_factory else None,
    )
    review = ReviewController(live)
    trial = TrialController(service, live)
    trial.review = review
    removal = AccountRemoval(service, live, review)
    trial.removal = removal
    if not worker_role:
        recover_interrupted_removals(store)
        # 旧的试看标记 trial:true 改写成 account_source:"system_pick"（只改这一个字段）。
        from .account_origin import migrate_legacy

        try:
            migrate_legacy(store)
        except Exception:  # noqa: BLE001 - the old marker is still read; retried next start
            logging.getLogger(__name__).warning("system pick marker migration failed")
    service.trial = trial
    service.assistant.digest_loader = review.digest
    if worker_role:
        live.worker = live_workers.WorkerRuntime(
            live,
            store,
            settings,
            worker_id=worker_id,
            port=port,
            controller_url=controller_url or "http://127.0.0.1:8899",
        )
    elif live_workers.enabled(settings):
        live.workers = live_workers.WorkerDispatch(live, store, settings)

        def login_disconnected(owner, account_id):
            try:
                asyncio.get_running_loop().create_task(
                    live.workers.broadcast(
                        "/internal/owners/login-disconnected",
                        owner=owner,
                        payload={"account_id": account_id},
                    )
                )
            except RuntimeError:
                pass

        service.connections.disconnect_listeners.append(login_disconnected)
    # Release maintenance gate (--interrupt-live). The controller's
    # alone: a worker must never rewrite the gate token the release script reads.
    maintenance = None if worker_role else release_maintenance.ReleaseMaintenance(store.root)
    for owner in [] if worker_role else recovery_owners(store):
        # P2: sessions a live worker still holds are not ours to interrupt.
        kept = live.workers.running_sids(owner) if live.workers is not None else ()
        with bind_lease(capture_lease(store, owner)):
            store.recover_jobs(owner)
            live.store.recover(owner, keep=kept)
            live.advice.store.recover(owner, keep=kept)
            review.store.recover(owner)
            service.suggestions.recover(owner)
            service.prelive.recover(owner)
            service.agent.recover(owner)
            service.connections.recover(owner)
            service.calibration.recover(owner)

    @asynccontextmanager
    async def lifespan(app):
        # a stop ends the page doorbells at once (uvicorn waits for open responses).
        from . import live_doorbell

        live_doorbell.watch_shutdown()
        if worker_role:
            live.worker.start()
            try:
                yield
            finally:
                try:
                    await live.worker_shutdown()
                    await live.worker.close()
                    service.media.cancelled.set()
                    store.close()
                finally:
                    runtime_lock.close()
            return
        if live.workers is not None:
            live.workers.reaper = asyncio.create_task(reap_workers())
        await resets.recover_pending()
        identity_service.deletion.sweep_retention()
        # an account in its cooling-off never resumes work after a restart,
        # even if the quiesce right after the request did not complete.
        for owner in identity_service.deletion.pending_owners():
            try:
                await identity_service.quiesce(owner)
            except Exception:
                logging.getLogger(__name__).warning("deletion re-quiesce failed", exc_info=True)
        refresher = (
            asyncio.create_task(persona_refresh.run(service))
            if settings.get("persona_auto_refresh_days", 7)
            else None
        )
        # 跨场观众记忆 (D4): expired notes (90 days) removed at startup and once a day.
        from . import viewer_notes

        notes_sweep = asyncio.create_task(viewer_notes.sweep_loop(store))
        yield
        # An interrupted deletion keeps its step; the console retries it (never automatic).
        await identity_service.deletion.shutdown()
        notes_sweep.cancel()
        await asyncio.gather(notes_sweep, return_exceptions=True)
        await trial.close()
        if refresher:
            refresher.cancel()
            await asyncio.gather(refresher, return_exceptions=True)
        owners = set(recovery_owners(store)) | set(registry.owners())
        for owner in owners:
            registry.signal(owner)
            try:
                lease = capture_lease(store, owner)
            except WorkspaceResetError:
                await registry.stop_and_drain(owner)
            else:
                with bind_lease(lease):
                    await quiesce_owner(owner, shutdown=True)
                    await registry.stop_and_drain(owner)
        service.media.cancelled.set()
        await resets.shutdown()
        maintenance.remove_token()
        if live.workers is not None:
            await live.workers.close()
        # Retained per-thread connections; anything still running after this opens one-off ones.
        store.close()

    async def reap_workers():
        """P2: sessions of a gone worker are moved (step 4, takeover on) or interrupted."""
        while True:
            slept = time.monotonic()
            await asyncio.sleep(live_workers.HEARTBEAT_SECONDS)
            overshoot = time.monotonic() - slept - live_workers.HEARTBEAT_SECONDS
            if overshoot > live_workers.REAPER_STALL_SECONDS:
                # This process was stalled: the silence says nothing about the workers.
                live.workers.started = live.workers.clock()
                continue
            try:
                await live.workers.reap_once()
            except Exception:
                logging.getLogger(__name__).warning("live worker reaper failed", exc_info=True)

    app = FastAPI(
        title=brand("播伴AI"),
        default_response_class=JSONResponse,
        docs_url=None,
        redoc_url=None,
        openapi_url=None if public_origin else "/openapi.json",
        lifespan=lifespan,
    )
    app.state.service = service
    app.state.store = store
    app.state.live = live
    app.state.review = review
    app.state.trial = trial
    app.state.account_removal = removal
    app.state.registry = registry
    app.state.resets = resets
    app.state.maintenance = maintenance
    app.state.identity = identity_service
    # Account deletion runs here (controller only: it needs the reset manager's
    # owner-file identity). Phase 1 never deletes by itself: a super admin starts each one.
    deletion = identity_service.deletion
    if resets is not None:
        from .workspace_purge import WorkspacePurger

        deletion.purger = WorkspacePurger(resets)

    if identity_service.legal_problems and not worker_role:
        # 配了登录但协议正文或联系方式缺了——照常运行、不开放登录，发一条告警。
        logging.getLogger(__name__).warning(
            brand("播伴AI 登录没有开放：settings 打开了 auth_mode，但缺 ")
            + "、".join(identity_service.legal_problems)
            + "（协议正文文件或站外联系方式），补齐后重启即可。"
        )
    service.connections.owner_gate = identity_service.owner_allowed
    service.owner_gate = lambda owner: identity_service.owner_allowed(owner, background=True)
    secret = store.secret().encode()
    cookie = "entertainment_device"
    hosts = (
        {urlsplit(public_origin).netloc}
        if public_origin
        else {f"127.0.0.1:{port}", f"localhost:{port}"}
    )
    origins = {public_origin} if public_origin else {"http://" + host for host in hosts}

    def signature(subject):
        return hmac.new(secret, subject.encode(), hashlib.sha256).hexdigest()

    def identity(value):
        if not value or "." not in value:
            return None
        subject, mac = value.split(".", 1)
        return (
            subject
            if re.fullmatch(r"[a-f0-9]{48}", subject)
            and hmac.compare_digest(mac, signature(subject))
            else None
        )

    def workspace_error(error, owner=None):
        state = None
        if owner:
            with store.connection() as db:
                row = db.execute(
                    "SELECT epoch,phase,reset_id FROM workspace_control WHERE owner=?", (owner,)
                ).fetchone()
            if row:
                state = dict(workspace_epoch=row[0], status=row[1], reset_id=row[2])
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}, "workspace": state},
            status_code=error.status,
        )

    async def validate_request(request):
        if worker_role:
            # InternalGateMiddleware verified the controller's signature and the path.
            request.state.owner = request.scope.get("state", {}).get("internal_owner")
            request.state.user_id = None
            request.state.auth = None
            return None
        if request.headers.get("host") not in hosts:
            return JSONResponse(
                {"error": {"code": "host_rejected", "message": "请从专用入口打开。"}},
                status_code=403,
            )
        if public_origin and request.url.scheme != "https":
            return JSONResponse(
                {"error": {"code": "https_required", "message": "请使用 HTTPS 入口。"}},
                status_code=403,
            )
        if request.url.path.startswith("/api/"):
            if (
                (request.headers.get("origin") and request.headers["origin"] not in origins)
                or request.headers.get("sec-fetch-site") == "cross-site"
                or (
                    public_origin
                    and request.method not in ("GET", "HEAD", "OPTIONS")
                    and request.headers.get("origin") != public_origin
                )
            ):
                return JSONResponse(
                    {"error": {"code": "origin_rejected", "message": "来源不匹配。"}},
                    status_code=403,
                )
            voice_upload = (
                request.method == "POST"
                and bool(
                    re.fullmatch(
                        r"/api/entertainment/accounts/[^/]+/prelive-ops/[^/]+/voice",
                        request.url.path,
                    )
                )
                and request.headers.get("content-type", "").startswith("audio/")
            )
            if (
                request.method in ("POST", "PUT", "PATCH")
                and not voice_upload
                and not request.headers.get("content-type", "").startswith("application/json")
            ):
                return JSONResponse(
                    {"error": {"code": "json_required", "message": "请求格式不正确。"}},
                    status_code=415,
                )
            path = request.url.path
            request.state.owner = None
            request.state.user_id = None
            if path.startswith("/api/admin/"):
                # Admin routes authenticate their own cookie.
                return None
            auth = identity_service.authenticate(
                request.cookies.get(SESSION_COOKIE), identity(request.cookies.get(cookie))
            )
            request.state.auth = auth
            request.state.owner = auth.owner
            request.state.user_id = auth.user_id
            if not path.startswith("/api/auth/") and path not in AUTH_EXEMPT and auth.owner is None:
                code = auth.error or "login_required"
                return JSONResponse(
                    {
                        "error": {
                            "code": code,
                            "message": brand("请重新打开播伴AI。")
                            if code == "session_required"
                            else IDENTITY_MESSAGES[code],
                        }
                    },
                    status_code={
                        "session_required": 401,
                        "login_required": 401,
                        "account_disabled": 403,
                        "workspace_unavailable": 403,
                        "workspace_required": 409,
                    }[code],
                )
        return None

    class IsolationMiddleware:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http" or scope["path"].startswith("/internal/"):
                # Internal paths were verified (or refused) by InternalGateMiddleware.
                return await self.app(scope, receive, send)
            request = Request(scope)
            rejected = await validate_request(request)
            if rejected is not None:
                return await rejected(scope, receive, send)
            path = request.url.path
            owned = (
                path.startswith("/api/entertainment/")
                and path not in AUTH_EXEMPT
                and not path.startswith("/api/entertainment/workspace/reset")
            )
            lease = None
            started = False

            async def guarded_send(message):
                nonlocal started
                if message["type"] == "http.response.start":
                    started = True
                    headers = list(message.get("headers", []))
                    # Static files set their own policy (hashed assets are immutable).
                    if path.startswith("/api/") or not any(
                        name.lower() == b"cache-control" for name, _ in headers
                    ):
                        headers = [
                            (name, value)
                            for name, value in headers
                            if name.lower() != b"cache-control"
                        ]
                        headers.append(
                            (
                                b"cache-control",
                                b"no-store" if path.startswith("/api/") else b"no-cache",
                            )
                        )
                    headers.extend(
                        [
                            (b"x-content-type-options", b"nosniff"),
                            (b"x-frame-options", b"DENY"),
                            (b"referrer-policy", b"no-referrer"),
                        ]
                    )
                    if lease is not None:
                        headers.append((b"x-workspace-epoch", str(lease.epoch).encode()))
                    message = {**message, "headers": headers}
                await send(message)

            try:
                if owned:
                    lease = capture_lease(store, request.state.owner)
                    expected = request.headers.get("x-workspace-epoch")
                    media_request = request.method in {"GET", "HEAD"} and bool(
                        re.fullmatch(
                            r"/api/entertainment/(?:accounts/[^/]+/evidence/[^/]+/"
                            r"(?:media|frames/[0-9]+)|live/[^/]+/media/[^/]+)",
                            path,
                        )
                    )
                    if expected is None and media_request:
                        expected = request.query_params.get("workspace_epoch")
                    if expected is None:
                        if lease.epoch > 0:
                            raise WorkspaceResetError(
                                "workspace_epoch_required", "这里的资料刚被清空，请刷新页面后继续。"
                            )
                    elif not re.fullmatch(r"0|[1-9][0-9]{0,18}", expected):
                        raise WorkspaceResetError("workspace_epoch_invalid", "请刷新页面后继续。")
                    elif int(expected) != lease.epoch:
                        raise WorkspaceResetError(
                            "workspace_epoch_expired",
                            "这里的资料刚被清空或换过，刚才那一步没有执行。请刷新页面后再来一次。",
                        )
                    with bind_lease(lease):
                        request_finished = asyncio.Event()
                        task = asyncio.current_task()
                        handle = registry.track_resource(
                            lease, kind="request", stop=task.cancel, done=request_finished.is_set
                        )
                        try:
                            # Bound the actual wire body before JSON decoding. A
                            # normalized model omits whitespace/escapes and is
                            # insufficient for this endpoint's 16 KiB contract.
                            app_receive = receive
                            if request.method == "POST" and re.fullmatch(
                                r"/api/entertainment/accounts/[^/]+/live/diagnostics/[^/]+",
                                path,
                            ):
                                length = request.headers.get("content-length", "")
                                digits = length.lstrip("0") or "0"
                                too_large = bool(re.fullmatch(r"[0-9]+", length)) and (
                                    len(digits) > 5 or int(digits) > 16 * 1024
                                )
                                chunks, size = [], 0
                                while not too_large:
                                    message = await receive()
                                    if message["type"] == "http.disconnect":
                                        return
                                    body = message.get("body", b"")
                                    size += len(body)
                                    if size > 16 * 1024:
                                        too_large = True
                                        break
                                    if body:
                                        chunks.append(body)
                                    if not message.get("more_body", False):
                                        break
                                if too_large:
                                    response = JSONResponse(
                                        {
                                            "error": {
                                                "code": "live_diagnostic_batch_limit",
                                                "message": "连接记录过长。",
                                            }
                                        },
                                        status_code=413,
                                    )
                                    await response(scope, receive, guarded_send)
                                    return
                                wire_body = b"".join(chunks)
                                replayed = False

                                async def replay_receive():
                                    nonlocal replayed
                                    if not replayed:
                                        replayed = True
                                        return {
                                            "type": "http.request",
                                            "body": wire_body,
                                            "more_body": False,
                                        }
                                    return await receive()

                                app_receive = replay_receive
                            # Complete ASGI call, including the final streamed body.
                            await self.app(scope, app_receive, guarded_send)
                        finally:
                            request_finished.set()
                            handle.release()
                else:
                    await self.app(scope, receive, guarded_send)
            except WorkspaceResetError as error:
                if started:
                    raise
                note_cause(scope, error)
                response = workspace_error(error, getattr(request.state, "owner", None))
                await response(scope, receive, guarded_send)

    class WorkerForwardMiddleware:
        """Controller (P2 step 1): session runtime requests go to the worker that runs the
        session. Inside IsolationMiddleware, so owner and workspace lease are already checked.
        A finished session, or one no worker holds, is answered here as before."""

        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http" or live.workers is None:
                return await self.app(scope, receive, send)
            path, method = scope["path"], scope["method"]
            sid = None
            match = FORWARD_SESSION_PATH.fullmatch(path)
            if match and (match[2] is not None or method == "GET"):
                sid = match[1]
            elif method == "GET" and (current := FORWARD_CURRENT_PATH.fullmatch(path)):
                owner = scope.get("state", {}).get("owner")
                try:
                    value = live.store.latest(owner, current[1]) if owner else None
                except Exception:
                    value = None
                if value and value.get("status") in {"connecting", "running", "reconnecting"}:
                    sid = value["id"]
            if sid is None:
                return await self.app(scope, receive, send)
            request = Request(scope, receive)
            try:
                worker, assignment = live.workers.route(sid)
            except Exception:
                worker, assignment = None, None
            if worker is None or assignment is None or assignment["owner"] != request.state.owner:
                return await self.app(scope, receive, send)
            body = await request.body()
            try:
                response = await live.workers.forward(request, worker, body=body)
            except Exception:
                if method != "GET":
                    response = JSONResponse(
                        {
                            "error": {
                                "code": "live_worker_unavailable",
                                "message": "正在重新连接，请稍后再试。",
                            }
                        },
                        status_code=503,
                    )
                    return await response(scope, receive, send)
                # A page poll still gets this process's answer from the stored state.
                replayed = False

                async def replay():
                    nonlocal replayed
                    if not replayed:
                        replayed = True
                        return {"type": "http.request", "body": body, "more_body": False}
                    return await receive()

                return await self.app(scope, replay, send)
            await response(scope, receive, send)

    class InternalGateMiddleware:
        """P2: ``/internal/*`` needs the controller/worker HMAC signature (404 otherwise, also
        when live workers are off). A worker answers nothing else but the forwarded session
        routes, signed by the controller with the page's owner."""

        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] != "http":
                return await self.app(scope, receive, send)
            path = scope["path"]
            if path.startswith("/api/entertainment/live/w/"):
                return await self.direct(scope, receive, send)
            internal = path.startswith("/internal/")
            if not internal and not worker_role:
                return await self.app(scope, receive, send)
            auth = live.worker.auth if worker_role else getattr(live.workers, "auth", None)
            allowed = (
                auth is not None
                and (internal or bool(WORKER_PAGE_PATH.fullmatch(path)))
                and auth.plausible(Request(scope).headers)
            )
            body, more = [], True
            while allowed and more:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body.append(message.get("body", b""))
                more = message.get("more_body", False)
                if sum(map(len, body)) > 256 * 1024:
                    allowed = False
            raw = b"".join(body)
            owner = None
            if allowed:
                headers = Request(scope).headers
                target = live_workers.target_of(path, scope.get("query_string", b""))
                valid, owner = auth.verify(headers, scope["method"], target, raw)
                allowed = valid and (internal or bool(owner))
            if not allowed:
                response = JSONResponse({"error": {"code": "not_found"}}, status_code=404)
                return await response(scope, receive, send)
            scope.setdefault("state", {})["internal_owner"] = owner
            replayed = False

            async def replay():
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": raw, "more_body": False}
                return await receive()

            # A page request the controller forwarded (login checked there): views may sign.
            mode = live_workers.ROUTE_MODE.set(("mint",) if owner and not internal else None)
            try:
                await self.app(scope, replay, send)
            finally:
                live_workers.ROUTE_MODE.reset(mode)

        async def direct(self, scope, receive, send):
            """Step 3: ``/api/entertainment/live/w/<worker>/<sid>/…`` from the page.

            A worker answers it with the session's view token (no identity database); the
            controller (Caddy not switched yet, or the worker gone) strips the prefix and
            answers it like the plain path, with the page's own login.
            """
            match = live_workers.DIRECT_PREFIX.fullmatch(scope["path"])
            rest = (match[3] or "") if match else None
            if match is None or not live_workers.DIRECT_REST.fullmatch(rest):
                response = JSONResponse({"error": {"code": "not_found"}}, status_code=404)
                return await response(scope, receive, send)
            worker_id, sid = match[1], match[2]
            plain = f"/api/entertainment/live/{sid}{rest}"
            # In place: the outer error exit reads this same scope and state.
            state = scope.setdefault("state", {})
            mode = None
            if worker_role:
                request = Request(scope)
                # Bodies only with a declared length within the limit: a
                # chunked request (no length) would otherwise skip the limit.  Refused like every
                # other direct refusal (404 not_found, nothing about the worker revealed); the
                # page then asks the controller.  GET/HEAD/OPTIONS may omit the length.
                lengths = request.headers.getlist("content-length")
                if not lengths and scope["method"] in {"GET", "HEAD", "OPTIONS"}:
                    lengths = ["0"]
                if (
                    "transfer-encoding" in request.headers
                    or len(lengths) != 1
                    or not (lengths[0].isascii() and lengths[0].isdigit())  # not 「²」
                    or int(lengths[0]) > live_workers.DIRECT_BODY_LIMIT
                ):
                    response = JSONResponse({"error": {"code": "not_found"}}, status_code=404)
                    return await response(scope, receive, send)
                declared = int(lengths[0])
                # A picture address carries its token (players cannot add headers): only GET
                # /media/* reads it from the URL; every other request sends it as a header.
                picture = rest.startswith("/media/") and scope["method"] in {"GET", "HEAD"}
                token = request.headers.get(live_workers.TOKEN_HEADER) or (
                    request.query_params.get("vt") if picture else None
                )
                claims = live.worker.tokens.verify(token, sid) if token else None
                # The picture's own token also covers its playback queries (the player only
                # knows its address); everything else needs the view token.
                media = rest.startswith(("/media/", "/playback"))
                if (
                    not live_workers.direct_enabled(settings)
                    or worker_id != live.worker.worker_id
                    or claims is None
                    or claims["scope"] not in ({"view", "media"} if media else {"view"})
                ):
                    response = JSONResponse({"error": {"code": "not_found"}}, status_code=404)
                    return await response(scope, receive, send)
                if live.worker_terms.get((claims["owner"], sid)) != claims["term"]:
                    # Not (or no longer) this worker's: the page asks the controller again.
                    response = JSONResponse(
                        {
                            "error": {
                                "code": "live_worker_not_holder",
                                "message": "本场已转到别处运行，请刷新。",
                            }
                        },
                        status_code=409,
                    )
                    return await response(scope, receive, send)
                state["internal_owner"] = claims["owner"]
                if claims["scope"] == "view":
                    mode = ("echo", token)
                # Defence in depth: the bytes actually received may not pass the declared length.
                body, size, more = [], 0, True
                while more:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        return
                    chunk = message.get("body", b"")
                    size += len(chunk)
                    if size > declared:
                        response = JSONResponse({"error": {"code": "not_found"}}, status_code=404)
                        return await response(scope, receive, send)
                    body.append(chunk)
                    more = message.get("more_body", False)
                raw, upstream, replayed = b"".join(body), receive, False

                async def receive():
                    nonlocal replayed
                    if not replayed:
                        replayed = True
                        return {"type": "http.request", "body": raw, "more_body": False}
                    return await upstream()
            elif live.workers is None:
                response = JSONResponse({"error": {"code": "not_found"}}, status_code=404)
                return await response(scope, receive, send)
            state["live_direct"] = True
            scope["path"], scope["raw_path"] = plain, plain.encode()
            token_mode = live_workers.ROUTE_MODE.set(mode)
            try:
                await self.app(scope, receive, send)
            finally:
                live_workers.ROUTE_MODE.reset(token_mode)

    app.add_middleware(WorkerForwardMiddleware)
    app.add_middleware(IsolationMiddleware)
    app.add_middleware(InternalGateMiddleware)
    install_connection_routes(app, service.connections)
    install_identity_routes(app, identity_service, secure=bool(public_origin), device_cookie=cookie)
    if identity_service.identity_ready and not worker_role:
        install_admin_routes(app, identity_service, secure=bool(public_origin))
    # Inside the error exit: compresses successful JSON answers, including isolation and
    # connection responses; error bodies (>= 400) are left for ErrorExitMiddleware to rewrite.
    app.add_middleware(JsonCompressionMiddleware)
    # Added last = outermost: trace id, unified error body/log, uncaught 500 (errors/render.py).
    app.add_middleware(
        ErrorExitMiddleware, access_log=bool(settings.get("boban_request_log", True))
    )

    @app.exception_handler(ServiceError)
    async def service_error(request, error):
        note_cause(request, error)
        body = {"code": error.code, "message": error.message}
        if getattr(error, "details", None) is not None:
            body["details"] = error.details
        return JSONResponse(
            {"error": body},
            status_code=error.status,
            headers={"X-Live-Start-Attempt": request.state.live_start_attempt_id}
            if getattr(request.state, "live_start_attempt_id", None)
            else None,
        )

    @app.exception_handler(IdentityError)
    async def identity_error(request, error):
        note_cause(request, error)
        return identity_error_response(error)

    @app.exception_handler(WorkspaceResetError)
    async def reset_error(request, error):
        note_cause(request, error)
        return workspace_error(error, getattr(request.state, "owner", None))

    @app.exception_handler(DialogueError)
    async def prelive_error(request, error):
        note_cause(request, error)
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}}, status_code=error.status
        )

    @app.exception_handler(AssistantError)
    async def assistant_error(request, error):
        note_cause(request, error)
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}}, status_code=error.status
        )

    @app.exception_handler(OpsError)
    async def ops_error(request, error):
        note_cause(request, error)
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}}, status_code=error.status
        )

    @app.exception_handler(AgentError)
    async def agent_error(request, error):
        note_cause(request, error)
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}}, status_code=error.status
        )

    @app.exception_handler(SuggestionError)
    async def suggestion_error(request, error):
        note_cause(request, error)
        return JSONResponse(
            {"error": {"code": error.code, "message": error.message}}, status_code=error.status
        )

    @app.exception_handler(sqlite3.IntegrityError)
    async def storage_conflict(request, error):
        note_cause(request, error)
        return workspace_error(
            WorkspaceResetError("workspace_changed", "资料刚变过，请刷新后继续。"),
            getattr(request.state, "owner", None),
        )

    @app.exception_handler(ProviderError)
    async def provider_error(request, error):
        note_cause(request, error)
        return JSONResponse(
            {
                "error": {
                    "code": str(error),
                    "message": (
                        "没能从这次输入核对到账号。请在抖音App重新复制主页分享链接，"
                        "把整段分享文字粘贴进来再查一次。"
                        if str(error) == "profile_identity_unverified"
                        else "这是作品或直播间的分享链接，不是主页链接。请在抖音App点「我」"
                        "→右上角「…」→分享主页→复制链接，再把整段分享文字粘贴进来。"
                        if str(error) == "account_share_not_profile"
                        else "本次未完整核对账号。请重试或使用主页链接，不代表账号不存在。"
                        if str(error) == "account_lookup_incomplete"
                        else "账号信息未能匹配，未接入该结果。请核对抖音号或完整主页链接。"
                        if str(error) == "profile_identity_mismatch"
                        else "请只提供一个目标账号的有效抖音主页链接或抖音号。"
                        if str(error)
                        in {
                            "account_url_invalid",
                            "account_query_invalid",
                            "account_query_ambiguous",
                        }
                        else provider_fallback_message(str(error), request.url.path)
                    ),
                }
            },
            status_code=409,
            headers={"X-Live-Start-Attempt": request.state.live_start_attempt_id}
            if getattr(request.state, "live_start_attempt_id", None)
            else None,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        # Field paths and error types only: the rejected input may be user text.
        request.scope.setdefault("state", {})["boban_error_cause"] = validation_fields(error)
        # Auth/owner/epoch checks already ran. Invalid starts still have a safe
        # server receipt, without recording the rejected request body.
        match = re.fullmatch(r"/api/entertainment/accounts/([^/]+)/live/start", request.url.path)
        if request.method == "POST" and match:
            try:
                owner, key = request.state.owner, match[1]
                service.account(owner, key)
                data = error.body if isinstance(error.body, dict) else {}
                client_id = data.get("client_start_attempt_id")
                if not isinstance(client_id, str) or not re.fullmatch(
                    r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", client_id
                ):
                    client_id = None
                attempt = live.store.start_attempt(owner, key, client_id=client_id)
                request.state.live_start_attempt_id = attempt
                failure = ServiceError("invalid_request", "请检查填写的内容及确认选项。", 422)
                live.diagnostic(
                    owner, attempt, stage="start", event="failed", status="failed", error=failure
                )
                live.diagnostic(
                    owner,
                    attempt,
                    stage="start",
                    event="stopped",
                    status="failed",
                    reason_code="invalid_request",
                    stop_initiator="system",
                )
            except (ServiceError, ValueError):
                pass
        old_confirmation = request.url.path == "/api/entertainment/confirm" and any(
            issue.get("type") == "extra_forbidden"
            and issue.get("loc", ())[-1:] in [("mode",), ("declared_self",)]
            for issue in error.errors()
        )
        return JSONResponse(
            {
                "error": {
                    "code": "invalid_request",
                    "message": (
                        brand("播伴AI账号接入已更新，请刷新页面后重新确认。")
                        if old_confirmation
                        else "请检查填写的内容。"
                        if request.url.path.startswith("/api/auth/")
                        or request.url.path in AUTH_EXEMPT
                        else "请检查填写的内容及确认选项。"
                    ),
                }
            },
            status_code=422,
            headers={"X-Live-Start-Attempt": request.state.live_start_attempt_id}
            if getattr(request.state, "live_start_attempt_id", None)
            else None,
        )

    @app.exception_handler(ValueError)
    async def value_error(request, error):
        note_cause(request, error)
        conflict = str(error) == "revision_conflict"
        return JSONResponse(
            {
                "error": {
                    "code": "revision_conflict" if conflict else "invalid_operation",
                    "message": "资料已更新，请刷新后重试。" if conflict else "无法完成这次操作。",
                }
            },
            status_code=409 if conflict else 400,
        )

    @app.get("/api/entertainment/health")
    async def health():
        return {
            "status": "ok",
            "product": "entertainment-v1",
            "stage": 4,
            "local_only": not bool(public_origin),
        }

    @app.get("/api/entertainment/session")
    async def session(request: Request):
        auth = request.state.auth
        # A new anonymous device workspace only where the old behaviour still applies:
        # auth_mode=off and no credential at all (P5-B: never in optional/required).
        minted = (
            auth.state == "anonymous"
            and identity_service.mode == "off"
            and auth.device_owner is None
        )
        subject = secrets.token_hex(24) if minted else auth.owner
        epoch, phase = 0, "ready"
        if subject:
            with store.connection() as db:
                row = db.execute(
                    "SELECT epoch,phase FROM workspace_control WHERE owner=?", (subject,)
                ).fetchone()
            epoch, phase = (row[0], row[1]) if row else (0, "ready")
        state = "device" if minted else auth.state
        claim_hint = (
            state != "device"
            and auth.device_owner is not None
            and (state == "user" or identity_service.login_available)
            and identity_service.device_claim_hint(auth)
        )
        response = JSONResponse(
            {
                "local_only": not bool(public_origin),
                "subject": "private-device",
                "workspace_epoch": epoch,
                "workspace_id": hashlib.sha256(subject.encode()).hexdigest() if subject else None,
                "workspace_status": phase if subject else None,
                "auth": {
                    "mode": identity_service.mode,
                    "state": state,
                    "login_available": identity_service.login_available,
                    "user": auth.user if state == "user" else None,
                    "workspace": (auth.workspace if state == "user" else "ready")
                    if state != "anonymous"
                    else None,
                    "claim_hint": bool(claim_hint),
                    "banner": "save_workspace"
                    if state == "device"
                    and identity_service.mode == "optional"
                    and identity_service.login_available
                    else None,
                    "consent": identity_service.consent_versions(),
                    # 登录前几页「请联系我们」后面显示的站外联系方式
                    # （只在打开登录且配置了时出现，auth_mode=off 的回答和以前一样）。
                    **(
                        {"support": identity_service.support_contact()}
                        if identity_service.mode != "off" and identity_service.support_contact()
                        else {}
                    ),
                    # the key exists only while this account is being deleted, so every
                    # other answer (auth_mode=off above all) stays exactly as before.
                    **(
                        {"deletion": auth.extra["deletion"]}
                        if state == "user" and auth.extra.get("deletion") is not None
                        else {}
                    ),
                },
                "features": {
                    "workspace_reset_enabled": settings.get("workspace_reset_enabled", True),
                    "douyin_connection_verify_enabled": service.connections.enabled,
                    # With prelive ops on, the older Agent V2 / R6 entries are hidden.
                    "prelive_agent_enabled": bool(
                        settings.get("external_ai_enabled", False)
                        and settings.get("prelive_agent_enabled", False)
                        and not ops_enabled(settings)
                    ),
                    "prelive_ops_enabled": ops_enabled(settings),
                    "ai_assistant_enabled": assistant_enabled(settings),
                    # Live may start on the AI draft persona before confirmation (default off).
                    "live_draft_profile_enabled": bool(
                        settings.get("live_draft_profile_enabled", False)
                    ),
                    # 新用户引导：试看别人正在直播的主播。
                    "onboarding_trial_enabled": trial.enabled(),
                    # D8: on air before the first portrait — start now, switch when ready.
                    "live_pending_profile_enabled": bool(
                        settings.get("live_pending_profile_enabled", True)
                    ),
                    # 帮助菜单和「我的」里的「问题反馈」。
                    "feedback_enabled": feedback.enabled(settings),
                },
            }
        )
        response.headers["X-Workspace-Epoch"] = str(epoch)
        if state == "device":
            response.set_cookie(
                cookie,
                subject + "." + signature(subject),
                httponly=True,
                secure=bool(public_origin),
                samesite="strict",
                path="/api/entertainment",
                max_age=31536000,
            )
        return response

    @app.get("/api/entertainment/workspace")
    async def workspace(request: Request):
        return service.workspace(request.state.owner)

    @app.post("/api/entertainment/workspace/reset/preview")
    async def reset_preview(request: Request, body: WorkspaceEmpty):
        if not settings.get("workspace_reset_enabled", True):
            raise WorkspaceResetError(
                "workspace_reset_disabled", "现在暂时不能清空资料，已有资料可以继续用。"
            )
        return resets.preview(request.state.owner)

    @app.post("/api/entertainment/workspace/reset")
    async def reset_confirm(request: Request, body: WorkspaceResetConfirm):
        if not settings.get("workspace_reset_enabled", True):
            with store.connection() as db:
                accepted = db.execute(
                    "SELECT 1 FROM workspace_resets WHERE owner=? AND request_id=? "
                    "AND accepted_at IS NOT NULL",
                    (request.state.owner, body.request_id),
                ).fetchone()
            if not accepted:
                raise WorkspaceResetError(
                    "workspace_reset_disabled", "现在暂时不能清空资料，已有资料可以继续用。"
                )
        result = await resets.confirm(
            request.state.owner, body.token, body.request_id, body.confirmed
        )
        return JSONResponse(result, status_code=200 if result["status"] == "complete" else 202)

    @app.get("/api/entertainment/workspace/reset")
    async def current_reset(request: Request):
        return {"reset": resets.current(request.state.owner)}

    @app.get("/api/entertainment/workspace/reset/{reset_id}")
    async def reset_status(request: Request, reset_id: str):
        return resets.status(request.state.owner, reset_id)

    @app.post("/api/entertainment/workspace/reset/{reset_id}/retry")
    async def reset_retry(request: Request, reset_id: str, body: WorkspaceEmpty):
        return await resets.retry(request.state.owner, reset_id)

    @app.post("/api/entertainment/workspace/reset/{reset_id}/cancel")
    async def reset_cancel(request: Request, reset_id: str, body: WorkspaceEmpty):
        return await resets.cancel(request.state.owner, reset_id)

    def track_lookup(owner, body, result, found=None):
        """Hook for your own metrics; does nothing by default."""

    @app.post("/api/entertainment/resolve")
    async def resolve(request: Request, body: ResolveRequest):
        owner = request.state.owner
        try:
            result = await service.resolve(owner, body)
        except Exception as error:
            # 输入不像账号这类 4xx 记 invalid，外部接口或程序出错记 failed。
            status = getattr(error, "status", 500)
            # 快手短链接暂时打不开、ID 暂时读不到：外部临时读不到，算出错，不算输入不合格。
            transient = {getattr(error, "code", None), str(error)} & {
                "account_share_unexpanded",
                "account_id_unread",
            }
            invalid = isinstance(status, int) and 400 <= status < 500 and not transient
            track_lookup(owner, body, "invalid" if invalid else "failed")
            raise
        found = len((result or {}).get("candidates") or []) if isinstance(result, dict) else 0
        track_lookup(owner, body, "hit" if found else "none", found)
        return result

    @app.post("/api/entertainment/confirm")
    async def confirm(request: Request, body: ConfirmRequest):
        result = await service.confirm(request.state.owner, body)
        if body.confirmed:
            platform = body.platform
            if not platform and isinstance(result, dict):
                platform = result.get("platform")
        return result

    # 新用户引导：试看别人正在直播的主播、引导进度。
    @app.get("/api/entertainment/trial/rooms")
    async def trial_rooms(request: Request):
        return await trial.rooms(request.state.owner)

    @app.post("/api/entertainment/trial/start")
    async def trial_start(request: Request, body: TrialStart):
        return await trial.start(request.state.owner, body.room_id)

    @app.post("/api/entertainment/trial/lookup")
    async def trial_lookup(request: Request, body: TrialLookup):
        return await trial.lookup(request.state.owner, body.query)

    @app.delete("/api/entertainment/accounts/{key}")
    async def account_delete(request: Request, key: str):
        # 系统帮找的账号也走正常移除（归档，不硬删）；旧页面的 DELETE 同样归档。
        return await removal.remove(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/remove")
    async def account_remove(request: Request, key: str):
        # 只归档这一个账号（自己的账号和系统帮找的账号一样）。
        return await removal.remove(request.state.owner, key)

    @app.get("/api/entertainment/onboarding")
    async def onboarding_read(request: Request):
        return trial.progress(request.state.owner)

    @app.put("/api/entertainment/onboarding")
    async def onboarding_save(request: Request, body: OnboardingProgress):
        return trial.save_progress(request.state.owner, body)

    @app.post("/api/entertainment/accounts/{key}/select")
    async def select(request: Request, key: str):
        return await live.select(request.state.owner, key)

    @app.get("/api/entertainment/accounts/{key}/profile-calibration")
    async def calibration_read(request: Request, key: str):
        return service.calibration.read(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/profile-calibration")
    async def calibration_begin(request: Request, key: str, body: CalibrationBegin):
        return service.calibration.begin(request.state.owner, key, body)

    @app.post("/api/entertainment/accounts/{key}/profile-calibration/messages", status_code=202)
    async def calibration_message(request: Request, key: str, body: CalibrationMessage):
        return service.calibration.message(request.state.owner, key, body)

    @app.post("/api/entertainment/accounts/{key}/profile-calibration/confirm")
    async def calibration_confirm(request: Request, key: str, body: CalibrationVersion):
        before = live.persona_marker(request.state.owner, key)
        result = service.calibration.confirm(request.state.owner, key, body)
        # A replayed request returns the old receipt: only a new confirmation resets.
        if live.persona_marker(request.state.owner, key) != before:
            await forget_voiceprint_after_confirm(request.state.owner, key)
        return result

    # H-6：每份画像都一样的部分（标签库、栏目名）单独给一次，画像接口不再每次带。
    @app.get("/api/entertainment/profile-static")
    async def profile_static_view():
        return profile_static()

    @app.get("/api/entertainment/accounts/{key}/persona")
    @app.get("/api/entertainment/accounts/{key}/profile")
    async def profile(request: Request, key: str):
        return compact_profile(
            service.profile(request.state.owner, key),
            request.headers.get(PROFILE_PAYLOAD_HEADER, ""),
        )

    @app.post("/api/entertainment/accounts/{key}/analyze")
    async def analyze(request: Request, key: str):
        return service.start_analysis(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/refresh")
    async def refresh_account(request: Request, key: str):
        return service.start_analysis(request.state.owner, key, refresh=True)

    @app.put("/api/entertainment/accounts/{key}/persona")
    @app.put("/api/entertainment/accounts/{key}/profile")
    async def save_profile(request: Request, key: str, body: PersonaPatch):
        result = service.save_profile(request.state.owner, key, body)
        if body.confirm:
            await forget_voiceprint_after_confirm(request.state.owner, key)
        return result

    @app.post("/api/entertainment/accounts/{key}/persona/undo")
    async def undo_profile(request: Request, key: str, body: PersonaUndo):
        return service.undo_profile(request.state.owner, key, body.revision)

    @app.post("/api/entertainment/accounts/{key}/persona/restore")
    async def restore_profile(request: Request, key: str, body: PersonaRestore):
        return service.restore_profile(
            request.state.owner, key, body.revision, body.expected_revision
        )

    @app.get("/api/entertainment/accounts/{key}/profile/history")
    async def profile_history(request: Request, key: str):
        account = service.account(request.state.owner, key)
        # D13: each version says what it changed (``changes``); see persona.store.history_changes.
        return {
            "items": [
                {**item, "input_provenance": input_provenance(item, account)}
                for item in persona_history_changes(
                    store.history(request.state.owner, "persona", key), account
                )
            ]
        }

    @app.get("/api/entertainment/accounts/{key}/evidence")
    async def evidence(
        request: Request,
        key: str,
        page: int = Query(1, ge=1),
        kind: str | None = None,
        ids: str | None = None,
        snapshot_id: str | None = None,
        kinds: str | None = Query(None, max_length=100),
        sort: str | None = Query(None, pattern="^(likes_desc|recent_desc|source_order)$"),
        cursor: str | None = Query(None, max_length=2048),
    ):
        if snapshot_id:
            items = service.evidence_snapshot(request.state.owner, key, snapshot_id)
            if ids:
                requested = set(ids.split(","))
                items = [item for item in items if item["id"] in requested]
        else:
            items = service.evidence(request.state.owner, key)
        if ids and not snapshot_id:
            # Explicit references may belong to the retained prior profile version.
            # Account authorization above still applies; never search another owner.
            current_ids = {x["id"] for x in items}
            requested = set(ids.split(","))
            items = [
                {**x, "historical": x["id"] not in current_ids}
                for x in store.list(request.state.owner, "evidence:" + key)
                if x["id"] in requested
            ]
        selected_kinds = (
            sorted(set(kinds.split(","))) if kinds is not None else ([kind] if kind else [])
        )
        if kinds is not None and (
            kind is not None
            or not selected_kinds
            or any(value not in {"work", "comment", "reply"} for value in selected_kinds)
        ):
            raise ServiceError("evidence_filter_invalid", "资料筛选条件无效。", 422)
        platform = service.account(request.state.owner, key)["platform"]
        public_items = [service.public_evidence(item, platform) for item in items]
        totals = {
            value: sum(item["kind"] == value for item in public_items)
            for value in ("work", "comment", "reply")
        }
        if selected_kinds:
            public_items = [item for item in public_items if item["kind"] in selected_kinds]
        order = sort or "source_order"
        if snapshot_id and order != "source_order":
            raise ServiceError("evidence_snapshot_order_fixed", "历史依据保留生成时顺序。", 422)
        if order != "source_order":
            public_items = sorted(public_items, key=lambda item: sort_key(item, order))
        try:
            result = paginate_evidence(
                public_items,
                scope={
                    "owner": request.state.owner,
                    "account": key,
                    "epoch": current_lease().epoch,
                    "kinds": selected_kinds,
                    "sort": order,
                    "snapshot": snapshot_id,
                    "ids": sorted(set(ids.split(","))) if ids else None,
                },
                secret=store.secret(),
                cursor=cursor,
                page=page,
            )
        except EvidenceCursorError as error:
            changed = str(error) == "evidence_dataset_changed"
            raise ServiceError(
                str(error),
                "资料已更新，请刷新列表后继续。" if changed else "分页已失效，请重新打开列表。",
                409 if changed else 422,
            ) from None
        collection = store.get(request.state.owner, "collection", key) or {}
        return {
            **result,
            "total_saved_by_kind": totals,
            "source_collection_complete": bool(collection.get("index_complete"))
            if collection and not snapshot_id
            else None,
        }

    @app.get("/api/entertainment/accounts/{key}/plan")
    async def plan(request: Request, key: str):
        return service.plan(request.state.owner, key)

    @app.put("/api/entertainment/accounts/{key}/plan")
    async def save_plan(request: Request, key: str, body: PlanPatch):
        return service.save_plan(request.state.owner, key, body)

    @app.post("/api/entertainment/accounts/{key}/opening")
    async def opening(request: Request, key: str):
        return await service.opening(request.state.owner, key)

    @app.get("/api/entertainment/accounts/{key}/evidence/{evidence_id}/media")
    async def media(request: Request, key: str, evidence_id: str):
        service.account(request.state.owner, key)
        item = store.get(request.state.owner, "evidence:" + key, evidence_id)
        if not item:
            raise ServiceError("evidence_not_found", "找不到这个作品。", 404)
        path = service.media.folder(request.state.owner, key, evidence_id) / "source.mp4"
        if not path.is_file():
            raise ServiceError("media_not_available", "该作品媒体尚未取得，请使用原作品入口。", 404)
        return FileResponse(path, media_type="video/mp4")

    @app.get("/api/entertainment/accounts/{key}/evidence/{evidence_id}/frames/{index}")
    async def frame(request: Request, key: str, evidence_id: str, index: int):
        service.account(request.state.owner, key)
        item = store.get(request.state.owner, "evidence:" + key, evidence_id)
        if not item or not 0 <= index < 8:
            raise ServiceError("frame_not_found", "这张作品画面已经找不到了。", 404)
        path = service.media.folder(request.state.owner, key, evidence_id) / f"frame-{index}.jpg"
        if not path.is_file():
            raise ServiceError("frame_not_found", "这张作品画面还没拿到，请稍后再看。", 404)
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/entertainment/accounts/{key}/preparation")
    async def preparation(request: Request, key: str):
        return service.preparation(request.state.owner, key)

    @app.get("/api/entertainment/accounts/{key}/preparation-suggestion")
    async def preparation_suggestion(request: Request, key: str):
        return service.suggestions.view(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/preparation-suggestion")
    async def ensure_preparation_suggestion(request: Request, key: str, body: SuggestionRequest):
        return await service.suggestions.ensure(request.state.owner, key, body)

    @app.post("/api/entertainment/accounts/{key}/preparation-suggestion/{job_id}/cancel")
    async def cancel_preparation_suggestion(
        request: Request, key: str, job_id: str, body: WorkspaceEmpty
    ):
        return await service.suggestions.cancel(request.state.owner, key, job_id)

    @app.get("/api/entertainment/accounts/{key}/prelive-ops")
    async def ops_view(request: Request, key: str):
        return service.ops.view(request.state.owner, key)

    @app.get("/api/entertainment/accounts/{key}/prelive-ops/{sid}")
    async def ops_session(request: Request, key: str, sid: str):
        return service.ops.get(request.state.owner, key, sid)

    @app.post("/api/entertainment/accounts/{key}/prelive-ops")
    async def ops_create(request: Request, key: str, body: WorkspaceEmpty):
        return await service.ops.create(request.state.owner, key)

    # 今晚卡: prefilled card, taps saved in one go, "说一句" split by the AI.
    @app.post("/api/entertainment/accounts/{key}/prelive-ops/card")
    async def ops_card_create(request: Request, key: str, body: WorkspaceEmpty):
        return service.ops.create_card(request.state.owner, key)

    @app.put("/api/entertainment/accounts/{key}/prelive-ops/{sid}/card")
    async def ops_card_save(request: Request, key: str, sid: str, body: OpsCardSlots):
        return service.ops.save_card(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-ops/{sid}/hear")
    async def ops_card_hear(request: Request, key: str, sid: str, body: OpsHear):
        return await service.ops.hear(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-ops/{sid}/messages")
    async def ops_message(request: Request, key: str, sid: str, body: OpsMessage):
        return await service.ops.message(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-ops/{sid}/generate")
    async def ops_generate(request: Request, key: str, sid: str, body: OpsVersion):
        return await service.ops.generate(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-ops/{sid}/ask")
    async def ops_ask(request: Request, key: str, sid: str, body: OpsAsk):
        return service.ops.ask(request.state.owner, key, sid, body)

    @app.put("/api/entertainment/accounts/{key}/prelive-ops/{sid}/plan")
    async def ops_edit(request: Request, key: str, sid: str, body: OpsPlanEdit):
        return service.ops.edit_plan(request.state.owner, key, sid, body)

    @app.put("/api/entertainment/accounts/{key}/prelive-ops/{sid}/slots")
    async def ops_slot(request: Request, key: str, sid: str, body: OpsSlotEdit):
        return service.ops.edit_slot(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-ops/{sid}/confirm")
    async def ops_confirm(request: Request, key: str, sid: str, body: OpsVersion):
        return service.ops.confirm(request.state.owner, key, sid, body)

    # 方案出完自动同步；「不用这份」撤回同步，今晚回到没有方案。
    @app.post("/api/entertainment/accounts/{key}/prelive-ops/{sid}/withdraw")
    async def ops_withdraw(request: Request, key: str, sid: str, body: OpsVersion):
        return service.ops.withdraw(request.state.owner, key, sid, body)

    # 「不用这份」后的「撤销」：方案没被用过时恢复同步。
    @app.post("/api/entertainment/accounts/{key}/prelive-ops/{sid}/restore")
    async def ops_restore(request: Request, key: str, sid: str, body: OpsVersion):
        return service.ops.restore(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-ops/{sid}/voice")
    async def ops_voice(request: Request, key: str, sid: str):
        limit = service.ops.limits["max_voice_bytes"]
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > limit:
            raise OpsError("ops_voice_too_large", status=413)
        chunks, size = [], 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                raise OpsError("ops_voice_too_large", status=413)
            chunks.append(chunk)
        return await service.ops.voice(
            request.state.owner, key, sid, b"".join(chunks), request.headers.get("content-type")
        )

    @app.get("/api/entertainment/assistant")
    async def assistant_view(request: Request):
        return service.assistant.view(request.state.owner)

    @app.get("/api/entertainment/assistant/next-steps")
    async def assistant_next_steps(
        request: Request, account_id: str | None = None, page: str | None = None
    ):
        from starlette.concurrency import run_in_threadpool

        return await run_in_threadpool(
            service.assistant.next_steps,
            request.state.owner,
            (account_id or "")[:128] or None,
            (page or "")[:24] or None,
        )

    @app.post("/api/entertainment/assistant/conversations")
    async def assistant_create(request: Request, body: AssistantCreate):
        return service.assistant.create(request.state.owner, body.account_id)

    @app.get("/api/entertainment/assistant/conversations/{cid}")
    async def assistant_get(request: Request, cid: str):
        return service.assistant.get(request.state.owner, cid)

    @app.post("/api/entertainment/assistant/conversations/{cid}/messages")
    async def assistant_message(request: Request, cid: str, body: AssistantMessage):
        from starlette.concurrency import run_in_threadpool

        # Context building reads several tables (and may summarise a past live): off the loop.
        turn = await run_in_threadpool(service.assistant.prepare, request.state.owner, cid, body)
        body = service.assistant.stream(turn)
        if request.state.auth.session_hash:
            # Revoking this login closes the stream.
            body = revocable_stream(body, identity_service, request.state.auth.session_hash)
        return AssistantStream(
            body,
            media_type="text/event-stream",
            headers=ASSISTANT_SSE_HEADERS,
        )

    @app.get("/api/entertainment/accounts/{key}/prelive-agent")
    async def agent_view(request: Request, key: str):
        return service.agent.view(request.state.owner, key)

    @app.get("/api/entertainment/accounts/{key}/prelive-agent/{sid}")
    async def agent_session(request: Request, key: str, sid: str):
        return service.agent.view(request.state.owner, key, sid)

    @app.post("/api/entertainment/accounts/{key}/prelive-agent")
    async def agent_create(request: Request, key: str, body: AgentCreate):
        return service.agent.create(request.state.owner, key, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-agent/{sid}/messages", status_code=202)
    async def agent_message(request: Request, key: str, sid: str, body: AgentMessage):
        return await service.agent.submit(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-agent/{sid}/preview")
    async def agent_preview(request: Request, key: str, sid: str, body: AgentPreview):
        return service.agent.preview(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-agent/{sid}/commit")
    async def agent_commit(request: Request, key: str, sid: str, body: AgentCommit):
        return service.agent.commit(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-agent/{sid}/cancel")
    async def agent_cancel(request: Request, key: str, sid: str, body: AgentCancel):
        return await service.agent.cancel(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-agent/{sid}/pause")
    async def agent_pause(request: Request, key: str, sid: str, body: AgentVersion):
        return await service.agent.pause(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-agent/{sid}/abandon")
    async def agent_abandon(request: Request, key: str, sid: str, body: AgentVersion):
        return await service.agent.abandon(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-agent/{sid}/resume")
    async def agent_resume(request: Request, key: str, sid: str, body: AgentResume):
        return service.agent.resume(request.state.owner, key, sid, body)

    @app.get("/api/entertainment/accounts/{key}/prelive-dialogue")
    async def prelive_view(request: Request, key: str):
        return service.prelive.view(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/prelive-dialogue")
    async def prelive_create(request: Request, key: str, body: PreliveCreate):
        return service.prelive.create(request.state.owner, key, body)

    @app.get("/api/entertainment/accounts/{key}/prelive-dialogue/{sid}")
    async def prelive_session(request: Request, key: str, sid: str):
        return service.prelive.view(request.state.owner, key, sid)

    @app.post("/api/entertainment/accounts/{key}/prelive-dialogue/{sid}/messages", status_code=202)
    async def prelive_message(request: Request, key: str, sid: str, body: PreliveMessage):
        return await service.prelive.submit(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-dialogue/{sid}/cancel")
    async def prelive_cancel(request: Request, key: str, sid: str, body: PreliveCancel):
        return await service.prelive.cancel(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-dialogue/{sid}/pause")
    async def prelive_pause(request: Request, key: str, sid: str, body: PreliveVersion):
        return await service.prelive.pause(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-dialogue/{sid}/resume")
    async def prelive_resume(request: Request, key: str, sid: str, body: PreliveResume):
        return service.prelive.resume(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-dialogue/{sid}/abandon")
    async def prelive_abandon(request: Request, key: str, sid: str, body: PreliveVersion):
        return await service.prelive.abandon(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/prelive-dialogue/{sid}/commit")
    async def prelive_commit(request: Request, key: str, sid: str, body: PreliveCommit):
        return service.prelive.commit(request.state.owner, key, sid, body)

    @app.post("/api/entertainment/accounts/{key}/ready")
    async def ready(request: Request, key: str, body: ReadyRequest):
        return service.ready(request.state.owner, key, body)

    @app.get("/api/entertainment/accounts/{key}/sessions")
    async def sessions(request: Request, key: str):
        service.account(request.state.owner, key)
        return {
            "items": [
                x for x in store.list(request.state.owner, "session") if x["account_id"] == key
            ]
        }

    @app.get("/api/entertainment/sessions/{key}")
    async def get_session(request: Request, key: str):
        value = store.get(request.state.owner, "session", key)
        if not value:
            raise ServiceError("session_not_found", "这一场已经找不到了，请刷新页面后再看。", 404)
        return value

    @app.get("/api/entertainment/accounts/{key}/live")
    async def current_live(
        request: Request,
        key: str,
        after: int = Query(0, ge=0),
        lite: bool = False,
        known: str | None = Query(None, max_length=64),
        advice_known: str | None = Query(None, max_length=64),
        transcript_cursor: str | None = Query(None, max_length=18, pattern=r"^\d+$"),
        reply_after: int = Query(0, ge=0),
    ):
        result = live.current(
            request.state.owner,
            key,
            after,
            lite=lite,
            known=known,
            advice_known=advice_known,
            transcript_cursor=transcript_cursor,
            reply_after=reply_after,
        )
        session = result.get("session") if isinstance(result, dict) else None
        if isinstance(session, dict) and session.get("id"):
            live.note_viewed(request.state.owner, session["id"])
        return result

    @app.get("/api/entertainment/live/running")
    async def running_live(request: Request):
        return live.running(request.state.owner)

    @app.get("/api/entertainment/accounts/{key}/tonight")
    async def tonight(request: Request, key: str):
        owner = request.state.owner
        return {
            "account_id": key,
            **live.tonight(owner, key),
            "last": review.last_conclusion(owner, key),
            # 首页「播前准备」入口写今晚方案的状态。
            "prep": service.ops.tonight_status(owner, key),
            # W-5：首页的陪跑时长按服务器时间算，前端用它校正本机时钟。
            "server_now": datetime.now(UTC).isoformat(),
        }

    @app.post("/api/entertainment/accounts/{key}/live/on-air")
    async def live_on_air(request: Request, key: str):
        return await live.on_air(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/live/resolve")
    async def resolve_live(request: Request, key: str):
        return await live.resolve(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/live/start")
    async def start_live(request: Request, key: str, body: LiveStart):
        owner = request.state.owner
        service.account(owner, key)
        attempt = live.store.start_attempt(
            owner,
            key,
            client_id=body.client_start_attempt_id,
            client_at=body.client_click_at.isoformat() if body.client_click_at else None,
        )
        request.state.live_start_attempt_id = attempt
        data = body.model_dump(
            exclude={"client_start_attempt_id", "client_click_at", "viewer_role"}
        )
        try:
            with maintenance.admission():
                result = await live.start(owner, key, start_attempt_id=attempt, **data)
                await release_maintenance.stop_if_gated(store, live, maintenance, owner, result)
            result["start_attempt"] = {
                "server_attempt_id": attempt,
                "client_start_attempt_id": body.client_start_attempt_id,
            }
            return result
        except Exception as error:
            live.diagnostic(
                owner, attempt, stage="start", event="failed", status="failed", error=error
            )
            live.set_attempt_state(owner, attempt, status="failed")
            from .live_diagnostics import error_fields

            live.diagnostic(
                owner,
                attempt,
                stage="start",
                event="stopped",
                status="failed",
                stop_initiator="system",
                **error_fields(error, stage="start"),
            )
            if isinstance(error, (ServiceError, ProviderError, WorkspaceResetError)):
                raise
            raise ServiceError(
                "live_start_failed", "这次没能开始，请稍后再点一次「开始陪跑」。", 502
            ) from None

    async def forget_voiceprint_after_confirm(owner, key):
        """re-confirming the portrait rebuilds the host voiceprint.
        Best effort: the confirmation itself already succeeded (load() also drops a
        print from an older confirmation)."""
        try:
            await forget_voiceprint_on_workers(owner, key)
            await asyncio.to_thread(live.forget_voiceprint, owner, key)
            await forget_voiceprint_on_workers(owner, key)
        except Exception:
            logging.getLogger(__name__).warning("live voiceprint reset after confirm skipped")

    async def forget_voiceprint_on_workers(owner, key):
        """P2: running sessions of this account live in worker processes."""
        if live.workers is not None:
            answers = await live.workers.broadcast(
                "/internal/owners/voiceprint-forget", owner=owner, payload={"account_id": key}
            )
            if any(answer is None for answer in answers.values()):
                logging.getLogger(__name__).warning("live voiceprint forget not confirmed")

    @app.get("/api/entertainment/accounts/{key}/live/voiceprint")
    async def live_voiceprint(request: Request, key: str):
        """Whether a host voiceprint is stored for this account (metadata only)."""
        service.account(request.state.owner, key)
        return await asyncio.to_thread(live.voiceprint_status, request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/live/voiceprint/reset")
    async def live_voiceprint_reset(request: Request, key: str):
        """Delete the stored host voiceprint; it is rebuilt from new solo speech."""
        service.account(request.state.owner, key)
        # Workers drop the print first (no re-save of the old one), then the row goes, then
        # once more for a save that raced the delete (review #8).
        await forget_voiceprint_on_workers(request.state.owner, key)
        result = await asyncio.to_thread(live.forget_voiceprint, request.state.owner, key)
        await forget_voiceprint_on_workers(request.state.owner, key)
        return result

    @app.get("/api/entertainment/accounts/{key}/live/diagnostics")
    async def live_diagnostics(request: Request, key: str):
        service.account(request.state.owner, key)
        return live.store.diagnostics(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/live/diagnostics/{attempt_id}")
    async def live_diagnostic_events(
        request: Request, key: str, attempt_id: str, body: LiveDiagnosticBatch
    ):
        service.account(request.state.owner, key)
        if len(body.model_dump_json().encode()) > 16 * 1024:
            raise ServiceError("live_diagnostic_batch_limit", "诊断记录过长。", 413)
        live.store.diagnostic_append(
            request.state.owner,
            attempt_id,
            body.events,
            origin="client",
            account=key,
            omitted_count=body.omitted_count,
        )
        return {"accepted": True}

    @app.get("/api/entertainment/live/{sid}")
    async def get_live(
        request: Request,
        sid: str,
        after: int = Query(0, ge=0),
        lite: bool = False,
        known: str | None = Query(None, max_length=64),
        advice_known: str | None = Query(None, max_length=64),
        transcript_cursor: str | None = Query(None, max_length=18, pattern=r"^\d+$"),
        reply_after: int = Query(0, ge=0),
    ):
        result = live.view(
            request.state.owner,
            sid,
            after,
            lite=lite,
            known=known,
            advice_known=advice_known,
            transcript_cursor=transcript_cursor,
            reply_after=reply_after,
        )
        live.note_viewed(request.state.owner, sid)  # after view(): only a session it found
        return result

    @app.get("/api/entertainment/live/{sid}/doorbell")
    async def get_live_doorbell(request: Request, sid: str):
        """a short event stream that says "read again now" (live_doorbell.py).

        Only the process that writes this session's cards can ring: a worker for its own
        sessions (the page reaches it through the direct prefix), the controller for the
        sessions it runs itself. Every refusal is a plain error; the page then just polls."""
        from . import live_doorbell
        from .live import ACTIVE

        owner = request.state.owner
        term, sub = live_doorbell.admit(live, owner, sid, worker_role=worker_role)
        try:
            first = live_doorbell.versions(live.advice.store.get(owner, sid))
        except Exception:
            sub.close()
            raise

        def still_mine():
            try:
                current = live.store.get(owner, sid)
            except Exception:  # noqa: BLE001 - the page falls back to polling
                return "error"
            if not current or current.get("status") not in ACTIVE:
                return "ended"
            if worker_role and live.worker_terms.get((owner, sid)) != term:
                return "moved"
            return None

        # Not a slow request (errors/render.py access log): it is held open on purpose.
        request.state.boban_stream = True
        return live_doorbell.response(
            sub,
            live_doorbell.stream(
                sub,
                first=first,
                still_mine=still_mine,
                seconds=live_doorbell.stream_seconds(live.settings),
            ),
            media_type="text/event-stream",
            headers=ASSISTANT_SSE_HEADERS,
        )

    @app.get("/api/entertainment/accounts/{key}/advice-style")
    async def get_advice_style(request: Request, key: str):
        return live.advice_style(request.state.owner, key)

    @app.put("/api/entertainment/accounts/{key}/advice-style")
    async def put_advice_style(request: Request, key: str, body: AdviceStyle):
        return live.set_advice_style(request.state.owner, key, body.style)

    @app.get("/api/entertainment/accounts/{key}/insiders")
    async def get_insiders(request: Request, key: str):
        return live.list_insiders(request.state.owner, key)

    @app.post("/api/entertainment/accounts/{key}/insiders")
    async def post_insider(request: Request, key: str, body: InsiderMark):
        result = live.mark_insider(
            request.state.owner, key, body.author_id, insider=body.insider, nickname=body.nickname
        )
        if live.workers is not None:  # P2: running sessions use the new marks at once
            await live.workers.broadcast(
                "/internal/owners/insiders-changed",
                owner=request.state.owner,
                payload={"account_id": key},
            )
        return result

    @app.get("/api/entertainment/live/{sid}/gifts")
    async def get_live_gifts(request: Request, sid: str, after: int = Query(0, ge=0)):
        from starlette.concurrency import run_in_threadpool

        # A whole-session scan; keep it off the event loop that runs WSS/ASR/HLS.
        return await run_in_threadpool(live.gifts, request.state.owner, sid, after)

    @app.post("/api/entertainment/live/{sid}/stop")
    async def stop_live(request: Request, sid: str):
        return await live.stop(request.state.owner, sid)

    @app.post("/api/entertainment/live/{sid}/operator-actions")
    async def operator_action(request: Request, sid: str, body: OperatorAction):
        return live.operator_action(request.state.owner, sid, body)

    @app.post("/api/entertainment/live/{sid}/advice/pause")
    async def pause_advice(request: Request, sid: str):
        return live.advice.pause(request.state.owner, sid)

    @app.post("/api/entertainment/live/{sid}/rollcall/clear")
    async def clear_rollcall(request: Request, sid: str, body: RollcallClear):
        return live.advice.clear_rollcall(request.state.owner, sid, body.through_seq)

    @app.post("/api/entertainment/live/{sid}/advice/density")
    async def advice_density(request: Request, sid: str, body: AdviceDensity):
        return live.advice.set_density(request.state.owner, sid, body.density)

    @app.post("/api/entertainment/live/{sid}/advice/resume")
    async def resume_advice(request: Request, sid: str):
        return live.advice.resume(request.state.owner, sid)

    @app.post("/api/entertainment/live/{sid}/reconnect")
    async def reconnect_live(request: Request, sid: str):
        with maintenance.admission():
            result = await live.reconnect(request.state.owner, sid)
            await release_maintenance.stop_if_gated(
                store, live, maintenance, request.state.owner, result
            )
        return result

    @app.get("/api/entertainment/accounts/{key}/reviews")
    async def list_reviews(request: Request, key: str):
        return review.listings(request.state.owner, key)

    @app.get("/api/entertainment/live/{sid}/review")
    async def get_review(request: Request, sid: str, review_id: str | None = None):
        return review.view(request.state.owner, sid, review_id)

    @app.post("/api/entertainment/live/{sid}/review")
    async def generate_review(request: Request, sid: str, body: ReviewStart):
        return await review.generate(request.state.owner, sid, body)

    @app.post("/api/entertainment/live/{sid}/review/cancel")
    async def cancel_review(request: Request, sid: str, body: ReviewCancel):
        return await review.cancel(request.state.owner, sid, body.review_id)

    @app.get("/api/entertainment/live/{sid}/review/evidence")
    async def review_evidence(request: Request, sid: str, ids: str, review_id: str | None = None):
        return review.evidence(request.state.owner, sid, ids.split(","), review_id)

    @app.post("/api/entertainment/live/{sid}/review/apply")
    async def apply_review(request: Request, sid: str, body: ReviewApply):
        return review.apply(request.state.owner, sid, body, "plan")

    @app.post("/api/entertainment/live/{sid}/review/profile")
    async def apply_review_profile(request: Request, sid: str, body: ReviewProfileApply):
        return review.apply(request.state.owner, sid, body, "profile")

    # 方案 B: the page asks which picture to play and reports when direct play fails.
    @app.get("/api/entertainment/live/{sid}/playback")
    async def live_playback(request: Request, sid: str):
        return live.playback(request.state.owner, sid)

    @app.post("/api/entertainment/live/{sid}/playback/fallback")
    async def live_playback_fallback(request: Request, sid: str, body: PlaybackFallback):
        return live.playback_failed(
            request.state.owner,
            sid,
            body.epoch,
            body.reason,
            browser=body.browser,
            engine=body.engine,
            elapsed_ms=body.elapsed_ms,
        )

    @app.post("/api/entertainment/live/{sid}/playback/report")
    async def live_playback_report(request: Request, sid: str, body: PlaybackReport):
        return live.playback_reported(
            request.state.owner,
            sid,
            body.epoch,
            body.first_frame_ms,
            browser=body.browser,
            engine=body.engine,
        )

    @app.get("/api/entertainment/live/{sid}/media/{name}")
    async def live_media(request: Request, sid: str, name: str, epoch: int = Query(..., ge=1)):
        path = live.media_file(request.state.owner, sid, epoch, name)
        if name.endswith(".m3u8"):
            try:
                lines = path.read_text().splitlines()
            except FileNotFoundError:
                raise ServiceError(
                    "live_media_not_ready", "画面正在准备或片段已过期。", 404
                ) from None
            # Generated media playlist only; no provider URL is exposed to the browser.
            if any(
                line and not line.startswith("#") and not re.fullmatch(r"[a-zA-Z0-9_-]+\.ts", line)
                for line in lines
            ):
                raise ServiceError("live_playlist_invalid", "播放清单暂不可用。", 502)
            # P2 step 3: a picture fetched from a worker carries its media token on.
            token = request.query_params.get("vt")
            carry = (
                f"&vt={token}" if token and re.fullmatch(r"[A-Za-z0-9_.=-]{1,512}", token) else ""
            )
            body = (
                "\n".join(
                    line + f"?epoch={epoch}&workspace_epoch={current_lease().epoch}{carry}"
                    if line and not line.startswith("#")
                    else line
                    for line in lines
                )
                + "\n"
            )
            return Response(
                body,
                media_type="application/vnd.apple.mpegurl",
                headers={"Cache-Control": "no-store"},
            )
        # ffmpeg deletes old segments (hls delete_segments) and rotation clears the window;
        # a segment can vanish between the check and the read. That is a 404, not a 500.
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except FileNotFoundError:
            raise ServiceError("live_media_not_ready", "画面正在准备或片段已过期。", 404) from None
        return Response(data, media_type="video/mp2t", headers={"Cache-Control": "no-store"})

    if not worker_role:
        release_maintenance.install_routes(app, store, live, maintenance)
    client_errors.install_routes(app)  # H-6：前端失败上报
    if not worker_role:
        feedback.install_routes(app, store.root, settings)  # 问题反馈
    install_live_internal_routes(app, store, live, maintenance, worker_role)

    if frontend_root:
        frontend_root = frontend_root.resolve()

        # H-6：首页和静态文件也接 HEAD（监控、链接预览用），200 只回响应头。
        @app.api_route("/{file_path:path}", methods=["GET", "HEAD"])
        async def static(request: Request, file_path: str):
            return static_response(frontend_root, file_path, request.headers)

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=brand("播伴AI本机独立入口"))
    parser.add_argument("--data-root", required=True, type=Path)
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--frontend-root", type=Path)
    args = parser.parse_args(argv)
    if args.port in (8792, 8892, 8897, 8898) or not 1024 <= args.port <= 65535:
        parser.error("existing product ports are protected")
    repo = Path(__file__).resolve().parents[4]
    from .errors.logging_setup import configure_logging

    configure_logging()
    app = create_app(
        args.data_root,
        port=args.port,
        frontend_root=args.frontend_root or repo / "frontend/dist-entertainment",
    )
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")


if __name__ == "__main__":
    main()

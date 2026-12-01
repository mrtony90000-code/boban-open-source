"""Recoverable collection, evidence-backed profiles, and immutable session plans."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from copy import deepcopy
from datetime import UTC, datetime
from uuid import uuid4

from .brand import brand
from . import analysis_progress
from .account_lookup import LINKISH, douyin_input, garbled_query, kuaishou_query_problem
from .assistant_controller import AssistantController
from .assistant_engine import AssistantEngine
from .collection_policy import pick_next
from .data_progress import project as project_data_progress
from .errors.public_text import PUBLIC_EVIDENCE_SOURCES
from .evidence_metadata import normalize as normalize_evidence
from .evidence_metadata import project_legacy, sort_key
from .media import MediaProcessor, audio_complete, media_complete, sources, visual_complete
from .models import Opening, PlanPatch
from .persona import audience_gate, live_stats
from .persona import guided as persona_guided
from .persona import presence as persona_presence
from .persona import sources as persona_sources
from .persona import store as persona_store
from .persona import synthesis as persona_synthesis
from .persona import taglib as persona_taglib
from .persona.projections import topics as persona_topics
from .planning import (
    fingerprint,
    model_plan,
    normalize_segments,
    opening_binding,
    opening_valid,
    persona_inputs,
    plan_inputs,
    project_plan,
)
from .portrait import metrics as portrait_metrics
from .portrait import sources as portrait_sources
from .portrait import targets as portrait_targets
from .portrait.targets import (
    COMMENT_PAGES_PER_WORK,
    INDEX_MAX_PAGES,
    KS_COMMENT_PAGES_PER_WORK,
    comment_extras,
    comment_targets,
    ks_comment_extras,
    ks_work_extras,
    reply_chains,
    work_extras,
)
from .prelive_agent import limits_from as agent_limits
from .prelive_agent_adapter import PreliveAgentBusinessAdapter
from .prelive_agent_controller import PreliveAgent
from .prelive_agent_engine import AgentEngine
from .prelive_agent_scope import PreliveAgentScope
from .prelive_dialogue import DialogueError
from .prelive_dialogue import digest as prelive_digest
from .prelive_dialogue_controller import PreliveDialogue, bind_cycle_ready
from .prelive_ops import limits_from as ops_limits
from .prelive_ops_controller import PreliveOps
from .prelive_ops_engine import OpsEngine
from .prelive_ops_plan import legacy_fields
from .preparation_suggestions import PreparationSuggestions
from .profile_view import analysis_state
from .provenance import account_view, input_provenance
from .providers import ProviderError
from .store import encode, now
from .workspace_reset import WorkspaceResetError, check_lease, current_lease

# what the Kuaishou portrait's audience view is based on (shown on the page).
KS_AUDIENCE_SOURCE = {
    "comments_only": True,
    "notice": "快手没有公开的粉丝统计，这里的观众情况只根据公开评论推断，不代表全部粉丝。",
}

SHARE_STEPS = (
    "填主页链接最准：抖音App点「我」→右上角「…」→分享主页→复制链接，把整段分享文字直接粘贴到这里。"
)


def douyin_query_kind(query):
    try:
        return douyin_input(query)[0]
    except ValueError:
        return None


def lookup_miss_notice(kind, query):
    """Why a typed 抖音号/昵称 can come back empty, and what to do instead."""
    value = douyin_input(query)[1]
    what = f"抖音号「{value}」" if kind == "handle" else f"昵称「{value}」"
    return (
        f"平台搜索没有找到{what}对应的账号。这不代表账号不存在：平台搜索不收录每个账号，"
        "新号、系统分配的数字抖音号和常见昵称经常搜不到。" + SHARE_STEPS
    )


# 快手查询的引导和报错按快手说，不叫快手用户去抖音 App。
KS_SHARE_STEPS = (
    "填主页链接最准：快手App点「我」→右上角菜单→分享主页→复制链接，把整段文字直接粘贴到这里。"
)
KS_LOOKUP_MESSAGES = {
    "profile_identity_unverified": (
        "没能从这次输入核对到账号。请换成快手号，或在快手App重新复制主页链接，"
        "把整段文字粘贴进来再查一次。"
    ),
    "profile_identity_mismatch": "账号信息未能匹配，未接入该结果。请核对快手号或完整主页链接。",
    "account_share_not_profile": (
        "这是作品或直播的分享链接，不是主页链接。请在快手App点「我」→右上角菜单→分享主页"
        "→复制链接，再把整段文字粘贴进来。"
    ),
    "account_id_unread": (
        "这个快手 ID 暂时读不到账号资料。请换成快手号或昵称再查，或在快手App复制主页链接粘贴进来。"
    ),
    "account_share_unexpanded": (
        "这条分享短链接暂时没能打开，请再试一次；也可以直接填快手号，或在快手App重新复制主页链接。"
    ),
    "account_url_invalid": "请只提供一个快手主页链接、快手号或昵称。",
    "account_query_invalid": "请只提供一个快手主页链接、快手号或昵称。",
    "account_query_ambiguous": "请只提供一个快手主页链接、快手号或昵称。",
}


def kuaishou_lookup_error(error):
    """A Kuaishou lookup ProviderError as a ServiceError with Kuaishou wording (or None)."""
    code = str(error)
    if code not in KS_LOOKUP_MESSAGES:
        return None
    return ServiceError(code, KS_LOOKUP_MESSAGES[code], 409)


def kuaishou_notice(candidates):
    if not candidates:
        return (
            "没有找到对应的快手账号。这不代表账号不存在：平台搜索不收录每个账号，"
            "新号和常见昵称经常搜不到。" + KS_SHARE_STEPS
        )
    if any(item.get("lookup_match") == "link_unread" for item in candidates):
        return (
            "这个链接的主页资料暂时没读到。可以点「再读一次主页」，读到后核对头像和昵称再接入；"
            "也可以换成快手号或昵称再查。"
        )
    if any(item.get("lookup_match") == "link_candidate" for item in candidates):
        return "这是按你填的链接查到的账号，请核对头像、昵称和简介，确认是你自己再继续。"
    if any(
        (item.get("lookup_verification") or {}).get("status") == "summary" for item in candidates
    ):
        return (
            "以下是搜索摘要：快手号标「待核对」、粉丝和作品数标「约」的，选中后会核对当前主页。"
            + (
                "同名或相近的账号很多，平台搜索只给出一部分，也不收录每个账号。"
                if len(candidates) > 1
                else ""
            )
            + "没看到你的账号？"
            + KS_SHARE_STEPS
        )
    return "请核对头像、昵称和简介，选出你自己的账号。"


class ServiceError(ValueError):
    def __init__(self, code, message, status=400, *, user_text=(), details=None):
        self.code, self.message, self.status = code, message, status
        # Optional structured data for the page (e.g. live_parallel_limit's running sessions).
        self.details = details
        # Streamer/viewer text interpolated into ``message`` (e.g. nicknames): the error exit
        # checks only the rest of the sentence for vendor or technical words.
        self.user_text = tuple(str(x) for x in user_text if x)


def evidence_order(item):
    return sort_key(
        project_legacy(
            item,
            positive_source_verified=item.get("source") in PUBLIC_EVIDENCE_SOURCES,
        ),
        "likes_desc",
    )


def stamp(value):
    try:
        return datetime.fromtimestamp(int(value), UTC).isoformat()
    except (ValueError, TypeError, OSError):
        return None


def counted_session(payload, session_seconds):
    """移除弹窗里的「N 场陪跑」只数真正陪跑过的场次：正在进行的算；结束的要有时长，启动失败
    （failed 且不到 1 分钟）和零时长的不算。"""
    from .live import ACTIVE

    try:
        session = json.loads(payload) if isinstance(payload, str) else dict(payload or {})
    except (TypeError, ValueError):
        return False
    status = session.get("status")
    if status in ACTIVE:
        return True
    seconds = session_seconds(session)
    if seconds <= 0:
        return False
    return not (status == "failed" and seconds < 60)


class Service:
    def __init__(
        self,
        store,
        providers,
        settings,
        *,
        prelive_engine=None,
        prelive_agent_engine=None,
        prelive_ops_engine=None,
        assistant_engine=None,
    ):
        self.store, self.providers, self.settings = store, providers, settings
        self.registry = store.registry
        self.tasks = {}
        self.media = MediaProcessor(store, providers, settings)
        self.suggestions = PreparationSuggestions(store, providers, settings, self.registry)
        self.prelive = PreliveDialogue(
            store,
            providers,
            settings,
            self.registry,
            self._commit_prelive_plan,
            engine=prelive_engine,
        )
        self.suggestions.retire_stale_idle = self.prelive.retire_stale_idle
        self.suggestions.stale_idle_releasable = self.prelive.stale_idle_releasable
        self.agent_scope = PreliveAgentScope(store, settings)
        self.agent_scope.retire_stale_idle = self.prelive.retire_stale_idle
        self.agent_adapter = PreliveAgentBusinessAdapter(
            store,
            state_loader=self.agent_scope.state_loader,
            cycle_committer=self.agent_scope.cycle_committer,
        )
        self.agent = PreliveAgent(
            store,
            settings,
            self.registry,
            snapshot_loader=self.agent_adapter.snapshot_loader,
            committer=self._commit_agent_business,
            assistance=self.agent_scope,
            scope_guard=self.agent_scope.scope_guard,
            engine=prelive_agent_engine or AgentEngine(store, providers, agent_limits(settings)),
        )
        self.ops = PreliveOps(
            store,
            settings,
            prelive_ops_engine or OpsEngine(store, providers, ops_limits(settings)),
            media=self.media,
            commit_plan=self._commit_ops_plan,
            ensure_plan=self.plan,
        )
        self.assistant = AssistantController(store, settings, assistant_engine or AssistantEngine())

    def _commit_agent_business(self, db, owner, key, lease, bundle):
        result = self.agent_adapter.committer(db, owner, key, lease, bundle)
        return self.agent_scope.finalize_commit(db, owner, key, lease, bundle, result)

    def spawn(self, coroutine, *, kind):
        try:
            lease = check_lease(self.store)
        except BaseException:
            coroutine.close()
            raise
        task = asyncio.create_task(coroutine)
        try:
            self.registry.track_task(task, lease, kind=kind)
        except BaseException:
            task.cancel()
            raise
        return task

    def account(self, owner, key):
        value = self.store.get(owner, "account", key)
        if not value:
            raise ServiceError(
                "account_not_found",
                "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                404,
            )
        return account_view(value)

    def require_active(self, owner, key):
        """The account, refused when 换一个 replaced it : only its reviews stay
        readable; it cannot be selected, started or analysed any more. Its running sessions
        still stop and finish normally (those paths use ``account``)."""
        value = self.account(owner, key)
        if value.get("replaced_at"):
            raise ServiceError(
                "account_replaced",
                "这位主播已经换掉了，请刷新页面；它的复盘还在「播后复盘」里可以看。",
                409,
            )
        return value

    def _account_overview(self, owner, accounts):
        """账号接入页每行的摘要：画像进度、抖音是否已连接、
        陪跑场次数（移除确认弹窗里「N 场陪跑和复盘」）、此刻是否在陪跑（live，换一个前要不要
        先确认）。只读。"""
        from .viewer_notes import session_seconds

        result = {}
        sessions = {}
        with self.store.connection() as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            rows = (
                db.execute(
                    "SELECT account_id,payload FROM live_sessions WHERE owner=?", (owner,)
                ).fetchall()
                if "live_sessions" in tables
                else []
            )
            # Same rule as the connection card: connected only once the identity matched.
            connected = (
                {
                    r[0]
                    for r in db.execute(
                        "SELECT account_id FROM platform_connections WHERE owner=? "
                        "AND connection_state='connected' AND identity_state='matched'",
                        (owner,),
                    )
                }
                if "platform_connections" in tables
                else set()
            )
        live = set()
        for account_id, payload in rows:
            if counted_session(payload, session_seconds):
                sessions[account_id] = sessions.get(account_id, 0) + 1
            try:
                if json.loads(payload).get("status") in {"connecting", "running", "reconnecting"}:
                    live.add(account_id)
            except (TypeError, ValueError):
                pass
        for account in accounts:
            key = account["id"]
            # a system-pick account has a portrait like any other account.
            job = self.store.get(owner, "job", key)
            state = analysis_state(key, job, self.store.get(owner, "persona", key))
            running = (job or {}).get("status") == "running"
            if state["ready"]:
                portrait = "done" if state.get("portrait_stage") == "deep" else "first"
                if portrait == "first" and not running:
                    portrait = "first_done"
            elif running:
                portrait = "running"
            elif job and job.get("status") == "failed":
                portrait = "failed"
            elif job:
                portrait = "stopped"
            else:
                portrait = "none"
            result[key] = {
                "portrait": portrait,
                "douyin_connected": (
                    key in connected if account.get("platform") == "douyin" else None
                ),
                "sessions": int(sessions.get(key, 0)),
                "live": key in live,
            }
        return result

    def workspace(self, owner):
        # An account replaced by 换一个 (replaced_at, trial.py) is not listed any more; its
        # reviews stay readable in 播后复盘 (review.listings), marked 「已换掉」.
        accounts = [
            account_view(item)
            for item in self.store.list(owner, "account")
            if not item.get("replaced_at")
        ]
        overview = self._account_overview(owner, accounts)
        accounts = [{**item, "overview": overview.get(item["id"])} for item in accounts]
        state = self.store.get(owner, "workspace", "current") or {}
        return {
            "accounts": accounts,
            "active_account_id": state.get("account_id"),
            "capabilities": {
                "douyin": {
                    "public_profile": "available",
                    "works_comments": "available",
                    "live": "available" if self.settings.get("live_enabled") else "disabled",
                    "creator_summary": "not_connected",
                },
                "kuaishou": {
                    "public_profile": "available",
                    "works_comments": "available",
                    "live": "media_available" if self.settings.get("live_enabled") else "disabled",
                    "audience_list": "not_connected",
                    "creator_summary": "not_connected",
                },
            },
            "local_only": True,
        }

    async def resolve(self, owner, request):
        # Nothing a handle, nickname or link could be made of ("!!!@@@###" used to
        # spend a paid nickname search and list random accounts).
        if not re.search(r"[^\W_]", request.query or ""):
            raise ServiceError(
                "account_query_unreadable",
                "看起来不像账号或昵称。"
                + (SHARE_STEPS if request.platform == "douyin" else "请填快手号、昵称或主页链接。"),
                400,
            )
        # W-4：快手乱码、别家链接和抖音一样在本地拦下（不发外部查询，1 秒内提示）。
        if request.platform == "kuaishou":
            problem = kuaishou_query_problem(request.query)
            if problem == "account_url_invalid":
                raise ServiceError(
                    problem, "这不像快手主页链接。请填快手号、昵称，或粘贴快手主页链接。", 400
                )
            if problem:
                raise ServiceError(
                    problem, "看起来不像账号或昵称。请填快手号、昵称或主页链接。", 400
                )
        elif not LINKISH.search(request.query or "") and garbled_query(request.query):
            raise ServiceError(
                "account_query_unreadable", "看起来不像账号或昵称。" + SHARE_STEPS, 400
            )
        try:
            candidates = await self.providers.resolve(owner, request.platform, request.query)
        except ProviderError as error:
            mapped = kuaishou_lookup_error(error) if request.platform == "kuaishou" else None
            if mapped:
                raise mapped from None
            raise
        for candidate in candidates:
            self.store.put(owner, "candidate", candidate["id"], candidate)
        if request.platform == "kuaishou":
            return {"candidates": candidates, "notice": kuaishou_notice(candidates)}
        kind = douyin_query_kind(request.query) if request.platform == "douyin" else None
        return {
            "candidates": candidates,
            "notice": (
                (lookup_miss_notice(kind, request.query) if kind in ("handle", "nickname") else "")
                if not candidates
                else (
                    "搜索摘要里抖音号或昵称一致，但主页还没核对上；选中后会再核对主页。"
                    + SHARE_STEPS
                )
                if kind == "handle"
                and douyin_input(request.query)[1].isdigit()
                and any(item.get("lookup_match") == "nickname_ambiguous" for item in candidates)
                else (
                    "没有找到抖音号完全一致、且已核对主页的账号。下面是搜索到的相近账号，"
                    "抖音号或昵称一致的排在最前；选中后会再核对主页。" + SHARE_STEPS
                )
                if any(item.get("lookup_match") == "nickname_ambiguous" for item in candidates)
                else (
                    "以下是搜索摘要：抖音号标「待核对」、粉丝和作品数标「约」的，选中后会核对当前主页。"
                    + (
                        "同名或相近的账号很多，平台搜索只给出一部分，也不收录每个账号。"
                        if len(candidates) > 1
                        else ""
                    )
                    + "没看到你的账号？"
                    + SHARE_STEPS
                )
                if kind == "nickname"
                else "以下是搜索摘要：抖音号标「待核对」、粉丝和作品数标「约」的，选中后会核对当前主页。"
                if any(
                    (item.get("lookup_verification") or {}).get("status") == "summary"
                    for item in candidates
                )
                else "本次搜索结果不完整，仅展示已回查的匹配账号，请核对后选择。"
                if any(item.get("lookup_incomplete") for item in candidates)
                else "请核对头像、昵称和简介，选出你自己的账号。"
            ),
        }

    async def confirm(self, owner, request):
        original = self.store.get(owner, "candidate", request.candidate_id)
        trial = getattr(self, "trial", None)
        if request.trial:
            if trial is None or not trial.enabled():
                raise ServiceError("trial_disabled", "让系统帮你找主播的功能暂时没有开放。", 404)
            if request.platform not in (None, "douyin") or (original or {}).get("platform") not in (
                None,
                "douyin",
            ):
                raise ServiceError("trial_douyin_only", "系统帮你找的主播目前只支持抖音。", 400)
        verified = None
        if original and (original.get("lookup_verification") or {}).get("status") == "summary":
            platform = original.get("platform")
            if platform not in ("douyin", "kuaishou") or request.platform not in (None, platform):
                raise ServiceError(
                    "candidate_platform_mismatch", "候选账号的平台已变化，请重新查询。"
                )
            if platform == "kuaishou" and not original.get("uid"):
                # A link whose homepage was not read yet is never stored as it
                # is (nobody saw its avatar and name): the page reads the homepage again first.
                raise ServiceError(
                    "candidate_unread",
                    "这个链接的主页还没读到，请点「再读一次主页」，或换成快手号、昵称再查。",
                    409,
                )
            if platform == "kuaishou":
                # Picked from the search summary: check this account on its own now. A failed
                # check keeps the candidate, so the user can simply try again.
                try:
                    verified = await self.providers.kuaishou_lookup_profile(owner, original["uid"])
                except ProviderError as error:
                    mapped = kuaishou_lookup_error(error)
                    if mapped:
                        raise mapped from None
                    raise
            else:
                verified = await self.providers.lookup_profile(owner, original["sec_uid"])
        if request.trial:
            # 「让系统帮我找」的链接路径：作为系统帮找的账号接入（换掉上一个，见 trial.confirm）。
            return await trial.confirm(
                owner, request.candidate_id, expected=original, verified=verified
            )
        try:
            return account_view(
                self.store.confirm_account(
                    owner,
                    request.candidate_id,
                    request.platform,
                    verified_profile=verified,
                    expected_candidate=original,
                )
            )
        except ValueError as error:
            code = str(error)
            if code == "candidate_not_found":
                raise ServiceError(code, "请先查询并选择账号。", 404) from None
            raise ServiceError(code, "候选资料尚未核对或已变化，请重新查询后再确认。") from None

    def select(self, owner, key):
        self.require_active(owner, key)
        return self.store.put(owner, "workspace", "current", {"account_id": key})

    def evidence(self, owner, key):
        self.account(owner, key)
        items = self.store.list(owner, "evidence:" + key)
        collection = self.store.get(owner, "collection", key) or {}
        if "visible_work_ids" in collection:
            return self._visible(items, collection["visible_work_ids"])
        return items

    def evidence_snapshot(self, owner, key, snapshot_id):
        account = self.account(owner, key)
        snapshot = self.store.get(owner, "evidence-snapshot:" + key, snapshot_id)
        if not snapshot:
            raise ServiceError(
                "evidence_snapshot_not_found", "当时用到的资料已经找不到了，没法原样展示。", 404
            )
        return [
            self.public_evidence({**item, "frozen_snapshot": True}, account["platform"])
            for item in snapshot["items"]
        ]

    @staticmethod
    def public_evidence(item, platform):
        item = project_legacy(
            item,
            positive_source_verified=item.get("source") in PUBLIC_EVIDENCE_SOURCES,
        )
        fields = (
            "id",
            "kind",
            "work_id",
            "account_id",
            "comment_id",
            "text",
            "likes",
            "metadata_version",
            "likes_status",
            "likes_source_field",
            "likes_missing_reason",
            "platform_created_at",
            "created_at_status",
            "created_at_unit",
            "created_at_source_field",
            "root_comment_id",
            "parent_comment_id",
            "declared_comments",
            "reply_count",
            "created_at",
            "source",
            "sampled_at",
            "revision",
            "updated_at",
            "media_status",
            "asr_status",
            "audio_complete",
            "audio_covered_seconds",
            "audio_covered_ranges_ms",
            "duration_seconds",
            "visual_status",
            "frames_read",
            "frames_available",
            "visual_observation",
            "expression_observation",
            "content_topics",
            "media_limitations",
            "transcript",
            "transcript_merge_note",
            "asr_chunks_complete",
            "asr_chunks_total",
            "historical",
            "frozen_snapshot",
            # a public cover image (platform image host only, never a video URL).
            "cover_url",
        )
        result = {field: item[field] for field in fields if field in item}
        # the cover is a signed platform *image* URL, exposed on purpose (like the
        # avatar). Re-checked on the way out so an older or other write path cannot pass anything
        # else (a video URL, an internal address) to the page.
        if "cover_url" in result:
            from .portrait.targets import safe_image_url

            result["cover_url"] = safe_image_url(result["cover_url"])
        # Links are reconstructed public permalinks. Never expose an internal URL,
        # filesystem path, or provider download/signed URL from a stored snapshot.
        work_id = item.get("work_id", "")
        if isinstance(work_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", work_id):
            prefix = (
                "https://www.douyin.com/video/"
                if platform == "douyin"
                else ("https://www.kuaishou.com/short-video/")
            )
            result["url"] = prefix + work_id
        return result

    def freeze_analysis_evidence(self, owner, key, result, evidence):
        result = dict(result)
        wanted = set(result.get("read_evidence_ids", []))
        by_id = {item["id"]: item for item in evidence if item["id"] in wanted}
        if wanted != set(by_id):
            raise ProviderError("model_evidence_missing")
        provided = result.pop("_provided_materials", None)
        if provided is not None:
            if not isinstance(provided, list) or wanted != {item.get("id") for item in provided}:
                raise ProviderError("model_evidence_missing")
            # Preserve precisely the strings supplied to this model call. Ancillary
            # provenance is copied separately; it never expands the supplied text.
            items = [
                {
                    **item,
                    **{
                        key: by_id[item["id"]][key]
                        for key in ("source", "sampled_at", "revision", "work_id")
                        if key in by_id[item["id"]]
                    },
                }
                for item in provided
            ]
        else:
            items = [by_id[eid] for eid in result.get("read_evidence_ids", [])]
        snapshot_id = fingerprint({"account_id": key, "items": items})[:32]
        self.store.create_once(
            owner,
            "evidence-snapshot:" + key,
            snapshot_id,
            {
                "account_id": key,
                "items": items,
                "created_at": now(),
            },
        )
        return {
            **result,
            "evidence_snapshot_id": snapshot_id,
            "topics": [
                {
                    **topic,
                    "evidence_snapshot_id": snapshot_id,
                    "evidence_snapshot_status": "available",
                }
                for topic in result.get("topics", [])
            ],
        }

    @staticmethod
    def _visible(items, ids):
        allowed = set(ids)
        return [
            e
            for e in items
            if (
                e["id"] in allowed
                if e["kind"] == "work"
                else "w-" + e.get("work_id", "") in allowed
            )
        ]

    def profile(self, owner, key):
        account = self.account(owner, key)
        collection = self.store.get(owner, "collection", key) or {
            "works": 0,
            "comments": 0,
            "replies": 0,
            "index_complete": False,
            "status": "not_started",
        }
        if self.store.get(owner, "collection", key):
            collection = self._collection_projection(owner, key, collection)
        job = self.store.get(owner, "job", key)
        if job and job.get("status") == "complete" and collection.get("media_pending_count", 0):
            job = {
                **job,
                "status": "partial",
                "phase": "资料仍有缺项",
                "message": "历史完成状态已按真实语音/画面覆盖纠正，缺项可继续补全。",
            }
        stored = self.store.get(owner, "persona", key)
        if (
            stored
            and stored.get("schema_version") == 3
            and not stored.get("persona_revision")
            and (job or {}).get("status") != "running"
            and persona_store.usable(stored)
        ):
            # A portrait written before still waits for the old confirmation step:
            # it takes effect now, like every new one. Best effort only: a concurrent write,
            # a maintenance gate, a workspace reset or a busy database leaves this read as a
            # plain read (the next read tries again).
            try:
                stored = self.store.put(
                    owner,
                    "persona",
                    key,
                    persona_store.auto_accept(stored, stored),
                    expected=stored.get("revision", 0),
                )
            except Exception:
                logging.getLogger(__name__).info("portrait lazy save skipped")
                stored = self.store.get(owner, "persona", key) or stored
        # D9：粉丝太少时，人群分布和据此写的结论不给页面。
        raw_analysis = audience_gate.gate_persona(persona_store.migrate(stored), account)
        confirmation = raw_analysis
        analysis = raw_analysis
        snapshot_id = (raw_analysis or {}).get("evidence_snapshot_id")
        snapshot = (
            self.store.get(owner, "evidence-snapshot:" + key, snapshot_id) if snapshot_id else None
        )
        evidence = self.evidence(owner, key)
        progress = project_data_progress(
            account,
            collection,
            evidence,
            raw_analysis,
            (snapshot or {}).get("items"),
            job,
        )
        stats = collection.get("page_outcomes_by_kind") or {}
        progress["collection"]["chains"] = {
            kind: {
                **{
                    field: (stats.get(kind) or {}).get(field)
                    for field in (
                        "returned_items",
                        "new_items",
                        "refreshed_items",
                        "updated_items",
                        "duplicate_items",
                        "excluded_items",
                    )
                },
                "attempted_pages": (collection.get("attempted_pages_by_kind") or {}).get(kind),
                "successful_pages": (collection.get("successful_pages_by_kind") or {}).get(kind),
                "failed_pages": (collection.get("failed_pages_by_kind") or {}).get(kind),
                "last_attempt_at": (collection.get("last_attempt_at_by_kind") or {}).get(kind),
                "scope": collection.get("page_statistics_scope"),
            }
            for kind in ("index", "comment", "reply")
        }
        # The private scheduler needs cursors and chain IDs; the public profile does not.
        public_collection = {
            field: collection[field]
            for field in (
                "revision",
                "updated_at",
                "works",
                "comments",
                "replies",
                "status",
                "index_complete",
                "index_pages",
                "comments_complete",
                "pages",
                "excluded_works",
                "scope_notice",
                "ranking_label",
                "media_analyzed",
                "asr_completed",
                "visual_completed",
                "audio_complete_count",
                "audio_pending_count",
                "visual_pending_count",
                "media_target_count",
                "media_pending_count",
                "media_scope",
                "branches",
                "collection_policy_revision",
                "page_statistics_scope",
                "cache_hits",
            )
            if field in collection
        }
        from . import persona_refresh

        try:
            persona_refresh.touch(self.store, owner, key)
        except Exception:
            pass
        if raw_analysis:
            raw_analysis = {
                **raw_analysis,
                "effective_tags": persona_store.effective_tags(raw_analysis),
            }
            analysis = raw_analysis
        return {
            "account": account,
            "collection": public_collection,
            "job": job,
            "data_access": self.data_access(owner, key, account),
            "tag_library": persona_taglib.library_view(),
            "analysis": analysis,
            "analysis_state": analysis_state(key, job, analysis),
            "data_progress": progress,
            "analysis_progress": (
                analysis_progress.view(
                    job,
                    collection,
                    evidence,
                    sources=self.store.get(owner, "persona-sources", key),
                    persona=raw_analysis,
                    platform=account["platform"],
                )
                if account["platform"] in ("douyin", "kuaishou")
                else None
            ),
            "persona": raw_analysis,
            # whether the page should ask the guided questions, and which.
            "profile_guide": persona_guided.view(
                raw_analysis, account, running=(job or {}).get("status") == "running"
            ),
            "topics": persona_topics(raw_analysis),
            "confirmation": confirmation or persona_store.empty(key),
        }

    def save_profile(self, owner, key, patch):
        """Save an edit; it is in effect at once. Also used by the assistant (H):
        ``changes`` says in plain words what was changed, for its reply."""
        self.account(owner, key)
        before = self.store.get(owner, "persona", key)
        result = persona_store.save(self.store, owner, key, patch)
        return {**result, "changes": persona_store.describe_changes(before, result)}

    def undo_profile(self, owner, key, revision):
        """undo the newest persona change (the assistant's or a re-read's)."""
        self.account(owner, key)
        try:
            before, result = persona_store.undo(self.store, owner, key, revision)
        except ValueError as exc:
            if str(exc) == "revision_conflict":
                raise ServiceError(
                    "revision_conflict", "画像刚刚又改过，这一步撤销不了，可以直接改回去。", 409
                ) from None
            raise ServiceError(
                "revision_conflict", "这次改动撤销不了，可以直接改回去。", 409
            ) from None
        return {**result, "changes": persona_store.describe_changes(before, result)}

    def restore_profile(self, owner, key, revision, expected_revision):
        """D13「恢复到这一版」: that version's content becomes the newest version."""
        self.account(owner, key)
        try:
            before, result = persona_store.restore(
                self.store, owner, key, revision, expected_revision
            )
        except ValueError as exc:
            if str(exc) == "revision_conflict":
                raise ServiceError(
                    "revision_conflict", "画像刚刚又改过，请重新打开「以前的画像」再选一次。", 409
                ) from None
            if str(exc) == "persona_restore_busy":
                # The portrait job would write the new analysis over the restored version.
                raise ServiceError(
                    "persona_restore_busy", "画像还在补全，补完再恢复。", 409
                ) from None
            raise ServiceError(
                "persona_version_not_found", "这一版找不到了，可以选别的版本。", 404
            ) from None
        return {**result, "changes": result["change_note"]["lines"]}

    def plan(self, owner, key):
        self.account(owner, key)
        existing = self.store.get(owner, "plan", key)
        if existing:
            return project_plan(existing, self.store.get(owner, "persona", key))
        created = self.store.create_once(
            owner,
            "plan",
            key,
            {
                "id": uuid4().hex,
                "account_id": key,
                "has_talent": False,
                "talents": [],
                "other_talent": "",
                "tonight": "",
                "tonight_intent": "unset",
                "boundaries": "",
                "tone": "自然聊天",
                "topic_ids": [],
                "segments": [
                    {"role": role, "title": n, "minutes": m}
                    for role, n, m in (
                        ("welcome", "欢迎暖场", 5),
                        ("chat", "聊天互动", 15),
                        ("topic", "话题延展", 20),
                        ("closing", "感谢收尾", 5),
                    )
                ],
            },
        )
        return project_plan(created, self.store.get(owner, "persona", key))

    def save_plan(self, owner, key, patch):
        self.plan(owner, key)
        with self.store.connection(True) as db:
            return self._save_plan_transaction(db, owner, key, patch)

    def _commit_prelive_plan(
        self,
        db,
        owner,
        key,
        *,
        expected_plan_revision,
        expected_profile_revision,
        patch,
        prelive_context,
    ):
        row = db.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind='plan' AND id=?", (owner, key)
        ).fetchone()
        if not row:
            raise DialogueError("prelive_inputs_changed")
        current = json.loads(row[0])
        data = {
            name: deepcopy(current[name])
            for name in PlanPatch.model_fields
            if name in current
            and name
            not in {
                "expected_revision",
                "tonight_intent",
                "suggestion_id",
                "suggestion_version",
                "suggestion_input_token",
            }
        }
        if data.get("review_focuses") is not None:
            data["review_focuses"] = [
                {"id": v["id"], "text": v["text"]} for v in data["review_focuses"]
            ]
        data.update(patch, expected_revision=expected_plan_revision)
        data["tonight_intent"] = (
            "unchanged"
            if data.get("tonight", "") == current.get("tonight", "")
            else "user_edit"
            if data.get("tonight", "").strip()
            else "user_clear"
        )
        return self._save_plan_transaction(
            db,
            owner,
            key,
            PlanPatch.model_validate(data),
            prelive_context=prelive_context,
            expected_profile_revision=expected_profile_revision,
            prelive_fields=frozenset(patch),
        )

    def _commit_ops_plan(self, db, owner, key, record):
        """Write a confirmed prelive-ops session plan onto kind='plan' (+ legacy fields)."""
        row = db.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind='plan' AND id=?", (owner, key)
        ).fetchone()
        if not row:
            raise ServiceError(
                "account_not_found",
                "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                404,
            )
        current = json.loads(row[0])
        fields = legacy_fields(record["plan"], record["slots"], current)
        if not fields["segments"]:
            fields["segments"] = [{"role": "chat", "title": "聊天互动", "minutes": 60}]
        persona_row = db.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind='persona' AND id=?", (owner, key)
        ).fetchone()
        available = {
            t["id"] for t in persona_topics(json.loads(persona_row[0]) if persona_row else None)
        } | {t["id"] for t in current.get("topics_snapshot", [])}
        fields["topic_ids"] = [t for t in fields["topic_ids"] if t in available]
        patch = PlanPatch.model_validate(
            {
                **fields,
                "expected_revision": current["revision"],
                "tonight_intent": "user_edit",
                "review_focuses": None,
            }
        )
        return self._save_plan_transaction(db, owner, key, patch, session_plan=record)

    def _save_plan_transaction(
        self,
        db,
        owner,
        key,
        patch,
        *,
        prelive_context=None,
        expected_profile_revision=None,
        prelive_fields=None,
        session_plan=None,
    ):
        records = {
            row["kind"]: json.loads(row["payload"])
            for row in db.execute(
                "SELECT CASE WHEN kind='persona' THEN 'profile' ELSE kind END AS kind,payload "
                "FROM documents WHERE owner=? AND id=? "
                "AND kind IN ('account','persona','plan','analysis')",
                (owner, key),
            )
        }
        if "account" not in records or "plan" not in records:
            raise ServiceError(
                "account_not_found",
                "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                404,
            )
        if (
            expected_profile_revision is not None
            and records.get("profile", {}).get("revision") != expected_profile_revision
        ):
            raise DialogueError("prelive_inputs_changed")
        raw_existing = records["plan"]
        existing = project_plan(raw_existing, records.get("profile"))
        data = patch.model_dump()
        expected = data.pop("expected_revision")
        if raw_existing["revision"] != expected:
            raise ValueError("revision_conflict")
        intent = data.pop("tonight_intent", None)
        suggestion = {
            field: data.pop(field, None)
            for field in ("suggestion_id", "suggestion_version", "suggestion_input_token")
        }
        if intent is None:
            intent = (
                "unchanged"
                if data["tonight"] == raw_existing.get("tonight", "")
                else "user_edit"
                if data["tonight"].strip()
                else "user_clear"
            )
        if prelive_context is not None and data["tonight"] != raw_existing.get("tonight", ""):
            provenance = {
                "tonight_intent": "user_edit" if data["tonight"].strip() else "user_clear",
                "tonight_provenance": {
                    "source": "user_confirmed_prelive_dialogue",
                    "preparation_scope_id": prelive_context["preparation_scope_id"],
                    "dialogue_session_id": prelive_context["dialogue_session_id"],
                    "notice": "经主播确认的今晚方案，不证明已经发生。",
                },
            }
        else:
            provenance = self.suggestions.plan_provenance(
                db, owner, key, intent=intent, tonight=data["tonight"], **suggestion
            )
        data.update(provenance)
        focuses = data.pop("review_focuses", None)
        if focuses is not None:
            previous = {item["id"]: item for item in existing.get("review_focuses", [])}
            if len({item["id"] for item in focuses}) != len(focuses) or any(
                item["id"] not in previous or not item["text"].strip() for item in focuses
            ):
                raise ServiceError("review_focus_invalid", "复盘重点已变化，请刷新后编辑。", 409)
            data["review_focuses"] = [
                {
                    **previous[item["id"]],
                    "text": item["text"].strip(),
                    **(
                        {"edited_at": now()}
                        if item["text"].strip() != previous[item["id"]]["text"]
                        else {}
                    ),
                }
                for item in focuses
            ]
        data["topic_ids"] = list(dict.fromkeys(data["topic_ids"]))
        analysis = {"topics": persona_topics(records.get("profile"))}
        available_topics = {t["id"]: t for t in analysis.get("topics", [])}
        available_topics.update({t["id"]: t for t in existing.get("topics_snapshot", [])})
        if not set(data["topic_ids"]).issubset(available_topics):
            raise ServiceError("topic_not_in_account", "所选话题不属于这个账号当前画像。")
        data["topics_snapshot"] = [available_topics[t] for t in data["topic_ids"]]
        data["talents"] = list(dict.fromkeys(data["talents"]))
        if data["has_talent"] and (
            not data["talents"] or ("其他" in data["talents"] and not data["other_talent"].strip())
        ):
            raise ServiceError("talent_required", "有才艺时请选择项目；其他才艺请填写说明。")
        if not data["has_talent"]:
            data["talents"] = []
            data["other_talent"] = ""
        try:
            data["segments"] = normalize_segments(data["segments"], has_talent=data["has_talent"])
        except ValueError as error:
            raise ServiceError(
                str(error), "请按环节类型选择流程；无才艺不能安排表演环节。"
            ) from None
        if prelive_context is not None:
            if prelive_context.get("version") != 2:
                raise DialogueError("prelive_provenance_invalid")
            allowed = {
                "tonight",
                "boundaries",
                "has_talent",
                "talents",
                "other_talent",
                "tone",
                "segments",
            }
            if not prelive_fields or not prelive_fields <= allowed:
                raise DialogueError("prelive_confirmation_invalid")
            # Full merged values were validated above. Persist only explicitly
            # confirmed fields; UI projections and untouched legacy fields stay raw.
            data = {name: value for name, value in data.items() if name in prelive_fields}
            if "tonight" in prelive_fields:
                data.update(provenance)
            data["prelive_context"] = deepcopy(prelive_context)
        elif raw_existing.get("prelive_context"):
            old_inputs = {k: v for k, v in existing.items() if k != "prelive_context"}
            new_inputs = {**old_inputs, **data}
            if fingerprint(plan_inputs(new_inputs)) != fingerprint(plan_inputs(old_inputs)):
                data["prelive_context"] = {
                    **deepcopy(raw_existing["prelive_context"]),
                    "status": "superseded",
                }
        proposed = {**existing, **data}
        if prelive_context is not None:
            for field, entry in prelive_context.get("field_origins", {}).items():
                if (entry.get("applicability") or {}).get(
                    "preparation_scope_id"
                ) == prelive_context["preparation_scope_id"] and entry.get(
                    "value_fingerprint"
                ) != prelive_digest(proposed.get(field)):
                    raise DialogueError(
                        "prelive_confirmation_changed",
                        "方案保存时有了变化，和你确认的不一样，请再看一眼后重新确认。",
                        409,
                    )
        changed = fingerprint(plan_inputs(proposed)) != fingerprint(plan_inputs(existing))
        opening = raw_existing.get("opening") if not changed else None
        had_opening = bool(raw_existing.get("opening")) or existing.get(
            "opening_state", ""
        ).startswith("invalidated")
        state = (
            "invalidated_inputs"
            if changed and had_opening
            else existing.get("opening_state", "not_generated")
        )
        value = {**raw_existing, **data, "opening": opening, "opening_state": state}
        if session_plan is not None:
            # AI-drafted from the prelive chat, confirmed by the streamer (not typed by them).
            value["tonight_provenance"] = {
                "source": "prelive_ops_plan",
                "kind": "ai_drafted_user_confirmed",
                "ops_session_id": session_plan["ops_session_id"],
                "confirmed_at": session_plan["confirmed_at"],
                "notice": brand("由播伴AI助理根据对话整理、经主播确认的今晚方案，不证明已经发生。"),
            }
            # Bound to this exact plan revision: any later plan save makes it stale.
            value["session_plan"] = {**session_plan, "plan_revision": expected + 1}
        saved = {**value, "revision": expected + 1, "updated_at": now()}
        db.execute(
            "UPDATE documents SET payload=? WHERE owner=? AND kind='plan' AND id=?",
            (encode(saved), owner, key),
        )
        db.execute(
            "INSERT INTO revisions VALUES(?,?,?,?,?)",
            (owner, "plan", key, saved["revision"], encode(saved)),
        )
        if prelive_context is None:
            self.prelive.retire_stale_idle(db, owner, key, current_lease())
        return project_plan(saved, records.get("profile"))

    def preparation(self, owner, key, selected_id=None):
        try:
            return self.store.preparation(owner, key, selected_id)
        except ValueError as error:
            if str(error) == "account_not_found":
                raise ServiceError(
                    "account_not_found",
                    "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                    404,
                ) from None
            raise

    def ready(self, owner, key, request):
        expected_profile_revision = getattr(request, "expected_profile_revision", None)
        if type(expected_profile_revision) is not int or expected_profile_revision < 1:
            raise ServiceError("profile_revision_required", "请提交已确认的画像版本。")

        def snapshot(account, profile, raw_plan):
            # A prelive-ops plan is bound to optional start (one plan, one live), not to /ready.
            raw_plan = {k: v for k, v in raw_plan.items() if k != "session_plan"}
            plan = project_plan(raw_plan, profile)
            if not plan["tonight"].strip():
                raise ServiceError("plan_required", "请填写今晚准备聊什么。")
            try:
                normalize_segments(plan["segments"], has_talent=plan["has_talent"])
            except ValueError as error:
                raise ServiceError(str(error), "无才艺场次不能包含表演，请修改流程。") from None
            if (
                raw_plan.get("opening") and not opening_valid(raw_plan["opening"], profile, plan)
            ) or plan.get("opening_state", "").startswith("invalidated"):
                raise ServiceError(
                    "opening_inputs_changed", "画像或计划已变化，请重新生成开场白。", 409
                )
            session_id = hashlib.sha256(
                json.dumps([key, plan["revision"], profile["revision"]]).encode()
            ).hexdigest()[:24]
            return {
                "id": session_id,
                "account_id": key,
                "platform": account["platform"],
                "input_provenance": input_provenance(account, profile, plan),
                "state": "prepared",
                "profile_snapshot": profile,
                "persona_snapshot": profile,
                "persona_revision": profile.get("persona_revision"),
                "plan_snapshot": plan,
                "created_at": now(),
                "collection_started": False,
            }

        try:
            return self.store.create_ready_session(
                owner,
                key,
                plan_revision=request.expected_revision,
                profile_revision=expected_profile_revision,
                build=snapshot,
                bind=lambda db, session, plan: self._bind_prelive_ready(
                    db, owner, key, session, plan
                ),
            )
        except ValueError as error:
            code = str(error)
            if code == "account_not_found":
                raise ServiceError(
                    code,
                    "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                    404,
                ) from None
            if code == "profile_not_confirmed":
                raise ServiceError(code, "请先保存已确认的画像。") from None
            if code == "revision_conflict":
                raise ServiceError(code, "画像或计划已更新，请刷新后重新确认。", 409) from None
            raise

    def _bind_prelive_ready(self, db, owner, key, session, plan):
        context = plan.get("prelive_context")
        if context is not None:
            if context.get("version") != 2 or not context.get("preparation_scope_id"):
                raise DialogueError("prelive_provenance_invalid")
            lease = check_lease(self.store)
            bind_cycle_ready(
                db, owner, key, lease.epoch, context["preparation_scope_id"], session["id"]
            )

    def start_analysis(self, owner, key, *, refresh=False, trigger="manual"):
        self.require_active(owner, key)
        task_key = (owner, key)
        if task_key in self.tasks and not self.tasks[task_key].done():
            return self.store.get(owner, "job", key)
        if refresh:
            account = self.account(owner, key)
            self.store.put(owner, "cache_namespace", "current", {"id": uuid4().hex})
            self.store.put(
                owner,
                "collection",
                key,
                {
                    "cursor": 0 if account["platform"] == "douyin" else "",
                    "visible_work_ids": [],
                    "index_complete": False,
                    "comment_cursors": {},
                    "reply_cursors": {},
                    "works": 0,
                    "comments": 0,
                    "replies": 0,
                    "pages": 0,
                    "index_pages": 0,
                    "excluded_works": 0,
                    "status": "refreshing",
                },
            )
        job = self.store.put(
            owner,
            "job",
            key,
            {
                "id": uuid4().hex,
                "account_id": key,
                # The waiting page's step table and time estimate differ by platform.
                "platform": (self.store.get(owner, "account", key) or {}).get("platform"),
                "status": "running",
                "trigger": trigger,
                "phase": "公开作品与评论",
                "started_at": now(),
                "message": "正在读取公开资料，可切换页面；成功分页会保存。",
            },
        )
        # 系统帮找的账号的画像，同一主播的公开数据和 AI 结果在工作区之间复用
        # （providers.SHARED_SCOPE；主动刷新只写不读）。任务创建时带上这个设置。
        from .account_origin import is_system_pick
        from .providers import SHARED_MODEL_SCOPE, SHARED_SCOPE

        shared = None
        if is_system_pick(self.store.get(owner, "account", key)):
            shared = "write" if refresh else "read_write"
        # AI answers only while nothing of the streamer's own is in the portrait yet.
        model = shared if shared and not self._user_confirmed(owner, key) else None
        token, model_token = SHARED_SCOPE.set(shared), SHARED_MODEL_SCOPE.set(model)
        try:
            self.tasks[task_key] = self.spawn(self._run(owner, key, job["id"]), kind="analysis")
        finally:
            SHARED_MODEL_SCOPE.reset(model_token)
            SHARED_SCOPE.reset(token)
        return job

    def _track_portrait(self, owner, kind, started, current_job, **props):
        """Hook for your own metrics; does nothing by default."""

    async def _run(self, owner, key, job_id=None):
        """Staged portrait: snapshot -> quick -> deepen -> media -> deep. Stages degrade alone."""

        def current_job():
            job = self.store.get(owner, "job", key) or {}
            return job if job_id is None or job.get("id") == job_id else None

        def update(**fields):
            job = current_job()
            if job is None:
                return None
            if fields.get("stage") and fields["stage"] != job.get("stage"):
                # When each step began, for the waiting page's time estimate.
                fields["stage_times"] = {**(job.get("stage_times") or {}), fields["stage"]: now()}
            return self.store.put(owner, "job", key, {**job, **fields})

        errors = {}
        timings = {}
        started = asyncio.get_running_loop().time()

        def failure(stage, error):
            if isinstance(error, (asyncio.CancelledError, WorkspaceResetError)):
                raise error
            if not isinstance(error, ProviderError):
                # 只记错误码时看不到栈；内部日志带上栈（不上页面）。
                logging.getLogger(__name__).error(
                    "portrait stage %s failed (job %s)",
                    stage,
                    job_id,
                    exc_info=(type(error), error, error.__traceback__),
                )
            errors[stage] = (
                str(error)
                if isinstance(error, ProviderError)
                else (
                    str(error)
                    if str(error).startswith(("model_", "public_"))
                    else "processing_failed"
                )
            )
            update(stage_errors=dict(errors))

        try:
            account = self.account(owner, key)
            # Kuaishou runs the same bounded stages. The data service has no
            # Kuaishou counterpart of the account snapshot (fan distribution, index, growth,
            # word clouds, live-side profile), so that part is skipped and the first version is
            # written from the first page of works alone.
            dy = account["platform"] == "douyin"
            # Stage A: account-level snapshot and the first page of works/comments together.
            update(
                stage="snapshot",
                phase="快速认识你",
                message="正在读取粉丝画像、近期增长和最新作品。"
                if dy
                else "正在读取最新的公开作品。",
            )
            quick_budget = int(self.settings.get("portrait_quick_calls", 6))
            if dy:
                snapshot, collected = await asyncio.gather(
                    persona_sources.collect_snapshot(self.providers, owner, account),
                    self.collect(owner, key, budget=quick_budget),
                    return_exceptions=True,
                )
            else:
                # First page of works only: the first version follows straight after it.
                snapshot = {"sources": {}, "platform_unavailable": True}
                try:
                    collected = await self.collect(owner, key, budget=1)
                except (asyncio.CancelledError, WorkspaceResetError):
                    raise
                except Exception as error:
                    collected = error
            if isinstance(snapshot, BaseException):
                failure("snapshot", snapshot)
                snapshot = {"sources": {}}
            if isinstance(collected, BaseException):
                failure("first_page", collected)
            works = [e for e in self.evidence(owner, key) if e["kind"] == "work"]
            cloud_ids = [w["work_id"] for w in portrait_targets.hot(works)[:3]] if dy else []
            clouds = (
                await portrait_sources.collect_word_clouds(self.providers, owner, cloud_ids)
                if cloud_ids
                else {}
            )
            presence = None
            if dy and persona_presence.few_works(account, snapshot):
                # Homepage with few or no works: read the live-side signals too (≤2 calls).
                try:
                    presence = await persona_presence.collect(
                        self.providers, owner, account, snapshot
                    )
                except Exception as error:
                    failure("presence", error)
            self.store.put(
                owner,
                "persona-sources",
                key,
                {
                    "account_id": key,
                    "snapshot": snapshot,
                    "word_clouds": clouds,
                    **({"presence": presence} if presence else {}),
                },
            )
            timings["snapshot_seconds"] = round(asyncio.get_running_loop().time() - started, 1)
            if current_job() is None:
                return
            # Quick portrait from what is already in hand.
            update(
                stage="quick_portrait",
                phase="整理第一版画像",
                message="正在把读到的资料整理成画像。",
                timings=dict(timings),
            )
            quick_published = False
            try:
                quick_result = await self._portrait(owner, key, job_id, stage="quick")
                for item in (quick_result or {}).get("model_coverage", {}).get("passes", []):
                    if item["status"] == "failed":
                        failure("quick_portrait_" + item["name"], ProviderError(item["error"]))
                quick_published = bool(
                    analysis_state(key, current_job(), self.store.get(owner, "persona", key)).get(
                        "ready"
                    )
                )
                timings["quick_seconds"] = round(asyncio.get_running_loop().time() - started, 1)
                update(
                    timings=dict(timings), **({"quick_ready_at": now()} if quick_published else {})
                )
                if quick_published:
                    self._track_portrait(owner, "portrait_first_ready", started, current_job)
            except Exception as error:
                failure("quick_portrait", error)
            # Stage B: bounded deep read of works, comments and replies.
            update(
                stage="deepening",
                phase="继续深读作品和评论",
                message=(
                    "基础资料已保存，AI 分析这次没整理成功，继续深读后再整理。"
                    if quick_published
                    and (quick_result or {}).get("model_coverage", {}).get("status") == "failed"
                    else "第一版先保存了一部分，继续深读，把还没整理好的部分补上。"
                    if quick_published
                    and (quick_result or {}).get("model_coverage", {}).get("status") == "partial"
                    else "第一版已出，正在读更多作品和评论，画像会继续加深。"
                    if quick_published
                    else "第一版尚未整理成功，继续深读资料后再整理画像。"
                ),
            )
            remaining = int(self.settings.get("portrait_deep_calls", 100))
            per_batch = int(self.settings.get("collection_calls_per_batch", 20))
            while remaining > 0 and current_job() is not None:
                before = (self.store.get(owner, "collection", key) or {}).get("pages", 0)
                try:
                    attempted = await self.collect(owner, key, budget=min(per_batch, remaining))
                except Exception as error:
                    failure("deepening", error)
                    break
                after = (self.store.get(owner, "collection", key) or {}).get("pages", 0)
                if not attempted or after == before:
                    # Nothing left, or a whole batch failed: stop instead of retrying blindly.
                    if attempted:
                        errors.setdefault("deepening", "no_page_progress")
                        update(stage_errors=dict(errors))
                    break
                remaining -= attempted
            # Stage C: listen to and look at a few representative works.
            update(
                stage="media",
                phase="看几条代表作",
                message="正在听和看几条代表作，了解才艺、说话方式和画面。",
            )
            try:
                await self._portrait_media(owner, key)
            except Exception as error:
                failure("media", error)
            if current_job() is None:
                return
            await self._creator_data(owner, key)
            update(stage="deep_portrait", phase="补全画像", message="正在用全部资料重写画像。")
            try:
                deep_result = await self._portrait(owner, key, job_id, stage="deep")
                for item in (deep_result or {}).get("model_coverage", {}).get("passes", []):
                    if item["status"] == "failed":
                        failure("deep_portrait_" + item["name"], ProviderError(item["error"]))
            except Exception as error:
                failure("deep_portrait", error)
            timings["total_seconds"] = round(asyncio.get_running_loop().time() - started, 1)
            analysis = self.store.get(owner, "persona", key) or {}
            ready = analysis_state(key, current_job(), analysis)["ready"]
            model_status = (analysis.get("model_coverage") or {}).get("status", "failed")
            unresolved = dict(errors)
            no_works = analysis.get("material_basis") == "no_works"
            if analysis.get("stage") == "deep" and model_status in {"complete", "skipped"}:
                unresolved = {k: v for k, v in errors.items() if not k.startswith("quick_portrait")}
            if no_works:
                # Audience panels and optional live-side reads are often empty for small
                # accounts; the base portrait is still complete for what exists.
                unresolved = {
                    k: v for k, v in unresolved.items() if k not in {"presence", "deepening"}
                }
            complete = (
                ready
                and model_status in {"complete", "skipped"}
                and not unresolved
                and (no_works or not analysis.get("source_gaps"))
            )
            update(
                stage="done",
                status="complete" if complete else "partial" if ready else "failed",
                phase=(
                    "基础版画像已生成"
                    if complete and no_works
                    else "完成"
                    if complete
                    else "画像已保存，还有几项没整理好"
                    if ready
                    else "未能生成画像"
                ),
                error=None
                if ready
                else (errors.get("deep_portrait") or errors.get("quick_portrait") or "no_material"),
                model_coverage=analysis.get("model_coverage"),
                message=(
                    (
                        "主页还没有公开作品，已用主页资料和直播信息整理出基础版画像；"
                        if dy
                        # Kuaishou reads no live-side profile.
                        else "主页还没有公开作品，已用主页资料整理出基础版画像；"
                    )
                    + "首次陪跑结束后会用直播内容自动补全。"
                    if complete and no_works
                    else "画像已全部完成，已自动保存。"
                    if complete
                    else "基础资料已保存，AI 分析这次没整理成功，可以点「继续补全分析」再试。"
                    if ready and model_status == "failed"
                    else "画像已保存，还有几项没整理好，可以点「继续补全分析」补上。"
                    if ready
                    else "这次没能生成画像，已取得的资料都保留，可以继续整理。"
                ),
                timings=dict(timings),
                stage_errors=dict(errors),
                finished_at=now(),
            )
            self._track_portrait(
                owner, "portrait_full_ready", started, current_job,
                status="complete" if complete else "partial" if ready else "failed",
            )
        except asyncio.CancelledError:
            if current_job() is not None:
                update(status="paused", message="服务停止，已取得资料已保存，重启后可继续。")
            raise
        except Exception as error:
            if current_job() is None:
                return
            code = str(error) if isinstance(error, ProviderError) else "processing_failed"
            update(
                status="failed",
                error=code,
                stage_errors={**errors, "run": code},
                message="本次读取未完成，已取得资料保留，可重试继续。",
                finished_at=now(),
            )

    def data_access(self, owner, key, account):
        """What the persona uses. A connected account's creator data is used by default."""
        live = self.store.get(owner, "live-stats", key) or {}
        connections = getattr(self, "connections", None)
        state = consent = None
        try:
            view = connections.read(owner, key) if connections else None
            connection = (view or {}).get("connection") or {}
            state, consent = connection.get("state"), connection.get("creator_data")
        except Exception:
            state = None
        authorized = state == "connected" and bool(consent)
        creator = (self.store.get(owner, "creator-data", key) or {}) if authorized else {}
        if account.get("platform") != "douyin":
            # only Douyin accounts can be connected; Kuaishou says so plainly.
            return {
                "platform": account.get("platform"),
                "connection_state": None,
                "can_connect": False,
                "authorized": False,
                "consent_version": None,
                "creator_fetched_at": None,
                "creator_sessions": 0,
                "live_sessions": len(live.get("sessions") or []),
                "unlocks": [],
                "note": "快手暂不支持连接本人账号，不影响画像、陪跑和复盘；"
                "直播粉结构、打赏和活跃时段会在开播陪跑后逐步统计。",
            }
        return {
            "platform": account.get("platform"),
            "connection_state": state,
            "can_connect": bool(connections and getattr(connections, "enabled", False)),
            "authorized": authorized,
            "consent_version": (consent or {}).get("consent_version"),
            "creator_fetched_at": creator.get("fetched_at"),
            "creator_sessions": len(creator.get("sessions") or []),
            "live_sessions": len(live.get("sessions") or []),
            "unlocks": []
            if authorized
            else [
                "直播粉/视频粉占比更准",
                "打赏能力与粉丝团占比",
                "粉丝活跃时段",
                "按真实直播数据判定账号阶段",
            ],
            "note": "连接抖音账号后，更新画像时会使用你本人账号的数据；"
            "不连接也能用全部功能，这几项会在开播陪跑后逐步统计。",
        }

    def _user_confirmed(self, owner, key):
        persona = self.store.get(owner, "persona", key) or {}
        from .persona import dossier as persona_dossier

        return [
            e
            for e in persona.get("entries", [])
            if e.get("status") in {"confirmed", "rejected"} or e.get("origin") == "streamer"
        ] + persona_dossier.said_lines(persona.get("dossier"))

    async def _portrait(self, owner, key, job_id, *, stage):
        account = self.account(owner, key)
        evidence = self.evidence(owner, key)
        source_collection = self.store.get(owner, "collection", key) or {}
        source_manifest = {
            "version": 1,
            "complete": True,
            "scope": "visible_saved_collection",
            "items": [
                {"id": e["id"], "kind": e["kind"], "revision": e.get("revision")} for e in evidence
            ],
        }
        stored = self.store.get(owner, "persona-sources", key) or {}
        account = persona_sources.effective_account(account, stored.get("snapshot"))
        # D9：粉丝少于 100 时不把分布交给画像（不出人群结论）。
        panel = audience_gate.gate_panel(
            portrait_sources.audience_panel(stored.get("snapshot")), account.get("followers")
        )
        dy = account.get("platform") == "douyin"
        if not dy:
            # no platform fan statistics for Kuaishou. Say where the audience view
            # comes from instead of leaving an empty panel that looks like a failed read.
            panel = {**panel, **KS_AUDIENCE_SOURCE}
        clouds = stored.get("word_clouds") or {}
        facts = portrait_metrics.build_facts(evidence, panel, clouds)
        work_sources = stored.get("work_sources")
        if not dy:
            work_sources = work_sources or {}
        if stage == "deep" and work_sources is None:
            work_sources = await persona_sources.enrich_works(
                self.providers, owner, [e for e in evidence if e.get("kind") == "work"], account
            )
            self.store.put(owner, "persona-sources", key, {**stored, "work_sources": work_sources})
        facts += persona_sources.source_facts(stored.get("snapshot"), work_sources)
        # "No works" only when the homepage says so (or the works list was read to the end
        # without errors) — a failed works read must not turn a works account into one.
        job_errors = (self.store.get(owner, "job", key) or {}).get("stage_errors") or {}
        declared = account.get("declared_works")
        no_works = not any(e["kind"] == "work" for e in evidence) and (
            declared == 0
            or (
                declared is None
                and bool(source_collection.get("index_complete"))
                and not ({"first_page", "deepening"} & set(job_errors))
            )
        )
        presence_entries = []
        if no_works or stored.get("presence"):
            presence_entries = persona_presence.entries(
                account,
                stored.get("snapshot"),
                stored.get("presence"),
                persona_presence.companion_history(self.store, owner, key),
            )
        if not evidence and not facts and not presence_entries and not account.get("nickname"):
            raise ProviderError("no_material")
        gaps = dict(panel.get("gaps") or {})
        gaps.update(
            {
                "word_cloud_" + wid: value.get("reason")
                for wid, value in clouds.items()
                if value.get("status") != "ok"
            }
        )
        works = [e for e in evidence if e["kind"] == "work"]
        targets = portrait_targets.media_targets(works, limit=self._media_limit())
        collection = self.store.get(owner, "collection", key) or {}
        coverage = {
            "works": len(works),
            "comments": sum(e["kind"] == "comment" for e in evidence),
            "replies": sum(e["kind"] == "reply" for e in evidence),
            "media_done": sum(media_complete(e) for e in targets),
            "media_targets": len(targets),
            "declared_works": account.get("declared_works"),
            "index_complete": bool(collection.get("index_complete")),
        }
        # The streamer's own correction of the account type wins.
        prior_persona = self.store.get(owner, "persona", key) or {}
        override = prior_persona.get("account_type_override")
        # the streamer's own word on gender wins over any analysis.
        gender_override = prior_persona.get("gender_override")
        result = await persona_synthesis.synthesize(
            self.providers,
            owner,
            {
                **account,
                **({"account_type_override": override} if override else {}),
                **({"gender_override": gender_override} if gender_override else {}),
            },
            evidence,
            facts,
            panel,
            stage=stage,
            user_confirmed=self._user_confirmed(owner, key),
            sources_gaps=gaps,
            coverage=coverage,
            snapshot=stored.get("snapshot"),
            live=live_stats.summary(self.store.get(owner, "live-stats", key)),
            creator=self._creator_data_in_use(owner, key),
            presence_entries=presence_entries,
            no_works=no_works,
            work_count=sum(e["kind"] == "work" for e in evidence),
        )
        job = self.store.get(owner, "job", key) or {}
        if job.get("id") != job_id:
            return None
        result = self.freeze_analysis_evidence(
            owner,
            key,
            {
                **result,
                "source_collection_revision": source_collection.get("revision"),
                "source_manifest": source_manifest,
            },
            evidence,
        )
        result["controversy_candidates"] = [
            {
                **candidate,
                "source": {
                    "account_id": key,
                    "analysis_job_id": job_id,
                    "evidence_snapshot_id": result["evidence_snapshot_id"],
                    "source_collection_revision": result.get("source_collection_revision"),
                    "input_fingerprint": result["input_manifest"]["input_fingerprint"],
                },
            }
            for candidate in result.get("controversy_candidates", [])
        ]
        generated = {**result, "account_id": key, "analysis_job_id": job_id}
        # The streamer may edit (goal, entries, labels) or even confirm while the portrait is
        # still being written: on a concurrent save, merge again onto the newest.
        for attempt in range(4):
            if (self.store.get(owner, "job", key) or {}).get("id") != job_id:
                return None
            previous = self.store.get(owner, "persona", key) or {}
            merged = persona_store.merge_generated(previous, generated)
            # the portrait is saved and in effect as soon as it is written;
            # what the streamer edited stays theirs (merge_generated protects it).
            merged = persona_store.auto_accept(previous, merged)
            try:
                return self.store.put(
                    owner,
                    "persona",
                    key,
                    {**merged, "account_id": key, "analysis_job_id": job_id},
                    expected=previous.get("revision", 0),
                )
            except ValueError as error:
                if str(error) != "revision_conflict" or attempt == 3:
                    raise

    def _creator_provider(self):
        from .creator_data_provider import CreatorDataProvider

        return getattr(self, "creator_data", None) or CreatorDataProvider(self)

    def _creator_data_in_use(self, owner, key):
        """Stored creator data, only while the account is still connected (断开即停用)."""
        if not self._creator_provider().connected(owner, key):
            return None
        return self.store.get(owner, "creator-data", key)

    async def _creator_data(self, owner, key):
        """Refresh the streamer's own creator data whenever the account is connected.

        Connecting the Douyin account is the consent (connection consent text v2):
        no separate opt-in or switch. Not connected or disconnected → nothing runs.
        """
        provider = self._creator_provider()
        if not provider.connected(owner, key):
            return None
        works = sorted(
            (e for e in self.evidence(owner, key) if e.get("kind") == "work"),
            key=lambda e: e.get("likes") or 0,
            reverse=True,
        )
        ids = [w.get("aweme_id") or str(w["id"]).removeprefix("w-") for w in works[:2]]
        try:
            return await provider.refresh(owner, key, ids)
        except (asyncio.CancelledError, WorkspaceResetError):
            raise
        except Exception:
            return None

    def _media_limit(self):
        return max(0, min(6, int(self.settings.get("portrait_media_works", 4))))

    async def _portrait_media(self, owner, key):
        if not self.media.enabled():
            return
        works = [e for e in self.evidence(owner, key) if e["kind"] == "work"]
        for work in portrait_targets.media_targets(works, limit=self._media_limit()):
            if media_complete(work) or work.get("media_error") == "no_public_media":
                continue
            if work.get("media_attempt_count", 0) >= 2:
                continue
            work = {
                **work,
                "media_attempt_count": work.get("media_attempt_count", 0) + 1,
                "media_last_attempt_at": now(),
            }
            self.store.put(owner, "evidence:" + key, work["id"], work)
            try:
                result = await self.media.process(owner, key, work)
                self.store.put(owner, "evidence:" + key, work["id"], result)
            except (asyncio.CancelledError, WorkspaceResetError):
                raise
            except Exception as error:
                code = str(error) if isinstance(error, ProviderError) else "media_processing_failed"
                current = self.store.get(owner, "evidence:" + key, work["id"]) or work
                self.store.put(
                    owner,
                    "evidence:" + key,
                    work["id"],
                    {**current, "media_status": "failed", "media_error": code},
                )
        c = self.store.get(owner, "collection", key)
        if c:
            self._save_collection(owner, key, c)

    async def collect(self, owner, key, *, budget=None):
        account = self.account(owner, key)
        dy = account["platform"] == "douyin"
        c = self.store.get(owner, "collection", key) or {
            "cursor": 0 if dy else "",
            "index_complete": False,
            "comment_cursors": {},
            "reply_cursors": {},
            "pages": 0,
            "index_pages": 0,
            "excluded_works": 0,
        }
        c.setdefault(
            "visible_work_ids",
            [e["id"] for e in self.store.list(owner, "evidence:" + key) if e["kind"] == "work"],
        )
        c.setdefault("index_state", {})
        c.setdefault("comment_cursors", {})
        c.setdefault("reply_cursors", {})
        if budget is None:
            budget = int(self.settings.get("collection_calls_per_batch", 20))
        budget = max(1, min(100, int(budget)))
        index_cap = max(1, int(self.settings.get("portrait_index_max_pages", INDEX_MAX_PAGES)))
        blocked = set()

        def pending():
            # One page per turn across all chains. Persisted last-attempt ordering
            # also survives restart/batch boundaries; failures cannot monopolize a budget.
            result = []
            if (
                not c["index_complete"]
                and not c.get("index_capped")
                and ("index", "") not in blocked
            ):
                result.append(("index", "", c["index_state"], None, 0))
            visible = self.evidence(owner, key)
            # both platforms read the same bounded targets (hot + recent works,
            # the busiest reply chains); Kuaishou no longer waits for the whole works list.
            works = comment_targets([e for e in visible if e["kind"] == "work"])
            for rank, work in enumerate(works):
                wid = work["work_id"]
                state = c["comment_cursors"].setdefault(
                    wid,
                    {
                        "cursor": 0 if dy else "",
                        "complete": False,
                        "discovered_sequence": c.get("queue_sequence", 0),
                    },
                )
                if not state["complete"] and ("comment", wid) not in blocked:
                    result.append(("comment", wid, state, work, rank))
            for rank, comment in enumerate(
                reply_chains([e for e in visible if e["kind"] == "comment"], c["reply_cursors"])
            ):
                cid = comment["comment_id"]
                state = c["reply_cursors"].setdefault(
                    cid,
                    {
                        "cursor": 0 if dy else "",
                        "complete": False,
                        "discovered_sequence": c.get("queue_sequence", 0),
                    },
                )
                if not state["complete"] and ("reply", cid) not in blocked:
                    result.append(("reply", cid, state, comment, rank))
            return result

        budget_state = {
            "limit": budget,
            "attempted": 0,
            "attempted_by_kind": {"index": 0, "comment": 0, "reply": 0},
        }
        for _ in range(budget):
            choices = pending()
            choice = pick_next(
                [
                    {
                        "kind": kind,
                        "id": item_id,
                        "last_attempt_sequence": state.get("last_attempt_sequence", 0),
                        "discovered_sequence": state.get("discovered_sequence", 0),
                        "rank": rank,
                        "complete": False,
                        "blocked_this_batch": (kind, item_id) in blocked,
                    }
                    for kind, item_id, state, item, rank in choices
                ],
                budget_state,
            )
            if choice["chain"] is None:
                break
            kind, item_id, state, item, _ = next(
                value
                for value in choices
                if value[:2] == (choice["chain"]["kind"], choice["chain"]["id"])
            )
            budget_state["attempted"] += 1
            budget_state["attempted_by_kind"][kind] += 1
            c["batch_attempted_by_kind"] = dict(budget_state["attempted_by_kind"])
            totals = c.setdefault("attempted_pages_by_kind", {"index": 0, "comment": 0, "reply": 0})
            totals[kind] = totals.get(kind, 0) + 1
            c["collection_policy_revision"] = "portrait-bounded-v2"
            c["page_statistics_scope"] = "since_index_minimum_fair_v1"
            cursor = c["cursor"] if kind == "index" else state["cursor"]
            if kind == "index":
                operation = "dy_works" if dy else "ks_works"
                query = (
                    {
                        "sec_user_id": account["sec_uid"],
                        "max_cursor": cursor,
                        "count": 20,
                        "sort_type": 0,
                    }
                    if dy
                    else {"user_id": account["uid"], "pcursor": cursor, "sort": "latest"}
                )
            elif kind == "comment":
                operation = "dy_comments" if dy else "ks_comments"
                query = (
                    {"aweme_id": item_id, "cursor": cursor, "count": 20}
                    if dy
                    else {"photo_id": item_id, "pcursor": cursor}
                )
            else:
                operation = "dy_replies" if dy else "ks_replies"
                query = (
                    {
                        "item_id": item["work_id"],
                        "comment_id": item_id,
                        "cursor": cursor,
                        "count": 20,
                    }
                    if dy
                    else {
                        "photo_id": item["work_id"],
                        "root_comment_id": item_id,
                        "pcursor": cursor,
                        "count": 20,
                    }
                )
            c["queue_sequence"] = c.get("queue_sequence", 0) + 1
            state.update(
                attempt_count=state.get("attempt_count", 0) + 1,
                last_attempt_sequence=c["queue_sequence"],
                attempted_at=now(),
            )
            c.setdefault("last_attempt_at_by_kind", {})[kind] = state["attempted_at"]
            self._save_collection(owner, key, c)
            page_seen = set()
            page_counts = dict.fromkeys(
                (
                    "returned_items",
                    "new_items",
                    "refreshed_items",
                    "updated_items",
                    "duplicate_items",
                    "excluded_items",
                ),
                0,
            )
            try:
                try:
                    raw = await self.providers.public(owner, operation, query)
                except ProviderError as error:
                    # Interface selection list: Web works list is the index backup.
                    if not (dy and kind == "index" and str(error) == "public_unavailable"):
                        raise
                    operation = "dy_works_web"
                    query = {
                        "sec_user_id": account["sec_uid"],
                        "max_cursor": str(cursor),
                        "count": 20,
                        "filter_type": "0",
                    }
                    raw = await self.providers.public(owner, operation, query)
                if raw.get("_cached") is True:
                    c["cache_hits"] = c.get("cache_hits", 0) + 1
                data = raw.get("data")
                row_keys = (
                    {"index": ("aweme_list",), "comment": ("comments",), "reply": ("comments",)}
                    if dy
                    else {
                        "index": ("feeds",),
                        "comment": ("rootComments", "comments"),
                        "reply": ("subComments", "comments"),
                    }
                )[kind]
                if not isinstance(data, dict):
                    raise ProviderError("public_page_invalid")
                rows = next((data[k] for k in row_keys if k in data), None)
                if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                    raise ProviderError("public_page_invalid")
                cursor_key = (
                    "max_cursor" if dy and kind == "index" else ("cursor" if dy else "pcursor")
                )
                if (dy and "has_more" not in data) or (not dy and cursor_key not in data):
                    raise ProviderError("public_page_invalid")
                nxt = data.get(cursor_key)
                more = bool(data.get("has_more")) if dy else nxt not in (None, "", "no_more")
                page_counts["returned_items"] = len(rows)
                for row in rows:
                    try:
                        metadata = normalize_evidence(
                            row,
                            platform=account["platform"],
                            kind="work" if kind == "index" else kind,
                            request_context={"root_comment_id": item_id}
                            if kind == "reply"
                            else None,
                        )
                    except ValueError:
                        raise ProviderError("public_evidence_invalid") from None
                    if kind == "index":
                        author = row.get("author") or {}
                        uid = str(
                            author.get("uid")
                            or row.get("author_user_id")
                            or row.get("user_id")
                            or ""
                        )
                        if uid != account["uid"]:
                            c["excluded_works"] += 1
                            page_counts["excluded_items"] += 1
                            continue
                        wid = str(row.get("aweme_id") if dy else row.get("photo_id"))
                        if not wid or wid == "None":
                            page_counts["excluded_items"] += 1
                            continue
                        eid = "w-" + wid
                        c["visible_work_ids"] = list(dict.fromkeys(c["visible_work_ids"] + [eid]))
                        metrics = row.get("statistics") or row
                        saved = {
                            "id": eid,
                            "kind": "work",
                            "work_id": wid,
                            "account_id": key,
                            "text": row.get("desc", "") if dy else row.get("caption", ""),
                            **metadata,
                            "declared_comments": int(metrics.get("comment_count") or 0),
                            "url": (
                                "https://www.douyin.com/video/"
                                if dy
                                else "https://www.kuaishou.com/short-video/"
                            )
                            + wid,
                            "source": "public_work_text",
                            "sampled_at": raw.get("_fetched_at") or now(),
                            "media_status": "not_analyzed",
                            **(work_extras(row) if dy else ks_work_extras(row)),
                        }
                        old = self.store.get(owner, "evidence:" + key, eid)
                        if old:
                            saved.update(
                                {
                                    k: v
                                    for k, v in old.items()
                                    if k not in saved or k == "media_status"
                                }
                            )
                        self.store.put(owner, "media-source:" + key, eid, sources(row, dy))
                    else:
                        cid = str(
                            row.get("cid") or row.get("comment_id") or row.get("commentId") or ""
                        )
                        if not cid or (
                            dy
                            and kind == "comment"
                            and str(row.get("aweme_id", item_id)) != item_id
                        ):
                            page_counts["excluded_items"] += 1
                            continue
                        saved = {
                            "id": ("c-" if kind == "comment" else "r-") + cid,
                            "kind": kind,
                            "work_id": item_id if kind == "comment" else item["work_id"],
                            "account_id": key,
                            "comment_id": cid,
                            "text": row.get("text") or row.get("content") or "",
                            **metadata,
                            "url": item["url"],
                            "source": "public_comment_sample"
                            if kind == "comment"
                            else "public_comment_reply",
                            "sampled_at": raw.get("_fetched_at") or now(),
                            **(
                                comment_extras(row, account["uid"])
                                if dy
                                else ks_comment_extras(row, account["uid"])
                            ),
                        }
                        if kind == "comment":
                            saved["reply_count"] = int(
                                row.get("reply_comment_total") or row.get("subCommentCount") or 0
                            )
                    if saved["id"] in page_seen:
                        page_counts["duplicate_items"] += 1
                        continue
                    page_seen.add(saved["id"])
                    previous = self.store.get(owner, "evidence:" + key, saved["id"])
                    if previous:
                        page_counts["refreshed_items"] += 1
                        ignored = {"revision", "updated_at", "sampled_at"}
                        before = {
                            field: value
                            for field, value in previous.items()
                            if field not in ignored
                        }
                        after = {
                            field: value for field, value in saved.items() if field not in ignored
                        }
                        if before != after:
                            page_counts["updated_items"] += 1
                    else:
                        page_counts["new_items"] += 1
                    self.store.put(owner, "evidence:" + key, saved["id"], saved)
                if more and (not rows or nxt in (None, cursor)):
                    raise ProviderError("empty_or_repeated_cursor")
                state.pop("stop_reason", None)
                state.pop("failed_in_row", None)
                if kind == "index":
                    c.update(cursor=nxt, index_complete=not more)
                    c.pop("index_stop_reason", None)
                else:
                    pages_read = state.get("pages", 0) + 1
                    # Kuaishou is bounded too, no more 10**9 pages.
                    comment_pages = COMMENT_PAGES_PER_WORK if dy else KS_COMMENT_PAGES_PER_WORK
                    page_cap = comment_pages if kind == "comment" else 1
                    state.update(
                        cursor=nxt,
                        pages=pages_read,
                        complete=not more or pages_read >= page_cap,
                        capped=bool(more and pages_read >= page_cap),
                    )
                c["pages"] += 1
                if kind == "index" and type(c.get("index_pages")) is int:
                    c["index_pages"] += 1
                if kind == "index" and more and c.get("index_pages", 0) >= index_cap:
                    c["index_capped"] = True
                returned = c.setdefault(
                    "returned_items_by_kind", {"index": 0, "comment": 0, "reply": 0}
                )
                returned[kind] = returned.get(kind, 0) + len(rows)
                successes = c.setdefault(
                    "successful_pages_by_kind", {"index": 0, "comment": 0, "reply": 0}
                )
                successes[kind] = successes.get(kind, 0) + 1
            except ProviderError as error:
                failures = c.setdefault(
                    "failed_pages_by_kind", {"index": 0, "comment": 0, "reply": 0}
                )
                failures[kind] = failures.get(kind, 0) + 1
                state["stop_reason"] = str(error)
                if kind != "index":
                    # a comment/reply chain that fails twice in a row (deleted
                    # comment, closed work) is finished with its reason instead of holding a
                    # place and keeping comments_complete false forever.
                    state["failed_in_row"] = state.get("failed_in_row", 0) + 1
                    if state["failed_in_row"] >= 2:
                        state["complete"] = True
                if str(error) in ("public_page_invalid", "empty_or_repeated_cursor"):
                    invalidate = getattr(self.providers, "invalidate_public_cache", None)
                    if invalidate:
                        invalidate(owner, operation, query)
                if kind == "index":
                    c["index_stop_reason"] = str(error)
                blocked.add((kind, item_id))
            cumulative = c.setdefault("page_outcomes_by_kind", {}).setdefault(
                kind, dict.fromkeys(page_counts, 0)
            )
            for field, count in page_counts.items():
                cumulative[field] = cumulative.get(field, 0) + count
            self._save_collection(owner, key, c)
        visible = self.evidence(owner, key)
        works = comment_targets([e for e in visible if e["kind"] == "work"])
        replies = reply_chains([e for e in visible if e["kind"] == "comment"], c["reply_cursors"])
        attempted_total = budget_state["attempted"]
        c["comments_complete"] = all(
            c["comment_cursors"].get(w["work_id"], {}).get("complete") for w in works
        ) and all(c["reply_cursors"].get(e["comment_id"], {}).get("complete") for e in replies)
        self._save_collection(owner, key, c)
        return attempted_total

    async def opening(self, owner, key):
        account = self.account(owner, key)
        plan = self.plan(owner, key)
        profile = self.store.get(owner, "persona", key)
        if not profile:
            raise ServiceError("profile_required", "请先保存已确认画像。")
        if not plan["tonight"].strip():
            raise ServiceError("plan_required", "请先填写并保存今晚内容。")
        refs = ["profile-" + str(profile["revision"]), "plan-" + str(plan["revision"])]
        output = await self.providers.model_json(
            owner,
            Opening,
            instruction="为娱乐直播写一段简短中文开场白，语气严格依照本场tone。参考已确认画像、才艺与今晚方案意图；tonight和tonight_provenance只是待执行计划，不能证明主播经历过、已经会或已经承诺相关内容。不发明亲身经历、才艺或时间承诺。资料由工作区用户提供，不代表主播本人意见、平台身份认证或创作者授权；input_provenance含历史模拟来源时，不得将其写成作者已说过或亲身经历。无才艺不提出唱歌等演出。使用review_focuses中的用户确认重点但不保证效果。不要把计划外的承诺加入。返回text与evidence_ids。",
            context={
                "profile": persona_inputs(profile),
                "plan": model_plan(plan_inputs(plan)),
                "input_provenance": input_provenance(account, profile, plan),
            },
            evidence_ids=refs,
            revision="entertainment-opening-v3",
        )
        current_profile = self.store.get(owner, "persona", key)
        current_plan = self.plan(owner, key)
        if current_profile["revision"] != profile["revision"] or fingerprint(
            plan_inputs(current_plan)
        ) != fingerprint(plan_inputs(plan)):
            raise ServiceError(
                "opening_inputs_changed", "生成期间画像或计划已变化，请重新生成。", 409
            )
        opening = {
            **output,
            "model": "deepseek-flash",
            "created_at": now(),
            "input_binding": opening_binding(profile, plan),
        }
        try:
            saved, current_profile = self.store.put_plan_opening(
                owner,
                key,
                plan_revision=plan["revision"],
                profile_revision=profile["revision"],
                opening=opening,
            )
        except ValueError:
            raise ServiceError(
                "opening_inputs_changed", "生成期间画像或计划已变化，请重新生成。", 409
            ) from None
        return project_plan(saved, current_profile)

    def _save_collection(self, owner, key, c):
        return self.store.put(owner, "collection", key, self._collection_projection(owner, key, c))

    def _collection_projection(self, owner, key, c):
        c = dict(c)
        evidence = self.store.list(owner, "evidence:" + key)
        if "visible_work_ids" in c:
            evidence = self._visible(evidence, c["visible_work_ids"])
        works = sorted(
            [e for e in evidence if e["kind"] == "work"],
            key=evidence_order,
        )
        account = self.store.get(owner, "account", key) or {}
        # Kuaishou uses the same bounded portrait targets as Douyin.
        portrait = account.get("platform") in ("douyin", "kuaishou")
        if portrait:
            media_targets = {
                e["id"]: e for e in portrait_targets.media_targets(works, limit=self._media_limit())
            }
        else:
            recent = sorted(works, key=lambda e: e.get("created_at") or "", reverse=True)[:10]
            media_targets = {e["id"]: e for e in works[:50] + recent}
        c.update(
            {
                "works": sum(e["kind"] == "work" for e in evidence),
                "comments": sum(e["kind"] == "comment" for e in evidence),
                "replies": sum(e["kind"] == "reply" for e in evidence),
                "status": "collected",
                "scope_notice": "公开可见样本；未提供音画的作品仅分析文字，不代表全量粉丝。",
                "ranking_label": (
                    ("已读作品内按点赞排序" if portrait else "可见集合内点赞前50")
                    if works
                    else "当前未读到可见作品"
                )
                if c.get("index_complete")
                else "已取得作品高赞候选（索引未遍历完）",
                "media_analyzed": sum(media_complete(e) for e in media_targets.values()),
                "asr_completed": sum(
                    e.get("asr_status") == "success" for e in media_targets.values()
                ),
                "visual_completed": sum(visual_complete(e) for e in media_targets.values()),
                "audio_complete_count": sum(audio_complete(e) for e in media_targets.values()),
                "audio_pending_count": sum(not audio_complete(e) for e in media_targets.values()),
                "visual_pending_count": sum(not visual_complete(e) for e in media_targets.values()),
                "media_target_count": len(media_targets),
                "media_pending_count": sum(not media_complete(e) for e in media_targets.values()),
                "media_scope": "最热2条、最新1条与不同类型的代表作"
                if portrait
                else "高赞50候选与近期10条去重，索引未完成时名单会更新",
                "branches": {
                    "index": "complete" if c.get("index_complete") else "partial",
                    "comments": "complete" if c.get("comments_complete") else "partial",
                    "media": "complete"
                    if media_targets and all(media_complete(e) for e in media_targets.values())
                    else "partial",
                },
            }
        )
        return c

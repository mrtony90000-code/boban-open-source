"""Logical live sessions with finite, owned capture windows."""

import asyncio
import collections
import hashlib
import logging
import math
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from .brand import brand
from . import account_origin, live_channel, live_online_stats, live_tone
from .live_lifecycle import (
    PROTECTION_SECONDS,
    WINDOW_REASONS,
    operation_seconds,
    session_deadline,
    session_end_reason,
    session_open,
)
from .live_operator import OperatorStore
from .live_store import LiveStore
from .owned_process import shutdown_lease
from .provenance import input_provenance
from .service import ServiceError
from .store import now
from .workspace_reset import (
    WorkspaceResetError,
    bind_lease,
    capture_lease,
    check_lease,
    current_lease,
)

ACTIVE = {"connecting", "running", "reconnecting"}
# Same value as live_providers.NO_LIVE_RECORD (not imported: this module stays provider-free).
NO_LIVE_RECORD = "no_live_record"


def start_lookup():
    """Marks a live start's own room lookup (only it retries a slow Kuaishou
    live-info call). Imported lazily: this module stays provider-free."""
    from .live_providers import start_lookup as marker

    return marker()


# How many such answers in a row a reconnect needs before it ends a session as offline.
NO_RECORD_ANSWERS = 2
# Two such answers count as "in a row" only this far apart (wall clock: the count is shared
# by workers): at least the wait below (never two back-to-back lookups), and at most the
# window (an old answer from an outage that already passed does not count).
NO_RECORD_MIN_GAP_SECONDS = 1.0
NO_RECORD_WINDOW_SECONDS = 300.0
CAPTURE_KINDS = frozenset({"live_media_open", "live_media_read", "live_media_process"})
# Host voiceprint persistence: at most this often during a session, and once at its end.
VOICEPRINT_SAVE_SECONDS = 120

log = logging.getLogger(__name__)
# (key, repr(raw value)) already warned by LiveController.setting_number_clamped.
_SETTING_WARNED = set()
_ABSENT = object()


class SessionRegistry:
    """Registry view handed to one session's capture: every resource kind is tagged
    ``kind@sid`` so the capture fence is per session, not per workspace owner.

    Parallel sessions of one owner (two pages, e.g. a PK page and another anchor) must
    not wait for, or be stopped by, each other's media resources. An untagged capture
    resource (unknown session) still fences every session of its owner.
    """

    def __init__(self, registry, sid):
        self._registry, self._sid = registry, sid

    def tag(self, kind):
        return f"{kind}@{self._sid}"

    _kind = tag

    def run_thread(self, fn, *args, stop=None, kind="worker"):
        return self._registry.run_thread(fn, *args, stop=stop, kind=self._kind(kind))

    def track_task(self, task, lease=None, *, kind="task", stop=None):
        return self._registry.track_task(task, lease, kind=self._kind(kind), stop=stop)

    def track_resource(self, lease, *, kind, stop, done):
        return self._registry.track_resource(lease, kind=self._kind(kind), stop=stop, done=done)

    def __getattr__(self, name):
        return getattr(self._registry, name)


def finite_metric_fields(value):
    """Do not persist NaN/Infinity from malformed provider statistics."""
    if isinstance(value, dict):
        return {key: finite_metric_fields(item) for key, item in value.items()}
    if isinstance(value, list):
        return [finite_metric_fields(item) for item in value]
    if type(value) is float and not math.isfinite(value):
        return None
    return value


def online_metric(value):
    """Keep original display text, but never present invalid numeric data as known."""
    if not isinstance(value, dict) or not value:
        return None
    result = finite_metric_fields(value)
    number = value.get("value")
    invalid = number is not None and not (
        type(number) in (int, float)
        and 0 <= number <= live_online_stats.MAX_ONLINE_VALUE
        and math.isfinite(number)
    )
    text = value.get("text")
    if isinstance(text, str) and text.strip():
        try:
            numeric_text = float(text)
        except (ValueError, OverflowError):
            pass  # A platform abbreviation is display text, never a numeric sample.
        else:
            invalid = invalid or not (
                math.isfinite(numeric_text)
                and 0 <= numeric_text <= live_online_stats.MAX_ONLINE_VALUE
            )
    if invalid:
        result.update(value=None, text=None, raw=None, stale=True)
    else:
        result["stale"] = bool(value.get("stale"))
        if number is None and not (isinstance(text, str) and text.strip()):
            result["stale"] = True
    return result


def pk_resume_fresh(stored, now_ms):
    """A stored PK state still worth carrying over a new events connection."""
    from .live_pk import RESUME_LINK_SECONDS, RESUME_MARGIN_SECONDS

    ends, punish = stored.get("ends_ms"), stored.get("punish_s") or 0
    if stored.get("phase") in ("battle", "punish") and isinstance(ends, (int, float)):
        extra = punish if stored.get("phase") == "battle" else 0
        return now_ms < ends + (extra + RESUME_MARGIN_SECONDS) * 1000
    try:
        at = datetime.fromisoformat(str(stored.get("at"))).timestamp() * 1000
    except ValueError:
        return False
    return now_ms - at < RESUME_LINK_SECONDS * 1000


def stream_identity(url):
    """A play address without its signature: Douyin re-signs the same stream on
    every lookup, so two rounds of one stream share scheme, host and path."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


class LiveController:
    # P2 roles (set per instance in __init__; class defaults keep bare test doubles working).
    workers = None
    worker = None

    def __init__(self, service, *, provider=None):
        from .live_providers import connector

        self.service, self.settings = service, service.settings
        self.store = LiveStore(service.store)
        self.operator = OperatorStore(service.store)
        self.provider = provider or connector(
            self.settings, service.store.root, store=service.store
        )
        self.tasks, self.stops, self.locks, self.resolved = {}, {}, {}, {}
        # (owner, account) -> (monotonic, room_id) of the last 1-call status check
        # that saw the already resolved room still live (reconnects reuse its pull address).
        self.room_confirmed = {}
        # (owner, sid) -> the epoch launched on a reused room: if that epoch fails, the next
        # attempt does the full lookup (a reused address is retried at most once in a row).
        self.reused_epochs = {}
        # (owner, sid) -> the latest epoch whose sound/picture really became ready; survives
        # the run loop's media_available=False before a renewal.
        self.played_epochs = {}
        self.insider_cache = {}
        self.on_air_locks = {}
        self.staff_state = {}
        self.gift_auths = {}  # (owner, sid) -> live_gift_auth.OwnerGiftAuth (no plaintext)
        self.gift_auth_listener = False
        self.cancel_requests = {}
        self.draining = {}
        self.diagnostic_seen = {}
        self.speakers = {}
        # 方案 B: (owner, sid) -> {"epoch", "hls", "flv", "expires_at", "tier"} of the running
        # epoch, and how often the page reported that playing them directly failed.
        self.direct_media = {}
        self.direct_failures = {}
        self.direct_failed_urls = {}  # (owner, sid) -> addresses that failed (never re-served)
        # direct-play outcomes since start, (outcome, reason, browser, engine) ->
        # count. Internal only (logs/ops); never shown to the page.
        self.direct_play_stats = collections.Counter()
        self.direct_reported = set()  # (owner, sid, epoch, source_id): one success each
        self.capture_overrides = {}  # (owner, sid) -> "standby" after an audio-mode fallback
        self.media_switches = {}  # (owner, sid) -> epoch whose audio-only capture must restart
        self.audio_only_epochs = {}  # (owner, sid) -> epoch that really captures audio only
        self.profile_checks = {}  # (owner, sid) -> monotonic time of the last pending check
        self.plan_attached = {}  # (owner, sid) -> session value with the auto plan (今晚卡)
        # ux-tech: (owner, sid) -> monotonic time a page last read this session. A
        # session nobody has looked at for live_unattended_stop_minutes (default 0 = off)
        # ends by itself
        # (reason "unattended"), so a page that lost it (closed, or its browser switched
        # workspace) does not hold a slot and AI quota until the two-hour protection.
        self.viewed = {}
        from .live_voiceprint import VoiceprintVault

        # Encrypted host voiceprints across sessions; None = in-memory only (no key).
        self.voiceprints = VoiceprintVault.from_settings(service.store, self.settings)
        self.voiceprint_locks = {}
        from .advice import AdviceController

        self.advice = AdviceController(self)
        # 第二阶段: with live_workers_enabled the controller process gets a
        # live_workers.WorkerDispatch here and runs no session itself; a worker process gets
        # a live_workers.WorkerRuntime. Both stay None in the single-process default.
        self.workers = None
        self.worker = None
        self.worker_terms = {}  # worker: (owner, sid) -> term of the assignment it holds
        self.worker_busy = set()  # worker: (owner, sid) with a reconnect in progress
        self.releasing = set()  # worker: release tasks started from synchronous code
        self.moved_keys = set()  # worker: run loops that found their session moved
        # worker: (owner, sid) -> term of a session this worker just ended; its own last writes
        # (stop's cleanup marks) still pass the holder check until the controller closes it.
        self.worker_closing = {}
        # worker, P2 rolling handover: (owner, sid) -> interaction handshake prepared before a
        # planned move (live_providers.prepare_events); used by the first connection after it.
        self.prepared_events = {}
        # worker: (owner, sid) -> timing of a move into this worker (epoch bump to connected).
        self.handover_marks = {}
        # Read the server-wide cap once at startup so a bad value warns right after a restart.
        self.global_capture_limit()

    def diagnostic(self, owner, attempt_id, *, error=None, **event):
        """Best effort after initial attempt creation; logging cannot fail capture."""
        if not attempt_id:
            return
        try:
            if error is not None:
                from .live_diagnostics import error_fields

                event.update(error_fields(error, stage=event.get("stage", "session")))
                event.setdefault("primary", True)
            self.store.diagnostic_append(owner, attempt_id, [event], origin="server")
        except Exception:
            pass

    def set_attempt_state(self, owner, attempt_id, **state):
        if not attempt_id:
            return
        try:
            self.store.attempt_update(owner, attempt_id, **state)
        except Exception:
            pass

    def session_diagnostic(self, owner, sid, **event):
        try:
            value = self.require(owner, sid)
            self.diagnostic(
                owner, value.get("start_attempt_id"), capture_epoch=value["epoch"], **event
            )
        except Exception:
            pass

    def enabled(self):
        if not self.settings.get("live_enabled", False):
            raise ServiceError("live_disabled", "当前暂不能开始陪跑。", 409)

    def asr_availability(self):
        available = bool(self.settings.get("live_asr_enabled", True))
        return {
            "asr_available": available,
            "asr_unavailable_reason": None
            if available
            else "语音转文字暂不可用；仍可查看实际接收到的画面和互动。",
        }

    def require(self, owner, sid):
        value = self.store.get(owner, sid)
        if not value:
            raise ServiceError(
                "live_not_found",
                "这一场已经找不到了。请刷新页面；如果正在直播，重新点「开始陪跑」。",
                404,
            )
        self.service.account(owner, value["account_id"])
        return value

    @staticmethod
    def public_room(room):
        return {
            "id": str(room.get("room_id") or ""),
            "web_rid": str(room.get("web_rid") or ""),
            "url": room.get("public_url"),
            "title": room.get("title", ""),
            "owner_nickname": room.get("nickname", ""),
            "platform": room.get("platform"),
            "account_uid": str(room.get("account_uid") or ""),
            "status": room.get("status", "unknown"),
        }

    def events_supported(self, room):
        """Interaction events come from the connected live provider."""
        platform = (room or {}).get("platform")
        known = getattr(self.provider, "event_platforms", None)
        return bool(platform) and (known is None or platform in known)

    def capabilities(self, room, *, owner=None, account_id=None):
        return {
            "events": "available" if self.events_supported(room) else "not_connected",
            "online": "observed" if room.get("online") else "awaiting_data",
            "asr": "cloud" if self.asr_availability()["asr_available"] else "unavailable",
            "gift_revenue": "not_verified",
            "gift": self.gift_capability(
                room,
                eligible=self.owner_login_eligible(owner, account_id, room),
                kuaishou_events=self.events_supported(room),
            ),
            "advice": "ai_text_context",
        }

    @staticmethod
    def gift_capability(room, feed=None, *, eligible=False, kuaishou_events=False):
        """How complete the gift feed is (T3 如实显示); see live_gift_auth.gift_capability.
        ``kuaishou_events``: the Kuaishou interaction stream is switched on (events_supported)."""
        from .live_gift_auth import gift_capability

        if (room or {}).get("platform") == "kuaishou" and kuaishou_events:
            # 快手网页互动：礼物随公开互动到达；价格按快手礼物面板标价（快币），背包、粉丝团等
            # 礼物不在面板里，价值未知（不是 0）。
            return {
                "status": "partial",
                "reason": "kuaishou_web_gifts",
                "message": "快手礼物来自直播间公开互动，金额按礼物标价（快币）估算；"
                "部分礼物（背包、粉丝团等）价值暂时未知。",
            }

        return gift_capability(room, feed, eligible=eligible)

    def owner_gift_auth(self, owner, sid, account_id):
        """The handle for the account's own login, or None. It holds no login itself."""
        from .live_gift_auth import OwnerGiftAuth
        from .live_login import login_choice

        uid = login_choice(self.service, self.settings, owner, account_id)
        if uid is None:
            return None
        connections = self.service.connections
        if not self.gift_auth_listener:
            connections.disconnect_listeners.append(self.owner_disconnected)
            self.gift_auth_listener = True
        key = owner, sid
        current = self.gift_auths.get(key)
        if (
            current is None
            or current.revoked
            or current.account_id != account_id
            or current.account_uid != uid
        ):
            current = self.gift_auths[key] = OwnerGiftAuth(connections, owner, account_id, uid)
        else:
            current.refresh()  # an expired login stays expired until a reconnect
        return current

    def login_status(self, owner, sid, value):
        """``session.login`` (登录有效性): valid / expired / unchecked / none."""
        from .live_login import login_view

        if (value.get("room") or {}).get("platform") != "douyin":
            return login_view(None, False)
        auth = self.gift_auths.get((owner, sid))
        if auth is not None and not auth.revoked:
            # Follow a reconnect (expired → usable again) or an expiry found elsewhere.
            auth.refresh()
            return login_view(auth, True)
        return login_view(
            None,
            self.owner_login_eligible(owner, value.get("account_id"), value.get("room")),
        )

    async def check_session_login(self, owner, sid):
        """登录有效性定时检查 for one session (read only; never raises)."""
        from .live_login import check_login

        auth = self.gift_auths.get((owner, sid))
        connections = getattr(self.service, "connections", None)
        if auth is None or connections is None:
            return None
        return await check_login(auth, connections, self.service.store)

    def with_gift_auth(self, owner, sid, value, room):
        """``room`` for one events connection, plus the session's OwnerGiftAuth handle.

        The handle (not a credential) lives only on this in-memory copy; ``room`` itself is
        never stored. Kuaishou or no connection service → the room unchanged (anonymous).
        """
        if room.get("platform") != "douyin":
            return room
        auth = self.owner_gift_auth(owner, sid, value["account_id"])
        return {**room, "_gift_auth": auth} if auth is not None else room

    def owner_disconnected(self, owner, account_id):
        """Connection service hook: a login was disconnected → stop using it now."""
        for (auth_owner, _sid), auth in list(self.gift_auths.items()):
            if auth_owner == owner and auth.account_id == account_id:
                auth.revoke()

    def owner_login_eligible(self, owner, account_id, room):
        if owner is None or account_id is None or (room or {}).get("platform") != "douyin":
            return False
        from .live_login import login_choice

        try:
            return login_choice(self.service, self.settings, owner, account_id) is not None
        except Exception:
            return False

    async def resolve(self, owner, account):
        self.enabled()
        bound = self.service.account(owner, account)
        room = await self.provider.resolve(bound)
        if str(room.get("account_uid")) != str(bound["uid"]):
            raise ServiceError(
                "live_identity_mismatch", "直播间与当前账号不匹配，已拒绝接入。", 409
            )
        self.resolved[(owner, account)] = (time.monotonic(), room)
        return {
            "room": self.public_room(room),
            "live": room.get("status") == "live",
            "online": self.online(room.get("online")) if room.get("online") else None,
            "capabilities": self.capabilities(room, owner=owner, account_id=account),
        }

    # 「今晚」首页（G7）：查「现在开播了吗」。一分钟内查过就用上次结果，刷新、多开标签页
    # 都不重复花数据服务额度；陪跑开始时 15 秒内的结果也直接复用（见 start）。
    ON_AIR_FRESH_SECONDS = 60
    START_REUSE_SECONDS = 15

    def start_reuse_seconds(self, room):
        """How old a looked-up room may be for a live start to use it without a new lookup.
        A room the 试看 start has just verified (owner = this account, room says live) is
        reused for up to a minute, like 「现在开播了吗」 (P2 收尾 开场调用预算)."""
        if isinstance(room, dict) and room.get("prepared_by") == "trial_start":
            return self.ON_AIR_FRESH_SECONDS
        return self.START_REUSE_SECONDS

    async def on_air(self, owner, account):
        self.enabled()
        self.service.account(owner, account)
        key = (owner, account)

        def fresh():
            cached = self.resolved.get(key)
            if cached and time.monotonic() - cached[0] <= self.ON_AIR_FRESH_SECONDS:
                return cached
            return None

        cached = fresh()
        if cached is None:
            async with self.on_air_locks.setdefault(key, asyncio.Lock()):
                cached = fresh()
                if cached is None:
                    try:
                        with start_lookup():  # a start may retry once
                            await asyncio.wait_for(
                                self.resolve(owner, account),
                                timeout=self.start_resolve_timeout(),
                            )
                    except TimeoutError:
                        raise ServiceError(
                            "live_resolve_timeout",
                            "查询直播间状态暂时没有结果，稍后会再查一次。",
                            504,
                        ) from None
                    cached = self.resolved[key]
        at, room = cached
        return {
            "account_id": account,
            "live": room.get("status") == "live",
            "status": room.get("status", "unknown"),
            "checked_seconds_ago": max(0, int(time.monotonic() - at)),
        }

    def tonight(self, owner, account):
        """「今晚」首页的陪跑部分：有没有正在陪跑的一场（只读本地，不调用外部服务）。"""
        self.service.account(owner, account)
        value = self.store.latest(owner, account)
        # 「停止中」也算还在进行（和前端 isLiveActive 一致）：首页显示「回到陪跑」。
        in_progress = ACTIVE | {"stopping", "starting"}
        active = value if value and value.get("status") in in_progress else None
        return {
            "enabled": bool(self.settings.get("live_enabled", False)),
            "session": {
                "id": active["id"],
                "status": active["status"],
                "started_at": active.get("started_at"),
            }
            if active
            else None,
        }

    def view(
        self,
        owner,
        sid,
        after=0,
        *,
        lite=False,
        known=None,
        advice_known=None,
        transcript_cursor=None,
        reply_after=0,
    ):
        value = self.require(owner, sid)
        tseq_after = live_channel.parse_transcript_cursor(transcript_cursor) if lite else None
        if tseq_after is not None and tseq_after > value.get("transcript_seq", 0):
            tseq_after = None  # a cursor from another session: answer in full instead
        # Even with advice off, an open page switches the session to a ready portrait (D8).
        value = self.upgrade_pending_profile(owner, sid, value) or value
        events = self.store.page(owner, sid, after)
        public = dict(value)
        view_at = now()
        public.pop("online_stats", None)
        # only the streamer's view. Older rows may carry
        # viewer_role="companion"; it is not shown any more (every session is the streamer's).
        public.pop("viewer_role", None)
        summary_at = (
            min(datetime.fromisoformat(view_at), session_deadline(value)).isoformat()
            if value["status"] in ACTIVE
            else view_at
        )
        public["online_average"] = live_online_stats.summarize(
            value.get("online_stats"), summary_at, active=value["status"] in ACTIVE
        )
        public["capabilities"] = {
            **public.get("capabilities", {}),
            "asr": "cloud" if self.asr_availability()["asr_available"] else "unavailable",
            "gift": self.gift_capability(
                value.get("room"),
                value.get("gift_feed"),
                # Only needed before the events branch reported its feed (one DB read).
                eligible=not value.get("gift_feed")
                and self.owner_login_eligible(owner, value.get("account_id"), value.get("room")),
                kuaishou_events=self.events_supported(value.get("room")),
            ),
        }
        public["viewer_roles"] = self.viewer_roles(owner, sid, value)
        # B-4: one audio status, from received transcripts, for the lights and the notice.
        public["audio_status"] = live_channel.audio_status(
            value,
            view_at,
            fresh_seconds=self.setting_number("live_audio_fresh_seconds", 60, 20, 600),
            asr_available=self.asr_availability()["asr_available"],
        )
        if "asr" in (public.get("connections") or {}):
            public["connections"] = {
                **public["connections"],
                "asr": live_channel.unified_asr_connection(
                    public["connections"]["asr"], public["audio_status"]
                ),
            }
        public["login"] = self.login_status(owner, sid, value)
        if value.get("profile_pending") or (value.get("profile_snapshot") or {}).get(
            "profile_pending"
        ):
            job = self.service.store.get(owner, "job", value.get("account_id")) or {}
            public["profile_job_running"] = job.get("status") in {"running", "queued", "pending"}
            # 决定 4：完整画像还要多久（典型秒数，页面取整到分钟），不是承诺。
            if public["profile_job_running"]:
                try:
                    from .analysis_progress import view as progress_view

                    public["profile_job_remaining_seconds"] = progress_view(job, {}).get(
                        "remaining_seconds"
                    )
                except Exception:  # noqa: BLE001 - an estimate never breaks the live view
                    public["profile_job_remaining_seconds"] = None
        public["media_url"] = (
            f"/api/entertainment/live/{sid}/media/index.m3u8?epoch={value['epoch']}"
            if value.get("media_available") and value["status"] in ACTIVE
            else None
        )
        if value["status"] in ACTIVE:
            public.update(self.route_fields(owner, sid))
            # the page listens on the doorbell only where one rings for it: on the
            # session's worker (direct route) or on a single process. Absent otherwise.
            from . import live_doorbell

            if live_doorbell.enabled(self.settings) and (
                "route_base" in public or (self.workers is None and self.worker is None)
            ):
                public["doorbell"] = True
        if self.direct_play_enabled() and value["status"] in ACTIVE:
            # the page mounts its player as soon as the session runs and tries
            # the direct picture on its own, without waiting for the server picture. The key
            # is absent while direct play is switched off (unchanged payload).
            public["direct_play"] = True
        online = dict(public.get("online") or {})
        if online.get("observed_at"):
            age = (
                datetime.fromisoformat(view_at) - datetime.fromisoformat(online["observed_at"])
            ).total_seconds()
            online["stale"] = (
                bool(online.get("stale"))
                # Shown number: at most 120 s old even if the poll interval is raised.
                or age >= min(self.online_freshness_seconds(), 120)
                or value["status"] not in ACTIVE
            )
        public["online"] = online or None
        result = {
            "session": public,
            "preparation": self.service.preparation(owner, value["account_id"]),
            "events": events,
            "transcripts": self.store.transcripts_since(owner, sid, after, tseq_after=tseq_after)
            if lite and (after > 0 or tseq_after is not None)
            else self.store.transcripts(owner, sid, limit=200),
            "cursor": events[-1]["seq"] if events else after,
            "enabled": bool(self.settings.get("live_enabled", False)),
            **self.asr_availability(),
            "advice": self.advice.view(owner, sid),
            "operator_state": self.operator.view(owner, sid),
            # L-6: the page measures its clock offset against this (timer on server time).
            "server_now": view_at,
        }
        # 线 0 滚动流：回复卡列表单独下发，按 reply_after 增量（不在 advice 块里）。只在
        # settings advice_v2_reply_mode="stream" 时给：页面看到这个字段才换成滚动流界面，
        # 所以出卡和界面由同一个开关一起打开、一起回退。
        if self.settings.get("advice_v2_reply_mode") == "stream":
            result["reply_cards"] = self.advice.store.replies(owner, sid, reply_after)
        # B-5: delta form for the 1.5-second poll (only with lite=1; old pages unchanged).
        if not lite:
            return result
        return live_channel.slim(
            result,
            after,
            known,
            advice_known,
            tseq_after,
            transcript_seq=value.get("transcript_seq", 0),
        )

    def insiders(self, owner, account_id, *, fresh=False):
        """The account's 自己人 marks, cached briefly for the per-event path."""
        from .live_staff import Insiders

        key = (owner, account_id)
        cached = self.insider_cache.get(key)
        if not fresh and cached and time.monotonic() - cached[0] < 15:
            return cached[1]
        value = Insiders(self.service.store).read(owner, account_id)
        self.insider_cache[key] = (time.monotonic(), value)
        while len(self.insider_cache) > 256:
            self.insider_cache.pop(next(iter(self.insider_cache)))
        return value

    def mark_insider(self, owner, account_id, author_id, *, insider, nickname=None):
        from .live_staff import Insiders

        self.service.account(owner, account_id)  # 404 for an unknown account
        try:
            result = Insiders(self.service.store).mark(
                owner, account_id, author_id, insider=insider, nickname=nickname
            )
        except LookupError:
            raise ServiceError(
                "account_not_found",
                "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                404,
            ) from None
        except ValueError as error:
            message = (
                "自己人最多标记 500 位，请先取消一些。"
                if str(error) == "insider_limit"
                else "这位观众不能标记（没有平台账号编号）。"
            )
            raise ServiceError(str(error), message, 422) from None
        self.insider_cache.pop((owner, account_id), None)
        return result

    def advice_style(self, owner, account_id):
        """the account's 建议风格 note ({"style": str, "max_length": n})."""
        from .advice_r5 import STYLE_KIND, STYLE_MAX

        self.service.account(owner, account_id)  # 404 for an unknown account
        doc = self.service.store.get(owner, STYLE_KIND, account_id) or {}
        return {"style": str(doc.get("style") or ""), "max_length": STYLE_MAX}

    def set_advice_style(self, owner, account_id, style):
        """Saved per account; the next card reads it (a running session included)."""
        from .advice_r5 import STYLE_KIND, clean_style

        self.service.account(owner, account_id)
        self.service.store.put(owner, STYLE_KIND, account_id, {"style": clean_style(style)})
        return self.advice_style(owner, account_id)

    def list_insiders(self, owner, account_id):
        from .live_staff import Insiders

        self.service.account(owner, account_id)
        return Insiders(self.service.store).public(owner, account_id)

    def viewer_roles(self, owner, sid, value):
        """{author_id: insider|admin|greeter} known so far in this session."""
        from .live_audience import AudienceStore
        from .live_staff import roles

        try:
            ledger = self.staff_state.get((owner, sid)) or AudienceStore(self.service.store).get(
                owner, sid
            )
            return roles(ledger, self.insiders(owner, value.get("account_id")))
        except Exception:  # noqa: BLE001 - labels are optional; the page works without
            return {}

    def gifts(self, owner, sid, after_seq=0):
        """送礼账本 for this session (see live_gifts); read-only."""
        from .live_gifts import GiftLedger

        value = self.require(owner, sid)
        platform = (value.get("room") or {}).get("platform") or "douyin"
        ledger = GiftLedger(self.service.store).read(
            owner, sid, platform=platform, after_seq=after_seq
        )
        return {"session_id": sid, "status": value.get("status"), **ledger}

    def operator_action(self, owner, sid, action):
        self.require(owner, sid)
        receipt = self.operator.append(owner, sid, action)
        return {**self.view(owner, sid), "operator_receipt": receipt}

    def current(
        self,
        owner,
        account,
        after=0,
        *,
        lite=False,
        known=None,
        advice_known=None,
        transcript_cursor=None,
        reply_after=0,
    ):
        self.service.account(owner, account)
        value = self.store.latest(owner, account)
        delta = dict(
            lite=lite,
            known=known,
            advice_known=advice_known,
            transcript_cursor=transcript_cursor,
            reply_after=reply_after,
        )
        if value and value["status"] in ACTIVE:
            return self.view(owner, value["id"], after, **delta)
        result = (
            self.view(owner, value["id"], after, **delta)
            if value
            else {
                "session": None,
                "preparation": self.service.preparation(owner, account),
                "events": [],
                "transcripts": [],
                "cursor": 0,
                "enabled": bool(self.settings.get("live_enabled", False)),
                **self.asr_availability(),
                "advice": self.advice.view(owner),
                "server_now": now(),
            }
        )
        return result

    UNATTENDED_REASON = "unattended"

    def note_viewed(self, owner, sid):
        """A page read this session (its poll, forwarded or direct). Only a session this
        process is running is tracked, so reads of ended sessions leave nothing behind."""
        if (owner, sid) in self.tasks:
            self.viewed[(owner, sid)] = time.monotonic()

    def unattended_seconds(self):
        """0 = off, the default (director decision): a phone browser in the background
        or a desktop tab frozen by memory saving stops polling entirely, so a streamer who
        switched to the Douyin app would lose a real session. Turn it on once the page can
        tell "in the background" from "gone". Otherwise clamped to 5–240 minutes (a hidden
        but running tab still polls about once a minute, well inside the floor)."""
        try:
            minutes = float(self.settings.get("live_unattended_stop_minutes", 0))
        except (TypeError, ValueError):
            minutes = 0.0  # unreadable: off, like the default
        if minutes != minutes or minutes <= 0:  # NaN or off
            return 0.0
        return min(max(minutes, 5.0), 240.0) * 60

    def unattended(self, owner, sid):
        """True once no page has read this session for the configured time. The first check
        of a run counts as a read (the start, a reconnect or a move came from a page or the
        controller), so a fresh process never stops a session it has just taken over."""
        limit = self.unattended_seconds()
        if not limit:
            return False
        seen = self.viewed.setdefault((owner, sid), time.monotonic())
        return time.monotonic() - seen >= limit

    def update(self, owner, sid, **changes):
        self.require(owner, sid)
        self.require_holder(owner, sid)
        return self.store.mutate_session(owner, sid, lambda value: value.update(changes))

    def still_holder(self, owner, sid):
        """P2 step 4 fencing: in a worker, True only while the assignment table still names
        this worker (process run and term) for the session. Elsewhere always True."""
        worker = getattr(self, "worker", None)
        if worker is None:
            return True
        term = self.worker_terms.get((owner, sid), self.worker_closing.get((owner, sid)))
        if term is None:
            return False
        try:
            return worker.holds(owner, sid, term)
        except Exception:  # noqa: BLE001
            # The table could not be read (a busy database): no answer is not "moved". A
            # write would hit the same database anyway; a real move bumps the epoch, which
            # fences every capture write of this run on its own.
            log.warning("live holder check unreadable sid=%s", sid[:8])
            return True

    def require_holder(self, owner, sid):
        if not self.still_holder(owner, sid):
            raise ServiceError("live_worker_not_holder", "本场已转到别处运行，请刷新。", 409)

    def observe_online(self, value, metric, at):
        metric = self.online(metric, at=at)
        state = value.get("online_stats") or live_online_stats.initialize(value["started_at"])
        updated = live_online_stats.observe(
            state,
            metric,
            at,
            freshness_seconds=self.online_freshness_seconds(),
        )
        value["online_stats"] = updated
        if updated == state:
            return
        if isinstance(metric, dict) and metric:
            value["online"] = self.online(metric, at=at)
        # A missing sample from one source (e.g. a status poll without a count) does not
        # invalidate the number another source reported seconds ago: the shown value
        # goes "—" only by age (view) or when the session closes (close_online final).

    def online_freshness_seconds(self):
        return 2 * float(self.settings.get("live_status_poll_seconds", 60))

    def close_online(self, value, at, *, final=False):
        state = value.get("online_stats") or live_online_stats.initialize(value["started_at"])
        updated = (
            live_online_stats.finalize(state, at) if final else live_online_stats.gap(state, at)
        )
        value["online_stats"] = updated
        if updated == state:
            return
        # Media window rotations, media failures and status-poll timeouts close the
        # average's coverage, but the WSS online count keeps arriving every few seconds;
        # marking the shown number stale here made 「当前在线」 flash "—".
        if final and value.get("online"):
            value["online"]["stale"] = True

    def record_online(self, owner, sid, metric, *, epoch=None):
        at = now()
        return self.store.mutate_session(
            owner,
            sid,
            lambda value: self.observe_online(value, metric, at) if session_open(value) else None,
            epoch=epoch,
            active=True,
        )

    def pending_capture_resources(self, owner, *, sid=None, account=None, exclude=None):
        """Capture resources still alive; exclude analysis, ASR and unrelated work.

        Scoped to one session (``sid``) or to the sessions of one account (``account``);
        with neither, every capture of the owner counts. A resource without a session tag
        (unknown session) always counts.
        """

        def wanted(tag):
            if not tag or (sid is None and account is None):
                return True
            if sid is not None:
                return tag == sid
            value = self.store.get(owner, tag)
            return bool(value and value.get("account_id") == account)

        counts = {}
        for resource in self.service.registry.pending(owner):
            kind, _, tag = resource.kind.partition("@")
            if kind in CAPTURE_KINDS and wanted(tag):
                counts[kind] = counts.get(kind, 0) + 1
        for task, (who, tag) in list(self.draining.items()):
            if task.done():
                self.draining.pop(task, None)
            elif who == owner and task is not exclude and wanted(tag):
                counts["live_capture_cleanup"] = counts.get("live_capture_cleanup", 0) + 1
        return counts

    async def cancel_capture_tasks(self, owner, tasks, sid=None):
        pending = [task for task in tasks if not task.done()]
        for task in pending:
            if task not in self.draining:
                self.draining[task] = (owner, sid)
                task.add_done_callback(lambda value: self.draining.pop(value, None))
                task.cancel()
        if pending:
            try:
                await asyncio.wait_for(
                    asyncio.shield(asyncio.gather(*pending, return_exceptions=True)), timeout=3
                )
            except TimeoutError:
                pass  # The true unfinished tasks remain fenced, not declared closed.

    def require_capture_drained(self, owner, sid=None, *, account=None):
        pending = self.pending_capture_resources(owner, sid=sid, account=account)
        if sid is not None:
            self.update(owner, sid, cleanup_pending=bool(pending), cleanup_resources=pending)
        if pending:
            raise ServiceError(
                "live_media_cleanup_pending", "上一段画面还在收尾，请过几秒再试一次。", 409
            )

    def setting_number(self, key, default, low, high):
        try:
            value = float(self.settings.get(key, default))
        except (TypeError, ValueError):
            return default
        return value if math.isfinite(value) and low <= value <= high else default

    def setting_number_clamped(self, key, default, low, high):
        """Like ``setting_number`` but loud: an out-of-range value is clamped to the nearest
        bound and a non-number falls back to ``default``, each with one WARNING per distinct
        (key, raw value) per process (the getters run on every request). Absent key: default."""
        raw = self.settings.get(key, _ABSENT)
        if raw is _ABSENT:
            return default
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = math.nan
        if not math.isfinite(value):
            result, why = default, "not a finite number, using default"
        elif value < low:
            result, why = low, "below the minimum, clamped"
        elif value > high:
            result, why = high, "above the maximum, clamped"
        else:
            return value
        marker = (key, repr(raw))
        if marker not in _SETTING_WARNED:
            _SETTING_WARNED.add(marker)
            log.warning("setting %s=%r %s to %s (allowed %s..%s)", key, raw, why, result, low, high)
        return result

    def start_resolve_timeout(self):
        return self.setting_number("live_start_resolve_timeout_seconds", 40, 0.05, 90)

    def parallel_limit(self):
        return int(self.setting_number("live_max_parallel_sessions", 2, 1, 6))

    def global_capture_limit(self):
        # Sized by the l3b pressure test: with the
        # picture remuxed instead of re-encoded a session costs little CPU; the server's
        # outbound bandwidth for watched pictures is the tighter ceiling.
        # Upper bound 500; a bad
        # value is clamped/defaulted with a WARNING instead of silently falling back to 6.
        return int(self.setting_number_clamped("live_max_global_captures", 6, 1, 500))

    def global_wait_minutes(self, running=None):
        """Upper bound until a server-wide slot frees: every session ends by its deadline
        (continuous sessions after the two-hour protection). None when nothing is known."""
        if running is None and self.workers is not None:
            running = [(row["owner"], row["sid"]) for row in self.workers.table.held()]
        if running is None:
            running = [key for key, task in list(self.tasks.items()) if not task.done()]
        moment = datetime.fromisoformat(now())
        remaining = []
        for who, sid in running:
            try:
                value = self.store.get(who, sid)
            except Exception:
                continue
            if not value or value.get("status") not in ACTIVE:
                continue
            seconds = (session_deadline(value) - moment).total_seconds()
            if 0 < seconds <= PROTECTION_SECONDS:
                remaining.append(seconds)
        return max(1, math.ceil(min(remaining) / 60)) if remaining else None

    def capacity_wait_hint(self) -> str | None:
        """Sentence for the server-wide limit refusal (called by require_parallel_capacity,
        line 3a). Never invents a number: None when no running session has a known end."""
        wait = self.global_wait_minutes()
        if not wait:
            return None
        return f"最晚约{wait}分钟后会有一场到时结束，通常会更早空出来；也可以先停止一场。"

    # ---- 方案 B：页面直连平台播放地址，播不了自动退回服务器画面 ----
    DIRECT_FAILURE_LIMIT = 2  # after this many reported failures the session stays on proxy
    DIRECT_MIN_VALIDITY_SECONDS = 60  # do not hand out an address about to expire
    AUDIO_ONLY_READY_SECONDS = 5  # an audio-only capture alive this long counts as ready
    MEDIA_SWITCH_DRAIN_SECONDS = 15  # wait this long for the audio-only capture to close
    DIRECT_FAILURE_REASONS = frozenset(
        {"network", "forbidden", "expired", "decode", "stall", "unsupported", "codec", "other"}
    )
    DIRECT_STATS_KEYS = 500  # distinct (outcome, reason, browser, engine) rows kept
    DIRECT_CLIENT_LABEL = re.compile(r"[a-z]{2,12}(?:-[a-z]{2,8})?(?:-\d{1,4})?")

    def direct_play_enabled(self):
        return self.settings.get("live_direct_play_enabled", False) is True

    def capture_source(self, owner, sid):
        """``standby`` (default): the server pulls the lowest picture tier and
        keeps its own picture ready, so a failed direct play switches instantly and the
        sound never stops. ``audio``: the server pulls only the audio tier; a failed direct
        play then reconnects onto the picture tier (sound pauses a few seconds)."""
        if self.capture_overrides.get((owner, sid)) == "standby":
            return "standby"
        return "audio" if self.settings.get("live_capture_source") == "audio" else "standby"

    def remember_direct_media(self, owner, value, room):
        media = room.get("direct_media") if isinstance(room, dict) else None
        key = owner, value["id"]
        # Mirrors live_capture: audio-only only when the mode asks for it and an audio tier
        # exists; otherwise the capture already pulls the picture tier.
        if self.capture_source(owner, value["id"]) == "audio" and (media or {}).get("audio"):
            self.audio_only_epochs[key] = value["epoch"]
        else:
            self.audio_only_epochs.pop(key, None)
        failed = self.direct_failed_urls.get(key, set())
        hls = media.get("hls") if isinstance(media, dict) else None
        flv = media.get("flv") if isinstance(media, dict) else None
        # A renewal that could not look the room up again reuses the old room: never hand
        # back an address the page already failed on.
        # every room lookup re-signs the same stream (only the query changes), so
        # failures and the page's source identity go by stream (scheme, host, path).
        hls, flv = (None if stream_identity(url) in failed else url for url in (hls, flv))
        if hls or flv:
            self.direct_media[key] = {
                "epoch": value["epoch"],
                "tier": media.get("tier"),
                "hls": hls,
                "flv": flv,
                "expires_at": media.get("expires_at"),
                "codec": media.get("codec"),
                "source_id": hashlib.sha256(
                    f"{stream_identity(hls)}|{stream_identity(flv)}".encode()
                ).hexdigest()[:16],
            }
        else:
            self.direct_media.pop(key, None)

    def proxy_media_url(self, sid, value):
        if value.get("media_available") and value["status"] in ACTIVE:
            return f"/api/entertainment/live/{sid}/media/index.m3u8?epoch={value['epoch']}"
        return None

    def playback(self, owner, sid):
        """Which picture the page should play. ``direct``: the platform's own https play
        addresses (no server bandwidth); ``proxy``: the server's rolling HLS (方案 A2)."""
        value = self.require(owner, sid)
        result = self.choose_playback(owner, sid, value)
        if result["mode"] == "proxy":
            self.need_server_picture(owner, sid, value)
        return result

    def need_server_picture(self, owner, sid, value):
        """Audio-only capture but the page needs the server picture (direct play failed,
        expired, unavailable or switched off): switch this capture onto the picture tier.
        The run loop restarts only the capture, same room and epoch; nothing is stopped."""
        key = owner, sid
        if value["status"] in ACTIVE and self.audio_only_epochs.get(key) == value["epoch"]:
            self.capture_overrides[key] = "standby"
            self.audio_only_epochs.pop(key, None)
            self.media_switches[key] = value["epoch"]

    def choose_playback(self, owner, sid, value):
        proxy = self.proxy_media_url(sid, value)
        result = {"mode": "proxy", "epoch": value["epoch"], "proxy_url": proxy}
        if value["status"] not in ACTIVE:
            return {**result, "mode": "none", "reason": "inactive"}
        if not self.direct_play_enabled():
            return {**result, "reason": "disabled"}
        if self.direct_failures.get((owner, sid), 0) >= self.DIRECT_FAILURE_LIMIT:
            return {**result, "reason": "direct_failed"}
        media = self.direct_media.get((owner, sid))
        if not media or media["epoch"] != value["epoch"]:
            return {**result, "reason": "direct_unavailable"}
        expires = media.get("expires_at")
        margin = timedelta(seconds=self.DIRECT_MIN_VALIDITY_SECONDS)
        try:
            deadline = datetime.fromisoformat(expires) if expires else None
            if deadline is not None and deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
        except (TypeError, ValueError):
            deadline = datetime.min.replace(tzinfo=UTC)  # unreadable: treat as expired
        if deadline is not None and deadline <= datetime.fromisoformat(now()) + margin:
            return {**result, "reason": "direct_expired"}
        sources = [{"type": kind, "url": media[kind]} for kind in ("hls", "flv") if media.get(kind)]
        return {
            **result,
            "mode": "direct",
            "source_id": media["source_id"],
            "sources": sources,
            "expires_at": expires,
            "codec": media.get("codec"),
        }

    @classmethod
    def direct_client(cls, browser, engine):
        """Coarse browser family and player engine for the direct-play statistics (
        线: failures by reason and by browser). Anything unexpected becomes ``other``."""
        browser = (
            browser
            if isinstance(browser, str) and cls.DIRECT_CLIENT_LABEL.fullmatch(browser)
            else "other"
        )
        engine = engine if engine in {"native", "hls"} else "other"
        return browser, engine

    def count_direct(self, outcome, reason, browser, engine):
        key = outcome, reason, browser, engine
        if (
            key not in self.direct_play_stats
            and len(self.direct_play_stats) >= self.DIRECT_STATS_KEYS
        ):
            key = outcome, reason, "other", "other"
        self.direct_play_stats[key] += 1

    def playback_reported(self, owner, sid, epoch, first_frame_ms, browser=None, engine=None):
        """The page showed the first direct frame: count a success (statistics only; it does
        not change which picture is served)."""
        value = self.require(owner, sid)
        media = self.direct_media.get((owner, sid))
        browser, engine = self.direct_client(browser, engine)
        if (
            self.direct_play_enabled()
            and value["status"] in ACTIVE
            and media
            and media["epoch"] == epoch == value["epoch"]
        ):
            once = owner, sid, epoch, media.get("source_id")
            if once in self.direct_reported:
                return {"ok": True}
            self.direct_reported.add(once)
            self.count_direct("ok", "", browser, engine)
            log.info(
                "live direct play ok sid=%s epoch=%s tier=%s browser=%s engine=%s "
                "first_frame_ms=%s",
                sid,
                epoch,
                media.get("tier"),
                browser,
                engine,
                first_frame_ms if isinstance(first_frame_ms, int) else "",
            )
        return {"ok": True}

    def playback_failed(
        self, owner, sid, epoch, reason, browser=None, engine=None, elapsed_ms=None
    ):
        """The page could not play the direct address: count it and answer with the
        server picture. A failure reported for an older epoch is ignored (new addresses)."""
        value = self.require(owner, sid)
        reason = reason if reason in self.DIRECT_FAILURE_REASONS else "other"
        key = owner, sid
        media = self.direct_media.get(key)
        if value["status"] in ACTIVE and media and media["epoch"] == epoch == value["epoch"]:
            # An expired signature is not the platform refusing us: renewal brings new ones.
            # Failed streams are tracked by identity (re-signed each lookup), so an expired
            # signature must not mark the stream itself as failed.
            if reason != "expired":
                self.direct_failures[key] = self.direct_failures.get(key, 0) + 1
                self.direct_failed_urls.setdefault(key, set()).update(
                    stream_identity(url) for url in (media.get("hls"), media.get("flv")) if url
                )
            browser, engine = self.direct_client(browser, engine)
            if self.direct_play_enabled():
                self.count_direct("failed", reason, browser, engine)
            # Internal log only: tier and reason, never the signed address.
            log.info(
                "live direct play failed sid=%s epoch=%s tier=%s reason=%s count=%s "
                "browser=%s engine=%s elapsed_ms=%s",
                sid,
                epoch,
                media.get("tier"),
                reason,
                self.direct_failures.get(key, 0),
                browser,
                engine,
                elapsed_ms if isinstance(elapsed_ms, int) else "",
            )
            # This epoch's addresses are spent; a renewal brings fresh ones.
            self.direct_media.pop(key, None)
        return self.playback(owner, sid)

    def running_sessions(self, owner):
        """(this workspace's running sessions, captures running on the whole server)."""
        if self.workers is not None:
            # P2: sessions run in worker processes; the assignment table is the count.
            held = self.workers.table.held()
            running = []
            for row in held:
                if row["owner"] != owner:
                    continue
                value = self.store.get(owner, row["sid"])
                if value and value["status"] in ACTIVE:
                    running.append(value)
            return running, len(held)
        running, everywhere = [], 0
        for (who, sid), task in list(self.tasks.items()):
            if task.done():
                continue
            everywhere += 1
            if who != owner:
                continue
            value = self.store.get(owner, sid)
            if value and value["status"] in ACTIVE:
                running.append(value)
        return running, everywhere

    def running_entries(self, owner, values):
        entries = []
        for value in values:
            try:
                nickname = self.service.account(owner, value["account_id"]).get("nickname")
            except Exception:
                nickname = None
            entries.append(live_channel.running_entry(value, nickname))
        return entries

    def running(self, owner):
        """B-3 / L-8: this workspace's running sessions, for "停止这场 / 去看看"."""
        values, everywhere = self.running_sessions(owner)
        return {
            "running": self.running_entries(owner, values),
            "workspace_limit": self.parallel_limit(),
            "server_limit": self.global_capture_limit(),
            "server_running": everywhere,
        }

    def require_parallel_capacity(self, owner, account):
        """Several pages of one workspace may each run a session (one per account).

        Starting another account never stops a running one any more; over the limit the
        start is refused with the running sessions listed (B-3: ``error.details.running``),
        so the page can offer "停止这场" for any of them; nothing is silently replaced.
        """
        values, everywhere = self.running_sessions(owner)
        running = [v for v in values if v["account_id"] != account]
        # Captures of other accounts that are still shutting down hold an ffmpeg too.
        seen = {v["id"] for v in running}
        for resource in self.service.registry.pending(owner):
            kind, _, tag = resource.kind.partition("@")
            if kind in CAPTURE_KINDS and tag and tag not in seen:
                value = self.store.get(owner, tag)
                if value and value["account_id"] != account and value["status"] not in ACTIVE:
                    seen.add(tag)
                    running.append(value)
        # 系统帮找的账号和自己的账号一样计场数（试看单独算 1 场的规则已取消）。
        listed = self.running_entries(owner, [v for v in running if v["status"] in ACTIVE])
        if everywhere >= self.global_capture_limit():
            hint = getattr(self, "capacity_wait_hint", None)  # line 3b, optional
            wait = hint() if callable(hint) else None
            raise ServiceError(
                "live_parallel_limit",
                f"现在同时陪跑的主播太多，已达{self.global_capture_limit()}场上限，名额满了。"
                + (f"{wait}" if wait else "请稍后再试或先停止一场。"),
                409,
                details={
                    "scope": "server",
                    "limit": self.global_capture_limit(),
                    "running": listed,
                    "other_workspaces": max(0, everywhere - len(values)),
                },
            )
        limit = self.parallel_limit()
        if len(running) >= limit:
            names = "、".join(
                str((v.get("room") or {}).get("owner_nickname") or v["account_id"])[:24]
                for v in running
            )
            raise ServiceError(
                "live_parallel_limit",
                f"你这里已有{len(running)}场陪跑在进行（{names}），同时最多{limit}场。"
                "请先停止其中一场，再开始这一场。",
                409,
                user_text=[names],
                details={
                    "scope": "workspace",
                    "limit": limit,
                    "running": listed,
                    "other_workspaces": 0,
                },
            )

    def pending_profile_allowed(self):
        """D8 : an on-air streamer may start before the first portrait is ready.

        Only its own switch counts: with the AI switch off the portrait cannot be
        made, so tying this to prelive ops would block the start instead of degrading it.
        """
        return bool(self.settings.get("live_pending_profile_enabled", True))

    def draft_profile_allowed(self):
        """Live may start on the AI draft persona before confirmation (default off)."""
        return bool(self.settings.get("live_draft_profile_enabled", False))

    PROFILE_UPGRADE_CHECK_SECONDS = 3.0

    def upgrade_pending_profile(self, owner, sid, live=None):
        """Switch a session started on a pending/draft snapshot to the portrait once it is in
        effect. Called from the advice loops; checks the store at most every few seconds.
        Returns the updated session value when it switched, else None. Never raises."""
        attached = self.plan_attached.pop((owner, sid), None)
        if attached is not None:
            # 今晚卡: the auto plan made after the start is in the store now (start_auto_plan);
            # only the plan fields move into the loop's copy, the rest stays as the loop has it.
            if live is None:
                return attached
            return {**live, **{k: attached[k] for k in self.PLAN_ATTACH_KEYS if k in attached}}
        snapshot = (live or {}).get("profile_snapshot") or {}
        if live is not None and (
            snapshot.get("persona_revision")
            or not (snapshot.get("profile_pending") or snapshot.get("draft_snapshot"))
            or live.get("status") not in ACTIVE
        ):
            return None
        checks = self.profile_checks
        moment = time.monotonic()
        if moment - checks.get((owner, sid), -1e9) < self.PROFILE_UPGRADE_CHECK_SECONDS:
            return None
        checks[(owner, sid)] = moment
        try:
            value = self.store.upgrade_profile(owner, sid)
        except Exception:
            log.warning("pending profile upgrade failed", exc_info=True)
            return None
        if value is not None:
            checks.pop((owner, sid), None)
            self.carry_voiceprint(owner, sid, value)
            self.session_diagnostic(
                owner,
                sid,
                stage="session",
                event="profile_upgraded",
                status=value.get("status"),
                reason_code=value.get("profile_upgraded_from"),
            )
        return value

    def carry_voiceprint(self, owner, sid, value):
        """a print learnt before the portrait took effect was keyed to no
        confirmation; key it to the new one (and re-save) so the next show keeps it."""
        attributor = self.speakers.get((owner, sid))
        marker = (value.get("profile_snapshot") or {}).get("confirmed_at")
        if attributor is None or not marker or getattr(attributor, "persona_marker", 1) is not None:
            return
        with self.voiceprint_lock(owner, attributor.account_id):
            attributor.persona_marker = marker
        try:
            # to_thread carries the workspace lease into the worker.
            task = asyncio.get_running_loop().create_task(
                asyncio.to_thread(self.save_voiceprint, attributor, force=True)
            )
        except RuntimeError:  # no loop here (a sync caller): the next periodic save keys it
            return

        def done(finished):
            if not finished.cancelled() and finished.exception() is not None:
                log.warning(
                    "voiceprint re-key after portrait switch failed: %r", finished.exception()
                )

        task.add_done_callback(done)

    # how long after a two-hour stop 「继续陪跑」 still continues that plan.
    CONTINUE_WINDOW_SECONDS = 30 * 60

    def continued_plan_start(self, owner, account, continue_from, started_at):
        """The plan clock of the session 「继续陪跑」 continues: only this account's own session
        that stopped at the two-hour limit a short while ago; anything else starts afresh."""
        if not continue_from:
            return None
        previous = self.store.get(owner, continue_from)
        if (
            not previous
            or previous.get("account_id") != account
            or previous.get("stop_reason") != "protection_limit"
        ):
            return None
        try:
            stopped = datetime.fromisoformat(previous["stopped_at"])
            origin = previous.get("plan_started_at") or previous["started_at"]
            datetime.fromisoformat(origin)
        except (KeyError, TypeError, ValueError):
            return None
        gap = (datetime.fromisoformat(started_at) - stopped).total_seconds()
        return origin if 0 <= gap <= self.CONTINUE_WINDOW_SECONDS else None

    async def start(
        self,
        owner,
        account,
        *,
        continuous=False,
        duration_seconds=180,
        asr_enabled=True,
        ready_session_id=None,
        advice_enabled=None,
        start_attempt_id=None,
        continue_from=None,
    ):
        self.enabled()
        availability = self.asr_availability()
        if asr_enabled and not availability["asr_available"]:
            raise ServiceError("live_asr_unavailable", availability["asr_unavailable_reason"], 409)
        if type(continuous) is not bool:
            raise ServiceError("live_duration_invalid", "请确认陪跑模式。")
        if not continuous and not 30 <= duration_seconds <= 1800:
            raise ServiceError(
                "live_duration_invalid", "陪跑时长要在 30 秒到 30 分钟之间，请重新选择。"
            )

        def admit():
            """Checks repeated under the owner lock before and after the room lookup."""
            bound = self.service.require_active(owner, account)
            current = self.store.latest(owner, account)
            held = (
                self.workers is not None
                and current is not None
                and current["id"] in self.workers.account_sids(owner, account)
            )
            # P2: a session a worker still holds is this account's session, even while its
            # reconnect briefly shows it stopped (the worker, not this lock, runs it).
            if current and (current["status"] in ACTIVE or held):
                if start_attempt_id:
                    self.set_attempt_state(
                        owner,
                        start_attempt_id,
                        session_id=current["id"],
                        capture_epoch=current["epoch"],
                        status=current["status"],
                    )
                return None, self.view(owner, current["id"])
            # Only this account's earlier captures fence a new start; parallel sessions of
            # other accounts (another page of the same workspace) are left running.
            self.require_capture_drained(owner, account=account)
            if self.workers is not None and self.workers.draining_workers(owner, account):
                # P2: the old capture shuts down in a worker (its heartbeat says so).
                raise ServiceError(
                    "live_media_cleanup_pending", "上一段画面还在收尾，请过几秒再试一次。", 409
                )
            self.require_parallel_capacity(owner, account)
            # Preparation is optional. An explicitly selected legacy preparation must still be
            # current; without one the session starts from the confirmed persona (plus a
            # confirmed prelive-ops plan when there is one).
            # the legacy readiness gate is retired for good. It used to hold whenever
            # prelive ops was off, so the AI emergency switch (external_ai_enabled) turned into
            # a stop switch once the only page that sent /ready was removed. A confirmed plan
            # is still frozen into the session by create_optional when this live gives advice;
            # 本场不出建议就不消耗方案（建议开关或 AI 总开关关）：方案留给下一场。
            preparation = self.service.preparation(owner, account, ready_session_id)
            legacy = preparation["status"] == "ready"
            if ready_session_id and not legacy:
                raise ServiceError(
                    "prelive_scope_consumed"
                    if preparation.get("reason") == "prelive_scope_consumed"
                    else "live_preparation_stale"
                    if preparation["status"] == "stale"
                    else "live_preparation_required",
                    preparation["message"],
                    409,
                )
            draft_allowed = self.draft_profile_allowed()
            if (
                not legacy
                and preparation.get("reason") == "profile_not_confirmed"
                and not draft_allowed
                and not self.pending_profile_allowed()
            ):
                raise ServiceError(
                    "live_profile_not_confirmed",
                    "画像还没做好，请先到主播画像页看看进度，做好后再开始陪跑。",
                    409,
                )
            return (bound, preparation, legacy, draft_allowed), None

        async with self.locks.setdefault(owner, asyncio.Lock()):
            admitted, existing = admit()
            if existing is not None:
                return existing
        # The room lookup (up to two provider calls) runs outside the owner lock, so a slow
        # platform answer for one page never holds every other page of this workspace in
        # "正在连接", and it is bounded with a clear reason instead of hanging.
        cached = self.resolved.get((owner, account))
        if not cached or time.monotonic() - cached[0] > self.start_reuse_seconds(cached[1]):
            self.diagnostic(
                owner, start_attempt_id, stage="room", event="connecting", status="connecting"
            )
            limit = self.start_resolve_timeout()
            try:
                with start_lookup():  # a start may retry once
                    await asyncio.wait_for(self.resolve(owner, account), timeout=limit)
            except TimeoutError:
                raise ServiceError(
                    "live_resolve_timeout",
                    "暂时没查到直播间的状态，这次还没开始。请确认已经开播，过一会儿再点一次「开始陪跑」。",
                    504,
                ) from None
        async with self.locks.setdefault(owner, asyncio.Lock()):
            admitted, existing = admit()
            if existing is not None:
                return existing
            bound, preparation, legacy, draft_allowed = admitted
            if (owner, account) not in self.resolved:
                try:
                    with start_lookup():  # a start may retry once
                        await asyncio.wait_for(
                            self.resolve(owner, account), timeout=self.start_resolve_timeout()
                        )
                except TimeoutError:
                    raise ServiceError(
                        "live_resolve_timeout",
                        "暂时没查到直播间的状态，这次还没开始。请确认已经开播，过一会儿再点一次「开始陪跑」。",
                        504,
                    ) from None
            room = self.resolved[(owner, account)][1]
            self.diagnostic(
                owner,
                start_attempt_id,
                stage="room",
                event="room_checked",
                status=room.get("status", "unknown"),
            )
            if room.get("status") != "live":
                raise ServiceError("live_not_on_air", "当前未确认账号正在直播，请重新检查。", 409)
            sid = uuid4().hex
            started_at = now()
            try:
                carried = live_tone.initial_flavor(self.service.store, owner, account)
            except Exception:  # noqa: BLE001 - a saved flavor is a bonus, never fails a start
                log.warning("flavor preference read failed", exc_info=True)
                carried = None
            duration = PROTECTION_SECONDS if continuous else duration_seconds
            plan_started_at = self.continued_plan_start(owner, account, continue_from, started_at)
            value = {
                "id": sid,
                "start_attempt_id": start_attempt_id,
                "account_id": account,
                "status": "connecting",
                "epoch": 1,
                "created_at": now(),
                "started_at": started_at,
                "continuous": continuous,
                "deadline_at": (
                    datetime.fromisoformat(started_at) + timedelta(seconds=duration)
                ).isoformat(),
                "duration_seconds": duration,
                "stopped_at": None,
                "stop_reason": None,
                "room": self.public_room(room),
                "capabilities": self.capabilities(room, owner=owner, account_id=account),
                "online": self.online(room.get("online")),
                "counts": {},
                "duplicates": 0,
                "cursor": 0,
                "received_count": 0,
                "media_available": False,
                "asr_enabled": asr_enabled,
                # only the streamer's view; older rows may still carry
                # viewer_role="companion", which nothing reads any more.
                "phase": "welcome",
                **({"plan_started_at": plan_started_at} if plan_started_at else {}),
                # 系统帮找的账号的场次带同一个标记（统计时排除）。
                **account_origin.marker(bound),
                # 本场味道：上一场点过「更撩／更逗」就自动沿用（账号偏好；没有就默认）。
                **({"flavor_initial": carried} if carried else {}),
                "connections": {
                    b: {"status": "connecting", "message": "连接中"}
                    for b in ("media", "events", "asr")
                },
            }
            self.observe_online(value, room.get("online"), started_at)
            if bound["platform"] == "kuaishou" and not self.events_supported(room):
                value["connections"]["events"] = {
                    "status": "not_connected",
                    "message": "快手实时互动通道未接入",
                }
            if not asr_enabled:
                value["connections"]["asr"] = {"status": "disabled", "message": "本场未开启转写"}

            def freeze(prepared):
                return {
                    **value,
                    "ready_session_id": prepared["id"],
                    "input_provenance": input_provenance(prepared, bound),
                    "plan_snapshot": prepared["plan_snapshot"],
                    "profile_snapshot": prepared["profile_snapshot"],
                }

            def freeze_optional(profile, plan_snapshot):
                provenance = input_provenance(
                    {"profile_snapshot": profile, "plan_snapshot": plan_snapshot}, bound
                )
                return {
                    **value,
                    "ready_session_id": None,
                    "plan_mode": "none"
                    if plan_snapshot.get("plan_mode") == "none"
                    else "session_plan",
                    "input_provenance": provenance,
                    "plan_snapshot": plan_snapshot,
                    "profile_snapshot": profile,
                    "profile_draft": profile.get("draft_snapshot") is True,
                    "profile_pending": profile.get("profile_pending") is True,
                    "profile_live_drafts": profile.get("live_draft_entries") or 0,
                }

            if legacy:
                final_preparation, value = self.store.create_prepared(
                    owner, account, preparation["ready_session_id"], freeze
                )
                if value is None:
                    raise ServiceError("live_preparation_stale", final_preparation["message"], 409)
            else:
                build = freeze_optional
                system_pick = account_origin.is_system_pick(bound)
                portrait = self.trial_portrait(bound) if system_pick else None
                if portrait:
                    # 系统帮找的账号完整画像出来之前，用精选池主播的每日
                    # 轻量画像（全站共用的公开资料）当第一版，按正式画像的格式带进场次。完整画像
                    # 有了（profile_pending 不再是真）就用完整画像，轻量画像不再叠加。
                    from .trial_portrait import apply as apply_trial_portrait

                    def build(profile, plan_snapshot):
                        if profile.get("profile_pending") is True:
                            try:
                                profile = apply_trial_portrait(profile, portrait)
                            except Exception:  # noqa: BLE001 - never fails a start
                                log.warning("trial portrait not applied", exc_info=True)
                        return freeze_optional(profile, plan_snapshot)

                try:
                    reason, value = self.store.create_optional(
                        owner,
                        account,
                        build,
                        allow_draft=draft_allowed,
                        allow_pending=self.pending_profile_allowed() or system_pick,
                        use_plan=self.advice.configured(),
                    )
                except ValueError as error:
                    if str(error) == "account_not_found":
                        raise ServiceError(
                            "account_not_found",
                            "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                            404,
                        ) from None
                    raise
                if value is None:
                    raise ServiceError(
                        "live_profile_not_confirmed",
                        "画像还没做好，请先到主播画像页看看进度，做好后再开始陪跑。",
                        409,
                    )
            if start_attempt_id:
                self.set_attempt_state(
                    owner, start_attempt_id, session_id=sid, capture_epoch=1, status="connecting"
                )
                self.diagnostic(
                    owner,
                    start_attempt_id,
                    stage="session",
                    event="session_created",
                    status="connecting",
                    capture_epoch=1,
                )
            try:
                if self.workers is not None:
                    await self.dispatch_start(owner, value, room, advice_enabled)
                else:
                    self.advice.initialize(owner, value, advice_enabled)
                    self.launch(owner, value, room)
                    self.start_auto_plan(owner, account, value)
                self.catch_up_portrait(owner, bound)
            except BaseException:
                if value.get("plan_mode") == "session_plan":
                    try:
                        self.store.release_plan(owner, sid, "start_failed")
                    except Exception:
                        log.warning("session plan release failed", exc_info=True)
                raise
            return self.view(owner, sid)

    def catch_up_portrait(self, owner, account):
        """a system-pick account with no full portrait yet (over the daily cap when it
        was added) starts one now; the show itself goes on with the light first version."""
        trial = getattr(self.service, "trial", None)
        if trial is not None and account_origin.is_system_pick(account):
            trial.auto_portrait(owner, account)

    def trial_portrait(self, account):
        """The day's light portrait of a trial account's streamer, or None.
        Reads the shared file only; never makes a call and never fails the start."""
        trial = getattr(self.service, "trial", None)
        try:
            return trial.portrait_for(account) if trial is not None else None
        except Exception:  # noqa: BLE001 - a portrait is a bonus, the trial starts anyway
            log.warning("trial portrait read failed", exc_info=True)
            return None

    PLAN_ATTACH_KEYS = ("plan_snapshot", "plan_mode", "plan_auto", "plan_attached_at")

    def start_auto_plan(self, owner, account, value):
        """今晚卡: a live started with no plan gets one made in the background.

        The prelive ops controller makes it from the card defaults and confirms it; the store
        attaches it to this live in one writer transaction, and the advice loops pick the new
        snapshot up through upgrade_pending_profile (the same path the portrait upgrade uses).
        Never raises: the live is already up, a plan is a bonus.
        """
        try:
            self._start_auto_plan(owner, account, value)
        except Exception:
            log.warning("prelive auto plan not started", exc_info=True)

    def _start_auto_plan(self, owner, account, value):
        ops = getattr(self.service, "ops", None)
        if (
            ops is None
            or not hasattr(ops, "auto_plan_for_live")
            or value.get("plan_mode") != "none"
            or value.get("profile_pending")
            or value.get("profile_draft")
        ):
            return
        from .prelive_ops import enabled as ops_enabled

        if not ops_enabled(self.settings) or ops.card_mode() != "card":
            return

        def attach(owner_, sid, *, takeover=False):
            attached = self.store.attach_plan(owner_, sid, takeover=takeover)
            if attached is not None:
                self.plan_attached[(owner_, sid)] = attached
                self.session_diagnostic(
                    owner_,
                    sid,
                    stage="session",
                    event="plan_attached",
                    status=attached.get("status"),
                    reason_code="auto_plan",
                )
            return attached

        def alive(owner_, sid):
            current = self.store.get(owner_, sid)
            return bool(current) and current.get("status") in ACTIVE

        self.service.spawn(
            ops.auto_plan_for_live(
                owner,
                account,
                value["id"],
                attach,
                alive=alive,
                started_at=value.get("started_at") or value.get("created_at"),
            ),
            kind="prelive_auto_plan",
        )

    @staticmethod
    def online(value, *, at=None):
        metric = online_metric(value)
        return {**metric, "observed_at": at or now()} if metric else None

    def launch(self, owner, value, room):
        self.require_capture_drained(owner, value["id"])
        # A move into this worker whose epoch is replaced before it connected (media retry).
        self.end_handover(owner, value["id"], "epoch_moved", epoch=value["epoch"])
        key = owner, value["id"]
        if value.get("start_attempt_id"):
            self.set_attempt_state(
                owner,
                value["start_attempt_id"],
                capture_epoch=value["epoch"],
                status=value["status"],
            )
        self.session_diagnostic(
            owner, value["id"], stage="session", event="connecting", status=value["status"]
        )
        self.advice.launch(owner, value["id"])
        self.remember_direct_media(owner, value, room)
        self.cancel_requests.setdefault(key, asyncio.Event())
        stop = asyncio.Event()
        self.stops[key] = stop
        self.tasks[key] = self.service.spawn(
            self.run(owner, value["id"], value["epoch"], room, stop), kind="live"
        )

    async def stop(self, owner, sid, *, reason="user_stop", _locked=False):
        if self.workers is not None and not _locked:
            self.require(owner, sid)
            result = await self.workers.stop(owner, sid, reason)
            if result is not None:
                return result
            # No worker holds it: a row left behind; the local stop below finishes it.
        if not _locked:
            self.require(owner, sid)
            if reason != "manual_reconnect":
                self.advice.stop(owner, sid, reason)
            self.cancel_requests.setdefault((owner, sid), asyncio.Event()).set()
            async with self.locks.setdefault(owner, asyncio.Lock()):
                return await self.stop(owner, sid, reason=reason, _locked=True)
        value = self.require(owner, sid)
        # P2 step 4: the session may have moved while this stop waited for the owner lock.
        self.require_holder(owner, sid)
        if value["status"] not in ACTIVE | {"stopping"}:
            return self.view(owner, sid)
        self.session_diagnostic(
            owner,
            sid,
            stage="session",
            event="stop_requested",
            status="stopping",
            reason_code=reason,
            stop_initiator="user"
            if reason in {"user_stop", "account_switch", "manual_reconnect"}
            else "system",
        )
        self.store.mark_unfinished(owner, sid, reason)
        stopped_at = now()

        def stopping(value):
            value.update(status="stopping", stop_reason=reason, media_available=False)
            self.close_online(value, stopped_at)

        self.store.mutate_session(owner, sid, stopping)
        key = owner, sid
        if key in self.stops:
            self.stops[key].set()
        task = self.tasks.get(key)
        if task and task is not asyncio.current_task():
            await self.cancel_capture_tasks(owner, [task], sid)
        self.finish(owner, sid, "stopped", reason)
        pending = self.pending_capture_resources(owner, sid=sid)
        self.update(owner, sid, cleanup_pending=bool(pending), cleanup_resources=pending)
        return self.view(owner, sid)

    EARLY_FAILURE_SECONDS = 300

    def release_plan_if_early(self, owner, sid, value, status, reason):
        """A live that failed before receiving anything did not use its session plan."""
        if (value or {}).get("plan_mode") != "session_plan" or status != "failed":
            return False
        try:
            age = (
                datetime.fromisoformat(value["stopped_at"])
                - datetime.fromisoformat(value["started_at"])
            ).total_seconds()
        except (KeyError, TypeError, ValueError):
            return False
        if value.get("received_count", 0) > 0 or age > self.EARLY_FAILURE_SECONDS:
            return False
        try:
            return self.store.release_plan(owner, sid, reason)
        except Exception:
            log.warning("session plan release failed", exc_info=True)
            return False

    def finish(self, owner, sid, status, reason):
        if getattr(self, "worker", None) is not None and not self.still_holder(owner, sid):
            # P2 step 4: another worker (or the controller) owns this session now. Ending it
            # here would overwrite their state; only this process's memory is let go.
            self.worker_terms.pop((owner, sid), None)
            log.warning("live finish skipped, not the holder sid=%s reason=%s", sid[:8], reason)
            if self.tasks.get((owner, sid)) is asyncio.current_task():
                self.moved_keys.add((owner, sid))  # the run's own cleanup lets go at its end
            else:
                self.release_soon(owner, sid)
            return
        terms = getattr(self, "worker_terms", None)  # absent on bare test doubles
        if terms is not None and reason != "manual_reconnect" and (owner, sid) in terms:
            self.worker_closing[(owner, sid)] = terms.pop((owner, sid))
        self.profile_checks.pop((owner, sid), None)
        self.plan_attached.pop((owner, sid), None)
        if reason != "manual_reconnect":  # a reconnect stops and relaunches the same session
            self.reused_epochs.pop((owner, sid), None)
            self.played_epochs.pop((owner, sid), None)
        # A manual reconnect is the streamer's recovery button: direct play gets a new chance.
        self.direct_failures.pop((owner, sid), None)
        self.direct_failed_urls.pop((owner, sid), None)
        self.direct_reported = {key for key in self.direct_reported if key[:2] != (owner, sid)}
        self.media_switches.pop((owner, sid), None)
        if reason != "manual_reconnect":
            getattr(self, "viewed", {}).pop((owner, sid), None)  # absent on bare test doubles
            self.direct_media.pop((owner, sid), None)
            self.capture_overrides.pop((owner, sid), None)
            self.audio_only_epochs.pop((owner, sid), None)
            self.advice.stop(owner, sid, reason)
            auth = self.gift_auths.pop((owner, sid), None)
            if auth is not None:
                auth.revoke()
        self.store.mark_unfinished(owner, sid, reason)
        stopped_at = now()

        def finishing(value):
            value.update(
                status=status, stop_reason=reason, stopped_at=stopped_at, media_available=False
            )
            for branch in value["connections"].values():
                if branch["status"] not in {"not_connected", "disabled", "failed"}:
                    branch.update(status="stopped", message="接收已停止")
            close_at = (
                min(datetime.fromisoformat(stopped_at), session_deadline(value)).isoformat()
                if reason == "protection_limit"
                else stopped_at
            )
            self.close_online(value, close_at, final=reason != "manual_reconnect")

        value = self.store.mutate_session(owner, sid, finishing)
        self.close_audience(owner, sid, keep=reason == "manual_reconnect")
        self.release_plan_if_early(owner, sid, value, status, reason)
        if reason != "manual_reconnect":
            # 直播统计、直播画像、跨场观众记忆都是这个账号自己的数据，系统帮找的
            # 账号照常做；只有真正跨账号的技巧统计和采纳报告排除它。
            self.record_live_stats(owner, sid, value)
            from .persona import live_portrait

            live_portrait.schedule(self.service, owner, sid, value)  # 直播画像 (E2), background
            from . import viewer_notes

            viewer_notes.schedule(self.service, owner, sid, value)  # 跨场观众记忆 (D4)
        if value.get("start_attempt_id"):
            self.set_attempt_state(owner, value["start_attempt_id"], status=status)
        self.session_diagnostic(
            owner,
            sid,
            stage="session",
            event="stopped",
            status=status,
            reason_code=reason,
            stop_initiator="user"
            if reason in {"user_stop", "account_switch", "manual_reconnect"}
            else "deadline"
            if reason == "deadline"
            else "platform"
            if reason in {"platform_end_observed", "platform_offline"}
            else "system",
        )

    def close_audience(self, owner, sid, *, keep=False):
        """The session's in-memory audience ledger is written as it stops (容量第一阶段)."""
        from .live_audience import AudienceStore

        try:
            AudienceStore(self.service.store).close(owner, sid, keep=keep)
        except Exception as error:  # noqa: BLE001 - stopping never fails on the ledger
            log.warning("live audience close failed sid=%s error=%s", sid[:8], type(error).__name__)

    def flush_audience_due(self, owner, sid):
        """A quiet room's last ledger changes are written within FLUSH_SECONDS too: the
        session's own loop (it holds the lease) checks every half second. Non-fatal."""
        from .live_audience import AudienceStore

        try:
            AudienceStore(self.service.store).flush_due(owner, sid)
        except Exception as error:  # noqa: BLE001 - the next event or the stop writes it
            log.warning("live audience flush failed sid=%s error=%s", sid[:8], type(error).__name__)

    def record_live_stats(self, owner, sid, value):
        """Fold a finished session into the account's live statistics (功能4/6). Non-fatal."""
        from .live_audience import BADGES_VERIFIED, AudienceStore, viewer_hash
        from .persona import live_stats

        try:
            started = datetime.fromisoformat(value["started_at"])
            ended = datetime.fromisoformat(value.get("stopped_at") or now())
            if (ended - started).total_seconds() < live_stats.MIN_SESSION_SECONDS:
                return
            account_id = value["account_id"]
            audience = AudienceStore(self.service.store)
            audience.flush(owner, sid)
            ledger = audience.get(owner, sid)
            viewers, gifts = {}, []
            for aid, row in (ledger.get("viewers") or {}).items():
                key = viewer_hash(account_id, aid)
                trusted = BADGES_VERIFIED or row.get("fanclub_joined")
                viewers[key] = {
                    "fanclub_level": row.get("fanclub_level") if trusted else 0,
                    "fanclub_joined": bool(row.get("fanclub_joined")),
                    "gift_events": row.get("gift_events", 0),
                }
                if row.get("gift_events"):
                    gifts.append({"hash": key, "value": row.get("gift_value")})
            doc = live_stats.record_session(
                self.service.store.get(owner, "live-stats", account_id),
                {
                    "session_id": sid,
                    "started_at": value["started_at"],
                    "ended_at": ended.isoformat(),
                    "online": ledger.get("online_samples") or [],
                    "viewers": viewers,
                    "gifts": gifts,
                    "follows": sum(
                        1 for r in (ledger.get("viewers") or {}).values() if r.get("followed")
                    ),
                    "chat_hours": ledger.get("chat_hours") or {},
                },
            )
            self.service.store.put(owner, "live-stats", account_id, doc)
        except Exception:
            return

    # 重连和自动重试复用已查到的房间信息。抖音拉流地址的签名按天有效，
    # 同一个房间还在播时重新查一遍拿到的还是同一个地址；重复查询会让
    # 「立即重连」变慢。只有地址确实坏了（平台 4xx、域名解析失败）、
    # 签名快过期、房间换了或下播时才完整重查。
    ROOM_REUSE_SECONDS = 90  # settings live_room_reuse_seconds; 0 turns reuse off
    ROOM_REUSE_MIN_VALIDITY_SECONDS = 600
    ADDRESS_FAILURE_CODES = frozenset({"dns_failed", "invalid_locator", "host_not_allowed"})
    FAILURE_CODE = re.compile(r"[a-z0-9_]{1,64}")

    def room_reuse_seconds(self):
        return self.setting_number("live_room_reuse_seconds", self.ROOM_REUSE_SECONDS, 0, 300)

    def address_reusable(self, value, room):
        """The resolved room's pull address may be tried again for this session."""
        if not isinstance(room, dict) or room.get("status") != "live" or not room.get("media_url"):
            return False
        if self.room_end_reason(value, room) or not room.get("room_id"):
            return False
        code = value.get("last_media_failure_code")
        if isinstance(code, str) and (
            code in self.ADDRESS_FAILURE_CODES or code.startswith("media_http_4")
        ):
            return False  # the platform refused this address: look the room up again
        from .live_providers import _expires

        expiry = _expires(room["media_url"])
        if expiry is not None:
            margin = timedelta(seconds=self.ROOM_REUSE_MIN_VALIDITY_SECONDS)
            if datetime.fromisoformat(expiry) <= datetime.fromisoformat(now()) + margin:
                return False
        return True

    async def reusable_room(self, owner, value, *, timeout):
        """This account's last verified room when a reconnect can reuse its pull address.

        ``None`` means "do the full lookup". Fresh (within ``live_room_reuse_seconds``)
        rooms are reused as they are; an older one only after a single status call (or a
        status poll within that window) confirms the same room is still live. Never decides
        that a room ended; the full lookup keeps that job. Online counts are dropped from a
        reused room (the interaction stream and the next poll report current ones).
        """
        window = self.room_reuse_seconds()
        key = owner, value.get("account_id")
        session_key = owner, value.get("id")
        cached = self.resolved.get(key)
        if window <= 0 or not cached or not self.address_reusable(value, cached[1]):
            return None
        failed = bool(
            value.get("last_media_failure")
            or value.get("media_degraded")
            or self.played_epochs.get(session_key) != value.get("epoch")
        )
        if failed and self.reused_epochs.get(session_key) == value.get("epoch"):
            # This epoch already ran on a reused address and failed (or never played).
            return None
        at, room = cached
        reused = {**room, "online": None}

        def take(source):
            self.reused_epochs[session_key] = int(value.get("epoch") or 0) + 1
            log.info("live room reused sid=%s source=%s", str(value.get("id", ""))[:8], source)
            return reused

        if time.monotonic() - at <= window:
            return take("cached")
        room_id = str(room["room_id"])
        confirmed = self.room_confirmed.get(key)
        if confirmed and time.monotonic() - confirmed[0] <= window and confirmed[1] == room_id:
            return take("confirmed")
        live_status = getattr(self.provider, "live_status", None)
        if room.get("platform") != "douyin" or live_status is None or timeout <= 0:
            return None
        try:
            account = self.service.account(owner, value["account_id"])
            status = await asyncio.wait_for(live_status(account), timeout=max(0.01, timeout))
        except asyncio.CancelledError:
            raise
        except Exception:
            return None  # the full lookup decides (and reports) what went wrong
        if (
            isinstance(status, dict)
            and str(status.get("account_uid")) == str(account.get("uid"))
            and status.get("status") == "live"
            and str(status.get("room_id") or "") == room_id
        ):
            self.room_confirmed[key] = (time.monotonic(), room_id)
            return take("status")
        return None

    # Online-count sources of the interaction stream (live_wire), not of a room lookup.
    STREAM_ONLINE_SOURCES = frozenset(
        {
            "douyin_wss",
            "RoomStats.displayValue",
            "RoomUserSeq.total",
            "RoomUserSeq.onlineUserForAnchor",
        }
    )

    def light_status_poll(self, value, room):
        """Poll with the 1-call status check while the interaction stream keeps the online
        count fresh; otherwise the full lookup (which also brings the online count)."""
        if room.get("platform") != "douyin" or getattr(self.provider, "live_status", None) is None:
            return False
        online = value.get("online") if isinstance(value.get("online"), dict) else {}
        if online.get("source") not in self.STREAM_ONLINE_SOURCES:
            return False
        try:
            age = (
                datetime.fromisoformat(now()) - datetime.fromisoformat(online["observed_at"])
            ).total_seconds()
        except (KeyError, TypeError, ValueError):
            return False
        return 0 <= age <= 90

    def quiet_poll_delay(self, value, room):
        """降本 2: extra seconds before the next in-session status poll.

        While the interaction stream keeps the online count fresh (the same test as the light
        poll), the stream already carries the count and the end of the show (control message ->
        platform_end_observed), and a media failure re-resolves the room by itself; the poll is
        then only a low-frequency backstop (identity, a silently stalled stream). With
        ``live_status_poll_quiet_seconds`` > ``live_status_poll_seconds`` it runs that often;
        the moment the stream count goes stale the normal cadence applies again. Default 0:
        off, the old cadence.
        """
        quiet = self.setting_number("live_status_poll_quiet_seconds", 0, 0, 3600)
        poll = float(self.settings.get("live_status_poll_seconds", 60))
        if quiet <= poll or not self.light_status_poll(value, room):
            return 0.0
        return quiet - poll

    async def reconnect(self, owner, sid):
        if self.workers is not None:
            result = await self.workers.reconnect(owner, sid)
            if result is not None:
                return result
            # No worker holds it (its worker went away): end it; the page offers a new start.
            value = self.require(owner, sid)
            if value["status"] in ACTIVE:
                self.finish(owner, sid, "interrupted", "service_restart")
            raise ServiceError("live_inactive", "本场已停止，请重新开始接入。", 409)
        async with self.locks.setdefault(owner, asyncio.Lock()):
            value = self.require(owner, sid)
            if value["status"] not in ACTIVE:
                raise ServiceError("live_inactive", "本场已停止，请重新开始接入。", 409)
            await self.stop(owner, sid, reason="manual_reconnect", _locked=True)
            if self.pending_capture_resources(owner, sid=sid):
                self.update(
                    owner,
                    sid,
                    status="reconnecting",
                    stopped_at=None,
                    stop_reason="live_media_cleanup_pending",
                )
                self.require_capture_drained(owner, sid)
            remaining = operation_seconds(value, 25)
            if remaining <= 0:
                self.finish(owner, sid, "expired", session_end_reason(value))
                return self.view(owner, sid)
            # a reconnect shortly after a lookup (or with the room confirmed live by
            # one status call) reuses that room's pull address instead of a 4–8 s full lookup.
            # After a sound/picture failure the streamer asks for a fresh address: full lookup.
            media_failed = bool(value.get("last_media_failure") or value.get("media_degraded"))
            room = (
                None
                if media_failed
                else await self.reusable_room(owner, value, timeout=min(remaining, 10))
            )
            if (
                room is not None
                and self.cancel_requests.get((owner, sid), asyncio.Event()).is_set()
            ):
                self.finish(owner, sid, "stopped", "user_stop")
                return self.view(owner, sid)
            if room is None:
                remaining = operation_seconds(value, 25)
                if remaining <= 0:
                    self.finish(owner, sid, "expired", session_end_reason(value))
                    return self.view(owner, sid)
                resolved = await self.cancellable_resolution(
                    owner, sid, value["account_id"], remaining
                )
                if not resolved:
                    self.finish(owner, sid, "stopped", "user_stop")
                    return self.view(owner, sid)
                room = self.resolved[(owner, value["account_id"])][1]
            if end_reason := self.room_end_reason(value, room):
                self.finish(owner, sid, "stopped", end_reason)
                raise ServiceError("live_room_changed", "房间已变化或下播，请核对后开始新场。", 409)
            if room.get("status") != "live":
                self.finish(owner, sid, "failed", "media_reconnect_status_unknown")
                return self.view(owner, sid)
            if not session_open(value):
                self.finish(owner, sid, "expired", session_end_reason(value))
                return self.view(owner, sid)
            value = self.update(
                owner,
                sid,
                status="reconnecting",
                epoch=value["epoch"] + 1,
                stopped_at=None,
                stop_reason=None,
                media_available=False,
                last_media_failure=None,
                last_media_failure_code=None,
            )
            self.launch(owner, value, room)
            return self.view(owner, sid)

    async def select(self, owner, account):
        # Selecting an account only changes what this page shows. Sessions of other
        # accounts keep running (they may be open in another page of the workspace).
        self.service.account(owner, account)
        async with self.locks.setdefault(owner, asyncio.Lock()):
            return self.service.select(owner, account)

    async def cancellable_resolution(self, owner, sid, account, seconds):
        call = self.service.spawn(self.resolve(owner, account), kind="live_resolve")
        stop = self.service.spawn(
            self.cancel_requests.setdefault((owner, sid), asyncio.Event()).wait(),
            kind="live_stop_wait",
        )
        try:
            done, _ = await asyncio.wait(
                {call, stop}, timeout=seconds, return_when=asyncio.FIRST_COMPLETED
            )
            if stop in done:
                return False
            if call not in done:
                raise TimeoutError
            call.result()
            return True
        finally:
            for task in (call, stop):
                if not task.done():
                    task.cancel()
            await asyncio.gather(call, stop, return_exceptions=True)

    # Errors that a retry cannot change: identity or configuration, never a network blip.
    RENEWAL_FATAL = frozenset(
        {
            "live_identity_mismatch",
            "live_status_identity_mismatch",
            "live_room_identity_mismatch",
            "live_account_identity_missing",
            "live_disabled",
            "live_operation_not_allowed",
            "account_not_found",
        }
    )

    def renewal_limits(self):
        def number(key, default, low, high):
            try:
                value = float(self.settings.get(key, default))
            except (TypeError, ValueError):
                return default
            return min(max(value, low), high) if math.isfinite(value) else default

        return {
            "attempts": int(number("live_renewal_resolve_attempts", 4, 1, 6)),
            "timeout": number("live_renewal_resolve_timeout_seconds", 20, 1, 30),
            "budget": number("live_renewal_resolve_budget_seconds", 90, 1, 180),
            "backoff": number("live_renewal_resolve_backoff_seconds", 2, 0, 10),
        }

    async def renewal_resolution(self, owner, sid, value, *, epoch):
        """Re-check the room after a capture window ends, with bounded exponential backoff.

        Returns (outcome, room, reason): "live" with the room to relaunch, "ended" with a
        confirmed platform end reason, "cancelled"/"inactive" when the session is being
        stopped, or "failed" with the last static reason code once retries are exhausted.
        Exceptions are reduced to typed static codes; text, URLs and secrets are never kept.
        """
        from .live_diagnostics import error_fields

        limits = self.renewal_limits()
        cancel = self.cancel_requests.setdefault((owner, sid), asyncio.Event())
        started = time.monotonic()
        budget = operation_seconds(value, limits["budget"])
        # reuse the room already looked up when its address is still good.
        latest = self.store.get(owner, sid) or value
        reused = await self.reusable_room(owner, latest, timeout=min(limits["timeout"], budget))
        if reused is not None and not cancel.is_set():
            if latest.get("no_record_answers"):
                self.no_record_streak(owner, sid, None, epoch=epoch)  # live again
            return "live", reused, None
        reason, detail, tried = "media_reconnect_resolution_failed", {}, 0
        no_record = False
        for attempt in range(1, limits["attempts"] + 1):
            left = budget - (time.monotonic() - started)
            if left <= 0:
                break
            error = None
            try:
                ok = await self.cancellable_resolution(
                    owner, sid, value["account_id"], min(limits["timeout"], left)
                )
            except asyncio.CancelledError:
                raise
            except Exception as caught:
                error, ok = caught, True
            latest = self.store.get(owner, sid)
            if not latest or latest["status"] not in ACTIVE or latest["epoch"] != epoch:
                return "inactive", None, None
            if not ok or cancel.is_set():
                return "cancelled", None, "user_stop"
            if error is None:
                current = self.resolved[(owner, value["account_id"])][1]
                streak = self.no_record_streak(owner, sid, current, epoch=epoch)
                no_record = streak > 0
                trusted = streak >= NO_RECORD_ANSWERS
                if end_reason := self.room_end_reason(value, current, trust_no_record=trusted):
                    return "ended", current, end_reason
                if current.get("status") == "live":
                    if attempt > 1:
                        self.renewal_event(owner, sid, epoch, started, "connected", "connected")
                        log.info(
                            "live renewal resolved after retry sid=%s epoch=%s attempt=%s",
                            sid[:8],
                            epoch,
                            attempt,
                        )
                    return "live", current, None
                reason = "media_reconnect_status_unknown"
                detail = {"reason_code": reason, "exception_class": "Exception"}
            else:
                self.no_record_streak(owner, sid, None, epoch=epoch)  # an error breaks it
                no_record = False
                reason = "media_reconnect_resolution_failed"
                detail = error_fields(error, stage="room")
                code = getattr(error, "code", None) or (
                    error.args[0] if len(getattr(error, "args", ())) == 1 else None
                )
                if isinstance(code, str) and code in self.RENEWAL_FATAL:
                    detail["fatal"] = True
            tried = attempt
            retrying = not detail.get("fatal") and attempt < limits["attempts"]
            if retrying:
                self.renewal_event(
                    owner,
                    sid,
                    epoch,
                    started,
                    "retry",
                    "reconnecting",
                    reason_code=detail.get("reason_code", "unclassified"),
                    exception_class=detail.get("exception_class", "Exception"),
                )
            log.warning(
                "live renewal resolve failed sid=%s epoch=%s attempt=%s/%s reason=%s class=%s",
                sid[:8],
                epoch,
                attempt,
                limits["attempts"],
                detail.get("reason_code", "unclassified"),
                detail.get("exception_class", "Exception"),
            )
            if detail.get("fatal") or attempt >= limits["attempts"]:
                break
            delay = min(limits["backoff"] * 2 ** (attempt - 1), 15)
            if no_record:  # the next answer must be a separate one (NO_RECORD_MIN_GAP_SECONDS)
                delay = max(delay, NO_RECORD_MIN_GAP_SECONDS)
            if budget - (time.monotonic() - started) <= delay:
                break
            try:
                await asyncio.wait_for(cancel.wait(), timeout=delay)
            except TimeoutError:
                pass
            else:
                return "cancelled", None, "user_stop"
        elapsed_ms = int((time.monotonic() - started) * 1000)
        failure = {
            "reason_code": detail.get("reason_code", "unclassified"),
            "exception_class": detail.get("exception_class", "Exception"),
            "attempts": tried,
            "fatal": bool(detail.get("fatal")),
            "elapsed_ms": elapsed_ms,
            "capture_epoch": epoch,
            "at": now(),
        }
        try:
            self.store.mutate_session(
                owner, sid, lambda state: state.update(renewal_failure=failure)
            )
        except Exception:
            pass
        self.renewal_event(
            owner,
            sid,
            epoch,
            started,
            "failed",
            "failed",
            primary=True,
            reason_code=failure["reason_code"] if tried else reason,
            exception_class=failure["exception_class"],
        )
        # "fatal" (identity mismatch etc.) is returned directly, never re-read from the store.
        return ("fatal" if detail.get("fatal") else "failed"), None, reason

    def no_record_streak(self, owner, sid, current, *, epoch):
        """Consecutive "no live record" answers of this session's room lookups.

        Kept on the session itself (shared store), so a worker taking the session over
        carries on the count of the one that ran it. A reconnect or a takeover ends the
        session as ``platform_offline`` once it reaches NO_RECORD_ANSWERS: separate lookups
        at least NO_RECORD_MIN_GAP_SECONDS apart (an answer sooner than that does not add
        one), within NO_RECORD_WINDOW_SECONDS of the previous one (older: it starts again at
        1), never one answer. Any other answer, any lookup error and any sign the room is
        live (``current`` None or live) clears it. Returns the count after this answer (0
        when it is not a "no live record" one)."""
        missing = isinstance(current, dict) and current.get("status_reason") == NO_LIVE_RECORD
        at = time.time()

        def change(state):
            if not missing:
                state.pop("no_record_answers", None)
                state.pop("no_record_at", None)
                return
            count = int(state.get("no_record_answers") or 0)
            last = state.get("no_record_at")
            gap = at - last if isinstance(last, (int, float)) else None
            if count and gap is not None and 0 <= gap < NO_RECORD_MIN_GAP_SECONDS:
                return  # too soon after the last one: not a separate answer
            if not count or gap is None or gap < 0 or gap > NO_RECORD_WINDOW_SECONDS:
                count = 0  # none yet, an old outage, or the wall clock went back: start at 1
            state["no_record_answers"], state["no_record_at"] = count + 1, at

        try:
            if not missing and not (self.store.get(owner, sid) or {}).get("no_record_answers"):
                return 0  # nothing to clear: no write
            # Fenced by the capture epoch: a worker that lost the session counts nothing.
            value = self.store.mutate_session(owner, sid, change, epoch=epoch)
        except Exception:  # noqa: BLE001 - counting never breaks a reconnect
            return 0
        return int((value or {}).get("no_record_answers") or 0) if missing else 0

    def renewal_event(self, owner, sid, epoch, started, event, status, **fields):
        self.session_diagnostic(
            owner,
            sid,
            stage="room",
            event=event,
            status=status,
            branch="media",
            elapsed_ms=min(int((time.monotonic() - started) * 1000), 86_400_000),
            **fields,
        )

    def diagnostic_wanted(self, owner, sid, epoch, branch, status):
        """ASR reconnects per audio piece; keep its first connecting/connected per window only.

        The start-attempt record holds 256 events, and per-piece ASR churn used to crowd
        out later window renewals and the terminal failure.
        """
        seen = self.diagnostic_seen.setdefault((owner, sid, epoch), set())
        if branch != "asr" or status not in {"connecting", "connected"}:
            if branch == "asr":
                seen.clear()  # After a failure the next recovery is worth recording.
            return True
        if status in seen:
            return False
        seen.add(status)
        return True

    def speaker_attributor(self, owner, sid):
        from .live_speaker import SpeakerAttributor, shared_embedder

        key = owner, sid
        if key not in self.speakers:
            try:
                account_id = (self.require(owner, sid) or {}).get("account_id")
            except Exception:
                account_id = None  # no session record: in-memory voiceprint only
            embedder = None
            if self.settings.get("speaker_enabled", True) is not False:
                configured = self.settings.get("speaker_model_path")
                path = (
                    Path(configured)
                    if isinstance(configured, str) and configured
                    else self.service.store.root / "models" / "speaker_eres2netv2_zh.onnx"
                )
                embedder = shared_embedder(path)
            attributor = SpeakerAttributor(embedder)
            attributor.owner, attributor.account_id = owner, account_id
            self.speakers[key] = attributor
        return self.speakers[key]

    def voiceprint_lock(self, owner, account_id):
        import threading

        return self.voiceprint_locks.setdefault((owner, account_id), threading.Lock())

    def load_voiceprint(self, attributor):
        """Blocking (worker thread): bring in the account's stored host print once."""
        from .live_speaker import MODEL_SHA256

        if attributor.voiceprint_state != "pending":
            return
        attributor.voiceprint_state = "none"
        if self.voiceprints is None or not attributor.account_id:
            return
        with self.voiceprint_lock(attributor.owner, attributor.account_id):
            # Read inside the lock: a confirmation's forget cannot land in between.
            current = self.persona_marker(attributor.owner, attributor.account_id)
            generation = attributor.generation
            bank, marker = self.voiceprints.load(
                attributor.owner, attributor.account_id, MODEL_SHA256, current
            )
            attributor.persona_marker = marker
            # Inside the lock: a reset cannot slip between reading and taking the bank.
            taken = bool(bank) and attributor.load_bank(bank, generation)
        if taken:
            attributor.voiceprint_state = "loaded"
            attributor.saved_at = time.monotonic()
        else:
            attributor.voiceprint_state = "new"

    def save_voiceprint(self, attributor, *, force=False):
        """Blocking: persist the host bank when enough new windows were enrolled."""
        from .live_speaker import ENROLL_READY, MODEL_SHA256

        if (
            self.voiceprints is None
            or not attributor.account_id
            or attributor.voiceprint_state in ("pending", "disabled")
        ):
            return False
        if not force and (
            attributor.dirty < ENROLL_READY
            or time.monotonic() - attributor.saved_at < VOICEPRINT_SAVE_SECONDS
        ):
            return False  # cheap check first: no bank copy per transcript piece
        snapshot = attributor.persist_snapshot()
        if snapshot is None:
            return False
        bank, dirty, generation = snapshot
        with self.voiceprint_lock(attributor.owner, attributor.account_id):
            if generation != attributor.generation:
                return False  # reset in the meantime: never write the old print back
            self.voiceprints.save(
                attributor.owner,
                attributor.account_id,
                MODEL_SHA256,
                attributor.persona_marker,
                bank,
            )
        attributor.mark_persisted(dirty, generation)
        attributor.saved_at = time.monotonic()
        return True

    def persona_marker(self, owner, account_id):
        persona = self.service.store.get(owner, "persona", account_id)
        return (persona or {}).get("confirmed_at")

    def voiceprint_status(self, owner, account_id):
        from . import live_voiceprint

        current = self.persona_marker(owner, account_id)
        return {
            **live_voiceprint.status(self.service.store, owner, account_id, current),
            "persistence_enabled": self.voiceprints is not None,
        }

    def forget_voiceprint(self, owner, account_id):
        """Manual reset or portrait (re)confirmation: delete the stored print and drop it
        from running sessions of that account; it is rebuilt from new solo speech."""
        from . import live_voiceprint

        current = self.persona_marker(owner, account_id)
        with self.voiceprint_lock(owner, account_id):
            deleted = live_voiceprint.delete_row(self.service.store, owner, account_id)
            self.forget_running_voiceprints(owner, account_id, current)
        return {"deleted": bool(deleted), **self.voiceprint_status(owner, account_id)}

    def forget_running_voiceprints(self, owner, account_id, current=None):
        """Drop the print of this account's running sessions in this process (P2: the
        controller asks each worker to do this after deleting the stored row)."""
        if current is None:
            current = self.persona_marker(owner, account_id)
        for (key_owner, _), attributor in list(self.speakers.items()):
            if key_owner == owner and getattr(attributor, "account_id", None) == account_id:
                attributor.forget()
                attributor.persona_marker = current  # the rebuilt print's confirmation
                attributor.saved_at = time.monotonic()

    async def pk_resume_room(self, owner, sid, epoch, room):
        """``room`` for a new events connection, carrying the session's last stored PK
        state. The new PkTracker keeps it until a frame confirms or replaces it and drops
        it when nothing does (live_pk.PkTracker.resume / tick). The
        old reset to idle showed "no PK" for minutes of a running battle. A stored state
        too old to carry over is closed here (idle), as the old reset did."""
        try:
            stored = (self.require(owner, sid).get("pk") or {}) if owner else {}
        except Exception:
            stored = {}
        if not isinstance(stored, dict) or stored.get("phase") in (None, "idle"):
            return room
        if not pk_resume_fresh(stored, time.time() * 1000):
            await self.close_stored_pk(owner, sid, epoch, "resume_stale")
            return room
        try:
            # Created if missing (after a service restart): transcripts of the resumed
            # link must be labelled as PK time, not as solo speech.
            attributor = self.speaker_attributor(owner, sid)
            if not attributor.in_pk:
                attributor.observe_pk(stored)
        except Exception:
            logging.getLogger(__name__).warning("live pk resume attributor skipped")
        return {**room, "pk_resume": stored}

    async def close_stored_pk(self, owner, sid, epoch, cause):
        """Write idle over a stored PK / 连麦 state that can no longer be current."""
        try:
            await self.emit(
                owner,
                sid,
                epoch,
                {
                    "kind": "pk_state",
                    "source": "douyin_wss",
                    "method": "local.pk_tracker",
                    "source_id": f"pk_state:close:{cause}:{time.time_ns()}",
                    "text": "连麦/PK 已结束",
                    "nickname": None,
                    "nickname_status": "not_applicable",
                    "pk": {"phase": "idle"},
                    "pk_cause": cause,
                    "received_at": now(),
                },
            )
        except Exception:
            logging.getLogger(__name__).warning("live pk close skipped", exc_info=True)
        attributor = self.speakers.get((owner, sid))
        if attributor is not None and attributor.in_pk:
            attributor.observe_pk({"phase": "idle"})

    async def label_speakers(self, owner, sid, event):
        """Final ASR piece → per-utterance labels and a piece-level ``speaker``.

        Optional and fail-safe: any problem leaves the event exactly as it was.
        """
        try:
            return await self._label_speakers(owner, sid, event)
        except Exception:
            logging.getLogger(__name__).warning("live speaker labelling skipped", exc_info=True)
            return event

    async def _label_speakers(self, owner, sid, event):
        """Speaker attribution is not part of the open edition."""
        return event

    async def emit(self, owner, sid, epoch, event):
        value = self.require(owner, sid)
        if value["epoch"] != epoch or value["status"] not in ACTIVE or not session_open(value):
            return
        if event.get("kind") in (
            "asr_partial",
            "asr_final",
            "asr_incomplete",
            "pk_state",
            "pk_signal",
            "connection",
        ):
            event = await self.label_speakers(owner, sid, event)
        allowed = {
            "kind",
            "picture",  # media "connected" with picture=unavailable (sound only)
            "gift_id",
            "group_count",
            "repeat_count",
            "combo_count",
            "repeat_end",
            "action",
            "gift_diamonds",
            "gift_name",
            "gift_name_source",
            "gift_diamonds_source",
            "gift_combo",
            "gift_count",
            "gift_tier",
            "gift_platform",  # 快手礼物：价格只查快手礼物表，不借抖音同 id/同名礼物的价
            "gift_price_basis",  # 快手：免费礼物 / 参考价（非官方），
            "gift_wire",
            "gift_validation",
            "gift_scope",
            "receiver_uid",
            "group_id",
            "fanclub_level",
            "fanclub_name",
            "pay_grade",
            "badge_validation",
            # viewer profile facts and the session's top-3 contribution board.
            "avatar_url",
            "display_id",
            "sec_uid",
            "gender",
            "follower_count",
            "top_viewers",
            "fanclub_action",
            "viewer_role",
            "on_mic",  # a chat from a guest on the 连麦 list (live_providers)
            "platform_admin",
            "duplicate_of",
            "source_id",
            "source",
            "text",
            "nickname",
            "nickname_status",
            "author_id",
            "source_at",
            "source_time",
            "source_time_raw",
            "piece_id",
            "segment_id",
            "revision",
            "is_final",
            "start_ms",
            "end_ms",
            "audio_start_ms",
            "audio_end_ms",
            "metrics",
            "status",
            "branch",
            "message",
            "reason",
            "failure_code",  # static input code (live_capture.failure_code)
            "method",
            "gap",
            "gap_started_at",
            "gap_coverage",
            "attempt",
            "room_ended",
            "connection_epoch",
            "final_status",
            "final_engine",  # 降本 1: "stream" / "flash" (only with live_asr_final_source=stream)
            "audio_format",
            "audio_ref",
            "audio_sha256",
            "audio_registration",
            "timing_issues",
            "pk",
            "pk_cause",
            "pk_phase",
            "pk_opponent",
            "pk_opponents",
            "speaker",
            "speaker_basis",
            "segments",
            "gift_feed",
        }
        item = {k: v for k, v in event.items() if k in allowed}
        if "gift_feed" in item:
            from .live_gift_auth import clean_feed

            item["gift_feed"] = clean_feed(item["gift_feed"])
            if item["gift_feed"] is None or item["kind"] != "connection":
                item.pop("gift_feed")
        if isinstance(item.get("metrics"), dict):
            metric_fields = item["metrics"]
            item["metrics"] = finite_metric_fields(metric_fields)
            if "online" in metric_fields:
                item["metrics"]["online"] = online_metric(metric_fields["online"])
        # Provider IDs remain strings; signed stream URLs never enter this projection.
        item["kind"] = str(item.get("kind", "unknown"))[:80]
        for key in ("text", "nickname", "message"):
            if key in item and item[key] is not None:
                item[key] = str(item[key])[: 4000 if key == "text" else 200]
        if item["kind"] in {"chat", "enter", "gift", "like", "social", "fanclub"}:
            self.annotate_viewer(owner, sid, value, item, event)
        source_id = event.get("source_id")
        if source_id:
            item["dedup_key"] = f"{value['room']['id']}:{item['kind']}:{source_id}"
        if item["kind"].startswith("asr_"):
            item["dedup_key"] = (
                f"asr:{epoch}:{item.get('piece_id', item.get('segment_id'))}:"
                f"{item.get('revision', 0)}:{item['kind']}"
            )
            item["start_ms"] = item.get("start_ms", item.get("audio_start_ms"))
            item["end_ms"] = item.get("end_ms", item.get("audio_end_ms"))
        accepted = self.store.append(
            owner, sid, epoch, item, limit=int(self.settings.get("live_event_limit", 50000))
        )
        if not accepted:
            return
        try:
            self.advice.ring(owner, sid, item["kind"], item.get("text"))
        except Exception:  # noqa: BLE001 - a wake-up only; the runner's own tick still comes
            log.exception("advice ring failed")
        from .live_audience import AudienceStore

        ledger = AudienceStore(self.service.store).ingest(
            owner,
            sid,
            accepted
            if isinstance(accepted, dict)
            else {**item, "seq": self.require(owner, sid)["cursor"], "received_at": now()},
        )
        self.remember_staff(owner, sid, ledger)
        branch = item.get("branch")
        if (
            item["kind"] == "connection"
            and item.get("status") in {"failed", "reconnecting"}
            and item.get("reason")
        ):
            # B-1: every channel drop and its static reason code in the internal log.
            log.info(
                "live channel sid=%s epoch=%s branch=%s status=%s reason=%s attempt=%s",
                sid[:8],
                epoch,
                branch,
                item.get("status"),
                item.get("reason"),
                item.get("attempt"),
            )
        if item["kind"] == "connection" and self.diagnostic_wanted(
            owner, sid, epoch, branch, item.get("status")
        ):
            self.session_diagnostic(
                owner,
                sid,
                stage="media_open"
                if branch == "media"
                else branch
                if branch in {"asr", "events"}
                else "session",
                event=item.get("status")
                if item.get("status") in {"connecting", "connected", "reconnecting", "failed"}
                else "error",
                status=item.get("status", "unknown"),
                branch=branch,
                reason_code=item.get("reason", "unclassified"),
            )

        def apply(value):
            if item["kind"] == "connection" and branch in value["connections"]:
                value["connections"][branch] = {
                    "status": item.get("status", "unknown"),
                    "message": item.get("message", ""),
                }
                if branch == "events" and item.get("gift_feed"):
                    value["gift_feed"] = item["gift_feed"]
                if branch == "asr":
                    # The source of this capture window has no audio track (live_capture).
                    if item.get("reason") == "live_source_no_audio":
                        value["audio_track"] = "missing"
                    else:  # any other recognition state comes from a source with sound
                        value.pop("audio_track", None)
                if branch == "media":
                    # a Kuaishou H.265 capture without a decoder keeps the sound
                    # only; the page shows that instead of waiting for a picture. Any other
                    # media state (a failure, the next capture epoch) clears it.
                    if item.get("status") == "connected" and item.get("picture") == "unavailable":
                        value["picture_unavailable"] = True
                    else:
                        value.pop("picture_unavailable", None)
                if branch == "media" and item.get("status") == "failed":
                    value["last_media_failure"] = item.get("reason")
                    code = item.get("failure_code")
                    value["last_media_failure_code"] = (
                        code
                        if isinstance(code, str) and self.FAILURE_CODE.fullmatch(code)
                        else None
                    )
                if (
                    branch == "media"
                    and item.get("status") == "reconnecting"
                    and item.get("reason") in WINDOW_REASONS
                    and value.get("continuous") is True
                ):
                    value["window_end_reason"] = item["reason"]
            if (
                item.get("gap") is True
                or item.get("reason") in WINDOW_REASONS
                or (
                    item["kind"] == "connection"
                    and branch in {"media", "events"}
                    and item.get("status") == "failed"
                )
            ):
                self.close_online(value, accepted["received_at"])
            if "online" in item.get("metrics", {}):
                self.observe_online(value, item["metrics"]["online"], accepted["received_at"])
            if item["kind"] in {"asr_partial", "asr_final"}:
                value["connections"]["asr"] = {"status": "connected", "message": "语音识别已连接"}
                # B-4: the audio status shown on the page follows received transcripts.
                value["last_transcript_at"] = accepted["received_at"]
                value.pop("audio_track", None)
            if (
                value.get("continuous") is True
                and type(item.get("audio_end_ms")) is int
                and item["audio_end_ms"] >= 0
            ):
                value["audio_offset_ms"] = max(
                    value.get("audio_offset_ms", 0), item["audio_end_ms"]
                )

        value = self.store.mutate_session(owner, sid, apply, epoch=epoch, active=True)
        if value is None:
            return
        if getattr(self, "handover_marks", None):
            self.note_handover(
                owner,
                sid,
                epoch,
                connected=item["kind"] == "connection"
                and branch == "events"
                and item.get("status") == "connected",
                event=item["kind"] != "connection",
            )
        if item.get("room_ended") is True:
            self.finish(owner, sid, "stopped", "platform_end_observed")
            self.stops[(owner, sid)].set()

    def remember_staff(self, owner, sid, ledger):
        """Keep the small staff/recent-text part of the audience ledger in memory."""
        state = {
            "staff": dict((ledger or {}).get("staff") or {}),
            "recent_texts": dict((ledger or {}).get("recent_texts") or {}),
        }
        self.staff_state[(owner, sid)] = state
        while len(self.staff_state) > 64:
            self.staff_state.pop(next(iter(self.staff_state)))
        return state

    def annotate_viewer(self, owner, sid, value, item, event):
        """viewer_role (自己人/场控/迎宾) and duplicate_of on an event before it is stored."""
        from .live_audience import AudienceStore
        from .live_staff import annotate

        try:
            account_id = value.get("account_id")
            insiders = self.insiders(owner, account_id)
            item["room_admin"] = event.get("room_admin") is True
            state = self.staff_state.get((owner, sid))
            if state is None:
                state = self.remember_staff(
                    owner, sid, AudienceStore(self.service.store).get(owner, sid)
                )
            annotate(item, state, insiders, at=now())
        except Exception:  # noqa: BLE001 - labels never block the event itself
            for key in ("room_admin", "viewer_role", "platform_admin", "duplicate_of"):
                item.pop(key, None)  # never keep an unjudged or upstream role

    def media_directory(self, sid, epoch):
        return self.service.store.root / "live-media" / sid / str(epoch)

    @staticmethod
    def room_end_reason(value, current, *, trust_no_record=False):
        """Why the platform says this session's room ended, or None.

        An "offline" read only from a missing live record (``no_live_record``) ends a
        running session only when the caller trusts it (``trust_no_record``): the reconnect
        after the stream already dropped, on its last attempt. The periodic poll, while
        the stream still flows, never ends a session on one such answer.
        """
        if current.get("room_id") and str(current["room_id"]) != value["room"]["id"]:
            return "room_changed"
        if current.get("status") == "offline":
            if current.get("status_reason") == NO_LIVE_RECORD and not trust_no_record:
                return None
            return "platform_offline"
        return None

    def cleanup_hls(self, directory):
        """Only closed playback cache files; audio evidence and manifests remain intact."""
        if directory.is_symlink() or not directory.is_dir():
            return
        for path in directory.iterdir():
            if (
                not path.is_symlink()
                and path.is_file()
                and re.fullmatch(r"(?:index\.m3u8(?:\.tmp)?|segment-\d+\.ts(?:\.tmp)?)", path.name)
            ):
                path.unlink(missing_ok=True)

    async def consume(self, owner, sid, epoch, generator, branch):
        try:
            async for event in generator:
                await self.emit(owner, sid, epoch, event)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if isinstance(error, ValueError) and str(error) in {
                "live_event_limit",
                "live_event_size_limit",
            }:
                self.finish(owner, sid, "stopped", str(error))
                self.stops[(owner, sid)].set()
                return
            from .live_diagnostics import error_fields

            detail = error_fields(error, stage="media_open" if branch == "media" else branch)
            self.session_diagnostic(
                owner,
                sid,
                stage="media_open" if branch == "media" else branch,
                event="failed",
                status="failed",
                branch=branch,
                error=error,
            )
            await self.emit(
                owner,
                sid,
                epoch,
                {
                    "kind": "connection",
                    "branch": branch,
                    "status": "failed",
                    "message": "连接异常，现有资料保留，可手动重连。",
                    "reason": detail.get("reason_code", "unclassified"),
                },
            )

    async def run(self, owner, sid, epoch, room, stop):
        tasks, login_tasks = [], []
        holder_checked, moved_away = 0, False
        media_dir = self.media_directory(sid, epoch)
        try:
            value = self.require(owner, sid)
            media_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

            def authorized():
                try:
                    check_lease(self.service.store)
                except WorkspaceResetError:
                    return False
                state = self.store.get(owner, sid)
                return bool(
                    state
                    and state["epoch"] == epoch
                    and state["status"] in ACTIVE
                    and not stop.is_set()
                    and session_open(state)
                    and self.still_holder(owner, sid)
                )

            def audio_saved(data):
                reference = data.get("audio_ref")
                if not isinstance(reference, str):
                    raise ValueError("audio_reference_required")
                path = self.service.store.root / reference
                if path.is_symlink() or not path.resolve().is_relative_to(media_dir / "audio"):
                    raise ValueError("audio_reference_invalid")
                if path.stat().st_size > 700000:
                    raise ValueError("audio_piece_size_limit")
                if hashlib.sha256(path.read_bytes()).hexdigest() != data.get("audio_sha256"):
                    raise ValueError("audio_hash_mismatch")
                allowed = {
                    "piece_id",
                    "audio_ref",
                    "audio_sha256",
                    "audio_format",
                    "audio_start_ms",
                    "audio_end_ms",
                    "duration_ms",
                    "status",
                }
                self.store.audio_saved(
                    owner, sid, epoch, {k: v for k, v in data.items() if k in allowed}
                )

            options = {
                **room,
                "_capture_source": self.capture_source(owner, sid),
                "asr_enabled": value["asr_enabled"] and self.asr_availability()["asr_available"],
                "_continuous": value.get("continuous") is True,
                "_audio_offset_ms": value.get("audio_offset_ms", 0),
                "_authorize": authorized,
                "_on_audio_saved": audio_saved,
                "_workspace_registry": SessionRegistry(self.service.registry, sid),
                "_workspace_store": self.service.store,
                "_diagnostic": lambda **event: self.diagnostic(
                    owner, value.get("start_attempt_id"), capture_epoch=epoch, **event
                ),
            }

            def spawn_media():
                return self.service.spawn(
                    self.consume(
                        owner, sid, epoch, self.provider.capture(options, stop, media_dir), "media"
                    ),
                    kind="live_media",
                )

            tasks.append(spawn_media())
            media_started_at = time.monotonic()
            switch_deadline = None  # set while an audio-only capture is being switched
            if self.events_supported(room):
                events_room = await self.pk_resume_room(owner, sid, epoch, room)
                events_room = self.with_gift_auth(owner, sid, value, events_room)
                events_room = self.with_prepared_events(owner, sid, events_room)
                tasks.append(
                    self.service.spawn(
                        self.consume(
                            owner, sid, epoch, self.provider.events(events_room, stop), "events"
                        ),
                        kind="live_events",
                    )
                )
            source = room.get("media_source")
            source = source if isinstance(source, dict) else None
            self.update(owner, sid, status="running", media_source=source)
            # A move into this worker is "connected" once running with interactions up (a
            # room without an interaction stream: once running).
            self.note_handover(
                owner, sid, epoch, running=True, connected=not self.events_supported(room)
            )
            # B-1: which kind of pull address this epoch uses (host only, no signature).
            log.info(
                "live media source sid=%s epoch=%s format=%s quality=%s host=%s",
                sid[:8],
                epoch,
                (source or {}).get("format"),
                (source or {}).get("quality"),
                (source or {}).get("host"),
            )
            if epoch > 1 and room.get("online"):
                # A reused room carries no count: recording None would cut coverage.
                self.record_online(owner, sid, room.get("online"), epoch=epoch)
            next_check = time.monotonic() + float(self.settings.get("live_status_poll_seconds", 60))
            media_ready_at = None  # monotonic time this epoch's picture became playable
            degraded_retry_at = None  # set while media is down but interactions continue
            events_restarts, events_retry_at = 0, None
            events_started_at = time.monotonic()
            # 登录有效性定时检查: shortly after the first connection, then every few minutes.
            from .live_login import check_interval

            login_check_at, login_task = time.monotonic() + 10, None
            while not stop.is_set():
                value = self.require(owner, sid)
                if not session_open(value):
                    self.finish(owner, sid, "expired", session_end_reason(value))
                    break
                if self.unattended(owner, sid):
                    log.warning("live unattended, stopping sid=%s", sid[:8])
                    self.finish(owner, sid, "stopped", self.UNATTENDED_REASON)
                    break
                self.flush_audience_due(owner, sid)
                if self.media_switches.get((owner, sid)) == epoch and not stop.is_set():
                    # 方案 B, audio mode: the page could not play the platform picture. Restart
                    # only this capture onto the picture tier, same room and epoch: no lookup,
                    # no session stop; the interactions branch keeps running.
                    if not tasks[0].done():
                        await self.cancel_capture_tasks(owner, [tasks[0]], sid)
                    if switch_deadline is None:
                        switch_deadline = time.monotonic() + self.MEDIA_SWITCH_DRAIN_SECONDS
                    pending = self.pending_capture_resources(owner, sid=sid)
                    if pending and time.monotonic() < switch_deadline:
                        await asyncio.sleep(0.5)  # let the old capture finish closing
                        continue
                    self.media_switches.pop((owner, sid), None)
                    switch_deadline = None
                    if not pending and not stop.is_set():
                        latest = self.require(owner, sid)
                        options["_capture_source"] = self.capture_source(owner, sid)
                        options["_resume_audio_dir"] = True
                        options["_audio_offset_ms"] = latest.get("audio_offset_ms", 0)
                        tasks[0] = spawn_media()
                        media_started_at = time.monotonic()
                        # A capture that was degraded is replaced by this one: its pending
                        # retry must not cancel the new picture later.
                        degraded_retry_at = None
                        log.info("live direct fallback restarted capture sid=%s", sid)
                    # Still pending after the bound: the normal media-failure path below takes
                    # over; with resources still stuck it ends the session as
                    # live_media_cleanup_pending, like any other stuck capture.
                if (
                    (
                        self.audio_only_epochs.get((owner, sid)) == epoch
                        or value.get("picture_unavailable")
                    )
                    and media_ready_at is None
                    and not tasks[0].done()
                    and time.monotonic() - media_started_at >= self.AUDIO_ONLY_READY_SECONDS
                ):
                    # Audio-only capture writes no playlist: a capture that keeps running
                    # counts as "media ready" (fresh retry budget, degraded notice cleared).
                    media_ready_at = time.monotonic()
                    self.played_epochs[(owner, sid)] = epoch  # this epoch played
                    if value.get("media_degraded"):
                        self.recover_media(owner, sid, epoch, value)
                    if value.get("picture_unavailable"):
                        # Sound flowing is as good as a playlist: an earlier
                        # "no live record" does not carry on.
                        self.no_record_streak(owner, sid, None, epoch=epoch)
                if len(tasks) > 1 and tasks[1].done() and not stop.is_set():
                    # Interactions dropped for good inside the provider: restart only that
                    # branch with backoff (the picture and transcript keep running).
                    if events_retry_at is None:
                        if time.monotonic() - events_started_at >= 300:
                            events_restarts = 0  # The last run was stable: fresh budget.
                        if events_restarts < self.events_restart_limit():
                            backoff = self.setting_number(
                                "live_events_restart_backoff_seconds", 15, 0, 120
                            )
                            events_retry_at = time.monotonic() + min(
                                backoff * 2 ** min(events_restarts, 3), 120
                            )
                        elif tasks[0].done():
                            self.finish(owner, sid, "failed", "live_connection_lost")
                            break
                    elif time.monotonic() >= events_retry_at:
                        events_restarts, events_retry_at = events_restarts + 1, None
                        events_started_at = time.monotonic()
                        self.session_diagnostic(
                            owner,
                            sid,
                            stage="events",
                            event="reconnecting",
                            status="reconnecting",
                            branch="events",
                            reason_code="live_events_restart",
                        )
                        events_room = await self.pk_resume_room(owner, sid, epoch, room)
                        events_room = self.with_gift_auth(owner, sid, value, events_room)
                        tasks[1] = self.service.spawn(
                            self.consume(
                                owner, sid, epoch, self.provider.events(events_room, stop), "events"
                            ),
                            kind="live_events",
                        )
                retry_due = degraded_retry_at is not None and time.monotonic() >= degraded_retry_at
                if tasks[0].done() and self.audio_only_epochs.get((owner, sid)) == epoch:
                    # Fresh read: the capture may have ended during an await in this iteration.
                    latest = self.require(owner, sid)
                    window_ended = latest.get("window_end_reason") in WINDOW_REASONS and not (
                        latest.get("last_media_failure")
                    )
                else:
                    window_ended = True
                if not window_ended:
                    # 方案 B: an audio-only capture that failed (not a normal window end) is
                    # relaunched on the picture tier, e.g. when the audio tier had no audio.
                    self.capture_overrides[(owner, sid)] = "standby"
                    self.audio_only_epochs.pop((owner, sid), None)
                if (tasks[0].done() and degraded_retry_at is None) or retry_due:
                    # Normal input windows renew the same session, not its advice generation.
                    boundary = value.get("window_end_reason")
                    attempts = value.get("media_reconnects", 0)
                    if media_ready_at is not None and time.monotonic() - media_ready_at >= 300:
                        attempts = 0  # A picture that ran a while earns a fresh fast budget.
                    failure = value.get("last_media_failure")
                    normal = (
                        value.get("continuous") is True
                        and boundary in WINDOW_REASONS
                        and not failure
                        and not retry_due
                    )
                    retryable = failure not in {
                        "live_media_byte_limit",
                        "live_media_cleanup_incomplete",
                    }
                    if not (normal or retry_due or (attempts < 2 and retryable)) and (
                        self.can_degrade(value, tasks, failure)
                    ):
                        degraded_retry_at = await self.degrade_media(
                            owner, sid, epoch, value, failure
                        )
                        continue
                    if normal or retry_due or (attempts < 2 and retryable):
                        stop.set()
                        await self.cancel_capture_tasks(owner, tasks, sid)
                        if normal:
                            self.store.mark_unfinished(owner, sid, boundary, epoch=epoch)
                        try:
                            self.require_capture_drained(owner, sid)
                        except ServiceError:
                            self.finish(owner, sid, "failed", "live_media_cleanup_pending")
                            return
                        self.cleanup_hls(media_dir)
                        remaining = operation_seconds(value, 25)
                        if remaining > 0:
                            async with self.locks.setdefault(owner, asyncio.Lock()):
                                latest = self.require(owner, sid)
                                if latest["status"] not in ACTIVE:
                                    return
                                if self.cancel_requests[(owner, sid)].is_set():
                                    self.finish(owner, sid, "stopped", "user_stop")
                                    return
                                self.update(
                                    owner, sid, status="reconnecting", media_available=False
                                )
                            # A window renewal must survive one slow or flaky status lookup:
                            # bounded retries, and only a confirmed end stops. It runs outside
                            # the owner lock so reconnect/select/start are not held for the
                            # whole retry budget; they cancel this task instead.
                            outcome, current, reason = await self.renewal_resolution(
                                owner, sid, value, epoch=epoch
                            )
                            async with self.locks.setdefault(owner, asyncio.Lock()):
                                latest = self.store.get(owner, sid)
                                if (
                                    outcome == "inactive"
                                    or not latest
                                    or latest["status"] not in ACTIVE
                                    or latest["epoch"] != epoch
                                ):
                                    return
                                if (
                                    outcome == "cancelled"
                                    or self.cancel_requests[(owner, sid)].is_set()
                                ):
                                    self.finish(owner, sid, "stopped", "user_stop")
                                    return
                                if outcome == "ended":
                                    self.finish(owner, sid, "stopped", reason)
                                    return
                                if outcome != "live":
                                    # A sound retry (fast or degraded) must not end a session
                                    # whose interactions still work just because one room lookup
                                    # failed: keep the last room (interactions resume, the sound
                                    # degrades again) and re-resolve on the next retry.
                                    if not (
                                        outcome == "failed"
                                        and not normal
                                        and (latest.get("room") or {}).get("platform")
                                        in {"douyin", "kuaishou"}
                                    ):
                                        self.finish(owner, sid, "failed", reason)
                                        return
                                    current = room
                                if not session_open(latest):
                                    self.finish(owner, sid, "expired", session_end_reason(value))
                                    return
                                updated = self.update(
                                    owner,
                                    sid,
                                    epoch=epoch + 1,
                                    status="reconnecting",
                                    media_available=False,
                                    media_reconnects=attempts if normal else attempts + 1,
                                    capture_windows=value.get("capture_windows", 0) + int(normal),
                                    last_window_reason=boundary if normal else None,
                                    window_end_reason=None,
                                    last_media_failure=None,
                                    last_media_failure_code=None,
                                )
                                self.launch(owner, updated, current)
                                return
                        self.finish(owner, sid, "expired", session_end_reason(value))
                        break
                    self.finish(owner, sid, "failed", failure or "media_connection_ended")
                    break
                playlist = media_dir / "index.m3u8"
                if not tasks[0].done() and playlist.is_file() and not value["media_available"]:
                    media_ready_at = time.monotonic()
                    self.played_epochs[(owner, sid)] = epoch  # this epoch played
                    if value.get("media_degraded"):
                        self.recover_media(owner, sid, epoch, value)
                    self.update(owner, sid, media_available=True)
                    # The stream plays: an earlier "no live record" does not carry on.
                    self.no_record_streak(owner, sid, None, epoch=epoch)
                    await self.emit(
                        owner,
                        sid,
                        epoch,
                        {
                            "kind": "connection",
                            "branch": "media",
                            "status": "connected",
                            "message": "同源直播画面",
                        },
                    )
                if (
                    time.monotonic() >= login_check_at
                    and (login_task is None or login_task.done())
                    and (owner, sid) in self.gift_auths
                ):
                    login_check_at = time.monotonic() + check_interval(self.settings)
                    login_task = self.service.spawn(
                        self.check_session_login(owner, sid), kind="live_login_check"
                    )
                    login_tasks.append(login_task)
                if time.monotonic() >= next_check and time.monotonic() >= (
                    next_check + self.quiet_poll_delay(value, room)
                ):
                    next_check = time.monotonic() + float(
                        self.settings.get("live_status_poll_seconds", 60)
                    )
                    try:
                        remaining = operation_seconds(value, 30)
                        polled = self.service.account(owner, value["account_id"])
                        # 1 data call instead of 2 while the online count is fresh.
                        light = self.light_status_poll(value, room)
                        current = await asyncio.wait_for(
                            self.provider.live_status(polled)
                            if light
                            else self.provider.resolve(polled),
                            timeout=max(0.01, min(remaining, 30)),
                        )
                        expected_uid = self.service.account(owner, value["account_id"])["uid"]
                        if str(current.get("account_uid")) != str(expected_uid):
                            self.finish(owner, sid, "failed", "live_identity_mismatch")
                            break
                        if end_reason := self.room_end_reason(value, current):
                            self.finish(owner, sid, "stopped", end_reason)
                            break
                        if current.get("status_reason") == NO_LIVE_RECORD:
                            # one such answer never ends a running session (the
                            # reconnect after the stream drops decides); say it as before.
                            self.mark_online_stale(owner, sid)
                            await self.emit(
                                owner,
                                sid,
                                epoch,
                                {
                                    "kind": "status_unknown",
                                    "text": "当前平台状态未确认，保留接收状态。",
                                },
                            )
                        else:
                            key = owner, value["account_id"]
                            if light:
                                if current.get("status") == "live" and current.get("room_id"):
                                    self.room_confirmed[key] = (
                                        time.monotonic(),
                                        str(current["room_id"]),
                                    )
                            elif current.get("status") == "live":
                                # A full poll is as good as a lookup: reconnects may reuse it.
                                self.resolved[key] = (time.monotonic(), current)
                            if current.get("status") == "live" and (
                                self.store.get(owner, sid) or {}
                            ).get("no_record_answers"):
                                # Live again: an earlier "no live record" does not carry on.
                                self.no_record_streak(owner, sid, None, epoch=epoch)
                            if not light:  # a status check carries no count: no false gap
                                self.record_online(owner, sid, current.get("online"), epoch=epoch)
                    except TimeoutError:
                        if not session_open(value):
                            self.finish(owner, sid, "expired", session_end_reason(value))
                            break
                        self.mark_online_stale(owner, sid)
                        await self.emit(
                            owner,
                            sid,
                            epoch,
                            {"kind": "status_unknown", "text": "平台状态查询超时。"},
                        )
                    except Exception:
                        self.mark_online_stale(owner, sid)
                        await self.emit(
                            owner,
                            sid,
                            epoch,
                            {
                                "kind": "status_unknown",
                                "text": "当前平台状态未确认，保留接收状态。",
                            },
                        )
                if self.worker is not None:
                    holder_checked += 1
                    if holder_checked % 4 == 0 and not self.still_holder(owner, sid):
                        # P2 step 4: moved to another worker (or released): stop here, write
                        # nothing more; the new holder carries the session on.
                        log.warning("live run stops, not the holder sid=%s", sid[:8])
                        self.worker_terms.pop((owner, sid), None)
                        self.worker_closing.pop((owner, sid), None)
                        moved_away = True
                        break
                await asyncio.sleep(0.5)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.finish(owner, sid, "failed", type(error).__name__)
        finally:
            stop.set()
            for task in login_tasks:
                if not task.done():
                    task.cancel()
            await self.cancel_capture_tasks(owner, tasks, sid)
            if not self.pending_capture_resources(owner, sid=sid, exclude=asyncio.current_task()):
                self.cleanup_hls(media_dir)
            self.diagnostic_seen.pop((owner, sid, epoch), None)
            key = owner, sid
            if key in self.moved_keys:
                self.moved_keys.discard(key)
                moved_away = True
            if self.tasks.get(key) is asyncio.current_task():
                # Save while the attributor is still registered, so a reset arriving
                # during the save reaches it (generation check); always unregister.
                attributor = self.speakers.get(key)
                try:
                    if attributor is not None and not moved_away:
                        try:
                            # Off the event loop: a busy database must not stall others.
                            await asyncio.to_thread(self.save_voiceprint, attributor, force=True)
                        except Exception:
                            logging.getLogger(__name__).warning(
                                "live speaker voiceprint save skipped"
                            )
                finally:
                    self.speakers.pop(key, None)
                    self.tasks.pop(key, None)
                    self.stops.pop(key, None)
                    # Reads during this cleanup re-recorded it (finish() popped it already);
                    # a relaunch starts a fresh window anyway (unattended() setdefault).
                    self.viewed.pop(key, None)
            if moved_away:
                # P2 step 4: this run is over; its advice task and memory go too (no writes).
                self.viewed.pop(key, None)
                self.release_soon(owner, sid)

    def events_restart_limit(self):
        return int(self.setting_number("live_events_restart_limit", 10, 0, 50))

    def can_degrade(self, value, tasks, failure):
        """Keep a session whose picture failed when its interaction branch is still useful."""
        return (
            self.events_supported(value.get("room"))
            and len(tasks) > 1
            and failure != "live_media_cleanup_incomplete"
            and value.get("status") in ACTIVE
        )

    DEGRADED_MESSAGES = {
        "live_media_input_failed": "直播声音和画面拉取失败（平台给的拉流地址暂时连不上）",
        "live_media_time_limit": "直播声音和画面长时间没有数据",
        "live_media_ended": "直播声音和画面中断",
        "media_connection_ended": "直播声音和画面中断",
    }

    # Floor for the steady sound-retry interval: each retry re-resolves the room (data source calls).
    MIN_STEADY_RETRY_SECONDS = 30

    def degraded_retry_delay(self, retries):
        """Seconds to the next automatic picture/sound retry: never gives up while the session runs.

        The first ``live_media_degraded_retries`` retries back off exponentially from
        ``live_media_degraded_backoff_seconds``; after that the session keeps retrying every
        ``live_media_degraded_steady_seconds`` (default 180, at most 300) until the sound is
        back or the session ends.: a session stopped retrying after 6 attempts and
        the streamer went a whole evening without transcription.
        """
        fast = int(self.setting_number("live_media_degraded_retries", 6, 0, 20))
        base = self.setting_number("live_media_degraded_backoff_seconds", 30, 0, 300)
        steady = self.setting_number(
            "live_media_degraded_steady_seconds", 180, self.MIN_STEADY_RETRY_SECONDS, 300
        )
        if retries < fast:
            return min(base * 2**retries, steady)
        return steady

    async def degrade_media(self, owner, sid, epoch, value, failure):
        """Sound/picture unavailable: keep interactions, explain, schedule the next retry.

        Returns the monotonic time of the next automatic retry. Retries continue (bounded
        interval, see ``degraded_retry_delay``) for as long as the session is active; each
        retry re-resolves the room's pull address and reconnects transcription on recovery.
        """
        previous = value.get("media_degraded") or {}
        retries = int(previous.get("retries", 0))
        delay = self.degraded_retry_delay(retries)
        reason = failure or "media_connection_ended"
        what = self.DEGRADED_MESSAGES.get(reason, "直播声音和画面暂时拉取不到")
        message = (
            f"收音中断，正在重连：{what}。弹幕、礼物等互动照常接收，"
            f"建议暂时只根据弹幕和互动给出；约{max(1, int(delay))}秒后自动再试，"
            "也可点「重连」立即重试。"
        )
        asr_message = brand("收音中断，转写暂停；播伴AI在自动重连，恢复后转写自动继续。")
        at = now()
        retry_at = (datetime.fromisoformat(at) + timedelta(seconds=delay)).isoformat()

        code = value.get("last_media_failure_code")

        def apply(current):
            current["media_degraded"] = {
                "reason": reason,
                # the static input code (e.g. host_not_allowed) for the page's
                # reconnect result; never a URL or error text.
                "code": current.get("last_media_failure_code") or code,
                "since": previous.get("since") or at,
                "retries": retries + 1,
                "next_retry_at": retry_at,
                "message": message,
                "audio": "interrupted",
            }
            current["media_available"] = False
            current["connections"]["media"] = {"status": "degraded", "message": message}
            if current.get("asr_enabled") and current["connections"].get("asr", {}).get(
                "status"
            ) not in {"disabled", "not_connected"}:
                current["connections"]["asr"] = {"status": "unavailable", "message": asr_message}

        self.store.mutate_session(owner, sid, apply, epoch=epoch, active=True)
        self.session_diagnostic(
            owner,
            sid,
            stage="media_open",
            event="degraded",
            status="degraded",
            branch="media",
            reason_code=reason,
        )
        log.warning(
            "live media degraded sid=%s epoch=%s reason=%s code=%s retries=%s next=%s",
            sid[:8],
            epoch,
            reason,
            code or "-",
            retries,
            delay,
        )
        return time.monotonic() + delay

    def recover_media(self, owner, sid, epoch, value):
        def apply(current):
            current["media_degraded"] = None
            current["media_reconnects"] = 0
            if (
                current.get("asr_enabled")
                and current["connections"].get("asr", {}).get("status") == "unavailable"
                # A source without an audio track keeps saying so (live_capture).
                and current.get("audio_track") != "missing"
            ):
                current["connections"]["asr"] = {
                    "status": "connecting",
                    "message": "画面已恢复，转写重新连接中",
                }

        self.store.mutate_session(owner, sid, apply, epoch=epoch, active=True)
        self.session_diagnostic(
            owner, sid, stage="media_open", event="recovered", status="connected", branch="media"
        )

    def mark_online_stale(self, owner, sid):
        at = now()
        self.store.mutate_session(
            owner, sid, lambda value: self.close_online(value, at), active=True
        )

    async def shutdown(self):
        await self.advice.shutdown()
        for (owner, sid), task in list(self.tasks.items()):
            if not task.done():
                with shutdown_lease(self.service.store, owner) as can_write:
                    if can_write and self.still_holder(owner, sid):
                        await self.stop(owner, sid, reason="service_shutdown")
                    else:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

    # ---- 第二阶段：中控 + 工作进程 (off unless live_workers_enabled) -----
    async def dispatch_start(self, owner, value, room, advice_enabled):
        """Controller: hand a just created session to a worker (under the owner lock)."""
        from .live_workers import WorkerUnavailable, unavailable_error

        sid = value["id"]
        cached = self.resolved.get((owner, value["account_id"]))
        age = max(0.0, time.monotonic() - cached[0]) if cached else 0.0
        try:
            await self.workers.start(
                owner,
                value,
                room,
                room_age=age,
                advice_enabled=advice_enabled,
                lease_epoch=current_lease().epoch,
            )
        except WorkerUnavailable:
            current = self.store.get(owner, sid)
            if not current or current["status"] not in ACTIVE:
                return  # stopped meanwhile (e.g. by the streamer): the stop stands
            self.finish(owner, sid, "failed", "worker_unavailable")
            raise unavailable_error() from None
        except BaseException:
            # Also after a 200 that came too late (e.g. cancelled): end the assignment, and
            # the worker's next heartbeat is told to let go of it.
            self.workers.table.end(sid)
            current = self.store.get(owner, sid)
            if current and current["status"] in ACTIVE:
                self.finish(owner, sid, "failed", "worker_start_failed")
            raise

    def route_fields(self, owner, sid):
        """P2 step 3 (``live_direct_routes_enabled``): where the page polls this session
        directly and the tokens for it. Empty unless a worker holds the session."""
        from . import live_workers

        if not live_workers.direct_enabled(self.settings):
            return {}
        if self.worker is not None:
            term = self.worker_terms.get((owner, sid))
            mode = live_workers.ROUTE_MODE.get()
            if term is None or mode is None:
                return {}
            return live_workers.route_fields(
                self.worker.tokens,
                self.worker.worker_id,
                owner,
                sid,
                term,
                echo=mode[1] if mode[0] == "echo" else None,
            )
        if self.workers is not None:
            try:
                row = self.workers.table.get(sid)
            except Exception:  # noqa: BLE001 - the page then keeps polling the controller
                return {}
            if not row or row["state"] not in live_workers.HELD or row["owner"] != owner:
                return {}
            return live_workers.route_fields(
                self.workers.tokens, row["worker_id"], owner, sid, row["term"]
            )
        return {}

    def worker_holds(self, owner, sid, term):
        if self.worker is None or not self.worker.holds(owner, sid, term):
            raise ServiceError("live_worker_not_holder", "本场已转到别处运行，请刷新。", 409)

    async def worker_start(self, owner, sid, term, room, *, room_age=0.0, advice_enabled=None):
        """Worker: run a session the controller assigned (the request's lease is bound)."""
        async with self.locks.setdefault(owner, asyncio.Lock()):
            self.worker_holds(owner, sid, term)
            value = self.require(owner, sid)
            key = owner, sid
            task = self.tasks.get(key)
            if task is not None and not task.done() and self.worker_terms.get(key) == term:
                return self.view(owner, sid)  # a retried start that already ran
            if value["status"] not in ACTIVE:
                raise ServiceError("live_inactive", "本场已停止，请重新开始接入。", 409)
            self.require_capture_drained(owner, account=value["account_id"])
            account = value["account_id"]
            age = room_age if isinstance(room_age, (int, float)) and room_age >= 0 else 0.0
            self.resolved[(owner, account)] = (time.monotonic() - min(age, 3600.0), room)
            self.worker_terms[key] = term
            self.worker_closing.pop(key, None)
            try:
                self.advice.initialize(owner, value, advice_enabled)
                self.launch(owner, value, room)
            except BaseException:
                self.worker_terms.pop(key, None)
                raise
            self.start_auto_plan(owner, account, value)
            return {"session_id": sid, "term": term}

    # P2 rolling handover (make-before-break for a planned move, issue p2-followups #1).
    HANDOVER_CONNECT_SECONDS = 15.0
    PREPARE_TIMEOUT_SECONDS = 15.0
    HANDOVER_MARK_SECONDS = 300.0

    def handover_room(self, owner, sid, term):
        """Source worker of a planned move (drain): the room this session captures right now
        and whether the new worker may use it without any lookup.

        Trusted only while this worker still holds the session at ``term``, the session runs
        here with its picture (or audio-only sound) playing in this epoch, so the capture
        itself proves the address live; no sound/picture failure is recorded; the room is the
        session's own; and the pull address stays valid for ``ROOM_REUSE_MIN_VALIDITY_SECONDS``
        (``address_reusable``). Otherwise the room still goes along untrusted (the new worker
        may confirm it with one status call), or nothing at all."""
        self.worker_holds(owner, sid, term)
        value = self.require(owner, sid)
        cached = self.resolved.get((owner, value.get("account_id")))
        if not cached or not isinstance(cached[1], dict):
            return {"room": None, "room_age": None, "trusted": False, "events_connected": False}
        at, room = cached
        playing = self.played_epochs.get((owner, sid)) == value.get("epoch") or (
            self.audio_only_epochs.get((owner, sid)) == value.get("epoch")
        )
        trusted = bool(
            value.get("status") == "running"
            and value.get("media_available")
            and playing
            and not value.get("last_media_failure")
            and not value.get("media_degraded")
            and str(room.get("room_id") or "") == str((value.get("room") or {}).get("id") or "")
            and self.address_reusable(value, room)
        )
        clean = {k: v for k, v in room.items() if not str(k).startswith("_")}
        events = ((value.get("connections") or {}).get("events") or {}).get("status")
        return {
            "room": clean,
            "room_age": round(max(0.0, time.monotonic() - at), 1),
            "trusted": trusted,
            # The new worker is required to connect interactions only if they were up here.
            "events_connected": events == "connected",
        }

    async def worker_prepare(self, owner, sid, room, *, drop=False, prepared_id=None):
        """Target worker of a planned move: make the interaction handshake (the slow, paid
        part of connecting) while the old worker still captures. Writes nothing; the move
        itself (``worker_takeover``) uses it while fresh, else connects normally. ``drop``:
        the move went elsewhere or stopped: forget it now, only if it is still the one with
        ``prepared_id`` (a late drop never removes a newer handshake)."""
        self.prune_prepared_events()
        if drop:
            current = self.prepared_events.get((owner, sid))
            if isinstance(current, dict) and prepared_id and current.get("id") == prepared_id:
                self.prepared_events.pop((owner, sid), None)
            return {"prepared": False}
        value = self.require(owner, sid)
        if value["status"] not in ACTIVE:
            raise ServiceError("live_inactive", "本场已停止，请重新开始接入。", 409)
        prepare = getattr(self.provider, "prepare_events", None)
        if (
            not isinstance(room, dict)
            or room.get("platform") != "douyin"
            or prepare is None
            or str(room.get("room_id") or "") != str((value.get("room") or {}).get("id") or "")
        ):
            return {"prepared": False}
        try:
            prepared = await asyncio.wait_for(prepare(room), self.PREPARE_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the move then connects normally
            log.warning("live handover prepare failed sid=%s: %s", sid[:8], type(error).__name__)
            return {"prepared": False}
        if not isinstance(prepared, dict):
            return {"prepared": False}
        prepared = {**prepared, "id": uuid4().hex}
        self.prepared_events[(owner, sid)] = prepared
        return {"prepared": True, "id": prepared["id"]}

    def prune_prepared_events(self):
        """Prepared handshakes (a visitor cookie, a signed address) live only as long as they
        could be used (``PREPARED_EVENTS_SECONDS``); also called on every heartbeat."""
        from .live_providers import PREPARED_EVENTS_SECONDS

        prepared = getattr(self, "prepared_events", None) or {}
        for key, item in list(prepared.items()):
            at = item.get("at") if isinstance(item, dict) else None
            if not isinstance(at, (int, float)) or time.monotonic() - at > PREPARED_EVENTS_SECONDS:
                prepared.pop(key, None)

    def with_prepared_events(self, owner, sid, room):
        """The first interaction connection after a planned move uses its prepared handshake
        (once; live_providers checks that it is fresh and for this room)."""
        prepared = (getattr(self, "prepared_events", None) or {}).pop((owner, sid), None)
        if prepared is None or room.get("platform") != "douyin":
            return room
        return {**room, "_prepared_events": prepared}

    def note_handover(self, owner, sid, epoch, *, running=False, connected=False, event=False):
        """Timing of a move into this worker: from the epoch bump (the old holder fenced) to
        running with interactions connected (``gap_ms``) and to the first new event."""
        mark = (getattr(self, "handover_marks", None) or {}).get((owner, sid))
        if mark is None or mark["epoch"] != epoch:
            return
        elapsed = int(round((time.monotonic() - mark["t0"]) * 1000))
        mark["running"] = mark["running"] or running
        mark["events"] = mark["events"] or connected
        if event and mark["first_event_ms"] is None:
            mark["first_event_ms"] = elapsed
            log.warning(
                "live session handover first event sid=%s epoch=%s first_event_ms=%d",
                sid[:8],
                epoch,
                elapsed,
            )
        if mark["gap_ms"] is None and mark["running"] and mark["events"]:
            mark["gap_ms"] = elapsed
            mark["done"].set()
            log.warning(
                "live session handover connected sid=%s epoch=%s gap_ms=%d room=%s prepared=%s",
                sid[:8],
                epoch,
                elapsed,
                mark["room"],
                int(mark["prepared"]),
            )

    def handover_state(self, owner, sid, term):
        """{"connected", "gap_ms"} of the latest move into this worker at ``term``, or None."""
        mark = self.handover_marks.get((owner, sid))
        if mark is None or mark["term"] != term:
            return None
        return {
            "connected": mark["gap_ms"] is not None,
            "gap_ms": mark["gap_ms"],
            "room": mark["room"],
            "prepared": mark["prepared"],
            # Why it will never be confirmed: the session ended here, or its epoch moved on.
            "ended": mark.get("ended"),
        }

    def end_handover(self, owner, sid, reason, *, epoch=None):
        """A move into this worker that will not connect: answer/report it as ended."""
        mark = (getattr(self, "handover_marks", None) or {}).get((owner, sid))
        if mark is None or mark["gap_ms"] is not None or mark.get("ended"):
            return
        if epoch is not None and mark["epoch"] == epoch:
            return
        mark["ended"] = reason
        mark["done"].set()

    def prune_handover_marks(self):
        for key, mark in list(self.handover_marks.items()):
            if time.monotonic() - mark["t0"] > self.HANDOVER_MARK_SECONDS:
                self.handover_marks.pop(key, None)

    async def worker_takeover(
        self,
        owner,
        sid,
        term,
        *,
        room=None,
        room_age=None,
        trusted=False,
        handover=False,
        need_events=True,
    ):
        """P2 step 4: carry on a session whose worker went away (or is being drained), like a
        reconnect: same session, next capture epoch, data kept. The epoch moves on first, so
        the old holder's writes stop at once.

        The room: a planned move (drain) brings the old worker's room, ``trusted`` when that
        worker's capture proved it live (``handover_room``): used as it is, no lookup, so the
        new capture starts right after the epoch bump (with the interaction handshake made
        beforehand by ``worker_prepare``). Otherwise a room that came along is reused the way
        a manual reconnect does (fresh, or confirmed by one status call); the full lookup only
        when neither works. ``handover``: answer once the session runs here (with interactions
        connected when ``need_events``: they were up on the old worker), bounded by
        HANDOVER_CONNECT_SECONDS, with the measured gap. Every answer carries ``handover``."""
        key = owner, sid

        def ended(reason):
            self.end_handover(owner, sid, reason)
            return {**self.view(owner, sid), "handover": self.handover_state(owner, sid, term)}

        async with self.locks.setdefault(owner, asyncio.Lock()):
            self.worker_holds(owner, sid, term)
            value = self.require(owner, sid)
            task = self.tasks.get(key)
            if task is not None and not task.done() and self.worker_terms.get(key) == term:
                # A retried move that already ran.
                return {**self.view(owner, sid), "handover": self.handover_state(owner, sid, term)}
            if value["status"] not in ACTIVE:
                raise ServiceError("live_inactive", "本场已停止，请重新开始接入。", 409)
            before = value
            given = room if isinstance(room, dict) and room.get("room_id") else None
            media_failed = bool(value.get("last_media_failure") or value.get("media_degraded"))
            ready = None
            if (
                given is not None
                and trusted is True
                and not media_failed
                and given.get("status") == "live"
                and session_open(value)
                and self.address_reusable(value, given)
            ):
                ready = {**given, "online": None}
            if given is not None:
                account = value["account_id"]
                age = room_age if isinstance(room_age, (int, float)) and room_age >= 0 else 3600.0
                at = time.monotonic() - min(float(age), 3600.0)
                cached = self.resolved.get((owner, account))
                if cached is None or cached[0] < at:
                    self.resolved[(owner, account)] = (at, given)
            self.worker_terms[key] = term
            self.worker_closing.pop(key, None)
            self.worker_busy.add(key)
            try:
                value = self.update(
                    owner,
                    sid,
                    status="reconnecting",
                    epoch=value["epoch"] + 1,
                    stopped_at=None,
                    stop_reason=None,
                    media_available=False,
                    last_media_failure=None,
                    last_media_failure_code=None,
                )
            except BaseException:
                self.worker_terms.pop(key, None)
                self.worker_busy.discard(key)
                raise
            self.prune_handover_marks()
            mark = self.handover_marks[key] = {
                "epoch": value["epoch"],
                "term": term,
                "t0": time.monotonic(),
                "running": False,
                # A room without interactions on the old worker: running is enough.
                "events": need_events is not True,
                "gap_ms": None,
                "first_event_ms": None,
                "done": asyncio.Event(),
                "room": "handover" if ready is not None else "pending",
                "prepared": key in self.prepared_events,
            }
            if ready is not None:
                if value.get("no_record_answers"):
                    # The old worker's capture proved the room live: no outage to count.
                    self.no_record_streak(owner, sid, None, epoch=value["epoch"])
                try:
                    self.session_diagnostic(
                        owner, sid, stage="session", event="reconnecting", status="reconnecting"
                    )
                    self.reused_epochs[key] = value["epoch"]
                    self.launch(owner, value, ready)
                except BaseException:
                    if self.tasks.get(key) is None or self.tasks[key].done():
                        self.worker_terms.pop(key, None)
                    self.worker_busy.discard(key)
                    raise
        try:
            if ready is None:
                remaining = operation_seconds(value, 25)
                if remaining <= 0 or not session_open(value):
                    self.finish(owner, sid, "expired", session_end_reason(value))
                    return ended("session_ended")
                found = (
                    None
                    if media_failed or given is None
                    else await self.reusable_room(owner, before, timeout=min(remaining, 10))
                )
                mark["room"] = "reused" if found is not None else "lookup"
                streak = 0
                if found is None:
                    try:
                        resolved = await self.cancellable_resolution(
                            owner, sid, value["account_id"], remaining
                        )
                    except Exception:
                        # An error breaks the streak.
                        self.no_record_streak(owner, sid, None, epoch=value["epoch"])
                        raise
                    if not resolved:
                        self.finish(owner, sid, "stopped", "user_stop")
                        return ended("session_ended")
                    found = self.resolved[(owner, value["account_id"])][1]
                    # Same count as the reconnect: it carries on what the worker
                    # that ran the session counted (its media failing on "no live record").
                    streak = self.no_record_streak(owner, sid, found, epoch=value["epoch"])
                elif value.get("no_record_answers"):
                    # A reused (live) room: the outage, if any, is over.
                    self.no_record_streak(owner, sid, None, epoch=value["epoch"])
                async with self.locks.setdefault(owner, asyncio.Lock()):
                    self.worker_holds(owner, sid, term)
                    value = self.require(owner, sid)
                    if value["status"] not in ACTIVE:
                        raise ServiceError("live_inactive", "本场已停止，请重新开始接入。", 409)
                    missing = found.get("status_reason") == NO_LIVE_RECORD
                    if missing and streak < NO_RECORD_ANSWERS:
                        # One "no live record" answer never ends a session (also when it
                        # could not be counted): refuse the move like a lookup error, so the
                        # controller keeps the session and tries again shortly
                        # (live_workers retry_at); the next answer decides.
                        raise ServiceError(
                            "live_status_unrecognized",
                            "这次没能核对到正在开播的直播间，稍后会再查一次；已有资料都保留。",
                            409,
                        )
                    trusted = streak >= NO_RECORD_ANSWERS
                    if end_reason := self.room_end_reason(value, found, trust_no_record=trusted):
                        self.finish(owner, sid, "stopped", end_reason)
                        return ended("session_ended")
                    if found.get("status") != "live":
                        self.finish(owner, sid, "failed", "media_reconnect_status_unknown")
                        return ended("session_ended")
                    self.session_diagnostic(
                        owner, sid, stage="session", event="reconnecting", status="reconnecting"
                    )
                    self.launch(owner, value, found)
            if handover:
                try:
                    await asyncio.wait_for(mark["done"].wait(), self.HANDOVER_CONNECT_SECONDS)
                except TimeoutError:
                    pass  # answered as not connected yet; the heartbeat reports it later
            return {**self.view(owner, sid), "handover": self.handover_state(owner, sid, term)}
        except BaseException:
            if self.tasks.get(key) is None or self.tasks[key].done():
                self.worker_terms.pop(key, None)
            raise
        finally:
            self.worker_busy.discard(key)

    async def worker_stop(self, owner, sid, term, reason):
        self.worker_holds(owner, sid, term)
        key = owner, sid
        if key not in self.worker_terms:
            # Held by the table but not started here yet (the start is still on its way):
            # the stop may still end the row; the late start then finds it stopped.
            self.worker_closing.setdefault(key, term)
        result = await self.stop(owner, sid, reason=reason)
        # Answer after the run loop's own end-of-session saves (bounded), so the controller's
        # "still collecting" checks (trial delete) see a finished session.
        task = self.tasks.get((owner, sid))
        if task is not None and not task.done():
            await asyncio.wait({task}, timeout=10)
        return result

    def collecting(self, owner, sid):
        """The session's run loop (here, or in a live worker) has not finished yet."""
        task = self.tasks.get((owner, sid))
        if task is not None and not task.done():
            return True
        return self.workers is not None and (
            sid in self.workers.running_sids(owner) or self.workers.closing(owner, sid)
        )

    async def worker_reconnect(self, owner, sid, term):
        self.worker_holds(owner, sid, term)
        key = owner, sid
        self.worker_busy.add(key)  # reported while its run task is being replaced
        try:
            return await self.reconnect(owner, sid)
        finally:
            self.worker_busy.discard(key)

    def release_soon(self, owner, sid):
        """Let go of a session this worker no longer holds (its advice task too), from code
        that cannot await. Writes nothing."""
        self.worker_terms.pop((owner, sid), None)
        self.worker_closing.pop((owner, sid), None)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.release_local(owner, sid))
        self.releasing.add(task)
        task.add_done_callback(self.releasing.discard)

    async def release_local(self, owner, sid):
        """Worker: let go of a session without writing its state (the holder changed, or
        the workspace is being reset). The run loop's own cleanup still runs."""
        key = owner, sid
        getattr(self, "viewed", {}).pop(key, None)
        # Decided before the term goes: only a holder may still write the audience ledger.
        holder = self.worker is None or (
            (key in self.worker_terms or key in self.worker_closing)
            and self.still_holder(owner, sid)
        )
        self.worker_terms.pop(key, None)
        self.worker_closing.pop(key, None)
        for mapping in (getattr(self, "prepared_events", {}), getattr(self, "handover_marks", {})):
            mapping.pop(key, None)
        if key in self.stops:
            self.stops[key].set()
        self.cancel_requests.setdefault(key, asyncio.Event()).set()
        tasks = [
            task
            for task in (self.tasks.get(key), self.advice.tasks.get(key))
            if task is not None and not task.done() and task is not asyncio.current_task()
        ]
        if tasks:
            await self.cancel_capture_tasks(owner, tasks, sid)
        self.advice.tasks.pop(key, None)
        for mapping in (
            self.cancel_requests,
            self.profile_checks,
            self.plan_attached,
            self.reused_epochs,
            self.played_epochs,
            self.direct_media,
            self.direct_failures,
            self.direct_failed_urls,
            self.media_switches,
            self.capture_overrides,
            self.audio_only_epochs,
            self.staff_state,
        ):
            mapping.pop(key, None)
        self.direct_reported = {item for item in self.direct_reported if item[:2] != key}
        auth = self.gift_auths.pop(key, None)
        if auth is not None:
            auth.revoke()
        # In-memory audience ledger (P1): written only while this process still holds the
        # session (step 4 review: a moved session's ledger belongs to its new worker).
        if holder:
            self.close_audience(owner, sid)
        else:
            from .live_audience import AudienceStore

            AudienceStore(self.service.store)._drop(owner, sid)

    async def release_local_sid(self, sid):
        for owner, held in list(self.worker_terms):
            if held == sid:
                await self.release_local(owner, sid)
        for owner, held in list(self.tasks):
            if held == sid:
                await self.release_local(owner, sid)

    async def worker_quiesce_owner(self, owner):
        """Worker side of a workspace reset / identity change: stop this owner's work here."""
        for who, sid in list(self.worker_terms) + list(self.tasks):
            if who == owner:
                await self.release_local(owner, sid)
        try:
            await self.service.registry.stop_and_drain(owner)
        except WorkspaceResetError:
            log.warning("live worker quiesce: owner work still draining")
        for key in list(self.speakers):
            if key[0] == owner:
                self.speakers.pop(key).forget()
        for mapping in (self.tasks, self.stops, self.resolved, self.room_confirmed):
            for key in list(mapping):
                if key[0] == owner:
                    mapping.pop(key, None)
        self.locks.pop(owner, None)

    async def worker_shutdown(self):
        """Worker process exit. Without takeover: end its sessions like the single process
        does on exit. With takeover (step 4): only let go; the controller moves them to
        another worker (a rolling release drains a worker before stopping it)."""
        from .live_workers import takeover_enabled

        moving = takeover_enabled(self.settings)
        for owner, sid in list(self.worker_terms) + [
            key for key, task in list(self.tasks.items()) if not task.done()
        ]:
            if not moving:
                with shutdown_lease(self.service.store, owner) as can_write:
                    value = self.store.get(owner, sid) if can_write else None
                    if value and value["status"] in ACTIVE | {"stopping"}:
                        self.finish(owner, sid, "stopped", "workspace_stopped")
            await self.release_local(owner, sid)
        for owner in self.service.registry.owners():
            try:
                await self.service.registry.stop_and_drain(owner)
            except WorkspaceResetError:
                log.warning("live worker shutdown: owner work still draining")

    def interrupt_lost(self, row, reason="service_restart", *, only_moving=False):
        """Controller: a session whose worker went away is ended as interrupted (step 1 has
        no takeover yet), then its assignment is closed. Never claims the host went off air."""
        owner, sid = row["owner"], row["sid"]
        # Exactly this holding first (step 4 review): if the session was moved or ended since
        # the row was read, nothing here touches it.
        if not self.workers.table.end(
            sid,
            worker_id=row["worker_id"],
            term=row["term"],
            state="moving" if only_moving else None,
        ):
            return
        try:
            with bind_lease(capture_lease(self.service.store, owner)):
                value = self.store.get(owner, sid)
                if value and value["status"] in ACTIVE | {"stopping"}:
                    self.store.recover(owner, sids={sid}, reason=reason)
                    self.advice.store.recover(owner, sids={sid})
                    log.warning(
                        "live session interrupted sid=%s worker=%s reason=%s",
                        sid[:8],
                        row.get("worker_id"),
                        reason,
                    )
        except WorkspaceResetError:
            pass  # a workspace reset owns this owner and finishes the row itself
        except Exception:
            # The row stays held so the reaper tries again (2nd review: never a session that
            # looks active with nobody running it).
            self.workers.table.reopen(sid, row["term"], row["state"])
            raise

    def media_file(self, owner, sid, epoch, name):
        value = self.require(owner, sid)
        if value["epoch"] != epoch or value["status"] not in ACTIVE:
            raise ServiceError("live_media_expired", "该场次播放入口已失效。", 410)
        if not re.fullmatch(r"(?:index\.m3u8|[a-zA-Z0-9_-]+\.ts)", name):
            raise ServiceError("live_media_not_found", "没有这个播放片段。", 404)
        root = self.media_directory(sid, epoch).resolve()
        path = root / name
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ServiceError("live_media_not_ready", "画面正在准备或片段已过期。", 404)
        return path

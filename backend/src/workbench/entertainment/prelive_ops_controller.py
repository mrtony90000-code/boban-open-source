"""Prelive ops sessions: chat rounds, plan generation, edits, confirmation and voice input.

One request = at most one model round (plus one retry). The session document carries a
revision used as the client's expected_version; budget is reserved before every call.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
import tempfile
import wave
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from .prelive_ops import (
    DEFAULT_OPTIONS,
    FORCE_PLAN_ROUND,
    MESSAGES,
    MULTI_SLOTS,
    PERSONA_RULES,
    PLAN_PROMISE,
    PLAN_RULES,
    REVISE_RULES,
    SESSION_KIND,
    SLOT_NAMES,
    SLOTS,
    TARGET_ROUNDS,
    TURN_RULES,
    OpsError,
    OpsTurn,
    PlanOutput,
    SessionPlan,
    VersionRequest,
    activity_answer,
    auto_fill,
    blanket_activity,
    canonical,
    carry_line,
    carry_more_line,
    clean_options,
    clock_minutes,
    complete_options,
    empty_slots,
    enabled,
    fallback_question,
    limits_from,
    merge_slots,
    missing_required,
    must_ask,
    negative,
    opening_reply,
    option_meta,
    pending_slots,
    planned_minutes,
    platform_words,
    positive,
    progress,
    said_fill,
    slot_question,
)
from .prelive_ops_answer import (
    TYPED_SLOTS,
    confirms,
    given_up,
    grounded,
    lead_in,
    relevant,
    several_questions,
    undecided,
)
from .prelive_ops_card import TonightCardMixin, undo_card_defaults
from .prelive_ops_facts import (
    canonical_goal,
    keep_goal_amount,
    moved_activity_times,
    pinned_for_model,
)
from .prelive_ops_plan import (
    constraint_hit,
    initial_meta,
    knowledge_context,
    lift_constraints,
    mark_manual,
    merge_revision,
    needs_repair,
    plan_constraints,
    plan_strings,
    post_check,
    strip_negations,
)
from .prelive_ops_tonight import DEFAULT_NOTES, unpicked_defaults
from .prelive_ops_tonight import ROWS as CARD_ROWS
from .store import encode, now
from .workspace_reset import WorkspaceResetError, check_lease, current_lease

log = logging.getLogger(__name__)

# the kind='plan' fields a synced session plan writes for older readers (the old prep
# page, /ready). 「不用这份」 puts them back as they were before the sync; 「撤销」 restores them.
LEGACY_FIELDS = (
    "has_talent",
    "talents",
    "other_talent",
    "tonight",
    "boundaries",
    "tone",
    "topic_ids",
    "topics_snapshot",
    "segments",
    "tonight_intent",
    "tonight_provenance",
    "opening",
    "opening_state",
    "prelive_context",  # a sync may mark it superseded
)
LEGACY_ABSENT = "__absent__"  # JSON-safe marker: the field was not on the plan document
NOT_A_NAME = re.compile(
    r"还没定|没定|随机|匹配|老朋友|大哥|几位|不确定|看情况|到时|再说|都行|随便|好几"
)
REVISE_SLOTS = {
    "start_time",
    "duration_minutes",
    "end_time",
    "pk_time",
    "guest_time",
    "giveaway_time",
    "pk_opponent",
    "guest_who",
    "pk_stakes",
}
# Questions whose answers may reopen a "no": the look-back and the PK stakes (赢了发福袋).
OPEN_SLOTS = frozenset({"activity_confirm", "pk_stakes"})
GIVEAWAY_WORD = re.compile(r"福利|福袋|抽奖|红包")
EXPLICIT_NONE = re.compile(r"(?:都没有|都没|没有|都不|没有PK[和或、]?连麦|没有PK或连麦)[。！!～~]*")
ACTIVITY_NAMED = re.compile(r"PK|pk|Pk|对战|连麦|连线|嘉宾")
PK_TIME_OPEN = re.compile(
    r"(?:时间|几点|啥时候|什么时候).{0,4}(?:还没定|没定|不知道|再说|待定|不确定)"
)
FINISH_LINE = "好，今晚的安排我心里有数了，这就给你出一份今晚方案～"
# Said instead of FINISH_LINE when no plan call is left: never promise a plan that cannot come.
NO_PLAN_LINE = (
    "好，今晚的安排我都记下了。不过这场出方案的次数用完了，可以先直接开始陪跑，或者重新聊一份。"
)
PLAN_FAILED_LINE = "方案这次没生成出来，你说的我都记着。点「重新出方案」再试一次。"
LIVE_ACTIVE = ("connecting", "running", "reconnecting")
# content type → (forced ffmpeg demuxer, accepted leading magic bytes)
VOICE_TYPES = {
    "audio/webm": ("matroska", (b"\x1a\x45\xdf\xa3",)),
    "audio/ogg": ("ogg", (b"OggS",)),
    "audio/mp4": ("mov", ()),  # ISO BMFF: "ftyp" at offset 4, checked below
    "audio/mpeg": ("mp3", (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")),
    "audio/wav": ("wav", (b"RIFF",)),
    "audio/x-wav": ("wav", (b"RIFF",)),
}


def audio_matches(kind, data):
    demuxer, magics = VOICE_TYPES[kind]
    if demuxer == "mov":
        return data[4:8] == b"ftyp"
    return any(data.startswith(m) for m in magics)


def read_doc(db, owner, kind, key):
    kind = "persona" if kind == "profile" else kind
    row = db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?", (owner, kind, key)
    ).fetchone()
    return json.loads(row[0]) if row else None


def portrait_unavailable(db, owner, key, persona=None):
    """No portrait in effect and its analysis is not running any more (failed, paused, or ended
    without content): the chat opens anyway and the streamer can describe themselves (C 线
    ). While the analysis runs, the page still waits for the first version."""
    if persona and persona.get("persona_revision"):
        return False
    job = read_doc(db, owner, "job", key)
    return bool(job and job.get("id") and job.get("status") != "running")


def write_doc(db, owner, kind, key, value):
    old = read_doc(db, owner, kind, key) or {}
    value = {**value, "revision": old.get("revision", 0) + 1, "updated_at": now()}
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


class PreliveOps(TonightCardMixin):
    def __init__(
        self,
        store,
        settings,
        engine,
        *,
        media=None,
        commit_plan=None,
        ensure_plan=None,
        knowledge=None,
    ):
        self.store, self.settings, self.engine = store, settings, engine
        self.media, self.commit_plan, self.ensure_plan = media, commit_plan, ensure_plan
        self.limits = limits_from(settings)
        self._knowledge = knowledge
        self.auto_inflight = set()  # (owner, account) with an automatic plan being made
        self.auto_waiting = {}  # (owner, account) -> the live that started meanwhile

    # ------------------------------------------------------------------ helpers

    def _lease(self, owner):
        lease = current_lease()
        if lease is None or lease.owner != owner:
            raise WorkspaceResetError("workspace_lease_required")
        check_lease(self.store, lease)
        return lease

    def _require_enabled(self):
        if not enabled(self.settings):
            raise OpsError("ops_disabled")

    def knowledge(self):
        if self._knowledge is None:
            from .knowledge_reader import KnowledgeError, KnowledgeReader

            try:
                self._knowledge = KnowledgeReader(
                    self.settings.get("knowledge_root"),
                    manifest_sha256=self.settings.get("knowledge_manifest_sha256"),
                )
            except (KnowledgeError, OSError) as exc:
                log.warning("knowledge library unavailable for prelive ops: %s", exc)
                self._knowledge = False
        return self._knowledge or None

    def banned_entries(self):
        reader = self.knowledge()
        if not reader:
            return []
        try:
            return reader.banned_words()
        except Exception:
            return list(getattr(reader, "_banned", []))

    def _session(self, db, owner, key, sid, lease):
        session = read_doc(db, owner, SESSION_KIND, sid)
        if not session or (session.get("account_id"), session.get("owner_epoch")) != (
            key,
            lease.epoch,
        ):
            raise OpsError("ops_session_not_found", status=404)
        return session

    def public(self, session, plan_status=None):
        if session is None:
            return None
        value = {
            k: deepcopy(session.get(k))
            for k in (
                "id",
                "account_id",
                "status",
                "round",
                "messages",
                "slots",
                "plan",
                "plan_issues",
                "plan_meta",
                "plan_change",
                "slot_edits",
                "confirmed_at",
                "calls_used",
                "voice_used",
                "created_at",
                "revision",
                "degraded",
                "plan_calls",
                "mode",
                "card_sources",
                "card_hints",
                "card_defaulted",
                "last_heard",
                "withdrawn_at",  # 「不用这份」: the page judges 「今天」 by Beijing date
            )
        }
        value["mode"] = session.get("mode") or "chat"
        if value["mode"] == "card":
            value["card_defaults"] = unpicked_defaults(session["slots"])
        value["version"] = session["revision"]
        value["carryover_new"] = []  # filled by view()/get() (F16)
        value["progress"] = progress(session["slots"])
        value["constraints"] = plan_constraints(session["slots"], self._transcript(session))
        value["limits"] = {
            "max_calls": self.limits["max_calls"],
            "max_voice": self.limits["max_voice"],
            "max_voice_seconds": self.limits["max_voice_seconds"],
            "target_rounds": list(TARGET_ROUNDS),
        }
        plan_left = self.limits["max_plan_calls"] - session.get("plan_calls", 0)
        value["can_generate"] = session["status"] == "chatting" and plan_left > 0
        value["generate_blocked"] = (
            MESSAGES["ops_plan_budget_exhausted"]
            if session["status"] == "chatting" and plan_left <= 0
            else None
        )
        value["plan_error"] = deepcopy(session.get("plan_error"))
        value["plan_missing"] = deepcopy(session.get("plan_missing") or [])
        value["finish_ready"] = bool(session.get("finish_ready"))
        start = clock_minutes(session["slots"].get("start_time"))
        value["start_clock_minutes"] = start % (24 * 60) if start is not None else None
        # P-1: the one length the cells, the summary and the rhythm all use.
        value["planned_minutes"] = planned_minutes(session["slots"])
        value["asking_slot"] = next(
            (
                m.get("asking_slot")
                for m in reversed(session["messages"])
                if m["role"] == "assistant"
            ),
            None,
        )
        value["plan_status"] = plan_status or (
            "confirmed" if session["status"] == "confirmed" else None
        )
        # 方案出完直接同步到陪跑；同步后、还没用于哪一场时照样能改（改完重新同步）。
        value["synced_at"] = session.get("synced_at") or session.get("confirmed_at")
        value["can_revise"] = self._editable(session, value["plan_status"]) and (
            session["calls_used"] < self.limits["max_calls"]
        )
        return value

    @staticmethod
    def _editable(session, plan_status):
        """A plan that can still be changed: made and not synced, or synced and not used yet."""
        return session["status"] == "plan_ready" or (
            session["status"] == "confirmed" and plan_status == "confirmed"
        )

    def auto_sync(self):
        """第 6 项（能自动就自动）: a plan takes effect once made; settings
        ``prelive_ops_auto_sync`` = false brings back the manual 「确认」."""
        return self.settings.get("prelive_ops_auto_sync", True) is not False

    def _save(self, owner, key, sid, lease, expected, mutate):
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, sid, lease)
            if session["revision"] != expected:
                raise OpsError("ops_version_conflict")
            updated = mutate(deepcopy(session))
            return write_doc(db, owner, SESSION_KIND, sid, updated)

    def _reserve(self, owner, key, sid, lease, expected, statuses, plan_budget=False):
        """Count one model call before it is sent; returns the new session revision.

        Plan generation has its own budget (max_plan_calls), so a long chat that used every
        chat call still gets the plan it was promised.
        """

        def mutate(session):
            if session["status"] not in statuses:
                raise OpsError("ops_state_invalid")
            if plan_budget:
                if session.get("plan_calls", 0) >= self.limits["max_plan_calls"]:
                    raise OpsError("ops_plan_budget_exhausted")
                session["plan_calls"] = session.get("plan_calls", 0) + 1
            elif session["calls_used"] >= self.limits["max_calls"]:
                raise OpsError("ops_budget_exhausted")
            session["calls_used"] += 1
            return session

        return self._save(owner, key, sid, lease, expected, mutate)

    def _receipt(self, owner, sid, operation, telemetry, status):
        try:
            self.store.receipt(
                owner,
                {
                    "provider": "deepseek",
                    "model": "deepseek-flash",
                    "operation": operation,
                    "prelive_ops_session_id": sid,
                    "status": status,
                    "actual_requests": (telemetry or {}).get("actual_requests"),
                    "usage": (telemetry or {}).get("usage"),
                    "elapsed_ms": (telemetry or {}).get("elapsed_ms"),
                    "error_code": (telemetry or {}).get("error_code"),
                },
            )
        except Exception:
            log.warning("prelive ops receipt failed", exc_info=True)

    def _budget_left(self, session, plan_budget):
        if plan_budget:
            return session.get("plan_calls", 0) < self.limits["max_plan_calls"]
        return session["calls_used"] < self.limits["max_calls"]

    async def _call(
        self,
        owner,
        key,
        sid,
        lease,
        version,
        statuses,
        operation,
        *,
        plan_budget=False,
        attempts=2,
        **request,
    ):
        """Reserve → call → (one retry when budget allows). Returns (output|None, version)."""
        for attempt in range(attempts):
            session = self._reserve(owner, key, sid, lease, version, statuses, plan_budget)
            version = session["revision"]
            try:
                result = await self.engine.generate(owner, lease=lease, **request)
            except OpsError as error:
                self._receipt(
                    owner,
                    sid,
                    operation,
                    {**(getattr(error, "telemetry", None) or {}), "error_code": error.code},
                    "failed",
                )
                if error.code == "ops_input_limit":
                    return None, version  # the same input would fail again
                if attempt + 1 < attempts and self._budget_left(session, plan_budget):
                    continue
                return None, version
            self._receipt(owner, sid, operation, result, "completed")
            return result["output"], version
        return None, version

    # --------------------------------------------------------------------- read

    def view(self, owner, key):
        lease = self._lease(owner)
        latest = None
        with self.store.connection() as db:
            for row in db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? ORDER BY rowid",
                (owner, SESSION_KIND),
            ):
                value = json.loads(row[0])
                if (value.get("account_id"), value.get("owner_epoch")) == (key, lease.epoch):
                    if latest is None or value.get("created_at", "") >= latest.get(
                        "created_at", ""
                    ):
                        latest = value
            effective = self._plan_status(db, owner, key, latest)
            persona = read_doc(db, owner, "persona", key)
            unavailable = portrait_unavailable(db, owner, key, persona)
            live_running = self._live_running(db, owner, key)
            live_has_plan = live_running and self._live_has_plan(db, owner, key)
            # a plan synced now (today) reaches the running live
            # only when attach_plan would take it (live_takes_plan: no plan yet, confirmed
            # portrait, no draft or pending snapshot) and it started today (a plan counts for
            # the day the live started on)
            live_takes_new_plan = live_running and self._live_takes_new_plan(db, owner, key)
            focuses = self._current_focuses(db, owner, key)
        return {
            "enabled": enabled(self.settings),
            # 今晚卡 (default) or the old chat (fallback): settings prelive_ops_mode
            "mode": self.card_mode(),
            "card_rows": CARD_ROWS,
            "card_default_notes": DEFAULT_NOTES,
            "profile_confirmed": bool(persona and persona.get("persona_revision")) or unavailable,
            # The portrait did not come out this time; the chat works without it.
            "profile_unavailable": unavailable,
            "live_running": live_running,
            # a live that froze a plan at start keeps it (changes are for the
            # next one); a live without one picks up a newly synced plan within ~20 s.
            "live_has_plan": live_has_plan,
            "live_takes_new_plan": live_takes_new_plan,
            "session": self._with_carryover(self.public(latest, effective), latest, focuses),
        }

    def _public_now(self, owner, key, session, plan_status=None):
        """public plus carryover_new read now, so every answer agrees."""
        with self.store.connection() as db:
            focuses = self._current_focuses(db, owner, key)
        return self._with_carryover(self.public(session, plan_status), session, focuses)

    @staticmethod
    def _with_carryover(value, session, focuses):
        """F16: items brought from the last review after this chat began, for the chat to say
        right away; the next turn or plan picks them up (no write on read)."""
        if value is None:
            return None
        known = set((session.get("known") or {}).get("review_focuses") or [])
        value["carryover_new"] = (
            [f for f in focuses if f not in known] if session.get("status") == "chatting" else []
        )
        return value

    @staticmethod
    def _live_running(db, owner, key):
        """A 陪跑 for this account is on: prep changes apply to the next show."""
        try:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND account_id=? "
                "ORDER BY rowid DESC LIMIT 1",
                (owner, key),
            ).fetchone()
        except sqlite3.Error:
            return False  # no live table yet
        return bool(row) and json.loads(row[0]).get("status") in LIVE_ACTIVE

    @staticmethod
    def _live_takes_new_plan(db, owner, key):
        """The account's latest live would take a plan synced now (see live_takes_plan)."""
        from .live_store import live_takes_plan
        from .prelive_ops_card import _day

        try:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND account_id=? "
                "ORDER BY rowid DESC LIMIT 1",
                (owner, key),
            ).fetchone()
        except sqlite3.Error:
            return False
        live = json.loads(row[0]) if row else {}
        started = live.get("started_at") or live.get("created_at")
        return live_takes_plan(live) and _day(started) == _day(now())

    @staticmethod
    def _live_started_at(db, owner, sid):
        """When live `sid` started (None when there is no such live or no live table)."""
        try:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
        except sqlite3.Error:
            return None
        live = json.loads(row[0]) if row else {}
        return live.get("started_at") or live.get("created_at")

    @staticmethod
    def _live_has_plan(db, owner, key):
        """The running live carries a session plan (frozen at start or attached since)."""
        try:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND account_id=? "
                "ORDER BY rowid DESC LIMIT 1",
                (owner, key),
            ).fetchone()
        except sqlite3.Error:
            return False
        live = json.loads(row[0]) if row else {}
        return bool((live.get("plan_snapshot") or {}).get("session_plan"))

    def tonight_status(self, owner, key):
        """首页「播前准备」入口的副标题: whether a synced plan rides along tonight,
        and a few words from it (「有 PK、播 2 小时」). Local read only; None when off or on any
        failure (the home page then shows its plain line).

        status: synced (rides along with the next live) / used (a live of today already took
        it) / withdrawn (「不用这份」 today) / none."""
        if not enabled(self.settings):
            return None
        try:
            return self._tonight_status(owner, key)
        except Exception:
            log.warning("prelive tonight status unreadable", exc_info=True)
            return None

    def _tonight_status(self, owner, key):
        from .prelive_ops import BINDING_KIND, usable_session_plan
        from .prelive_ops_card import _day

        today = _day(now())
        with self.store.connection() as db:
            doc = read_doc(db, owner, "plan", key) or {}
            record = usable_session_plan(doc)
            binding = (
                read_doc(db, owner, BINDING_KIND, record["ops_session_id"]) if record else None
            )
            used_by = (binding or {}).get("used_live_session_id")
            used_row = (
                db.execute(
                    "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, used_by)
                ).fetchone()
                if used_by
                else None
            )
        if used_by:
            live = json.loads(used_row[0]) if used_row else {}
            if _day(live.get("started_at") or live.get("created_at")) == today:
                return {"status": "used", "facts": []}
            return {"status": "none", "facts": []}
        last = doc.get("session_plan") or {}
        if not record:
            if last.get("status") == "withdrawn" and _day(last.get("withdrawn_at")) == today:
                return {"status": "withdrawn", "facts": []}
            return {"status": "none", "facts": []}
        plan, slots = record.get("plan") or {}, record.get("slots") or {}
        kinds = {n.get("kind") for n in (plan.get("reminders") or {}).get("nodes") or []}
        kinds |= {r.get("role") for r in plan.get("rhythm") or []}
        words = (("pk", "有 PK"), ("guest", "有嘉宾"), ("giveaway", "有福袋"))
        facts = [word for kind, word in words if kind in kinds]
        minutes = plan.get("duration_minutes") or planned_minutes(slots)
        hours, rest = divmod(int(minutes), 60)
        facts.append(
            f"播 {hours} 小时" + (f" {rest} 分钟" if rest else "") if hours else f"播 {rest} 分钟"
        )
        return {
            "status": "synced",
            "synced_at": record.get("synced_at") or record.get("confirmed_at"),
            "facts": facts,
        }

    def get(self, owner, key, sid):
        lease = self._lease(owner)
        with self.store.connection() as db:
            session = self._session(db, owner, key, sid, lease)
            return self._with_carryover(
                self.public(session, self._plan_status(db, owner, key, session)),
                session,
                self._current_focuses(db, owner, key),
            )

    @staticmethod
    def _plan_status(db, owner, key, session):
        """For a confirmed session: confirmed (will ride along) / used / stale (plan changed) /
        withdrawn (the streamer chose 「不用这份」) / expired (synced on an earlier day and not
        used: 今晚方案 is for that night only)."""
        from .prelive_ops import BINDING_KIND, usable_session_plan

        if not session or session.get("status") != "confirmed":
            return None
        if session.get("withdrawn_at"):
            return "withdrawn"  # 「不用这份」: tonight goes back to no plan
        doc = read_doc(db, owner, "plan", key)
        usable = usable_session_plan(doc, any_day=True)
        if not usable or usable.get("ops_session_id") != session["id"]:
            return "stale"
        binding = read_doc(db, owner, BINDING_KIND, session["id"])
        if binding and binding.get("used_live_session_id"):
            return "used"
        return "confirmed" if usable_session_plan(doc) else "expired"

    # ------------------------------------------------------------------- create

    def _known(self, db, owner, key):
        from .persona.projections import for_preparation

        persona = read_doc(db, owner, "persona", key)
        if not (persona and persona.get("persona_revision")):
            if not portrait_unavailable(db, owner, key, persona):
                raise OpsError("ops_profile_not_confirmed")
            persona = None  # nothing to go on yet: the streamer tells the assistant themselves
        plan = read_doc(db, owner, "plan", key) or {}
        if (plan.get("session_plan") or {}).get("status") == "withdrawn":
            # 「不用这份」: the streamer set it aside, nothing of it is carried into a new plan
            plan = {**plan, "session_plan": None}
        previous = (plan.get("session_plan") or {}).get("plan") or {}
        return {
            "persona": for_preparation(persona)[:6000],
            "previous_plan": {
                "summary": previous.get("summary"),
                "pk_opponent": ((plan.get("session_plan") or {}).get("slots") or {}).get(
                    "pk_opponent"
                ),
                "pk_stakes": ((plan.get("session_plan") or {}).get("slots") or {}).get("pk_stakes"),
                "goal": previous.get("goal"),
                "taboos": (previous.get("reminders") or {}).get("taboos"),
                "key_users": [
                    u.get("nickname")
                    for u in (previous.get("reminders") or {}).get("key_users", [])
                ],
            }
            if previous
            else None,
            "review_focuses": [
                f.get("text") for f in plan.get("review_focuses") or [] if f.get("text")
            ][:8],
        }

    @staticmethod
    def _current_focuses(db, owner, key):
        """「带入下一场」 items now on the plan (F16): a session made earlier picks them up."""
        plan = read_doc(db, owner, "plan", key) or {}
        return [f.get("text") for f in plan.get("review_focuses") or [] if f.get("text")][:8]

    @classmethod
    def _refresh_focuses(cls, db, owner, key, session):
        focuses = cls._current_focuses(db, owner, key)
        session["known"] = {**(session.get("known") or {}), "review_focuses": focuses}
        if not session["known"].get("persona"):
            # a chat opened while the portrait was not in effect
            # picks it up on the next turn / plan once it is.
            from .persona.projections import for_preparation

            persona = read_doc(db, owner, "persona", key)
            if persona and persona.get("persona_revision"):
                session["known"]["persona"] = for_preparation(persona)[:6000]
        return focuses

    async def create(self, owner, key):
        self._require_enabled()
        lease = self._lease(owner)
        with self.store.connection(True) as db:
            if not read_doc(db, owner, "account", key):
                raise OpsError(
                    "account_not_found",
                    "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                    404,
                )
            known = self._known(db, owner, key)
            sid = uuid4().hex
            session = write_doc(
                db,
                owner,
                SESSION_KIND,
                sid,
                {
                    "id": sid,
                    "account_id": key,
                    "owner_epoch": lease.epoch,
                    "status": "chatting",
                    "round": 0,
                    "messages": [],
                    "slots": empty_slots(),
                    "known": known,
                    "calls_used": 0,
                    "voice_used": 0,
                    "plan": None,
                    "plan_issues": [],
                    "created_at": now(),
                },
            )
        return await self._turn(owner, key, sid, lease, session["revision"])

    # --------------------------------------------------------------------- turns

    def _turn_context(self, session):
        slots = session["slots"]
        skipped = given_up(session["messages"], slots)
        messages = [
            {"id": m["id"], "role": m["role"], "text": m["text"]} for m in session["messages"]
        ]
        context = {
            "round": session["round"],
            "target_rounds": list(TARGET_ROUNDS),
            "slot_names": {name: SLOTS[name][1] for name in SLOT_NAMES},
            "slots": slots,
            "must_ask": [s for s in must_ask(slots) if s not in skipped],
            "missing": [s for s in missing_required(slots) if s not in skipped],
            "skipped": sorted(skipped),
            "constraints": plan_constraints(slots, self._transcript(session))["notes"],
            "known": session["known"],
            "messages": messages,
        }
        budget = self.limits["max_input_chars"] - 2500
        while len(canonical(context)) > budget and len(context["messages"]) > 2:
            context["messages"] = context["messages"][2:]  # slots keep what older rounds said
        if len(canonical(context)) > budget:
            context["known"] = {**context["known"], "persona": context["known"]["persona"][:1500]}
        return context, tuple(m["id"] for m in context["messages"]) or ("none",)

    def _decide(self, session, output):
        """Merge the model turn with program rules. Returns the assistant message dict."""
        updates = (output or {}).get("slot_updates") or []
        before = dict(session["slots"])
        answer = next((m["text"] for m in reversed(session["messages"]) if m["role"] == "user"), "")
        asked = next(
            (
                m.get("asking_slot")
                for m in reversed(session["messages"])
                if m["role"] == "assistant"
            ),
            None,
        )
        if asked == "pk" and not GIVEAWAY_WORD.search(answer):
            # "都没有" to the PK / 连麦 question says nothing about 福利: that is asked on its own.
            updates = [u for u in updates if u.get("slot") not in {"giveaway", "giveaway_time"}]
        # an off-topic answer fills nothing. The model says so (answer_relevant),
        # and the program keeps only updates the streamer's own words can support.
        on_topic = (output or {}).get("answer_relevant") is not False
        if asked in SLOTS or asked is None:
            said = [m["text"] for m in session["messages"] if m["role"] == "user"][:-1]
            # When the answer did answer the question, the model's other readings of it are
            # trusted if they are values of the right kind; when it did not (off-topic), every
            # value must be backed by something the streamer actually said.
            answered = (
                asked is None
                or relevant(asked, answer)
                or any(
                    u.get("slot") == asked and grounded(asked, u.get("value"), answer, asked)
                    for u in updates
                )
            )
            updates = [
                u
                for u in updates
                if on_topic
                and (
                    grounded(u.get("slot"), u.get("value"), answer, asked, said)
                    or (
                        answered
                        and u.get("slot") != asked
                        and relevant(u.get("slot"), u.get("value"))
                    )
                )
            ]
        slots = merge_slots(session["slots"], updates)
        name_check = session.get("name_check")
        if asked == "name_confirm" and name_check:
            reply_text = answer.strip()
            corrected = re.search(r"不是.{0,12}?[，,]?\s*是(.{1,20})$", reply_text) or re.match(
                r"^(?:是|就是|叫)(?!的$)(.{2,20})$", reply_text
            )
            if re.fullmatch(
                r"(?:对|对的|是的|是|嗯|嗯嗯|没错|没问题|对呀|对啊)[。！!～~]*", reply_text
            ):
                pass
            elif corrected:
                slots[name_check["slot"]] = corrected.group(1).strip("。！!～~ ")[:300]
            elif re.search(r"不对|错了|不是", reply_text):
                session["name_check"] = {**name_check, "fixing": True}
                return {
                    "text": "那正确的名字是？直接打字告诉我～",
                    "options": [],
                    "asking_slot": "name_fix",
                }
            else:
                slots[name_check["slot"]] = reply_text[:300]  # they typed the right name
            session.pop("name_check", None)
        elif asked == "name_fix" and name_check:
            slots[name_check["slot"]] = answer[:300]
            session.pop("name_check", None)
        elif asked == "pk" and on_topic and undecided(answer) and not ACTIVITY_NAMED.search(answer):
            # "还没定" to 「PK 或连麦」 is not a "no": both are recorded as not decided yet
            for slot in ("pk", "guests"):
                slots[slot] = slots.get(slot) or answer[:300]
        elif asked == "pk" and on_topic and relevant("pk", answer):
            for slot, value in activity_answer(answer).items():
                slots.setdefault(slot, None)
                if not slots.get(slot):
                    slots[slot] = value[:300]  # one merged question answers PK and 连麦
            if (
                positive(slots.get("pk"))
                and not slots.get("pk_time")
                and PK_TIME_OPEN.search(answer)
            ):
                slots["pk_time"] = "还没定"  # "有PK，时间还没定"
        if (
            asked in SLOTS
            and answer
            and not slots.get(asked)
            and on_topic
            and relevant(asked, answer)
            and (
                output is None
                or (output or {}).get("asking_slot") == asked
                or undecided(answer)  # #9: "还没定" answers the question, it is not asked again
                or (asked in TYPED_SLOTS and not updates)  # "9点" to 几点开播, model silent
            )
        ):
            # the model would ask the same thing again: the answer is taken for that slot
            slots[asked] = answer[:300]
        for slot in ("pk_opponent", "pk_stakes"):
            if str(slots.get(slot) or "").startswith("还是"):
                slots[slot] = slots[slot][2:]  # the prefilled "还是小雨" option means 小雨
        slots = said_fill(auto_fill(slots), answer)
        slots = keep_goal_amount(slots, self._transcript(session))
        heard = self._voice_name(session, slots)
        if heard:
            session["slots"] = slots
            session["name_check"] = heard
            return {
                "text": f"我听到的名字是「{heard['value']}」，对吗？",
                "options": ["对的", "名字不对"],
                "asking_slot": "name_confirm",
            }
        # A tapped "都没有" (or "都没有，福袋也不发") answers it explicitly: no look-back re-ask.
        if blanket_activity(answer, updates) and not (
            asked == "pk"
            and (EXPLICIT_NONE.fullmatch(answer.strip()) or GIVEAWAY_WORD.search(answer))
        ):
            slots["activity_blanket"] = "1"  # look back once before accepting "nothing planned"
        if (
            asked == "activity_confirm"
            and slots.get("activity_blanket")
            and on_topic
            and (relevant("activity_confirm", answer) or confirms(answer))
        ):
            slots["activity_confirm"] = slots.get("activity_confirm") or answer[:300]
            reopened = {
                "pk": r"PK|pk|对战|开打",
                "guests": r"连麦|嘉宾",
                "giveaway": r"福利|福袋|抽奖",
            }
            for slot, pattern in reopened.items():
                if re.search(pattern, answer) and negative(slots.get(slot)):
                    slots[slot] = answer[:300]  # "其实有PK": the follow-ups for it start again
        session["slots"] = slots
        constraints = plan_constraints(slots, self._transcript(session))
        # Asked twice and still not answered: not asked a third time, the plan marks it 没聊到.
        skipped = given_up(session["messages"], slots)
        must = [s for s in must_ask(slots) if s not in skipped]
        missing = [s for s in missing_required(slots) if s not in skipped]
        # Budget never cuts the must-talk list short: tight budgets switch to program questions
        # (see _turn), so only completeness or the round cap ends the chat.
        finish = (not must and not missing) or session["round"] >= FORCE_PLAN_ROUND
        if finish:
            session["finish_ready"] = True
            if session.get("plan_calls", 0) >= self.limits["max_plan_calls"]:
                return {"text": NO_PLAN_LINE, "options": [], "asking_slot": None}
            reply = (output or {}).get("reply") if (output or {}).get("can_finish") else None
            if reply and constraint_hit(strip_negations(reply), constraints):
                reply = None
            return {
                "text": platform_words(reply or FINISH_LINE),
                "options": [],
                "asking_slot": None,
            }
        session["finish_ready"] = False
        asking = (output or {}).get("asking_slot")
        pending = must or missing
        reply = (output or {}).get("reply")
        if reply and PLAN_PROMISE.search(reply):
            # Items are still open, so no plan is coming yet: a reply promising one (often with
            # can_finish=true) is replaced by the program's question for the next open item.
            reply, output = None, None
        # Hard constraint, enforced by the program: after "没有才艺 / 不发福利 / 别聊X" a model
        # reply that brings it up again (e.g. "今晚最想唱哪首？") is replaced by a program question.
        # Echoing the "no" itself ("没才艺也没事") is fine; the look-back question is exempt.
        if (
            reply
            and asking not in OPEN_SLOTS
            and constraint_hit(strip_negations(reply), constraints)
        ):
            reply, output = None, None
        if asked in pending and asking != asked and slots == before:
            # The answer said nothing usable (off-topic): the same item is asked once more now,
            # in plain words, rather than skipped and asked again later.
            pending = [asked, *[s for s in pending if s != asked]]
            reply, output = None, None
        if reply and asking in pending and several_questions(reply, asking):
            # #9: one question per turn, so one set of options answers it. A reply asking two
            # things keeps its lead-in and asks the model's slot with the program's words.
            question, options = fallback_question(asking, after_answer=False, slots=slots)
            text = (lead_in(reply) or "好嘞，") + question
            options = self._options(session, asking, options, constraints)
            return {"text": platform_words(text), "options": options, "asking_slot": asking}
        if output is None or asking not in pending:
            # Program fallback: the required follow-up / next must-talk item is asked
            # verbatim. A model reply without its own question keeps its empathy line.
            if reply and not any(mark in reply for mark in "？?"):
                question, options = fallback_question(pending[0], after_answer=False, slots=slots)
                text = reply.rstrip("。.!！～~") + "。" + question
            elif pending[0] == asked:
                # the answer did not answer it: asked once more, in plain words, then let go
                question, options = slot_question(pending[0], slots)
                options = list(options)[: 6 if pending[0] in MULTI_SLOTS else 4]
                text = "没事～我是想问：" + question
            else:
                question, options = fallback_question(pending[0], slots=slots)
                text = question
            options = self._options(session, pending[0], options, constraints)
            return {"text": platform_words(text), "options": options, "asking_slot": pending[0]}
        options = clean_options(output.get("options"), asking)
        if asking == "goal":
            options = DEFAULT_OPTIONS["goal"]  # the four goals are always offered
        options = self._options(session, asking, options, constraints)
        return {
            "text": platform_words(reply),
            "options": [platform_words(o) for o in options],
            "asking_slot": asking,
        }

    def _options(self, session, slot, options, constraints):
        """Prefill last session's values, add the required answers, drop ruled-out ones."""
        options = complete_options(slot, self._prefill(session, slot, options))
        if slot in OPEN_SLOTS:
            return options  # "其实有PK" / PK 赌注"有福利" must stay offered
        kept = [o for o in options if not constraint_hit(o, constraints)]
        if len(kept) < 2:
            _question, defaults = fallback_question(slot, slots=session["slots"])
            kept += [o for o in defaults if o not in kept and not constraint_hit(o, constraints)]
        return complete_options(slot, kept)

    NAME_SLOTS = ("pk_opponent", "guest_who", "pk_backers", "key_users")

    @staticmethod
    def _voice_name(session, slots):
        """A person's name heard through ASR is confirmed once before it is used."""
        last = next((m for m in reversed(session["messages"]) if m["role"] == "user"), None)
        if not last or last.get("via") != "voice":
            return None
        for slot in PreliveOps.NAME_SLOTS:
            value = str(slots.get(slot) or "").strip()
            if (
                value
                and value != session["slots"].get(slot)
                and not negative(value)
                and len(value) <= 12
                and value not in DEFAULT_OPTIONS.get(slot, [])
                and not NOT_A_NAME.search(value)
            ):
                return {"slot": slot, "value": value}
        return None

    @staticmethod
    def _prefill(session, asking, options):
        """PK opponent / stakes options start with last session's values."""
        previous = (session.get("known") or {}).get("previous_plan") or {}
        value = {"pk_opponent": previous.get("pk_opponent"), "pk_stakes": previous.get("pk_stakes")}
        hint = value.get(asking)
        if not hint or negative(hint):
            return options
        first = ("还是" + str(hint))[:16]
        return [first, *[o for o in options if o != first]][:4]

    async def _turn(self, owner, key, sid, lease, version):
        with self.store.connection() as db:
            session = self._session(db, owner, key, sid, lease)
            known_before = set((session.get("known") or {}).get("review_focuses") or [])
            focuses = self._refresh_focuses(db, owner, key, session)
        fresh_items = (
            list(focuses)
            if not session["messages"]
            else [f for f in focuses if f not in known_before]
        )
        context, sources = self._turn_context(session)
        if fresh_items:
            # the program says these first; the model must not repeat them.
            context["carryover_said"] = fresh_items
        # Keep two calls for the plan (generate + repair): past that, ask with program questions.
        last_ask = next(
            (
                m.get("asking_slot")
                for m in reversed(session["messages"])
                if m["role"] == "assistant"
            ),
            None,
        )
        program_only = bool(session["messages"]) and (
            self.limits["max_calls"] - session["calls_used"] <= 2
            or last_ask in {"name_confirm", "name_fix"}  # a yes/no on a name needs no model
        )
        output = None
        if not program_only:
            output, version = await self._call(
                owner,
                key,
                sid,
                lease,
                version,
                {"chatting"},
                "prelive_ops_turn",
                instruction=PERSONA_RULES + TURN_RULES,
                context=context,
                sources=sources,
                output_model=OpsTurn,
                max_tokens=self.limits["max_output_tokens"],
                revision="entertainment-prelive-ops-turn-v3",
            )

        def mutate(current):
            first = not current["messages"]
            seen = set((current.get("known") or {}).get("review_focuses") or [])
            said = list(focuses) if first else [f for f in focuses if f not in seen]
            current["known"] = {**(current.get("known") or {}), "review_focuses": focuses}
            if output is None and first:
                message = opening_reply(current["known"])
                message = {
                    "text": message["reply"],
                    "options": message["options"],
                    "asking_slot": message["asking_slot"],
                }
            else:
                message = self._decide(current, output)
            if said:
                # F16: items brought in by 「带入下一场」 are the first thing this turn says —
                # at the opening, or in the first turn after they were carried into a live chat.
                line = carry_line(said) if first else carry_more_line(said)
                message = {**message, "text": line + message["text"]}
            message = {**message, **option_meta(message.get("asking_slot"), message["options"])}
            current["degraded"] = output is None and not program_only
            current["program_turn"] = program_only
            current["messages"].append(
                {
                    "id": f"m{len(current['messages']) + 1}",
                    "role": "assistant",
                    "at": now(),
                    **message,
                }
            )
            return current

        saved = self._save(owner, key, sid, lease, version, mutate)
        return self._public_now(owner, key, saved)

    async def message(self, owner, key, sid, request):
        self._require_enabled()
        lease = self._lease(owner)
        text = request.text.strip()
        if not text:
            raise OpsError("ops_text_required", status=422)

        with self.store.connection() as db:
            current = self._session(db, owner, key, sid, lease)
            synced = self._plan_status(db, owner, key, current) == "confirmed"

        def append(session):
            # a synced plan not used yet is revised like a made one
            if session["status"] not in {"chatting", "plan_ready"} and not (
                synced and session["status"] == "confirmed"
            ):
                raise OpsError("ops_state_invalid")
            if session["status"] != "chatting" and (
                session["calls_used"] >= self.limits["max_calls"]
            ):
                raise OpsError("ops_revise_exhausted")
            session["messages"].append(
                {
                    "id": f"m{len(session['messages']) + 1}",
                    "role": "user",
                    "text": text[:1000],
                    "via": request.via,
                    "at": now(),
                }
            )
            if session["status"] == "chatting":
                session["round"] += 1
            return session

        session = self._save(owner, key, sid, lease, request.expected_version, append)
        if session["status"] != "chatting":
            return await self._revise(owner, key, sid, lease, session["revision"], text)
        return await self._turn(owner, key, sid, lease, session["revision"])

    # ---------------------------------------------------------------------- plan

    def _transcript(self, session):
        return "\n".join(m["text"] for m in session["messages"] if m["role"] == "user")

    def _plan_context(self, session, extra=None):
        slots = session["slots"]
        context = {
            "slots": slots,
            "duration_minutes": planned_minutes(slots),
            "start_time": slots.get("start_time"),
            "pinned_blocks": pinned_for_model(slots),
            "goal": canonical_goal(slots),
            "constraints": plan_constraints(slots, self._transcript(session)),
            "highlights": slots.get("highlights"),
            "persona": session["known"].get("persona", "")[:5000],
            "previous_plan": session["known"].get("previous_plan"),
            "review_focuses": session["known"].get("review_focuses"),
            "knowledge": knowledge_context(self.knowledge(), slots),
            "streamer_messages": [
                {"id": m["id"], "text": m["text"]}
                for m in session["messages"]
                if m["role"] == "user"
            ][-30:],
            **(extra or {}),
        }
        budget = self.limits["max_input_chars"] - 3000
        while len(canonical(context)) > budget and context["knowledge"]:
            context["knowledge"] = context["knowledge"][:-1]
        while len(canonical(context)) > budget and len(context["streamer_messages"]) > 4:
            context["streamer_messages"] = context["streamer_messages"][2:]  # slots keep them
        if len(canonical(context)) > budget:
            context["persona"] = context["persona"][:1500]
        sources = tuple(m["id"] for m in context["streamer_messages"]) or ("none",)
        return context, sources

    async def _plan_call(
        self,
        owner,
        key,
        sid,
        lease,
        version,
        statuses,
        context,
        sources,
        rules,
        *,
        plan_budget=False,
        attempts=2,
    ):
        output, version = await self._call(
            owner,
            key,
            sid,
            lease,
            version,
            statuses,
            "prelive_ops_plan",
            instruction=PERSONA_RULES + rules,
            context=context,
            sources=sources,
            output_model=PlanOutput,
            max_tokens=self.limits["plan_output_tokens"],
            revision="entertainment-prelive-ops-plan-v4",
            timeout_seconds=self.limits["plan_timeout_seconds"],
            plan_budget=plan_budget,
            attempts=attempts,
        )
        return (output or {}).get("plan"), (output or {}).get("slot_updates") or [], version

    async def generate(self, owner, key, sid, request, *, auto_sync=True):
        """Write the plan; also callable before every item is talked through ("先出方案").

        At most two model calls per request, from the plan's own budget: the plan, then one
        retry when it failed or one repair when it came back with problems. A failure keeps the
        whole conversation, records plan_error and says so in the chat with a retry button.
        the plan made is synced to live at once (no 「确认」 click); a sync that
        fails leaves it made and unsynced, and the page offers 「同步到陪跑」. The automatic plan
        for a live passes auto_sync=False: it confirms with auto_for_live itself.
        """
        made = await self._generate_once(owner, key, sid, request)
        if not (auto_sync and self.auto_sync()) or made.get("status") != "plan_ready":
            return made
        try:
            return self.confirm(owner, key, sid, VersionRequest(expected_version=made["version"]))
        except Exception:
            log.warning("prelive plan made but not synced sid=%s", sid[:8], exc_info=True)
            # something else may have moved it on meanwhile (the live-start
            # automatic plan confirmed and bound this very card): answer with what is stored now.
            try:
                return self.get(owner, key, sid)
            except Exception:
                return made

    async def _generate_once(self, owner, key, sid, request):
        self._require_enabled()
        lease = self._lease(owner)
        with self.store.connection() as db:
            session = self._session(db, owner, key, sid, lease)
            self._refresh_focuses(db, owner, key, session)
        if session["revision"] != request.expected_version:
            raise OpsError("ops_version_conflict")
        if session["status"] != "chatting":
            raise OpsError("ops_state_invalid")  # a ready plan is revised, never regenerated
        if session.get("plan_calls", 0) >= self.limits["max_plan_calls"]:
            raise OpsError("ops_plan_budget_exhausted")
        if session.get("mode") == "card":
            # 「就这样，出方案」: what nobody touched gets the default written under the button
            session = self._card_defaults(owner, key, sid, lease, session["revision"])
            try:
                return await self._generate_plan(owner, key, sid, lease, session)
            except Exception:
                self._undo_card_defaults(owner, key, sid, lease)
                raise
        return await self._generate_plan(owner, key, sid, lease, session)

    async def _generate_plan(self, owner, key, sid, lease, session):
        open_items = progress(session["slots"])["missing_items"]
        still_missing = [item["label"] for item in open_items]
        context, sources = self._plan_context(session, {"still_missing": still_missing})
        before = session.get("plan_calls", 0)
        raw, updates, version = await self._plan_call(
            owner,
            key,
            sid,
            lease,
            session["revision"],
            {"chatting"},
            context,
            sources,
            PLAN_RULES,
            plan_budget=True,
        )
        if raw is None:
            self._plan_failed(owner, key, sid, lease, version)
            raise OpsError("ops_plan_failed", status=502)
        transcript, banned = self._transcript(session), self.banned_entries()
        plan, issues = post_check(raw, session["slots"], transcript, banned)
        current = self._read(owner, key, sid, lease)
        retried = current.get("plan_calls", 0) - before > 1
        plan_left = current.get("plan_calls", 0) < self.limits["max_plan_calls"]
        # An empty model rhythm is filled by the program pins; it still deserves the repair call.
        if (needs_repair(plan) or not (raw.get("rhythm") or [])) and plan_left and not retried:
            repair_context, _ = self._plan_context(
                session,
                {
                    "previous_attempt": plan,
                    "problems": issues[:20],
                    "still_missing": still_missing,
                },
            )
            retry, _updates, version = await self._plan_call(
                owner,
                key,
                sid,
                lease,
                version,
                {"chatting", "plan_ready"},
                repair_context,
                sources,
                PLAN_RULES + "上一版有问题（见 problems），请修正后重写完整方案。",
                plan_budget=True,
                attempts=1,  # the first version is usable: a failed repair keeps it
            )
            if retry is not None:
                plan, issues = post_check(retry, session["slots"], transcript, banned)

        def mutate(current):
            current.update(
                status="plan_ready",
                plan=plan,
                plan_issues=issues,
                finish_ready=True,
                plan_meta=initial_meta(now()),
                plan_change=None,
                plan_error=None,
                plan_missing=open_items,
            )
            current.pop("card_before_defaults", None)
            defaulted = [s for s in current.get("card_defaulted") or [] if s in DEFAULT_NOTES]
            parts = [
                "方案先出好了。"
                if still_missing or defaulted
                else "方案出好了，看看哪里要改，直接在方案上改，或者跟我说一声就行。"
            ]
            if defaulted:
                parts.append(
                    "没点的按默认排了：" + "、".join(DEFAULT_NOTES[s] for s in defaulted) + "。"
                )
            if still_missing:
                parts.append("还没聊到的我标成了待定：" + "、".join(still_missing[:6]) + "。")
            if still_missing or defaulted:
                parts.append("想补的直接跟我说，或者在方案上改。")
            text = "".join(parts)
            current["messages"].append(
                {
                    "id": f"m{len(current['messages']) + 1}",
                    "role": "assistant",
                    "at": now(),
                    "text": text,
                    "options": [],
                    "asking_slot": None,
                }
            )
            return current

        return self._public_now(owner, key, self._save(owner, key, sid, lease, version, mutate))

    def _plan_failed(self, owner, key, sid, lease, version):
        """Keep everything said; tell the streamer in the chat and offer 「重新出方案」."""

        def mutate(current):
            left = current.get("plan_calls", 0) < self.limits["max_plan_calls"]
            code = "ops_plan_failed" if left else "ops_plan_budget_exhausted"
            current["plan_error"] = {"code": code, "message": MESSAGES[code], "at": now()}
            # 今晚卡: the defaults were filled for this plan only; with no plan the card goes
            # back to what the streamer picked (nightly items stay unpicked).
            undo_card_defaults(current)
            current["messages"].append(
                {
                    "id": f"m{len(current['messages']) + 1}",
                    "role": "assistant",
                    "at": now(),
                    "text": PLAN_FAILED_LINE if left else NO_PLAN_LINE,
                    "options": [],
                    "asking_slot": None,
                    "action": "generate" if left else None,
                }
            )
            return current

        try:
            self._save(owner, key, sid, lease, version, mutate)
        except OpsError:
            log.warning("prelive ops plan failure note not saved", exc_info=True)

    def _read(self, owner, key, sid, lease):
        with self.store.connection() as db:
            return self._session(db, owner, key, sid, lease)

    def ask(self, owner, key, sid, request):
        """The streamer taps one open item ("PK 几点"): the program asks exactly that, no model."""
        self._require_enabled()
        lease = self._lease(owner)

        def mutate(current):
            if current["status"] != "chatting":
                raise OpsError("ops_state_invalid")
            if request.slot not in pending_slots(current["slots"]):
                raise OpsError("ops_slot_not_missing")
            constraints = plan_constraints(current["slots"], self._transcript(current))
            question, options = fallback_question(
                request.slot, after_answer=False, slots=current["slots"]
            )
            options = self._options(current, request.slot, options, constraints)
            current["messages"].append(
                {
                    "id": f"m{len(current['messages']) + 1}",
                    "role": "assistant",
                    "at": now(),
                    "text": platform_words(question),
                    "options": [platform_words(o) for o in options],
                    "asking_slot": request.slot,
                    **option_meta(request.slot, options),
                }
            )
            return current

        return self._public_now(
            owner, key, self._save(owner, key, sid, lease, request.expected_version, mutate)
        )

    async def _revise(self, owner, key, sid, lease, version, text):
        with self.store.connection() as db:
            session = self._session(db, owner, key, sid, lease)
            self._refresh_focuses(db, owner, key, session)
        locked = [
            name
            for name, entry in (session.get("plan_meta") or {}).items()
            if entry.get("origin") == "manual"
        ]
        context, sources = self._plan_context(
            session,
            {"current_plan": session["plan"], "change_request": text, "locked_blocks": locked},
        )
        context["knowledge"] = []  # a local edit does not need the method library
        raw, updates, version = await self._plan_call(
            owner,
            key,
            sid,
            lease,
            version,
            {"plan_ready", "confirmed"},
            context,
            sources,
            REVISE_RULES,
        )
        # A revision may move facts, but never add taboos or key users the streamer did not say.
        allowed = [u for u in updates if u.get("slot") in REVISE_SLOTS] if raw is not None else []
        # "中间加个唱歌环节" in a revision lifts the "没有才艺" constraint it contradicts.
        slots = lift_constraints(auto_fill(merge_slots(session["slots"], allowed)), text)
        if raw is not None and not any(u["slot"].endswith("_time") for u in allowed):
            slots = moved_activity_times(session["plan"], raw, slots)  # model moved a block only
        if raw is not None:
            plan, issues = post_check(raw, slots, self._transcript(session), self.banned_entries())
        change = None
        if raw is not None:
            plan, meta, change = merge_revision(
                session["plan"], plan, session.get("plan_meta"), now()
            )
            # Restored hand-edited blocks go through today's checks too (e.g. a new taboo).
            names = "\n".join(u["nickname"] for u in plan["reminders"].get("key_users") or [])
            manual = [n for n, e in meta.items() if e.get("origin") == "manual"]
            plan, issues = post_check(
                {k: v for k, v in plan.items() if k != "duration_minutes"},
                slots,
                self._transcript(session) + "\n" + names,
                self.banned_entries(),
                keep=plan_strings(plan, manual),
            )
        reply = change["summary"] if change else "这次没改成功，你可以直接在方案上手动改。"

        def mutate(current):
            if change is not None:
                current.update(
                    plan=plan, plan_issues=issues, plan_meta=meta, plan_change=change, slots=slots
                )
            current["messages"].append(
                {
                    "id": f"m{len(current['messages']) + 1}",
                    "role": "assistant",
                    "at": now(),
                    "text": reply,
                    "options": [],
                    "asking_slot": None,
                }
            )
            return current

        saved, status = self._save_plan_change(owner, key, sid, lease, version, mutate)
        return self._public_now(owner, key, saved, status)

    def edit_slot(self, owner, key, sid, request):
        """The streamer corrects a recorded item on the forming-plan list (no model call)."""
        self._require_enabled()
        lease = self._lease(owner)

        def mutate(current):
            if current["status"] != "chatting":
                raise OpsError("ops_state_invalid")
            value = request.value.strip()
            current["slots"] = auto_fill({**current["slots"], request.slot: value or None})
            current.setdefault("slot_edits", {})[request.slot] = now()
            current.pop("name_check", None)
            current["finish_ready"] = not must_ask(current["slots"]) and not missing_required(
                current["slots"]
            )
            return current

        return self._public_now(
            owner, key, self._save(owner, key, sid, lease, request.expected_version, mutate)
        )

    def edit_plan(self, owner, key, sid, request):
        self._require_enabled()
        lease = self._lease(owner)
        with self.store.connection() as db:
            session = self._session(db, owner, key, sid, lease)
        edited = request.plan.model_dump()
        # The streamer's own edits may name people the AI could not: their names count as said,
        # while their greeting lines still go through the banned-word and taboo checks.
        # Hand edits count as said: names, taboos and lines the streamer typed themselves.
        names = "\n".join(
            [u["nickname"] for u in edited["reminders"]["key_users"]]
            + list(edited["reminders"]["taboos"])
            + [line for lines in edited["scripts"].values() for line in lines]
        )
        # Moving a pinned activity block by hand moves the stated time, so the pin follows it.
        slots = moved_activity_times(session["plan"], edited, session["slots"])
        # What the streamer typed on the card is theirs: hard constraints do not delete it.
        plan, issues = post_check(
            edited,
            slots,
            self._transcript(session) + "\n" + names,
            self.banned_entries(),
            keep=plan_strings(edited),
        )

        def mutate(current):
            meta, changed = mark_manual(current["plan"], plan, current.get("plan_meta"), now())
            current.update(
                slots=slots,
                plan=plan,
                plan_issues=issues,
                plan_meta=meta,
                plan_change={"changed": changed, "kept_manual": [], "origin": "manual"},
            )
            return current

        # 方案已同步、还没用于哪一场时也能改：改完在同一个写事务里重新同步（_save_plan_change）。
        saved, status = self._save_plan_change(
            owner, key, sid, lease, request.expected_version, mutate
        )
        return self._public_now(owner, key, saved, status)

    def _sync_record(self, session, confirmed_at, auto_for_live=None, synced_at=None):
        """What kind='plan' carries for live advice (the session plan record)."""
        SessionPlan.model_validate(
            {k: v for k, v in session["plan"].items() if k != "duration_minutes"}
        )
        return {
            "version": 1,
            "status": "confirmed",
            "ops_session_id": session["id"],
            "confirmed_at": confirmed_at,
            # the day this plan is for: the last time it was synced
            "synced_at": synced_at or confirmed_at,
            "slots": deepcopy(session["slots"]),
            # Hard constraints for live advice: what the streamer said "no" to tonight.
            "constraints": plan_constraints(session["slots"], self._transcript(session)),
            "plan": deepcopy(session["plan"]),
            "plan_meta": deepcopy(session.get("plan_meta") or {}),
            # 今晚卡: items the plan took from the defaults (not said; the next card does
            # not carry them over), and the live an automatic plan was made for.
            "card_defaulted": list(session.get("card_defaulted") or []),
            **({"auto_for_live": auto_for_live} if auto_for_live else {}),
        }

    def confirm(self, owner, key, sid, request, *, auto_for_live=None):
        self._require_enabled()
        lease = self._lease(owner)
        if self.ensure_plan:
            self.ensure_plan(owner, key)
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, sid, lease)
            if session["revision"] != request.expected_version:
                raise OpsError("ops_version_conflict")
            if session["status"] != "plan_ready" or not session.get("plan"):
                raise OpsError("ops_plan_missing")
            confirmed_at = now()
            # a plan made for a live counts for that live's day (its start),
            # even when it is confirmed after midnight; otherwise attach would refuse it and
            # the next live would take it instead.
            synced_at = self._live_started_at(db, owner, auto_for_live) if auto_for_live else None
            record = self._sync_record(
                session, confirmed_at, auto_for_live, synced_at=synced_at or confirmed_at
            )
            saved_plan = self.commit_plan(db, owner, key, record)
            session.update(
                status="confirmed",
                confirmed_at=confirmed_at,
                synced_at=confirmed_at,
                plan_revision=saved_plan["revision"],
            )
            session = write_doc(db, owner, SESSION_KIND, sid, session)
        return {**self.public(session), "plan_revision": saved_plan["revision"]}

    def _save_plan_change(self, owner, key, sid, lease, expected, mutate):
        """Save a change to a made plan; a synced one (not used yet) is synced again in the
        same writer transaction, so what the streamer changed is what live advice follows."""
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, sid, lease)
            if session["revision"] != expected:
                raise OpsError("ops_version_conflict")
            status = self._plan_status(db, owner, key, session)
            if not self._editable(session, status):
                raise OpsError("ops_state_invalid")
            updated = mutate(deepcopy(session))
            if updated["status"] == "confirmed" and updated.get("plan") != session.get("plan"):
                synced_at = now()
                # an automatic plan is bound at once (used), so an editable one is the streamer's
                record = self._sync_record(
                    updated, updated.get("confirmed_at") or synced_at, synced_at=synced_at
                )
                saved_plan = self.commit_plan(db, owner, key, record)
                updated.update(synced_at=synced_at, plan_revision=saved_plan["revision"])
            return write_doc(db, owner, SESSION_KIND, sid, updated), status

    def withdraw(self, owner, key, sid, request):
        """「不用这份」: tonight's synced plan no longer rides along; tonight has no plan again.

        Only a synced plan no live has used. The plan record is marked withdrawn (live start
        and the assistant then find no usable plan); the session keeps everything said.
        """
        self._require_enabled()
        lease = self._lease(owner)
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, sid, lease)
            if session["revision"] != request.expected_version:
                raise OpsError("ops_version_conflict")
            if self._plan_status(db, owner, key, session) != "confirmed":
                raise OpsError("ops_state_invalid")
            plan = read_doc(db, owner, "plan", key)
            at = now()
            # The legacy fields go back to what they were before this plan was synced (the old
            # prep page and /ready read them); what the sync wrote is kept for 「撤销」.
            before, synced = self._legacy_before_sync(db, owner, key, plan, sid)
            # withdrawn_at (Beijing day) also tells the live-start automatic plan 「今天不用方案」;
            # withdrawn_revision is the plan revision this write makes: 「撤销」 is refused once
            # anything else changed the plan document since (the old prep page, the assistant).
            self._write_session_plan(
                db,
                owner,
                key,
                plan,
                {
                    **plan["session_plan"],
                    "status": "withdrawn",
                    "withdrawn_at": at,
                    "withdrawn_legacy": synced,
                    "withdrawn_revision": plan["revision"] + 1,
                },
                legacy=before,
            )
            session["withdrawn_at"] = at
            session = write_doc(db, owner, SESSION_KIND, sid, session)
        return self.public(session, "withdrawn")

    def restore(self, owner, key, sid, request):
        """「撤销」 after 「不用这份」: the same plan rides along again (no live used it meanwhile,
        and nothing newer replaced it). The plan itself is not changed."""
        self._require_enabled()
        lease = self._lease(owner)
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, sid, lease)
            if session["revision"] != request.expected_version:
                raise OpsError("ops_version_conflict")
            plan = read_doc(db, owner, "plan", key) or {}
            record = plan.get("session_plan") or {}
            if not (
                session.get("withdrawn_at")
                and session.get("status") == "confirmed"
                and record.get("status") == "withdrawn"
                and record.get("ops_session_id") == sid
            ):
                raise OpsError("ops_state_invalid")
            from .prelive_ops_card import _day

            # only a plan set aside today (Beijing date) can be taken back
            if _day(record.get("withdrawn_at")) != _day(now()):
                raise OpsError("ops_restore_expired")
            # the plan document changed after 「不用这份」 (old prep page, assistant): writing the
            # synced fields back would overwrite that, so 「撤销」 is refused
            if plan.get("revision") != record.get("withdrawn_revision"):
                raise OpsError("ops_plan_changed_elsewhere")
            restored = {
                k: v
                for k, v in record.items()
                if k not in {"withdrawn_at", "withdrawn_legacy", "withdrawn_revision"}
            }
            # the legacy fields the sync had written come back with it (W2)
            saved = self._write_session_plan(
                db,
                owner,
                key,
                plan,
                {**restored, "status": "confirmed"},
                legacy=record.get("withdrawn_legacy") or {},
            )
            session.pop("withdrawn_at", None)
            session.update(synced_at=now(), plan_revision=saved["revision"])
            session = write_doc(db, owner, SESSION_KIND, sid, session)
            status = self._plan_status(db, owner, key, session)
        return self.public(session, status)

    @staticmethod
    def _legacy_before_sync(db, owner, key, plan, sid):
        """the legacy plan fields (tonight, segments, provenance…) as they were before
        session `sid` was first synced, so 「不用这份」 does not leave them describing it.

        Returns (before, current): each {field: value or LEGACY_ABSENT}."""
        current = {f: plan.get(f, LEGACY_ABSENT) for f in LEGACY_FIELDS}
        for (payload,) in db.execute(
            "SELECT payload FROM revisions WHERE owner=? AND kind='plan' AND id=? "
            "ORDER BY revision DESC",
            (owner, key),
        ):
            older = json.loads(payload)
            provenance = older.get("tonight_provenance") or {}
            if provenance.get("ops_session_id") != sid:
                before = {f: older.get(f, LEGACY_ABSENT) for f in LEGACY_FIELDS}
                # that version was written by another (older) ops plan; its
                # fields stay as they were, but not the claim 「经主播确认的本场方案」.
                if provenance.get("source") == "prelive_ops_plan":
                    before["tonight_provenance"] = LEGACY_ABSENT
                return before, current
        return {f: LEGACY_ABSENT for f in LEGACY_FIELDS}, current

    @staticmethod
    def _write_session_plan(db, owner, key, plan, session_plan, legacy=None):
        """Replace kind='plan'.session_plan (one new plan revision). `legacy` (field → value, or
        LEGACY_ABSENT to remove it) sets the legacy fields too; otherwise they stay as they are.
        A confirmed record is bound to that new revision so it stays usable."""
        at = now()
        revision = plan["revision"] + 1
        if session_plan.get("status") == "confirmed":
            session_plan = {**session_plan, "plan_revision": revision}
        saved = {**plan, "session_plan": session_plan, "revision": revision, "updated_at": at}
        for field, value in (legacy or {}).items():
            if value == LEGACY_ABSENT:
                saved.pop(field, None)
            else:
                saved[field] = value
        db.execute(
            "UPDATE documents SET payload=? WHERE owner=? AND kind='plan' AND id=?",
            (encode(saved), owner, key),
        )
        db.execute(
            "INSERT INTO revisions VALUES(?,?,?,?,?)",
            (owner, "plan", key, saved["revision"], encode(saved)),
        )
        return saved

    # --------------------------------------------------------------------- voice

    def _refund_voice(self, owner, key, sid, lease):
        try:
            with self.store.connection(True) as db:
                session = self._session(db, owner, key, sid, lease)
                session["voice_used"] = max(0, session["voice_used"] - 1)
                db.execute(
                    "UPDATE documents SET payload=? WHERE owner=? AND kind=? AND id=?",
                    (encode(session), owner, SESSION_KIND, sid),
                )
        except Exception:
            log.warning("voice refund failed", exc_info=True)

    async def voice(self, owner, key, sid, data, content_type):
        self._require_enabled()
        lease = self._lease(owner)
        kind = (content_type or "").split(";")[0].strip().lower()
        if kind not in VOICE_TYPES:
            raise OpsError("ops_voice_unsupported", status=415)
        if not data:
            raise OpsError("ops_voice_empty", status=422)
        if len(data) > self.limits["max_voice_bytes"]:
            raise OpsError("ops_voice_too_large", status=413)
        if not audio_matches(kind, data):
            raise OpsError("ops_voice_unsupported", status=415)
        with self.store.connection(True) as db:
            session = self._session(db, owner, key, sid, lease)
            if session["status"] not in {"chatting", "plan_ready"}:
                raise OpsError("ops_state_invalid")
            if session["voice_used"] >= self.limits["max_voice"]:
                raise OpsError("ops_voice_limit")
            session["voice_used"] += 1
            # A usage counter, not a content change: the client's expected_version stays valid.
            db.execute(
                "UPDATE documents SET payload=? WHERE owner=? AND kind=? AND id=?",
                (encode(session), owner, SESSION_KIND, sid),
            )
        root = self.store.root / "tmp"
        root.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix="prelive-voice-", dir=root))
        try:
            source, target = folder / "input.audio", folder / "voice.wav"
            source.write_bytes(data)
            await self.media.command(
                [
                    self.settings.get("ffmpeg", "ffmpeg"),
                    "-nostdin",
                    "-y",
                    "-loglevel",
                    "error",
                    # client bytes: no playlists / network / other local files, fixed demuxer
                    "-protocol_whitelist",
                    "file",
                    "-f",
                    VOICE_TYPES[kind][0],
                    "-i",
                    str(source),
                    "-t",
                    str(self.limits["max_voice_seconds"]),
                    "-ar",
                    "16000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(target),
                ],
                timeout=30,
            )
            try:
                with wave.open(str(target), "rb") as handle:
                    duration = handle.getnframes() / float(handle.getframerate() or 16000)
            except (wave.Error, OSError, EOFError):
                raise OpsError("ops_voice_unsupported", status=415) from None
            if duration < 0.3:
                raise OpsError("ops_voice_empty", status=422)
            result = await self.media.transcribe(owner, target, duration)
        except WorkspaceResetError:
            raise
        except Exception as error:
            self._refund_voice(owner, key, sid, lease)  # a failed clip does not use the quota
            if isinstance(error, OpsError):
                raise
            log.warning("prelive ops voice failed", exc_info=True)
            raise OpsError("ops_voice_failed", status=502) from None
        finally:
            shutil.rmtree(folder, ignore_errors=True)  # audio never persists
        text = str((result or {}).get("text") or "").strip()
        if not text:
            raise OpsError("ops_voice_empty", status=422)
        return {"text": text[:1000], "voice_used": session["voice_used"]}

"""One bounded model turn per live session; collection never waits for the model."""

import asyncio
import hashlib
import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from .brand import brand
from .advice_store import AdviceStore
from .advice_v2 import chant_texts, v2_enabled
from .live_audience import (
    AudienceStore,
    aggregate_gifts,
    eligible_events,
    has_question,
    is_cheer,
    pending_gift_ids,
    trigger,
)
from .live_knowledge import banned_decision
from .live_lifecycle import operation_seconds, session_deadline, session_open
from .live_rollcall import build as build_rollcall
from .live_wire import for_model
from .owned_process import shutdown_lease
from .persona import reply_policy, taglib
from .persona.projections import confirmed_entries, for_live, live_entry_ids
from .planning import (
    SOOTHE_GUIDE_FACTOR,
    live_plan_view,
    model_plan,
    model_plan_view,
    plan_ref_label,
)
from .prelive_ops_plan import taboo_terms
from .provenance import input_provenance
from .service import ServiceError
from .store import now

log = logging.getLogger(__name__)

DEFAULTS = {
    "min_interval_seconds": 8,
    "round_timeout_seconds": 45,
    "max_requests_per_round": 5,
    "max_tools_per_round": 4,
    "max_input_chars": 24000,
    "max_output_tokens": 1800,
    "context_events": 120,
    "history_events": 80,
    "ttl_min_seconds": 15,
    "ttl_max_seconds": 120,
    "max_result_age_seconds": 90,
    "evidence_max_age_seconds": 120,
    "card_spacing_seconds": 20,
    "topic_check_seconds": 55,
    "follow_guide_seconds": 180,
}
RANGES = {
    "min_interval_seconds": (0.1, 600),
    "round_timeout_seconds": (1, 180),
    "max_requests_per_round": (1, 12),
    "max_tools_per_round": (0, 10),
    "max_input_chars": (2000, 100000),
    "max_output_tokens": (256, 6000),
    "context_events": (1, 500),
    "history_events": (1, 300),
    "ttl_min_seconds": (1, 300),
    "ttl_max_seconds": (1, 600),
    "max_result_age_seconds": (1, 300),
    "evidence_max_age_seconds": (1, 600),
    "card_spacing_seconds": (0, 600),
    "topic_check_seconds": (10, 600),
    "follow_guide_seconds": (0, 3600),
}


def limits_from(settings):
    result = {}
    for key, default in DEFAULTS.items():
        value = settings.get("advice_" + key, default)
        lo, hi = RANGES[key]
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not lo <= value <= hi:
            raise ValueError("invalid_advice_setting:" + key)
        result[key] = float(value) if key.endswith("seconds") else int(value)
    if result["ttl_min_seconds"] > result["ttl_max_seconds"]:
        raise ValueError("invalid_advice_ttl_range")
    return result


def audio_basis(live):
    """While the sound is down, a card says honestly that it only used interactions."""
    if not (live or {}).get("media_degraded"):
        return {}
    from .advice_v2_runtime import AUDIO_INTERRUPTED_NOTE

    return {"basis": "interactions_only", "basis_note": AUDIO_INTERRUPTED_NOTE}


def audio_status(live):
    """While the sound is down, the v1 model is told there is no audio right now
    (v2 already says so in its material)."""
    if not (live or {}).get("media_degraded"):
        return {}
    from .advice_v2_runtime import AUDIO_INTERRUPTED_MATERIAL

    return {"audio_status": AUDIO_INTERRUPTED_MATERIAL}


class AdviceController:
    def __init__(self, live, *, engine=None):
        self.live = live
        self.settings = live.settings
        self.store = AdviceStore(live.service.store)
        self.limits = limits_from(self.settings)
        from .advice_money import configure_pay_grades

        configure_pay_grades(self.settings)  # 大哥 / 常送礼 wealth-level thresholds
        if v2_enabled(self.settings):
            from .advice_v2 import v2_limits

            v2_limits(self.settings)  # invalid advice_v2_* settings fail at start, like v1's
        self.engine = engine
        self.tasks = {}
        self.bells = {}  # (owner, sid) → the v2 runner's Bell (new events wake it)
        self.audience = AudienceStore(live.service.store)
        self.policies = {}
        self.recent_events = {}
        self._knowledge = None
        from .knowledge_pin import PinnedKnowledge

        self._pinned = PinnedKnowledge()

    def knowledge(self, owner=None, sid=None):
        """The knowledge library from settings' knowledge_root (one reader per controller).

        With ``owner`` and ``sid``: the library this session was pinned to when it started
        (knowledge_pin.py), so a session moved by a rolling release keeps its manifest.
        A broken library must not stop live advice: hints and the banned-word list then come
        back empty and the error is logged once.
        """
        own = self._own_knowledge()
        if sid is None or not own:
            return own
        return self._pinned.reader(own, self._pinned.pin(self.store, owner, sid), sid=sid)

    def _own_knowledge(self):
        if self._knowledge is None:
            from .knowledge_reader import KnowledgeError, KnowledgeReader

            try:
                self._knowledge = KnowledgeReader(
                    self.settings.get("knowledge_root"),
                    manifest_sha256=self.settings.get("knowledge_manifest_sha256"),
                )
            except (KnowledgeError, OSError) as exc:
                # Cached: a broken library is not re-read and re-hashed every round.
                log.warning("knowledge library unavailable: %s", exc)
                self._knowledge = False
        return self._knowledge or None

    def banned_entries(self, owner=None, sid=None):
        own = self._banned_of(self.knowledge())
        pinned = self.knowledge(owner, sid) if sid is not None else None
        if pinned is None or pinned is self.knowledge():
            return own
        from .knowledge_pin import merged_banned

        return merged_banned(own, self._banned_of(pinned))

    @staticmethod
    def _banned_of(reader):
        if not reader:
            return []
        try:
            return reader.banned_words()
        except Exception:
            # The file changed after load: keep checking with the list accepted at load time.
            log.warning("banned word list changed after load; using the loaded list")
            return list(reader._banned)

    def configured(self):
        return bool(
            self.settings.get("advice_enabled", False)
            and self.settings.get("external_ai_enabled", False)
        )

    def initialize(self, owner, session, requested=None):
        from .knowledge_pin import manifest_digest

        # Pin the manifest this session starts with (kept when a rolling release moves it).
        self.store.initialize(
            owner,
            session,
            self.configured() and requested is not False,
            knowledge=manifest_digest(self.knowledge()) if self.configured() else None,
        )

    def launch(self, owner, sid):
        state = self.store.get(owner, sid)
        if state and state["status"] == "budget_paused":
            state = self.store.mutate(
                owner,
                sid,
                lambda value: value.update(
                    status="paused" if value["paused"] else "waiting", warning=None
                ),
            )
        task = self.tasks.get((owner, sid))
        if (
            not state
            or not state["enabled"]
            or state["status"] == "stopped"
            or (task and not task.done())
        ):
            return
        self.tasks[(owner, sid)] = self.live.service.spawn(self.run(owner, sid), kind="advice")

    def permitted(self, owner, sid, generation):
        state, live = self.store.get(owner, sid), self.live.store.get(owner, sid)
        return bool(
            state
            and live
            and state["generation"] == generation
            and state["status"] != "stopped"
            and (
                live["status"] in {"connecting", "running", "reconnecting"}
                or live.get("stop_reason") == "manual_reconnect"
            )
            and session_open(live)
            # P2 step 4: a session moved to another worker is not advised from here.
            and self.live.still_holder(owner, sid)
        )

    def stop(self, owner, sid, reason):
        self.store.stop(owner, sid, reason)
        task = self.tasks.get((owner, sid))
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def shutdown(self):
        for (owner, sid), task in list(self.tasks.items()):
            with shutdown_lease(self.live.service.store, owner) as can_write:
                if can_write:
                    self.stop(owner, sid, "service_shutdown")
                else:
                    task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.tasks.clear()

    def view(self, owner, sid=None):
        state = self.store.get(owner, sid) if sid else None
        if not state:
            return dict(
                available=self.configured(),
                status="waiting" if self.configured() else "disabled",
                version=0,
                snapshot_at=now(),
                active_advice=None,
                round=None,
                usage={},
                coverage={},
                limits=self.limits,
                warning=None if self.configured() else "实时建议尚未启用。",
            )
        active = state.get("active_advice")
        if active and self.live.operator.view(owner, sid)["feedback_by_advice"].get(active["id"]):
            active = None
        if active and (
            datetime.now(UTC) >= datetime.fromisoformat(active["expires_at"])
            or state["status"] == "stopped"
        ):
            active = None
        item = state.get("round")
        live = self.live.store.get(owner, sid) or {}
        ledger = self.audience.get(owner, sid)
        labels = (state.get("scene") or {}).get("speech_labels")
        labels = labels if isinstance(labels, dict) else {}
        rollcall = (
            build_rollcall(
                ledger,
                live.get("profile_snapshot"),
                rotation=ledger.get("rollcall_cleared_seq", 0),
                banned=self.banned_entries(owner, sid),
                key_users=(self.plan_view(live) or {}).get("key_users") or (),
                spoken=self.live.store.transcripts(owner, sid, limit=12),
                lyrics=[key for key, label in labels.items() if label == "唱歌歌词"],
            )
            if state["status"] != "stopped"
            else None
        )
        extra = {}
        if v2_enabled(self.settings):
            from .advice_v2_runtime import public_scene

            stopped = state["status"] == "stopped"
            extra = dict(
                engine="v2",
                density=self.live.operator.view(owner, sid).get("density")
                or self.settings.get("advice_v2_density")
                or "standard",
                recent_cards=list(state.get("recent_cards") or [])[:3],
                last_skip=None if stopped else state.get("last_skip"),
                scene=public_scene(state.get("scene")),
            )
        return dict(
            **extra,
            available=self.configured(),
            rollcall=rollcall,
            status=state["status"],
            version=state["version"],
            snapshot_at=now(),
            active_advice=active,
            cards=[
                c
                for c in state.get("active_cards", [])
                if datetime.now(UTC) < datetime.fromisoformat(c["expires_at"])
                and state["status"] != "stopped"
                and not self.live.operator.view(owner, sid)["feedback_by_advice"].get(c["id"])
            ],
            round={
                k: item[k]
                for k in ("id", "status", "started_at", "finished_at", "reason")
                if k in item
            }
            if item
            else None,
            usage=dict(
                requests=state["requests"],
                total_tokens=state["total_tokens"],
                unknown_usage_requests=state["unknown_usage_requests"],
                unknown_reserved_tokens=state["unknown_reserved_tokens"],
                accounting=(
                    "reported provider tokens plus conservative unknown reservation upper bound; "
                    "usage accounting only, not a session limit"
                ),
            ),
            coverage=state["coverage"],
            limits=self.limits,
            warning=state.get("warning"),
        )

    def clear_rollcall(self, owner, sid, through_seq):
        self.live.require(owner, sid)
        self.audience.clear_rollcall(owner, sid, through_seq)
        return self.live.view(owner, sid)

    def pause(self, owner, sid):
        self.live.require(owner, sid)

        def change(state):
            if state["enabled"] and state["status"] != "stopped":
                state.update(paused=True, status="paused")

        self.store.mutate(owner, sid, change)
        return self.live.view(owner, sid)

    def set_density(self, owner, sid, density):
        """The streamer's 多/标准/少 for this live: an operator action the v2 runner reads."""
        from uuid import uuid4

        from .live_operator import OperatorAction

        self.live.require(owner, sid)
        action = OperatorAction(action_id="density-" + uuid4().hex, kind="density", density=density)
        self.live.operator.append(owner, sid, action)
        return self.live.view(owner, sid)

    def resume(self, owner, sid):
        live = self.live.require(owner, sid)
        state = self.store.get(owner, sid)
        if live["status"] not in {"connecting", "running", "reconnecting"}:
            raise ServiceError("advice_inactive", "本场已停止，请开始新场。", 409)
        if not self.configured() or not state or not state["enabled"]:
            raise ServiceError("advice_disabled", "本场实时建议未启用。", 409)

        def change(value):
            value.update(paused=False, status="waiting", warning=None)

        self.store.mutate(owner, sid, change)
        self.launch(owner, sid)
        return self.live.view(owner, sid)

    def history(self, owner, sid, cutoff, request):
        start = max(1, int(request.get("from_seq", 1)))
        end = min(cutoff, int(request.get("to_seq", cutoff)))
        limit = max(
            1,
            min(
                self.limits["history_events"],
                int(request.get("limit", self.limits["history_events"])),
            ),
        )
        with self.live.service.store.connection() as db:
            rows = db.execute(
                "SELECT payload FROM live_events WHERE owner=? AND session_id=? "
                "AND seq>=? AND seq<=? ORDER BY seq LIMIT ?",
                (owner, sid, start, end, limit + 1),
            ).fetchall()
        events = []
        for row in rows[:limit]:
            value = json.loads(row[0])
            if (
                len(json.dumps(events + [value], ensure_ascii=False))
                > self.limits["max_input_chars"] // 2
            ):
                break
            events.append(value)
        return dict(
            events=events,
            available_through=cutoff,
            from_seq=start,
            to_seq=end,
            truncated=len(events) < len(rows),
            next_seq=events[-1]["seq"] + 1 if events else start,
        )

    def knowledge_hints(self, events, transcripts, live, ledger, owner=None):
        reader = self.knowledge(owner, (live or {}).get("id")) if owner else self.knowledge()
        if not reader:
            return []
        from .live_knowledge import topic_hints

        snapshot = {"events": events, "transcripts": transcripts, "session": live}
        return topic_hints(reader, snapshot, ledger)

    def context(self, owner, live, state, rid):
        cutoff = live["cursor"]
        with self.live.service.store.connection() as db:
            rows = db.execute(
                "SELECT payload FROM live_events WHERE owner=? AND session_id=? "
                "AND seq<=? AND json_extract(payload,'$.kind') IN "
                "('chat','cold_room','online_drop','topic_check') "
                "ORDER BY seq DESC LIMIT ?",
                (owner, live["id"], cutoff, self.limits["context_events"]),
            ).fetchall()
        ledger = self.audience.get(owner, live["id"])
        pending = sorted(pending_gift_ids(ledger, datetime.now(UTC).timestamp()))[:40]
        with self.live.service.store.connection() as db:
            gift_rows = (
                db.execute(
                    "SELECT payload FROM live_events WHERE owner=? AND session_id=? "
                    "AND json_extract(payload,'$.id') IN (" + ",".join("?" for _ in pending) + ")",
                    (owner, live["id"], *pending),
                ).fetchall()
                if pending
                else []
            )
        event_map = {e["id"]: e for e in (json.loads(x[0]) for x in rows + gift_rows)}
        events = aggregate_gifts(
            sorted(event_map.values(), key=lambda e: e["seq"]),
            ledger,
            datetime.now(UTC).timestamp(),
        )
        repeats = {}
        for event in events:
            if event.get("kind") == "chat":
                key = str(event.get("text", "")).strip()
                repeats[key] = repeats.get(key, 0) + 1
        chants = chant_texts(events, datetime.now(UTC))  # r6: 福袋口令 across batches
        for event in events:
            if event.get("kind") != "chat":
                continue
            text = str(event.get("text", ""))
            if "@" in text:
                event["mentions_other"] = True
            if is_cheer(text):
                event["cheer"] = True  # already thanked on the roll-call strip
            if (
                repeats.get(text.strip(), 0) >= 3
                or LOTTERY_SPAM.search(text)
                or text.strip() in chants
            ):
                event["spam"] = True  # repeated lines and 福袋/抽奖 floods are not content
            if PERSONAL_SHARE.search(text) and len(text.strip()) >= 6:
                event["personal"] = True  # a viewer sharing something of their own: high value
            if taglib.DRAMA_WORDS.search(text):
                event["drama_mention"] = True  # viewer brought up 短剧: drama memes allowed more
            if taboo_hit(text, confirmed_entries(live["profile_snapshot"])):
                event["taboo"] = True  # answered by the program fallback card, not the model
        events = [for_model(e) for e in events]  # no avatar / ids in model input
        max_event_chars = self.limits["max_input_chars"] // 2
        while len(events) > 1 and len(json.dumps(events, ensure_ascii=False)) > max_event_chars:
            events.pop(0)
        coverage = dict(
            from_seq=state["cursor"] + 1,
            to_seq=cutoff,
            retained_from_seq=events[0]["seq"] if events else cutoff,
            omitted_count=max(
                0, (events[0]["seq"] if events else cutoff + 1) - state["cursor"] - 1
            ),
            total_available=cutoff,
            included_count=len(events),
            includes_previous_context=bool(events and events[0]["seq"] <= state["cursor"]),
            source="observed_events_and_asr_revisions",
            visual_understanding=False,
            asr_notice="临时转写可能修订；正式文本和中断标记以最新版本为准。",  # noqa: E501 - term-scan:allow（只给 AI 看）
        )
        # Include current transcript versions when historical partials were truncated.
        transcripts = self.live.store.transcripts(owner, live["id"], limit=12)
        context = dict(
            session={
                k: live[k]
                for k in ("id", "account_id", "room", "started_at", "deadline_at", "epoch")
            },
            session_id=live["id"],
            account_id=live["account_id"],
            input_provenance=input_provenance(live),
            round_id=rid,
            input_cursor=dict(start_seq=state["cursor"] + 1, end_seq=cutoff),
            persona_card=for_live(live["profile_snapshot"]),
            persona_entry_ids=live_entry_ids(live["profile_snapshot"]),
            audience=self.audience.relevant(owner, live["id"], events, transcripts),
            noise_counts=self.audience.get(owner, live["id"])["counts"],
            plan=self.model_plan(live),
            plan_view=model_plan_view(self.plan_view(live)),
            memory=state["memory"],
            previous_advice=state["advice_history"],
            guidance_due=self.guidance_due(live, state),
            knowledge_hints=self.knowledge_hints(events, transcripts, live, ledger),
            room=room_facts(live, ledger),
            **audio_status(live),
            events=events,
            transcripts=transcripts,
            coverage=coverage,
            observed_at=now(),
            evidence_max_age_seconds=self.limits["evidence_max_age_seconds"],
        )

        # Fit the first request's actual envelope, including operator metadata.
        # Budget trimming is chronological, never a semantic selection.
        def envelope_chars():
            return len(
                json.dumps(
                    {
                        "snapshot": context,
                        "tool_results": [],
                        "remaining_steps": self.limits["max_requests_per_round"],
                        "remaining_tools": self.limits["max_tools_per_round"],
                    },
                    ensure_ascii=False,
                )
            )

        minimum = self.live.operator.context(owner, live["id"], char_budget=0)
        key_overhead = len(', "operator_inputs": ')
        required = len(json.dumps(minimum, ensure_ascii=False)) + key_overhead
        trimmed = {}
        for key in ("events", "transcripts", "previous_advice"):
            while context[key] and envelope_chars() + required > self.limits["max_input_chars"]:
                context[key].pop(0)
                trimmed[key] = trimmed.get(key, 0) + 1
                coverage["context_budget_trimmed"] = dict(trimmed)
        if trimmed.get("events"):
            coverage.update(
                retained_from_seq=context["events"][0]["seq"] if context["events"] else cutoff,
                included_count=len(context["events"]),
                omitted_count=max(
                    0,
                    cutoff
                    - state["cursor"]
                    - len([item for item in context["events"] if item["seq"] > state["cursor"]]),
                ),
                includes_previous_context=bool(
                    context["events"] and context["events"][0]["seq"] <= state["cursor"]
                ),
            )
        remaining = self.limits["max_input_chars"] - envelope_chars() - key_overhead
        context["operator_inputs"] = self.live.operator.context(
            owner,
            live["id"],
            char_budget=max(0, min(self.limits["max_input_chars"] // 4, remaining)),
        )
        return context

    def validated_advice(self, live, rid, result, state, snapshot_at, *, owner):
        if result.get("decision") != "suggest" or not isinstance(result.get("advice"), dict):
            return None
        item = result["advice"]
        text = str(item.get("say", "")).strip()
        if not text or len(text) > MAX_SAY_CHARS:
            return None  # a card is something to say out loud, not a paragraph
        persona = live["profile_snapshot"]
        entries = confirmed_entries(persona)
        ids = {e["id"] for e in entries}
        if any(ref not in ids for ref in item.get("persona_refs", [])):
            return None
        kind = item.get("kind")
        if kind not in {"reply", "topic", "game", "rescue", "retain", "follow_guide", "fallback"}:
            return None
        policy = self.policy(live)
        hook = item.get("hook") if item.get("hook") in HOOKS else "none"
        meme = item.get("meme") if item.get("meme") in {"none", "hot", "drama"} else "none"
        quota = policy["quota_seconds"].get(hook)
        if quota:
            quota *= self.guide_factor(live)
        if quota and any(
            x.get("hook") == hook and _age(x.get("created_at")) < quota
            for x in state["advice_history"]
        ):
            # Guidance too soon for this stage/goal: keep the content, drop the ask.
            if kind == "follow_guide":
                return None
            parts = [p for p in re.split(r"(?<=[，,。！!～~？?])", text) if p]
            text = "".join(p for p in parts if not GUIDE.search(p)).strip().rstrip("，,")
            hook = "none"
            if not text:
                return None
        recent = [x.get("meme", "none") for x in state["advice_history"][-(MEME_WINDOW - 1) :]]
        if meme == "hot" and recent.count("hot") + 1 > policy["meme"]["hot_cap"] * MEME_WINDOW:
            return None
        if meme == "drama":
            asked = any(e.get("drama_mention") for e in (self.recent_events.get(live["id"]) or []))
            cap = policy["meme"]["drama_cap_asked" if asked else "drama_cap"]
            if recent.count("drama") + 1 > cap * MEME_WINDOW:
                return None
        if kind != "follow_guide" and not (hook in {"follow", "fanclub"} and quota):
            # Strip appended follow tails; the card must stand on its content alone.
            parts = [p for p in re.split(r"(?<=[，,。！!～~？?])", text) if p]
            while parts and FOLLOW_TAIL.search(parts[-1]):
                parts.pop()  # only trailing tails; a mid-sentence mention stays
            text = "".join(parts).strip().rstrip("，,")
            if not text:
                return None
        elif kind == "follow_guide" and any(
            x.get("kind") == "follow_guide"
            and _age(x.get("created_at")) < self.limits["follow_guide_seconds"]
            for x in state["advice_history"]
        ):
            return None
        if PRIVATE_TALK.search(text):
            return None
        recent_speech = "".join(
            str(t.get("text") or "")
            for t in self.live.store.transcripts(owner, live["id"], limit=4)
        )
        if recent_speech and _echo(text, recent_speech) >= 0.6:
            return None  # mostly repeats what the streamer just said
        if CALL_TO_ACTION.search(text) and any(
            CALL_TO_ACTION.search(x.get("say", "")) and _age(x.get("created_at")) < 180
            for x in state["advice_history"]
        ):
            parts = re.split(r"(?<=[，,。！!～~？?])", text)
            text = "".join(p for p in parts if not CALL_TO_ACTION.search(p)).strip().rstrip("，,")
            if not text:
                return None
        tail = _tail(text)
        if tail and any(
            _tail(x.get("say", "")) == tail and _age(x.get("created_at")) < 300
            for x in state["advice_history"]
        ):
            return None
        if any(
            _similar(text, x.get("say", "")) and _age(x.get("created_at")) < 600
            for x in state["advice_history"]
        ):
            return None
        if kind in {"game", "topic", "rescue"} and any(
            x.get("kind") == kind
            and _age(x.get("created_at")) < 600
            and _similar(text, x.get("say", ""), 0.45)
            for x in state["advice_history"]
        ):
            return None
        if hook in {"follow", "fanclub", "gift", "share"} and not GUIDE.search(text):
            hook = "none"  # the label must match the words: no lead-in, no guidance hook
        goal_ids = {e["id"] for e in entries if e["slot"] == "goal"}
        item = {
            **item,
            "persona_refs": [r for r in item.get("persona_refs", []) if r not in goal_ids],
        }

        from .persona.safety import violates

        if violates(text, entries):
            return None
        from .persona.synthesis import PROMISE

        if PROMISE.search(text):
            return None  # the card cannot know the streamer will keep this promise
        if not premise_supported(text, room_facts(live, self.audience.get(owner, live["id"]))):
            result["publication_status"] = "premise_unsupported"
            return None  # "刚开播人还不多" must match the live stats
        if third_person_self(text, live):
            return None  # the streamer would not narrate themself: "主播刚说…"
        decision, _hits = banned_decision(text, self.banned_entries(owner, live.get("id")))
        if decision == "drop":
            # 违禁词: the streamer would say a banned word affirmatively. Never published.
            result["publication_status"] = "banned_word"
            return None
        view = self.plan_view(live)
        if view and any(term in text for term in taboo_terms(view["taboos"])):
            # 本场方案的禁聊话题: an extra post-check for this live only.
            result["publication_status"] = "plan_taboo"
            result["plan_ref"] = "reminders.taboos"
            return None
        if re.search(
            r"(?:礼物|打赏|收益|收入|在线|观众人数).{0,12}[0-9一二三四五六七八九十百千万]+|[0-9]+.{0,4}(?:元|块|音浪|钻石)",
            text,
        ):
            return None
        target = item.get("target")
        if target and target.get("event_id") not in item.get("evidence_ids", []):
            return None
        digest = hashlib.sha256(text.encode()).hexdigest()
        if any(
            hashlib.sha256(x.get("say", "").encode()).hexdigest() == digest
            for x in state["advice_history"]
        ):
            return None
        seconds = max(
            self.limits["ttl_min_seconds"],
            min(self.limits["ttl_max_seconds"], float(item.get("ttl_seconds", 45))),
        )
        # References are selected semantically by the model. Here only check local identity/time.
        fresh_times = []
        valid_records = {}
        fresh_ids = set()
        current_time = datetime.now(UTC)
        with self.live.service.store.connection() as db:
            for reference in item.get("evidence_ids", []):
                prefix, separator, sequence = str(reference).rpartition(":")
                if not separator or prefix != live["id"] or not sequence.isdigit():
                    return None
                row = db.execute(
                    "SELECT payload FROM live_events WHERE owner=? AND session_id=? AND seq=?",
                    (owner, live["id"], int(sequence)),
                ).fetchone()
                if not row:
                    return None
                record = json.loads(row[0])
                valid_records[reference] = record
                try:
                    stamp = datetime.fromisoformat(record["received_at"])
                    age = (current_time - stamp).total_seconds()
                except (KeyError, ValueError, TypeError):
                    continue
                if 0 <= age < self.limits["evidence_max_age_seconds"]:
                    fresh_times.append(stamp)
                    fresh_ids.add(reference)
        if target:
            event = valid_records.get(target.get("event_id"))
            if not event or not event.get("author_id") or target.get("event_id") not in fresh_ids:
                return None
            viewer = self.audience.get(owner, live["id"])["viewers"].get(event["author_id"])
            if not viewer:
                return None
            from .live_audience import layer

            target = {
                "event_id": event["id"],
                "nickname": str(event.get("nickname") or viewer["nickname"])[:100],
                "layer": layer(viewer),
            }
            if target["layer"] != "路人" and re.search(r"第一次来|新来的|新朋友|初次", text):
                return None
            if any(
                (x.get("target") or {}).get("nickname") == target["nickname"]
                and _age(x.get("created_at")) < 120
                for x in state["advice_history"]
            ):
                return None
        if not fresh_times:
            result["publication_status"] = "freshness_rejected"
            return None
        observed = datetime.fromisoformat(snapshot_at)
        expiry = min(
            observed + timedelta(seconds=seconds),
            observed + timedelta(seconds=self.limits["max_result_age_seconds"]),
            max(fresh_times) + timedelta(seconds=self.limits["evidence_max_age_seconds"]),
        )
        if (deadline := session_deadline(live)) is not None:
            expiry = min(expiry, deadline)
        if datetime.now(UTC) >= expiry:
            result["publication_status"] = "freshness_rejected"
            return None
        return dict(
            id=uuid4().hex,
            session_id=live["id"],
            account_id=live["account_id"],
            round_id=rid,
            kind=kind,
            target=target,
            say=text,
            why=str(item.get("why") or "")[:300],
            persona_refs=item.get("persona_refs", []),
            ttl_seconds=seconds,
            created_at=now(),
            expires_at=expiry.isoformat(),
            snapshot_at=snapshot_at,
            evidence_ids=item.get("evidence_ids", []),
            topic_ids=item.get("topic_ids", []),
            hook=hook,
            meme=meme,
            **self.plan_source(live),
            **audio_basis(live),
        )

    def plan_source(self, live, ref=None):
        """Which block of the confirmed plan this card follows (shown as 依据 on the card)."""
        view = self.plan_view(live)
        if not view:
            return {}
        if ref is None:
            ref = (view.get("current_segment") or {}).get("ref")
            if view["mindset_mode"] == "soothe" and not ref:
                ref = "mindset"
        if not ref:
            return {}
        return {"plan_ref": ref, "plan_ref_label": plan_ref_label(ref, view)}

    @staticmethod
    def plan_view(live):
        """The confirmed prelive-ops plan at this moment of the live; None in no-plan mode."""
        snapshot = live.get("plan_snapshot") or {}
        if not snapshot.get("session_plan"):
            return None
        # a session continued after the two hours keeps the plan's clock.
        origin = live.get("plan_started_at") or live.get("started_at")
        return live_plan_view(snapshot, _age(origin), started_at=origin)

    @staticmethod
    def model_plan(live):
        plan = model_plan(live.get("plan_snapshot") or {})
        plan.pop("session_plan", None)  # the compact plan_view carries it
        return plan

    def guide_factor(self, live):
        view = self.plan_view(live)
        return SOOTHE_GUIDE_FACTOR if view and view["mindset_mode"] == "soothe" else 1

    def guidance_due(self, live, state):
        """Asks (关注/粉丝团/送礼/转发) whose stage/goal quota has elapsed; the model may weave one in."""
        policy = self.policy(live)
        started = _age(live.get("started_at"))
        due = []
        factor = self.guide_factor(live)
        for hook, seconds in policy["quota_seconds"].items():
            seconds *= factor
            if started < min(seconds, 60):
                continue  # let the room warm up a minute before the first ask
            if not any(
                x.get("hook") == hook and _age(x.get("created_at")) < seconds
                for x in state["advice_history"]
            ):
                due.append(hook)
        order = {"follow": 0, "fanclub": 1, "gift": 2, "share": 3}
        goal = policy["goal"]["goal"]
        if goal == "变现":
            order = {"gift": 0, "fanclub": 1, "follow": 2, "share": 3}
        return sorted(due, key=lambda h: order.get(h, 9))

    def policy(self, live):
        key = (live["id"], (live.get("profile_snapshot") or {}).get("persona_revision"))
        if key not in self.policies:
            self.policies[key] = reply_policy.compile(live.get("profile_snapshot"))
            while len(self.policies) > 32:
                self.policies.pop(next(iter(self.policies)))
        return self.policies[key]

    NODE_LEAD_SECONDS = 120
    NODE_LABELS = {"pk": "PK", "guest": "嘉宾连麦", "giveaway": "福利", "other": "活动"}

    def plan_node_card(self, owner, sid, state, live):
        """Program card 2 minutes before a plan activity node (抽奖/PK…). No model call."""
        view = self.plan_view(live)
        if not view:
            return False
        elapsed = view["elapsed_minutes"] * 60
        for node in view["nodes"]:
            remaining = node["at_min"] * 60 - elapsed
            if not -60 <= remaining <= self.NODE_LEAD_SECONDS:
                continue
            marker = f"plan:{node['id']}"
            if marker in state.get("program_markers", []):
                continue
            say = str(node.get("text") or "").strip()[:MAX_SAY_CHARS]
            if not say or banned_decision(say, self.banned_entries(owner, sid))[0] == "drop":
                continue
            seconds = self.limits["ttl_max_seconds"]
            label = self.NODE_LABELS.get(node.get("kind"), "活动")
            card = dict(
                id=uuid4().hex,
                session_id=live["id"],
                account_id=live["account_id"],
                round_id=None,
                kind="plan_node",
                target=None,
                say=say,
                why=f"今晚方案的{label}节点快到了（约{max(0, round(remaining / 60))}分钟后）。",
                persona_refs=[],
                ttl_seconds=seconds,
                created_at=now(),
                expires_at=(datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(),
                snapshot_at=now(),
                evidence_ids=[],
                topic_ids=[],
                hook="none",
                meme="none",
                **self.plan_source(live, node["ref"]),
            )
            return self.store.push_program_card(owner, sid, state["generation"], card, marker)
        return False

    def fallback_cards(self, live, rid, events, state, snapshot_at, owner):
        """Program card for a viewer question that touches a taboo: no model call needed."""
        entries = confirmed_entries(live["profile_snapshot"])
        banned = self.banned_entries(owner, live.get("id"))
        # Fallback lines are refusals by design; the streamer's own lines are never filtered,
        # model-drafted ones only when they would affirmatively say a banned word.
        lines = sorted(
            (
                e
                for e in entries
                if e["slot"] == "taboo_fallback"
                and banned_decision(str(e.get("value", "")), banned)[0] == "keep"
            ),
            key=lambda e: (e.get("origin") != "streamer", e.get("form") == "drafted"),
        )
        cards = []
        ledger = self.audience.get(owner, live["id"])
        for event in events:
            if not event.get("taboo") or not event.get("author_id"):
                continue
            viewer = ledger["viewers"].get(event["author_id"])
            if not viewer or any(
                (x.get("target") or {}).get("event_id") == event["id"]
                for x in state["advice_history"]
            ):
                continue
            from .live_audience import layer

            pick = lines[len(state["advice_history"]) % len(lines)] if lines else None
            seconds = self.limits["ttl_max_seconds"]
            cards.append(
                dict(
                    id=uuid4().hex,
                    session_id=live["id"],
                    account_id=live["account_id"],
                    round_id=rid,
                    kind="fallback",
                    target={
                        "event_id": event["id"],
                        "nickname": str(event.get("nickname") or viewer["nickname"])[:100],
                        "layer": layer(viewer),
                    },
                    say=str(pick["value"]) if pick else FALLBACK_LINE,
                    why="观众问到隐私或禁区话题，不正面回答，用兜底话术轻松岔开。",
                    persona_refs=[pick["id"]] if pick else [],
                    ttl_seconds=seconds,
                    created_at=now(),
                    expires_at=(datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(),
                    snapshot_at=snapshot_at,
                    evidence_ids=[event["id"]],
                    topic_ids=[],
                    hook="none",
                    meme="none",
                )
            )
            break  # one fallback per round is enough
        return cards

    def ring(self, owner, sid, kind=None, text=None):
        """a new event for this session — wake its v2 runner now instead of at its
        next 0.5 s tick (and again when a comment's settle time is up). No runner: nothing."""
        from .advice_v2_runtime import KINDS

        if kind not in KINDS:
            return  # likes, partial speech, stats…: the runner does not read them (its tick does)
        bell = self.bells.get((owner, sid))
        if bell is not None:
            bell.ring(kind, text)

    async def run(self, owner, sid):
        from .advice_v2 import v2_enabled

        if v2_enabled(self.settings):
            # Engine v2 (scene understanding + event-driven cards). Switch off → v1 below.
            from .advice_v2_runtime import V2Runner

            return await V2Runner(self).run(owner, sid)
        from .advice_engine import AdviceEngine, AdviceEngineError

        next_time = 0.0
        checked_cursor = -1
        last_round = time.monotonic()
        last_card = 0.0
        asr_mark = None
        try:
            while True:
                state, live = self.store.get(owner, sid), self.live.store.get(owner, sid)
                if not state or not self.permitted(owner, sid, state["generation"]):
                    return
                live = self.live.upgrade_pending_profile(owner, sid, live) or live
                if not state["paused"] and live["status"] == "running":
                    if self.plan_node_card(owner, sid, state, live):
                        state = self.store.get(owner, sid)
                    ledger = self.audience.get(owner, sid)
                    current_stamp = datetime.now(UTC)

                    def stamp(value, fallback=current_stamp):
                        try:
                            return datetime.fromisoformat(value)
                        except (ValueError, TypeError):
                            return fallback

                    last_chat = stamp(ledger.get("last_chat_at") or live.get("started_at"))
                    last_cold = stamp(ledger.get("last_cold_at") or live.get("started_at"))
                    cold_seconds = max(
                        15, min(300, float(self.settings.get("advice_cold_seconds", 45)))
                    )
                    event = None
                    if ledger.get("pending_online_drop"):
                        event = {
                            "kind": "online_drop",
                            "text": "程序观测在线较上一有效读数下降，原因未知。",
                        }
                    elif (
                        min(
                            (current_stamp - last_chat).total_seconds(),
                            (current_stamp - last_cold).total_seconds(),
                        )
                        >= cold_seconds
                    ):
                        event = {
                            "kind": "cold_room",
                            "text": "程序在近期采集窗口未见新弹幕，不证明全场无人发言。",  # noqa: E501 - term-scan:allow（只给 AI 看）
                        }
                    finals = ledger.get("counts", {}).get("asr_final", 0)
                    if asr_mark is None:
                        asr_mark = finals
                    if (
                        not event
                        and finals > asr_mark
                        and time.monotonic() - last_round >= self.limits["topic_check_seconds"]
                    ):
                        # The streamer keeps talking: look whether the topic deserves a nudge.
                        event = {
                            "kind": "topic_check",
                            "text": "主播持续在讲，程序定时检查是否值得顺着当前话题给一句建议。",
                        }
                        asr_mark = finals
                    if event:
                        await self.live.emit(owner, sid, live["epoch"], event)
                        live = self.live.store.get(owner, sid)
                operator_count = self.live.operator.revision(owner, sid)
                if (
                    state["paused"]
                    or live["status"] not in {"connecting", "running", "reconnecting"}
                    or (
                        (live["cursor"] <= state["cursor"] or live["cursor"] == checked_cursor)
                        and operator_count <= state.get("operator_cursor", 0)
                    )
                    or time.monotonic() < next_time
                ):
                    await asyncio.sleep(0.25)
                    continue
                rid = uuid4().hex
                context = self.context(owner, live, state, rid)
                fresh = eligible_events(
                    context["events"],
                    state["cursor"],
                    self.audience.get(owner, sid),
                    datetime.now(UTC).timestamp(),
                )
                manual = operator_count > state.get("operator_cursor", 0)
                self.recent_events[sid] = context["events"][-40:]
                program_cards = self.fallback_cards(
                    live, rid, fresh, state, context["observed_at"], owner
                )
                triggered = trigger(
                    [e for e in fresh if not e.get("taboo")],
                    self.audience.get(owner, sid),
                    now_seconds=datetime.now(UTC).timestamp(),
                )
                if program_cards and not manual and not triggered:
                    item = dict(
                        id=rid,
                        status="running",
                        started_at=now(),
                        from_seq=state["cursor"] + 1,
                        to_seq=live["cursor"],
                        operator_through=context["operator_inputs"]["total_count"],
                        epoch=live["epoch"],
                        attempts=[],
                    )
                    self.store.begin(owner, sid, item, context["coverage"])
                    done = self.store.complete(
                        owner,
                        sid,
                        state["generation"],
                        item,
                        {
                            "decision": "suggest",
                            "usage": {},
                            "trace": [],
                            "program": "taboo",
                            "completed": True,
                        },
                        program_cards,
                    )
                    if done:
                        authors = {e.get("id"): e.get("author_id") for e in fresh}
                        self.audience.suggested(
                            owner,
                            sid,
                            [authors.get(c["target"]["event_id"]) for c in program_cards],
                        )
                    last_card = time.monotonic()
                    checked_cursor = live["cursor"]
                    continue
                urgent = has_question(fresh) or any(
                    e.get("kind") in {"cold_room", "online_drop"} for e in fresh
                )
                wait = self.limits["card_spacing_seconds"] - (time.monotonic() - last_card)
                spaced = wait <= 0
                if not manual and triggered and not (spaced or urgent):
                    # Hold until spacing ends instead of rebuilding context every tick.
                    await asyncio.sleep(min(wait, 2.0))
                    continue
                if not manual and not triggered:
                    # Nothing worth a round in these events; re-check only when new ones arrive.
                    checked_cursor = live["cursor"]
                    await asyncio.sleep(0.5)
                    continue
                checked_cursor = -1
                last_round = time.monotonic()
                item = dict(
                    id=rid,
                    status="running",
                    started_at=now(),
                    from_seq=state["cursor"] + 1,
                    to_seq=live["cursor"],
                    operator_through=context["operator_inputs"]["total_count"],
                    epoch=live["epoch"],
                    attempts=[],
                )
                self.store.begin(owner, sid, item, context["coverage"])
                generation = state["generation"]
                result, error = {}, None

                def reserve(info, generation=generation, rid=rid):
                    try:
                        self.store.reserve(owner, sid, generation, rid, info, self.limits)
                    except ValueError as exc:
                        raise AdviceEngineError(str(exc)) from None

                try:
                    if self.engine is None:
                        if self.knowledge() is None:
                            raise AdviceEngineError("knowledge_unavailable")
                        self.engine = AdviceEngine(
                            self.live.service.providers,
                            self.settings.get("knowledge_root"),
                            knowledge=self.knowledge(),
                        )
                    budget = dict(
                        max_calls=self.limits["max_requests_per_round"],
                        max_tool_calls=self.limits["max_tools_per_round"],
                        max_input_chars=self.limits["max_input_chars"],
                        max_output_tokens=self.limits["max_output_tokens"],
                        timeout_seconds=self.limits["round_timeout_seconds"],
                    )
                    remaining = operation_seconds(live, self.limits["round_timeout_seconds"])
                    result = await asyncio.wait_for(
                        self.engine.run_round(
                            context,
                            read_history=lambda req, cutoff=item["to_seq"]: self.history(
                                owner, sid, cutoff, req
                            ),
                            authorize=lambda generation=generation: self.permitted(
                                owner, sid, generation
                            ),
                            on_attempt=reserve,
                            budget=budget,
                        ),
                        timeout=min(remaining, self.limits["round_timeout_seconds"]),
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    # Provider bodies, URLs and secrets are deliberately never persisted here.
                    error = getattr(exc, "code", type(exc).__name__)
                    if error not in {
                        "request_limit",
                        "token_limit",
                        "input_limit",
                        "tool_limit",
                        "advice_timeout",
                        "model_rate_limited",
                        "model_quota_exhausted",
                        "model_rejected",
                        "model_unavailable",
                        "model_credential_unavailable",
                        "ai_disabled",
                        "knowledge_unavailable",
                    }:
                        error = "model_round_failed"
                    result = dict(usage=getattr(exc, "usage", {}), trace=getattr(exc, "trace", []))
                current = self.store.get(owner, sid)
                advice = []
                if not error:
                    rejection_statuses = []
                    # One card per round; a second only when someone asked a real question.
                    allowed = 2 if has_question(fresh) else 1
                    for candidate in (result.get("advice") or [])[:allowed]:
                        candidate_result = {**result, "advice": candidate}
                        card = self.validated_advice(
                            live,
                            rid,
                            candidate_result,
                            current,
                            context["observed_at"],
                            owner=owner,
                        )
                        if candidate_result.get("publication_status"):
                            rejection_statuses.append(candidate_result["publication_status"])
                        if card and card["say"] not in {c["say"] for c in advice}:
                            advice.append(card)
                    if not advice and rejection_statuses:
                        result["publication_status"] = rejection_statuses[-1]
                    if not any(c["kind"] == "fallback" for c in advice):
                        advice = program_cards + advice
                completed = self.store.complete(
                    owner, sid, generation, item, result, advice, error=error
                )
                if completed and error and program_cards:
                    # The cursor moved past the taboo question; its program card must not be
                    # lost because the model part of the same batch failed.
                    if self.store.publish_program(owner, sid, generation, program_cards, rid):
                        advice = program_cards
                if completed and not error:
                    self.audience.consume_gifts(owner, sid, context["events"])
                if completed and advice:
                    event_authors = {e.get("id"): e.get("author_id") for e in context["events"]}
                    self.audience.suggested(
                        owner,
                        sid,
                        [
                            event_authors.get(c.get("target", {}).get("event_id"))
                            for c in advice
                            if c.get("target")
                        ],
                    )
                if advice:
                    last_card = time.monotonic()
                next_time = time.monotonic() + self.limits["min_interval_seconds"]
        finally:
            if self.tasks.get((owner, sid)) is asyncio.current_task():
                self.tasks.pop((owner, sid), None)


# 福袋 / 抽奖 floods ("福袋", "抽奖" and similar) are platform noise, never a topic to answer.
LOTTERY_SPAM = re.compile(r"福袋|左上角(?:福袋|抽|领|红包)|抽钻石|抽奖|抢红包|红包雨")
# A viewer sharing something personal: worth answering before generic chat.
PERSONAL_SHARE = re.compile(
    r"我(?:老公|老婆|家|妈|爸|孩子|儿子|女儿|们家|今天|刚|前几天|昨天|一直|第一次|以前)|"
    r"前几天|好久不见|好久没|刷到你|想你了|第一次来|从.{1,6}来的|老乡"
)
# Crowd-size claims ("人不多""人这么多"), not compounds ("一个人多自在""老人少见").
CROWD_SMALL = re.compile(
    r"(?<![个家老别亲客有些熟工夫])人(?:还)?(?:不多|很少|少)|没几个人|就几个人"
)
CROWD_BIG = re.compile(r"这么多人|(?<![个家老别亲客有些熟工])人(?:这么|好|真|挺)?多|人山人海|爆满")
JUST_STARTED = re.compile(r"刚开播|才开播|开播(?:没多久|不久)|刚开始播")


def online_ago(trail, seconds, now=None):
    """The online count of the newest trail point at least `seconds` old ([iso, value] pairs)."""
    now = now or datetime.now(UTC)
    best = None
    for point in trail or ():
        try:
            at = datetime.fromisoformat(str(point[0]))
            value = point[1]
            age = (now - at).total_seconds()  # a naive timestamp cannot be compared: skip it
        except (TypeError, ValueError, IndexError):
            continue
        if type(value) not in (int, float):
            continue
        if seconds <= age <= seconds * 3:  # a point from long ago says nothing about now
            best = value  # trail is oldest first: the last one old enough wins
    return best


def room_facts(live, ledger):
    """What the program actually knows about the room right now (for the model and checks)."""
    online = (ledger or {}).get("online_value")
    started = _age(live.get("started_at"))
    before = online_ago((ledger or {}).get("online_trail"), 300)
    return {
        "online": online if type(online) in (int, float) else None,
        # the count about five minutes ago (None when unknown), for 在线变化
        "online_5min_ago": before,
        "companion_minutes": round(started / 60, 1) if started < 1e8 else None,
        # 给 AI 的上下文（提示词不改），下面一行跳过文案检查。
        "note": brand("在线人数来自平台统计；直播实际开始时间未知，"
        "只知道播伴陪跑开始了多久。"),  # term-scan:allow
    }


def premise_supported(text, facts):
    """Claims about crowd size / stream age must match live stats; unknown means unsupported."""
    online = facts.get("online")
    if CROWD_SMALL.search(text) and not (online is not None and online <= 15):
        return False
    if CROWD_BIG.search(text) and not (online is not None and online >= 200):
        return False
    # The real stream start is unknown (the companion may join mid-stream): never claim it.
    return not JUST_STARTED.search(text)


def third_person_self(text, live):
    """The card narrates the streamer in the third person ("主播刚说…""主播说过…")."""
    names = {"主播"}
    room = live.get("room") or {}
    nickname = str(room.get("owner_nickname") or room.get("nickname") or "")
    nickname = re.sub(r"[^\u4e00-\u9fff]", "", nickname)
    if len(nickname) >= 2:
        names.add(nickname[:4])
    for entry in confirmed_entries(live.get("profile_snapshot")):
        value = str(entry.get("value") or "")
        for word in re.findall(r"(?:我是|叫我|喊我)([\u4e00-\u9fff]{2,3})", value):
            names.add(word)
    pattern = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    # Narration only: "主播刚说…""主播之前提过…""主播说过…". A self-reference in the streamer's
    # own voice ("主播讲个故事""主播说句实在话") is first person and stays.
    return bool(
        re.search(rf"(?:{pattern})(?:刚刚|刚才|刚|之前|前面)(?:说|讲|提)(?!到哪)", text)
        or re.search(rf"(?:{pattern})(?:说|讲|提)过(?!的话)", text)
        or re.search(rf"(?:{pattern})说了[，,]", text)
    )


FOLLOW_TAIL = re.compile(
    r"点点关注|点个关注|点关注|关注一下|关注走一波|加个关注|关注主播|关注我|"
    r"常来坐坐|常来玩|多来坐坐|点点小红心|点个小红心"
)


GUIDE = re.compile(r"关注|粉丝团|灯牌|礼物|小心心|刷个|送个|转发|分享给|进团|加团|点赞|点个赞")
MAX_SAY_CHARS = 120
HOOKS = {"retain", "interact", "follow", "fanclub", "gift", "share", "none"}
MEME_WINDOW = 10
FALLBACK_LINE = "这个咱就先不聊啦，来，咱们接着玩～"
# Viewer questions that touch privacy or taboo areas (功能3 话题禁区, answered by 兜底话术).
VIEWER_TABOO = re.compile(
    r"结婚了?[吗没]|有对象|有男朋友|有女朋友|老公[呢在是]|老婆[呢在是]|离婚|住哪|住在哪|"
    r"家在哪|电话多少|手机号|微信号|加个?微信|真名|真实姓名|身份证|月入|收入多少|赚多少|"
    r"挣多少|工资多少|一个月[挣赚]"
)


def taboo_hit(text, entries):
    from .persona.safety import violates

    text = str(text or "")
    return bool(VIEWER_TABOO.search(text)) or violates(text, entries)


PRIVATE_TALK = re.compile(
    r"老公|老婆|对象|男朋友|女朋友|孩子|儿子|女儿|爸妈|父母|住在|住哪|电话|微信|小号|工资|单位"
)
CALL_TO_ACTION = re.compile(r"扣个?[^，,。！!～~？?]{0,6}|公屏(?:打|扣|刷)|打个?[0-9一1]")


def _age(value):
    try:
        return (datetime.now(UTC) - datetime.fromisoformat(value)).total_seconds()
    except (TypeError, ValueError):
        return 1e9


ADDRESS = re.compile(r"^(?:兄弟姐妹们?|兄弟们?|姐妹们?|家人们?|朋友们?|宝宝们?|大家|老铁们?)$")


def _tail(text):
    """Last clause; forms of address are the persona's voice, not a repeated ending."""
    parts = [
        p
        for p in re.split(r"[，,。！!～~？?、\s]+", re.sub(r"\[[^\]]{1,8}\]", "", str(text)))
        if p and not ADDRESS.match(p)
    ]
    tail = parts[-1][-8:] if parts else ""
    return tail if len(tail) >= 4 else ""


def _echo(say, speech):
    def grams(value):
        value = re.sub(r"\W", "", str(value))
        return {value[i : i + 2] for i in range(len(value) - 1)}

    x, y = grams(say), grams(speech)
    return len(x & y) / len(x) if x else 0.0


def _similar(a, b, threshold=0.7):
    def grams(value):
        value = re.sub(r"\W", "", str(value))
        return {value[i : i + 2] for i in range(len(value) - 1)}

    x, y = grams(a), grams(b)
    return bool(x and y) and len(x & y) / min(len(x), len(y)) >= threshold

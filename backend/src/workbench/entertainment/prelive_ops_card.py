"""Prelive ops 「今晚卡」 endpoints, mixed into PreliveOps (see prelive_ops_tonight for rules).

- create_card: a card session prefilled from the last confirmed plan and the portrait (no
  model call);
- save_card: the streamer's taps, several slots at once (no model call);
- hear: "说一句" — one model call splits a sentence into the card; every value goes through
  the round-4 relevance backstop (prelive_ops_answer.grounded), so small talk fills nothing;
- generate (in the controller) fills the items nobody touched with the card defaults;
- auto_plan_for_live: a live that started with no plan gets one made from the card in the
  background, confirmed and attached to that live (直播中能自动就自动).
"""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from datetime import timedelta, timezone
from uuid import uuid4

from .errors.public_text import vendor_terms
from .prelive_ops import (
    SESSION_KIND,
    OpsError,
    OpsTurn,
    VersionRequest,
    auto_fill,
    carry_line,
    empty_slots,
    merge_slots,
    platform_words,
)
from .prelive_ops_answer import grounded
from .prelive_ops_facts import keep_goal_amount
from .prelive_ops_plan import constraint_hit, plan_constraints, strip_negations
from .prelive_ops_tonight import (
    CARD_OPTIONS,
    HEAR_INSTRUCTION,
    ROW_SLOTS,
    ROWS,
    clean_card_slots,
    drop_closed_children,
    mode_from,
    prefill,
    with_defaults,
)
from .store import now

log = logging.getLogger(__name__)
CN = timezone(timedelta(hours=8))
CARD_OPENING = "今晚和上次比有什么不一样？直接说一句就行，我来填进卡片；没变化的不用管。"
CARD_OPENING_FIRST = "今晚打算怎么播？直接说一句就行，比如几点播、播多久、有没有 PK，我来填进卡片。"
HEARD_NOTHING = "这句我没听出今晚的安排，可以直接在卡片上点。"


class TonightCardMixin:
    """Needs PreliveOps: store, settings, limits, _lease, _require_enabled, _session, _save,
    _call, _public_now, _known, _transcript, generate, confirm."""

    def card_mode(self):
        return mode_from(self.settings)

    def _card_prefill(self, db, owner, key):
        from .persona.projections import confirmed_entries
        from .prelive_ops_controller import read_doc

        plan = read_doc(db, owner, "plan", key) or {}
        last = plan.get("session_plan") or {}
        if last.get("status") == "withdrawn":
            last = {}  # 「不用这份」: the card does not start from the plan the streamer set aside
        persona = read_doc(db, owner, "persona", key)
        return prefill(
            last.get("slots") or {},
            confirmed_entries(persona) if persona else [],
            last.get("card_defaulted") or (),
        )

    def create_card(self, owner, key, *, auto_for_live=None):
        """A new 今晚卡, prefilled. No model call."""
        self._require_enabled()
        lease = self._lease(owner)
        from .prelive_ops_controller import read_doc, write_doc

        with self.store.connection(True) as db:
            if not read_doc(db, owner, "account", key):
                raise OpsError(
                    "account_not_found",
                    "这个账号已经不在列表里了（可能被删除或资料被清空），请刷新页面后重新选一个账号。",
                    404,
                )
            known = self._known(db, owner, key)  # raises ops_profile_not_confirmed
            values, sources, hints = self._card_prefill(db, owner, key)
            sid = uuid4().hex
            focuses = known.get("review_focuses") or []
            # F16: what the last review asked to try tonight is said first, as in the chat.
            opening = carry_line(focuses) if focuses else ""
            session = write_doc(
                db,
                owner,
                SESSION_KIND,
                sid,
                {
                    "id": sid,
                    "mode": "card",
                    "account_id": key,
                    "owner_epoch": lease.epoch,
                    "status": "chatting",
                    "round": 0,
                    "messages": [
                        {
                            "id": "m1",
                            "role": "assistant",
                            "at": now(),
                            "text": opening
                            + (CARD_OPENING if known.get("previous_plan") else CARD_OPENING_FIRST),
                            "options": [],
                            "asking_slot": None,
                        }
                    ],
                    "slots": {**empty_slots(), **values},
                    "card_sources": sources,
                    "card_hints": hints,
                    "card_defaulted": [],
                    "known": known,
                    "calls_used": 0,
                    "voice_used": 0,
                    "plan": None,
                    "plan_issues": [],
                    "auto_for_live": auto_for_live,
                    "created_at": now(),
                },
            )
        return self._public_now(owner, key, session)

    def _card_session(self, current):
        if current.get("mode") != "card" or current["status"] != "chatting":
            raise OpsError("ops_state_invalid")

    def save_card(self, owner, key, sid, request):
        """The streamer's taps on the card, several slots at once. No model call."""
        self._require_enabled()
        lease = self._lease(owner)
        values = clean_card_slots(request.slots)

        def mutate(current):
            self._card_session(current)
            slots = {**current["slots"], **values}
            current["slots"] = drop_closed_children(auto_fill(slots))
            sources = dict(current.get("card_sources") or {})
            for slot in values:
                sources.pop(slot, None)  # now the streamer's own pick
            current["card_sources"] = sources
            current["finish_ready"] = False  # the card is sent with its own button
            return current

        return self._public_now(
            owner, key, self._save(owner, key, sid, lease, request.expected_version, mutate)
        )

    async def hear(self, owner, key, sid, request):
        """ "说一句": one model call splits the sentence into the card (relevance-checked)."""
        self._require_enabled()
        lease = self._lease(owner)
        text = request.text.strip()
        if not text:
            raise OpsError("ops_text_required", status=422)

        def append(current):
            self._card_session(current)
            if current["calls_used"] >= self.limits["max_calls"] - 4:
                # two calls stay for the plan (with its repair), two for changing it afterwards
                raise OpsError("ops_budget_exhausted")
            current["messages"].append(
                {
                    "id": f"m{len(current['messages']) + 1}",
                    "role": "user",
                    "text": text[:500],
                    "via": request.via,
                    "at": now(),
                }
            )
            return current

        session = self._save(owner, key, sid, lease, request.expected_version, append)
        message_id = session["messages"][-1]["id"]
        labels = _slot_labels()
        context = {
            "sentence": {"id": message_id, "text": text},
            # only what the card shows: a value in any other slot would be invisible to the streamer
            "card_slots": {name: labels[name][1] for name in ROW_SLOTS},
            "card_options": CARD_OPTIONS,
            "card": {name: session["slots"].get(name) for name in ROW_SLOTS},
            "known": {"previous_plan": (session.get("known") or {}).get("previous_plan")},
        }
        output, version = await self._call(
            owner,
            key,
            sid,
            lease,
            session["revision"],
            {"chatting"},
            "prelive_ops_hear",
            attempts=1,
            instruction=HEAR_INSTRUCTION,
            context=context,
            sources=(message_id,),
            output_model=OpsTurn,
            max_tokens=self.limits["max_output_tokens"],
            revision="entertainment-prelive-ops-hear-v1",
        )
        on_topic = (output or {}).get("answer_relevant") is not False
        offered = (output or {}).get("slot_updates") or []
        updates = [
            {"slot": u.get("slot"), "value": str(u.get("value") or "").strip()}
            for u in (output or {}).get("slot_updates") or []
            if on_topic
            and u.get("slot") in ROW_SLOTS
            and grounded(u.get("slot"), u.get("value"), text, None)
        ]

        def mutate(current):
            self._card_session(current)
            before = dict(current["slots"])
            slots = drop_closed_children(auto_fill(merge_slots(current["slots"], updates)))
            slots = keep_goal_amount(slots, self._transcript(current))
            current["slots"] = slots
            changed = [s for s in slots if slots.get(s) != before.get(s)]
            heard = [s for s in changed if slots.get(s)]
            sources = dict(current.get("card_sources") or {})
            for slot in changed:
                sources.pop(slot, None)  # a row the sentence closed has no source left
            sources.update({s: "刚听到" for s in heard})
            current["card_sources"] = sources
            # the model's own words only when every value it offered is on the card as it said:
            # a value dropped (not a card row, not relevant, a row it closed) would be claimed
            kept_all = len(updates) == len(offered) and all(
                u["slot"] in heard and str(slots.get(u["slot"]) or "") == u["value"][:300]
                for u in updates
            )
            reply = (output or {}).get("reply") if heard and kept_all else None
            constraints = plan_constraints(slots, self._transcript(current))
            if reply and constraint_hit(strip_negations(reply), constraints):
                reply = None
            if reply and vendor_terms(str(reply)):
                reply = None  # 前端不露服务商: the program's own line instead
            if heard and not reply:
                reply = "记下啦：" + "、".join(_heard_line(s, slots) for s in heard[:4]) + "。"
            if output is None:
                reply = "这次没听清，可以再说一次，或者直接在卡片上点。"
            current["last_heard"] = heard
            current["messages"].append(
                {
                    "id": f"m{len(current['messages']) + 1}",
                    "role": "assistant",
                    "at": now(),
                    "text": platform_words(reply or HEARD_NOTHING),
                    "options": [],
                    "asking_slot": None,
                    "heard": heard,
                }
            )
            current["degraded"] = output is None
            return current

        saved = self._save(owner, key, sid, lease, version, mutate)
        return self._public_now(owner, key, saved)

    def _card_defaults(self, owner, key, sid, lease, expected):
        """Before the plan: empty items with a default get it (said under the button)."""

        def mutate(current):
            self._card_session(current)
            # kept so a failed plan puts the card back exactly as the streamer left it
            before = {
                "slots": dict(current["slots"]),
                "sources": dict(current.get("card_sources") or {}),
            }
            slots, defaulted = with_defaults(current["slots"])
            current["slots"] = drop_closed_children(auto_fill(slots))
            current["card_defaulted"] = defaulted
            sources = dict(current.get("card_sources") or {})
            sources.update({slot: "默认" for slot in defaulted})  # the card says so if kept
            current["card_sources"] = sources
            # kept so a failed plan puts back what the defaults changed (and only that)
            before["after"] = dict(current["slots"])
            before["after_sources"] = dict(sources)
            current["card_before_defaults"] = before
            return current

        return self._save(owner, key, sid, lease, expected, mutate)

    def _undo_card_defaults(self, owner, key, sid, lease):
        """A plan that did not come: the card goes back to what the streamer picked."""

        def mutate(current):
            undo_card_defaults(current)
            return current

        try:
            current = self._read(owner, key, sid, lease)
            if current.get("card_before_defaults") and current["status"] == "chatting":
                self._save(owner, key, sid, lease, current["revision"], mutate)
        except Exception:
            log.warning("prelive card defaults not undone", exc_info=True)

    def _open_card(self, owner, key, started_at):
        """The streamer's own card from the day of this live (newest): still being filled in
        or with a plan made but not confirmed. An older card is not used (每场会变的项不沿用)."""
        from .prelive_ops_controller import read_doc

        lease = self._lease(owner)
        today = _day(started_at)
        latest = None
        with self.store.connection() as db:
            for (payload,) in db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? ORDER BY rowid",
                (owner, SESSION_KIND),
            ):
                value = json.loads(payload)
                if (
                    (value.get("account_id"), value.get("owner_epoch")) == (key, lease.epoch)
                    and value.get("mode") == "card"
                    and value.get("status") in {"chatting", "plan_ready"}
                    and (today is None or _day(value.get("created_at")) == today)
                    and value.get("created_at", "") >= (latest or {}).get("created_at", "")
                ):
                    latest = value
            if latest is not None:
                latest = read_doc(db, owner, SESSION_KIND, latest["id"])
        return latest

    def _today_plan(self, owner, key, started_at):
        """Whether a confirmed plan already covers tonight for this account.

        Returns "attach" (a confirmed plan no live used yet, or an automatic plan made today:
        bind it to this live), "takeover" (the streamer's own plan, used by an earlier live of
        the same day: the restart keeps following it), or None (make one).
        """
        from .prelive_ops import BINDING_KIND, usable_session_plan
        from .prelive_ops_controller import read_doc

        with self.store.connection() as db:
            plan = read_doc(db, owner, "plan", key)
            session_plan = usable_session_plan(plan, started_at)
            if not session_plan:
                return None
            binding = read_doc(db, owner, BINDING_KIND, session_plan["ops_session_id"]) or {}
            used_by = binding.get("used_live_session_id")
            if not used_by:
                return "attach"  # confirmed after the start: this live takes it
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, used_by)
            ).fetchone()
            other = json.loads(row[0]) if row else {}
        same_day = (
            other.get("account_id") == key
            and _day(started_at) is not None
            and _day(other.get("started_at") or other.get("created_at")) == _day(started_at)
        )
        if not same_day:
            return None
        return "attach" if session_plan.get("auto_for_live") else "takeover"

    def _withdrawn_on(self, owner, key, started_at):
        """the streamer chose 「不用这份」 on the Beijing day of this live (and has
        not synced another plan since): no automatic plan for it."""
        from .prelive_ops_controller import read_doc

        with self.store.connection() as db:
            record = (read_doc(db, owner, "plan", key) or {}).get("session_plan") or {}
        if record.get("status") != "withdrawn":
            return False
        day = _day(started_at) or _day(now())
        if day is None or _day(record.get("withdrawn_at")) != day:
            return False
        # a card the streamer opened after 「不用这份」 (the same day) is a new
        # plan in the making: the live takes it as usual.
        card = self._open_card(owner, key, started_at)
        return not (card and card.get("created_at", "") > record.get("withdrawn_at", ""))

    def _started_now(self, owner, key, session):
        """The live has begun: tonight's start is now, whatever the card said before."""
        lease = self._lease(owner)

        def mutate(current):
            self._card_session(current)
            current["slots"]["start_time"] = "现在就播"
            sources = dict(current.get("card_sources") or {})
            sources.pop("start_time", None)
            current["card_sources"] = sources
            return current

        saved = self._save(owner, key, session["id"], lease, _revision(session), mutate)
        return saved

    async def _plan_from_card(self, owner, key, live_sid, session, attach, alive):
        """One card to a confirmed plan bound to this live. Raises on any failure."""
        if session["status"] == "chatting":
            if not alive(owner, live_sid):
                return None
            session = self._started_now(owner, key, session)
            session = await self.generate(
                owner,
                key,
                session["id"],
                VersionRequest(expected_version=_revision(session)),
                auto_sync=False,  # confirmed below, bound to this live
            )
        if session.get("status") != "plan_ready":
            raise OpsError("ops_plan_failed", status=502)
        # A live that ended meanwhile still gets the plan bound (attach consumes it), so a
        # later live never picks up a plan the streamer did not confirm.
        self.confirm(
            owner,
            key,
            session["id"],
            VersionRequest(expected_version=_revision(session)),
            auto_for_live=live_sid,
        )
        return "attached" if attach(owner, live_sid) is not None else None

    async def auto_plan_for_live(self, owner, key, live_sid, attach, *, alive, started_at=None):
        """A live started with no plan: make one from the card, confirm it, attach it.

        Runs in the background and never raises. One at a time per account. Tonight's plan is
        reused when there is one (never made twice a day). Otherwise the streamer's own card of
        today is used (what they tapped counts; a plan made but not confirmed is confirmed as
        it is, no model call); when that card cannot be used (being edited, out of budget) a
        fresh card is tried once. `alive(owner, sid)` says the live is still on: checked before
        any model call. `attach(owner, sid, takeover=False)` binds the confirmed plan to that
        live (live store, one writer transaction). Returns "attached" or None (reason logged).
        """
        flight = (owner, key)
        if flight in self.auto_inflight:
            # a restart while the last live's plan is still being made: served right after it
            self.auto_waiting[flight] = (live_sid, attach, alive, started_at)
            return None
        self.auto_inflight.add(flight)
        try:
            result = await self._auto_plan(owner, key, live_sid, attach, alive, started_at)
        finally:
            self.auto_inflight.discard(flight)
            waiting = self.auto_waiting.pop(flight, None)
        if waiting and waiting[0] != live_sid:
            try:
                if waiting[2](owner, waiting[0]):
                    await self.auto_plan_for_live(
                        owner, key, waiting[0], waiting[1], alive=waiting[2], started_at=waiting[3]
                    )
            except Exception:
                log.warning("prelive auto plan for the waiting live failed", exc_info=True)
        return result

    async def _auto_plan(self, owner, key, live_sid, attach, alive, started_at):
        try:
            if self.card_mode() != "card":
                return None
            if self._withdrawn_on(owner, key, started_at):
                log.info("prelive auto plan skipped: the streamer chose 不用这份 today")
                return None
            today = self._today_plan(owner, key, started_at)
            if today:
                attached = attach(
                    owner, live_sid, **({"takeover": True} if today == "takeover" else {})
                )
                return "attached" if attached is not None else None
            own = self._open_card(owner, key, started_at)
            if own is not None:
                try:
                    return await self._plan_from_card(owner, key, live_sid, own, attach, alive)
                except Exception:
                    log.warning("prelive auto plan: the streamer's card failed", exc_info=True)
            if not alive(owner, live_sid):
                return None
            fresh = self.create_card(owner, key, auto_for_live=live_sid)
            if own is not None:
                try:
                    fresh = self._copy_picks(owner, key, own["id"], fresh)
                except Exception:  # the fresh card as it is still beats no plan
                    log.warning("prelive auto plan: picks not copied", exc_info=True)
            return await self._plan_from_card(owner, key, live_sid, fresh, attach, alive)
        except Exception:
            log.warning("prelive auto plan for live failed", exc_info=True)
            return None

    def _copy_picks(self, owner, key, own_sid, fresh):
        """What the streamer picked on their own card tonight goes onto the fresh card."""
        lease = self._lease(owner)
        own = self._read(owner, key, own_sid, lease)
        own_sources = own.get("card_sources") or {}
        fresh_sources = fresh.get("card_sources") or {}
        picks = {
            slot: value
            for slot, value in (own.get("slots") or {}).items()
            if slot in ROW_SLOTS
            and own_sources.get(slot) not in {"上一场", "画像", "默认"}
            # a value they picked, or a carried one they cleared (not to be carried again)
            and (
                value or (slot not in own_sources and fresh_sources.get(slot) in {"上一场", "画像"})
            )
        }
        if not picks:
            return fresh

        def mutate(current):
            current["slots"] = drop_closed_children(auto_fill({**current["slots"], **picks}))
            sources = dict(current.get("card_sources") or {})
            for slot in picks:
                sources.pop(slot, None)
                if own_sources.get(slot) == "刚听到":
                    sources[slot] = "刚听到"
            current["card_sources"] = sources
            return current

        return self._save(owner, key, fresh["id"], lease, _revision(fresh), mutate)


def undo_card_defaults(current):
    """In place: the card's slots and sources before 「就这样，出方案」 filled the defaults.

    Only items still as the defaults left them go back: a tap saved meanwhile (another tab)
    stays.
    """
    before = current.pop("card_before_defaults", None)
    if current.get("mode") != "card" or not before:
        return
    after, after_sources = before.get("after") or {}, before.get("after_sources") or {}
    slots, sources = dict(current["slots"]), dict(current.get("card_sources") or {})
    for slot, value in after.items():
        untouched = slots.get(slot) == value and sources.get(slot) == after_sources.get(slot)
        if slot in before["slots"] and value != before["slots"][slot] and untouched:
            slots[slot] = before["slots"][slot]
            if slot in before["sources"]:
                sources[slot] = before["sources"][slot]
            else:
                sources.pop(slot, None)
    current["slots"], current["card_sources"] = drop_closed_children(slots), sources
    current["card_defaulted"] = []


def _day(value):
    """The Beijing date of an ISO time, or None."""
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(value)).astimezone(CN).date()
    except (TypeError, ValueError):
        return None


def _revision(session):
    """create_card returns the public view (version); stored docs carry revision."""
    return session["version"] if "version" in session else session["revision"]


def _heard_line(slot, slots):
    """「PK 对手：小雨」 for the program's own reply."""
    labels = {r["slot"]: r["label"] for r in ROWS} | {
        "pk": "PK",
        "guests": "连麦",
        "end_time": "下播",
    }
    return f"{labels.get(slot, '卡片')}：{slots.get(slot) or '空'}"


def _slot_labels():
    from .prelive_ops import SLOTS

    return deepcopy(SLOTS)

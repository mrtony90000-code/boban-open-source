"""Live runtime of advice engine v2 (enabled by settings `advice_engine_v2`).

One runner per live session. A 0.5 s tick reads newly received events, then
- starts a background scene understanding when due (never blocks cards), and
- starts a card round when a worthy comment arrived, the room went quiet, or no card was shown
  for `idle_seconds`.
The scheduling, prompts and hard checks live in advice_v2 so the offline replay runs the same
logic. Turning the switch off makes AdviceController.run use the v1 loop again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from . import advice_playbook as playbook
from . import advice_v2 as v2
from . import live_tone
from .advice_store import FLAVOR_MAX
from .persona.projections import confirmed_entries, for_live
from .store import now as now_iso

log = logging.getLogger(__name__)
ONLINE_CHECK_SECONDS = 5.0  # how often the scheduler re-reads the online count
ONLINE_MAX_AGE = 180.0  # an older online reading is unknown (the stats feed stopped)

KINDS = ("chat", "gift", "fanclub", "social", "asr_final", "pk_state", "pk_signal", "enter")
KEEP_SECONDS = 20 * 60


def persona_brief(profile, limit=3000):
    """Short persona for understanding: who the streamer is, not the script lines.

    was 1500 — real live portraits are 0.3–1.1k characters, a rich one up to 4.6k;
    3000 keeps the identity and topics of a rich portrait in the scene's view."""
    text = for_live(profile) or ""
    return text[:limit]


def style_copy_lines(library):
    """the reference lines for the copy check (只作参考，不照抄); placeholders
    such as {昵称} are dropped so a copy with a real name filled in still counts."""
    from .advice_style import all_lines

    out = []
    for line in all_lines(library):
        pieces = [p for p in re.split(r"\{[^{}]*\}", line) if len(re.sub(r"\W", "", p)) >= 6]
        out.append(re.sub(r"\{[^{}]*\}", " ", line))
        if "{" in line:
            out.extend(pieces)  # a filled-in copy still matches its fixed pieces
    return out


def persona_templates(profile):
    return [
        str(e.get("value") or "")
        for e in confirmed_entries(profile)
        if len(str(e.get("value") or "")) >= 8
    ]


# Persona slots holding reusable lines (topics, games, rescue/retention lines…): a fixed line or
# action from these may be used once per session. Facts (demographics, talent…) are not here.
SCRIPT_SLOTS = {
    "topic",
    "interaction_game",
    "question_template",
    "rescue",
    "retention",
    "live_opening",
    "song_template",
    "praise_template",
    "negative_template",
    "questions",
    "sentence_pattern",
}


def persona_script_lines(profile):
    return [
        str(e.get("value") or "")
        for e in confirmed_entries(profile)
        if e.get("slot") in SCRIPT_SLOTS and len(str(e.get("value") or "")) >= 5
    ]


def plan_brief(view):
    if not view:
        return None
    segment = view.get("current_segment") or {}
    return {
        "summary": view.get("summary"),
        "goal": view.get("goal"),
        "current_segment": {
            k: segment.get(k) for k in ("title", "goal", "actions") if segment.get(k)
        }
        or None,
        "mindset_mode": view.get("mindset_mode"),
        "key_users": [u.get("nickname") for u in view.get("key_users") or [] if u.get("nickname")][
            :6
        ],
    }


def knowledge_excerpts(reader, hints, limit=1200):
    """Talk-template lines of the first hinted topic (reference only, rewritten by the model)."""
    out = []
    for hint in hints[:2]:
        try:
            text = reader.topic(hint["id"])["text"]
        except Exception:
            continue
        lines = [line.strip() for line in text.splitlines() if line.strip().startswith("- 「")]
        if lines:
            out.append({"title": hint.get("title"), "lines": lines[:8]})
        if len(json.dumps(out, ensure_ascii=False)) > limit:
            out.pop()
            break
    return out


def playbook_focus(trigger, events, scene, history, now=None):
    """Names of the 金牌话术 entries that fit this moment (A3)."""
    now = now or datetime.now(UTC)
    trigger_events = trigger.get("events") or []
    return playbook.focus(
        trigger["type"],
        pk=v2.pk_view(events, now),
        gifts=any(e.get("kind") == "gift" for e in trigger_events),
        chats=any(e.get("kind") == "chat" for e in trigger_events),
        recent_hooks=[c.get("hook") for c in history or []],
        activity=(scene or {}).get("activity") or "",
    )


AUDIO_INTERRUPTED_NOTE = "收音中断期间：这条建议只依据弹幕、礼物等互动，没有听到你此刻说的话。"
AUDIO_INTERRUPTED_MATERIAL = (
    "收音中断：直播声音暂时拉取不到，最近没有主播语音转写。只能依据弹幕、礼物等互动给建议；"
    "不要假设、复述或回应主播刚才说了什么。"
)


def audio_interrupted(live):
    """True while the session's sound is down (picture/sound degraded, retrying)."""
    return bool((live or {}).get("media_degraded"))


INTERACTIONS_MISSING_NOTE = "这场还没接上弹幕和礼物，这条建议只依据你说的话和画面。"
INTERACTIONS_MISSING_MATERIAL = (
    "本场还没接上弹幕、礼物、进场等实时互动（平台暂未接入），看不到观众在说什么。"
    "没有弹幕不代表冷场或没人说话：不要说「公屏安静」「没人发弹幕」「没人说话」之类，"
    "也不要点名或回应具体观众；只依据主播语音转写和画面给建议。"
)


def interactions_missing(live):
    """True when this room has no live interaction channel at all (Kuaishou
    while its interaction stream is not connected). Unlike a dropped channel, this is the
    normal state of the session, so silence in it says nothing about the room."""
    events = ((live or {}).get("connections") or {}).get("events") or {}
    return events.get("status") == "not_connected"


INTERACTIONS_DOWN_NOTE = "弹幕和互动暂时没接上，这条建议只依据你说的话和画面。"
INTERACTIONS_DOWN_MATERIAL = (
    "本场弹幕、礼物等实时互动暂时没接上，看不到观众此刻在说什么。没有弹幕不代表冷场："
    "不要说「公屏安静」「没人发弹幕」「没人说话」之类，也不要点名或回应具体观众；"
    "只依据主播语音转写和画面给建议。"
)
# An interaction channel counts as working only in these states (live.py, live_providers
# writes connected; the others are kept for older records).
INTERACTIONS_OK = frozenset({"available", "connected", "receiving", "running"})
# States that mean the channel is really down, not just starting or briefly reconnecting
# (Douyin starts every session in "connecting" for a few seconds).
INTERACTIONS_DOWN = frozenset({"failed", "not_connected"})


def interactions_unavailable(live):
    """True whenever the room's interaction channel is not working right now: never
    connected (``not_connected``), failed, reconnecting or still connecting. Silence then
    says nothing about the room, so it is never read as a cold room (a room
    whose interaction stream failed must not get 「公屏有点安静」 cards)."""
    events = ((live or {}).get("connections") or {}).get("events") or {}
    status = events.get("status")
    # No channel state at all (a replay, an old record): unknown, the old rule stays.
    return status is not None and status not in INTERACTIONS_OK


def interactions_down(live):
    """The channel is really down (failed, or never connected): only then do cards and the
    prompt say the advice could not see the viewers. Brief starts and reconnects only lift
    the cold-room reading (``interactions_unavailable``)."""
    events = ((live or {}).get("connections") or {}).get("events") or {}
    return events.get("status") in INTERACTIONS_DOWN


def mark_basis(card, live):
    """Tell the streamer honestly what a card was based on while the sound is down."""
    if card and audio_interrupted(live):
        card["basis"] = "interactions_only"
        card["basis_note"] = AUDIO_INTERRUPTED_NOTE
    elif card and interactions_missing(live):
        card["basis"] = "speech_and_picture_only"
        card["basis_note"] = INTERACTIONS_MISSING_NOTE
    elif card and interactions_down(live):
        card["basis"] = "speech_and_picture_only"
        card["basis_note"] = INTERACTIONS_DOWN_NOTE
    return card


def platform_of(live):
    """抖音 / 快手 for platform-specific facts and technique cards."""
    account = str((live or {}).get("account_id") or "")
    platform = str((live or {}).get("platform") or "").lower()
    return "快手" if account.startswith("ks") or platform in {"kuaishou", "快手"} else "抖音"


TECHNIQUE_CHARS = 1100  # two compact cards (≤900 characters of card text)


def lean_knowledge(
    reader,
    events,
    scene,
    trigger,
    live,
    now,
    started_at=None,
    ledger=None,
    *,
    stats=None,
    fact_overrides=None,
):
    """T10 lean knowledge for one card: the fixed platform block and two technique cards for
    this moment (K's scene tags, corrected per).

    the block's facts come from the fact table (`fact_overrides` = settings
    "事实覆盖"); `stats` (`TechniqueStats.streamer(...)`, None = off) reranks the cards by how
    this streamer — all streamers as the prior — took them before."""
    from .live_knowledge import scene_tags, technique_cards

    pk = v2.pk_view(events, now)
    # enter frames (read for old fans walking in) would crowd the comments out of the window
    chats = [e for e in events if e.get("kind") not in {"asr_final", "enter"}][-40:]
    finals = v2.latest_finals(events)[-6:]
    trigger_type = "冷场" if trigger["type"] in {"冷场", "陪伴带播"} else trigger["type"]
    try:
        tags = scene_tags(
            {"events": chats, "transcripts": finals, "session": live},
            ledger,
            pk=pk,
            trigger_type=trigger_type,
            now=now,
        )
    except Exception:
        tags = []
    opening = bool(started_at and (now - started_at).total_seconds() <= 600)
    flagged = [{"flags": v2.chat_flags(e)} for e in trigger.get("events") or []]
    # 创收: the revenue moment (a gift to relay, an old fan walking in, a new fan-club
    # member, a lively room without gifts) leads the retrieval, after the PK tags.
    try:
        from .advice_money import money_view

        _, money_tags, _ = money_view(
            events,
            now,
            pk=pk,
            mode=(trigger.get("pace") or {}).get("mode"),
            trigger_type=trigger.get("type"),
        )
    except Exception:
        money_tags = []
    pk_tags = [t for t in tags if t.startswith("pk_") or t == "linkmic"]
    tags = [*pk_tags, *money_tags, *[t for t in tags if t not in pk_tags]]
    tags = list(dict.fromkeys(tags))
    tags = playbook.technique_tags(tags, scene=scene, trigger={"flagged": flagged}, opening=opening)
    query = " ".join(str(e.get("text") or "") for e in [*chats[-8:], *finals[-3:]] if e.get("text"))
    angle = v2.COMPANION_QUERY.get(trigger.get("angle") or "")
    if angle:  # the cold-room angle picks its playbook cards (自我介绍、才艺预告…);
        query = query + " " + angle  # last: the retrieval keeps the query's tail
    try:
        cards = technique_cards(
            reader,
            tags,
            query=query,
            limit=4,
            max_chars=2400,
            platform=platform_of(live),
            stats=stats or None,
        )
    except Exception:
        cards = []
    cards = playbook.pick_techniques(cards, tags, limit=2)
    # Over the budget: shorten the cards (fewer lines/points) before dropping one.
    for key in ("lines", "points"):
        while len(json.dumps(cards, ensure_ascii=False)) > TECHNIQUE_CHARS and any(
            len(c.get(key) or []) > 1 for c in cards
        ):
            longest = max(cards, key=lambda c: len(c.get(key) or []))
            longest[key] = longest[key][:-1]
    while cards and len(json.dumps(cards, ensure_ascii=False)) > TECHNIQUE_CHARS:
        cards.pop()
    block = playbook.lean_block(playbook.card_facts(reader, overrides=fact_overrides))
    from .advice_r8 import play_facts

    facts_now = play_facts(  # 第二版: the plays being talked about now
        reader,
        scene=scene,
        trigger=trigger,
        events=[e for e in events if e.get("kind") in {"chat", "asr_final"}],
        platform=platform_of(live),
        overrides=fact_overrides,
        fixed=(block or {}).get("platform_facts") or (),
    )
    return dict(
        block=block,
        facts_now=facts_now,
        techniques=cards,
        tags=tags,
        ids=[c.get("id") for c in cards],
        lines=[line for c in cards for line in c.get("lines") or []],
    )


FACT_OVERRIDES_KEY = "knowledge_fact_overrides"
RULE_WINDOW_CHATS = 40  # recent comments a card might answer (same window as lean_knowledge)


def fact_overrides(settings):
    """The settings "事实覆盖" ({PF-xxx: 新说法 or null}); malformed entries are left out."""
    from .live_knowledge import clean_overrides

    try:
        return clean_overrides((settings or {}).get(FACT_OVERRIDES_KEY))
    except Exception:  # noqa: BLE001 - an odd settings object: no overrides
        return {}


async def streamer_stats(controller, owner, account_id, sid, reader):
    """This streamer's technique numbers for the card round (None when unavailable). One
    `StreamerStats` per controller (= per service)."""
    try:
        cache = getattr(controller, "_technique_stats", None)
        if cache is None:
            from .technique_stats import StreamerStats

            store = getattr(controller.store, "store", controller.store)
            cache = controller._technique_stats = StreamerStats(store)
        return await cache.get(owner, account_id, sid, reader)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.warning("technique stats unavailable; cards rank without them", exc_info=True)
        return None


def fact_checker(events, trigger, now, live, techniques=(), *, reader=None, fact_overrides=None):
    """fact_check bound to this moment's PK view, trigger comments, clock and platform. Rules
    the platform facts or the retrieved teachers' cards state are no made-up rule (T11)."""
    pk = v2.pk_view(events, now)
    chats = [e for e in trigger.get("events") or [] if e.get("kind") == "chat"]
    # a PK-triggered card may answer a rule stated in a comment from
    # the window, not from its trigger, so the rule check never saw it. Recent comments that
    # state a PK rule are checked too.
    seen = {e.get("id") for e in chats}
    for event in [e for e in events if e.get("kind") == "chat"][-RULE_WINDOW_CHATS:]:
        if event.get("id") not in seen and v2.viewer_rule(event):
            chats.append({**event, "window_rule": True})
            seen.add(event.get("id"))
    platform = platform_of(live)
    known = " ".join(
        [playbook.facts_text(reader, overrides=fact_overrides)]
        + [" ".join([*c.get("points", []), *c.get("lines", [])]) for c in techniques or ()]
    )

    grief = v2.host_grief(events, now)

    def check(say, target=None):
        return v2.fact_check(
            say,
            pk=pk,
            chats=chats,
            now=now,
            platform=platform,
            known_rules=known,
            target=target,
            grief=grief,
        )

    return check


# A step or cheer that tells something about her (who she is, where she is from) must be backed
# like a card's self_claims.
SELF_FACT = re.compile(r"我是|自己是|我在|我家|老家|姑娘|岁|属[鼠牛虎兔龙蛇马羊猴鸡狗猪]")


def clean_companion(card, banned, facts, support=None, room=None):
    """cheer / steps are model text too: drop the ones a line would fail on (F7: 「人少」 when
    the online count does not say so, too)."""
    from .advice import premise_supported
    from .live_knowledge import banned_decision

    own = v2._grams((support or {}).get("self", "")) if isinstance(support, dict) else None

    def bad(text):
        if banned_decision(text, banned)[0] == "drop" or facts(text):
            return True
        if room is not None and not premise_supported(text, room):
            return True
        return (
            own is not None and bool(SELF_FACT.search(text)) and not v2.claim_supported(text, own)
        )

    if card.get("cheer") and bad(card["cheer"]):
        card.pop("cheer")
    if card.get("steps"):
        card["steps"] = [x for x in card["steps"] if not bad(x)]
        if not card["steps"]:
            card.pop("steps")
    return card


def r5_material(profile, live, style=None, library=None):
    """per-session card material — the streamer's gender and how she may
    call herself, the room's keywords, her own style note. 决策 1: the portrait's style
    tags and one-line persona (`voice_src`) and the knowledge base's 风格话术参考库
    (`style_library`) for the card's `voice`."""
    from . import advice_r5 as r5

    gender = r5.host_gender(profile, live)
    out = {
        "host": {
            "性别": r5.GENDER_WORD.get(gender, "不确定"),
            "自称": r5.HOST_SELF_RULE[gender],
            **host_name(live),
        },
        "gender": gender,
        "keywords": r5.room_keywords(profile, live),
    }
    style = r5.clean_style(style)
    if style:
        out["style"] = style
    out["voice_src"] = voice_source(profile)
    out["style_library"] = library or {}
    return out


def host_name(live):
    """her room nickname and how viewers' nicknames for her point to her."""
    from .advice_r8 import host_alias_note

    nickname = str(((live or {}).get("room") or {}).get("owner_nickname") or "").strip()[:30]
    note = host_alias_note(nickname)
    return {"昵称": nickname, "外号": note} if note else {}


def voice_source(profile):
    """The portrait's style evidence: flat tags and the one-line persona texts (slot tone)."""
    from .persona.store import flat_tags

    try:
        tags = flat_tags(profile or {})
    except Exception:  # noqa: BLE001 - an odd old portrait just gives no tags
        tags = {}
    entries = confirmed_entries(profile)
    tones = [
        str(e.get("value") or "") for e in entries if e.get("slot") == "tone" and e.get("value")
    ][:3]
    own_tones = [
        str(e.get("value") or "")
        for e in entries
        if e.get("slot") == "tone" and e.get("origin") == "streamer" and e.get("value")
    ][:3]
    own_dont = [  # 「不要…」 she wrote for the cards herself
        str(e.get("value") or "")
        for e in entries
        if e.get("slot") == "speech_dont" and e.get("origin") == "streamer" and e.get("value")
    ][:3]
    overrides = (profile or {}).get("tag_overrides") if isinstance(profile, dict) else None
    own_core = overrides.get("core_style") if isinstance(overrides, dict) else None
    own_core = [t for t in own_core if isinstance(t, str)] if isinstance(own_core, list) else []
    # what she wrote herself for the cards (speech_do by her)
    own_speech = [
        str(e.get("value") or "")
        for e in entries
        if e.get("slot") == "speech_do" and e.get("origin") == "streamer" and e.get("value")
    ][:3]
    try:  # her picked style tags with their library rows (core style, voice)
        from .persona.style_tags import guide

        picked = guide(tags.get("host_style") or ())
    except Exception:  # noqa: BLE001 - no tag library: the tags still count by their words
        picked = []
    return {
        "tags": tags,
        "tones": tones,
        "own_speech": own_speech,
        "picked": picked,
        "own_tones": own_tones,
        "own_core": own_core,
        "own_dont": own_dont,
    }


def style_library(reader):
    """The knowledge base's 风格话术参考库, {} without one (cards then go without lines)."""
    try:
        return reader.style_lines() if reader is not None else {}
    except Exception:  # noqa: BLE001 - the library is optional; a changed file disables it
        log.exception("style library unavailable; cards go without reference lines")
        return {}


def r5_card_context(events, trigger, now, history, scene):
    """小心心 / 灯牌 facts for this card round (support_rules + check input)."""
    from . import advice_r5 as r5

    return r5.context(
        events=events,
        now=now,
        history=history,
        trigger=trigger,
        pk=v2.pk_view(events, now),
        scene=scene,
        host_text=v2._host_recent(events, now),
    )


def candidate_target(events, trigger):
    """candidate → the event it answers: its target_event_id, else (a reply lane) the
    trigger's last comment, else None."""
    by_id = {e.get("id"): e for e in events if e.get("id")}
    by_id.update({e.get("id"): e for e in trigger.get("events") or () if e.get("id")})
    last_chat = (
        next((e for e in reversed(trigger.get("events") or ()) if e.get("kind") == "chat"), None)
        if trigger.get("lane") == "reply"  # one viewer's lines: the reply answers them
        else None
    )
    return lambda candidate: by_id.get(candidate.get("target_event_id")) or last_chat


def notes_support(support, profiles, target_of):
    """candidate → the self-claims support plus that candidate's target viewer's earlier-session
    notes, so 「上次你说在北京」 is not taken for an invented fact."""
    from .advice_money import profile_of

    def support_for(candidate):
        target = target_of(candidate)
        return v2.with_notes(support, profile_of(profiles, target) if target else None)

    return support_for


def r3_context(events, trigger, now, memory=None, r5=None):
    """per-card helpers shared by the runtime and the replay:
    (viewer profiles, spoken gifts, prepare(candidate), r3 check(candidate)).

    `r5` ({"ctx": r5_card_context, "gender": host gender}) adds the checks."""
    from .advice_money import spoken_gifts, viewer_profiles

    spoken = spoken_gifts(events, now)
    profiles = viewer_profiles(events, memory=memory, spoken=spoken)
    chats = [
        e
        for e in [*(trigger.get("events") or ()), *events]
        if e.get("kind") == "chat" and 0 <= v2.age_seconds(e.get("received_at"), now) <= 150
    ]
    target_of = candidate_target(events, trigger)

    def prepare(candidate):
        candidate["say"] = v2.strip_retell(candidate.get("say"), chats)

    def r3(candidate):
        # a reply without a target answers the trigger's own (last) comment
        target = target_of(candidate)
        code = v2.r3_check(candidate, events=events, now=now, profiles=profiles, target=target)
        if code or r5 is None:
            return code
        from . import advice_r5
        from .advice_money import profile_of

        return advice_r5.check(
            candidate,
            ctx=r5["ctx"],
            profiles=profiles,
            target_row=profile_of(profiles, target) if target else None,
            host_gender=r5.get("gender"),
        )

    return profiles, spoken, prepare, r3


# a 「更撩／更逗」 rewrite ends this long after the tap (the page waits 15 s);
# a second write after a gift merge only starts with this much time left.
FLAVOR_DEADLINE_SECONDS = 12.0
FLAVOR_RETRY_MIN_SECONDS = 5.0


def locked_merge(trigger):
    """A merge whose card is locked becomes a new card about the new gift only."""
    out = {k: v for k, v in trigger.items() if k not in {"merge_into", "rewrite"}}
    if trigger.get("fresh_gift_merge"):
        out["gift_merge"] = dict(trigger["fresh_gift_merge"])
        out["merge_groups"] = dict(trigger.get("fresh_groups") or {})
    return out


def reply_store_ready(store):
    """线 0's reply store methods are deployed (回复流 can run)."""
    return callable(getattr(store, "publish_reply", None)) and callable(
        getattr(store, "merge_gift", None)
    )


def reply_fields(card, trigger):
    """回复卡的对外字段 (七): lane, source, priority_hint, gift_merge."""
    card["lane"] = "reply"
    if trigger.get("type") and not trigger.get("flavor"):
        card["trigger_type"] = trigger["type"]  # a rewrite keeps the card's own context
    if trigger.get("source"):
        card["source"] = dict(trigger["source"])
    if trigger.get("priority_hint") is not None:
        card["priority_hint"] = int(trigger["priority_hint"])
    if trigger.get("gift_merge"):
        card["gift_merge"] = dict(trigger["gift_merge"])
    return card


def clean_bridge(card, check):
    """⑨: every 节目桥段 line passes the same hard checks as a card's line; fewer than two
    left → no bridge."""
    lines = card.get("bridge") or []
    if not lines:
        return
    kept = [
        line
        for line in lines
        if len(line) <= 40 and not check({"say": line, "target_event_id": None, "self_claims": []})
    ]
    if len(kept) >= 2:
        card["bridge"] = kept
    else:
        card.pop("bridge", None)


def shanghai_day(value):
    stamp = v2.parse_time(value)
    return stamp.astimezone(v2.CN).date() if stamp else None


class PlanResolver:
    """The confirmed plan this live should follow right now (plan A-2 ⑤).

    - A plan frozen at start is used as before.
    - Otherwise the account's current confirmed session plan is used when it was not used yet
      (confirmed after the live started), or when it was used by a live of the same account on
      the same day (the streamer restarted the live).
    """

    def __init__(self, controller):
        self.controller = controller
        self.cache = {}

    def snapshot(self, owner, live):
        frozen = live.get("plan_snapshot") or {}
        if frozen.get("session_plan"):
            return frozen
        key = (owner, live["id"])
        cached = self.cache.get(key)
        current = datetime.now(UTC)
        if cached and (current - cached[0]).total_seconds() < 20:
            return cached[1]
        value = self._lookup(owner, live) or frozen
        self.cache[key] = (current, value)
        return value

    def _lookup(self, owner, live):
        from .planning import project_plan
        from .prelive_ops import BINDING_KIND, usable_session_plan

        store = self.controller.live.service.store
        with store.connection() as db:
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='plan' AND id=?",
                (owner, live["account_id"]),
            ).fetchone()
            plan = json.loads(row[0]) if row else None
            # a plan counts for the day this live started on
            session_plan = usable_session_plan(plan, live.get("started_at"))
            if not session_plan:
                return None
            binding_row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, BINDING_KIND, session_plan["ops_session_id"]),
            ).fetchone()
            binding = json.loads(binding_row[0]) if binding_row else None
            used_by = (binding or {}).get("used_live_session_id")
            if used_by and used_by != live["id"]:
                other = db.execute(
                    "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, used_by)
                ).fetchone()
                other = json.loads(other[0]) if other else None
                day = shanghai_day(live.get("started_at"))
                if not (
                    other
                    and day is not None
                    and other.get("account_id") == live["account_id"]
                    and shanghai_day(other.get("started_at") or other.get("created_at"))
                    == shanghai_day(live.get("started_at"))
                ):
                    return None
        plan = {k: v for k, v in plan.items() if k != "prelive_context"}
        return project_plan(plan, live.get("profile_snapshot"))


TICK_SECONDS = 0.5  # the runner's longest wait between ticks (as before)


MIN_WAKE_SECONDS = 0.2  # rings closer together than this share one tick (≤ 5 ticks/s)


class Bell:
    """wakes a session's v2 runner when something it reads comes in, instead of at
    its next 0.5 s tick. A comment is not ready at once (the reply lane waits for the viewer
    to finish typing), so a comment rings when its settle time is up — the moment the reply
    lane may take it — instead of on arrival. A reply slot freed by a finished card rings too.
    Wakes are at least MIN_WAKE_SECONDS apart and the tick stays the upper bound, so a missed
    ring only costs what it cost before."""

    def __init__(self, limits):
        self.event = asyncio.Event()
        self.settle = float(limits.get("stream_settle_seconds", 1.0))
        self.timers = []
        self.woke = None  # loop time of the last wake

    def ring(self, kind=None, text=None):
        if kind != "chat":
            self.event.set()
            return
        # A hair after the boundary: the scheduler's age check is "not younger than settle";
        # a 1–2 character line waits for the rest (max(settle, 4 s)).
        short = len(re.sub(r"\W", "", str(text or ""))) <= 2
        delay = (max(self.settle, 4.0) if short else self.settle) + 0.05
        loop = asyncio.get_running_loop()
        now = loop.time()
        self.timers = [t for t in self.timers if not t.cancelled() and t.when() > now]
        if len(self.timers) < 64:  # a flood needs no more timers: the tick is there
            self.timers.append(loop.call_later(delay, self.event.set))

    async def wait(self, timeout=TICK_SECONDS):
        loop = asyncio.get_running_loop()
        if self.woke is not None:
            gap = MIN_WAKE_SECONDS - (loop.time() - self.woke)
            if gap > 0:
                await asyncio.sleep(gap)
                timeout = max(0.0, timeout - gap)
        try:
            await asyncio.wait_for(self.event.wait(), timeout)
        except TimeoutError:
            pass
        self.event.clear()
        self.woke = loop.time()

    def close(self):
        for timer in self.timers:
            timer.cancel()
        self.timers = []


class V2Runner:
    def __init__(self, controller):
        self.controller = controller
        self.live = controller.live
        self.store = controller.store
        self.limits = v2.v2_limits(controller.settings)
        if self.limits.get("reply_mode") == "stream" and not reply_store_ready(self.store):
            # 回复流 needs 线 0's store methods (publish_reply / merge_gift keep reply cards
            # apart from the stage card). Without them a reply would replace the stage card
            # every few seconds: run the single-card pace until they are deployed.
            log.warning("advice_v2_reply_mode=stream needs the reply store; running card mode")
            self.limits["reply_mode"] = "card"
        self.plans = PlanResolver(controller)
        self.client = None

    def flash(self):
        if self.client is None:
            self.client = v2.FlashClient(
                self.live.service.providers.transport, self.controller.settings
            )
        return self.client

    # ---------------------------------------------------------------- context

    def effective_live(self, owner, live):
        snapshot = self.plans.snapshot(owner, live)
        return (
            {**live, "plan_snapshot": snapshot}
            if snapshot is not live.get("plan_snapshot")
            else live
        )

    def constraints(self, live, state=None):
        snapshot = live.get("plan_snapshot") or {}
        session_plan = snapshot.get("session_plan") or {}
        result = v2.plan_constraints(
            session_plan, snapshot, confirmed_entries(live.get("profile_snapshot"))
        )
        if (state or {}).get("sang_confirmed"):
            result = v2.relax_for_singing(result)  # 以现场为准 
        return result

    def room(self, owner, live):
        from .advice import room_facts

        return room_facts(live, self.controller.audience.get(owner, live["id"]))

    def advice_style(self, owner, live):
        """the account's 建议风格 note (empty when unset or unreadable)."""
        from .advice_r5 import STYLE_KIND

        try:
            doc = self.live.service.store.get(owner, STYLE_KIND, live.get("account_id")) or {}
        except Exception:  # noqa: BLE001 - a style note never blocks a card
            return ""
        return str(doc.get("style") or "")

    def layer_of(self, owner, sid):
        from .live_audience import layer

        ledger = self.controller.audience.get(owner, sid)
        viewers = ledger.get("viewers", {})
        real = bool(ledger.get("pay_grade_real"))

        def find(event):
            author = str(event.get("author_id") or "")
            if author in v2.MASKED_AUTHOR_IDS or author not in viewers:
                return "观众"
            return layer(viewers[author], real)

        return find

    def fetch(self, owner, sid, after):
        with self.live.service.store.connection() as db:
            rows = db.execute(
                "SELECT payload FROM live_events WHERE owner=? AND session_id=? AND seq>? "
                "AND (json_extract(payload,'$.kind') IN (" + ",".join("?" for _ in KINDS) + ") "
                "OR (json_extract(payload,'$.kind')='unknown' AND json_extract(payload,'$.method') "
                "IN (" + ",".join("?" for _ in v2.PK_METHODS) + "))) "
                "ORDER BY seq LIMIT 3000",
                (owner, sid, after, *KINDS, *v2.PK_METHODS),
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    # ---------------------------------------------------------------- loop

    async def run(self, owner, sid):
        controller = self.controller
        live = self.live.store.get(owner, sid)
        started = v2.parse_time(live.get("started_at")) if live else None
        state = self.store.get(owner, sid) or {}
        # A resumed runner (pause/resume, reconnect) does not re-answer earlier comments.
        resumed = bool(state.get("advice_history") or state.get("round"))
        scheduler = v2.Scheduler(
            self.limits,
            started or datetime.now(UTC),
            answered_after=datetime.now(UTC) if resumed else None,
        )
        if resumed and state.get("advice_history"):
            scheduler.last_card_at = v2.parse_time(state["advice_history"][-1].get("created_at"))
        # (审阅): the revision first, then the view — an action landing between the two
        # is read again by the next tick instead of being missed.
        op_rev = controller.live.operator.revision(owner, sid)
        try:
            operator_view = controller.live.operator.view(owner, sid)
            scheduler.density = operator_view.get("density")
            scheduler.flavor = live_tone.clean(operator_view.get("flavor"))  # 本场味道
        except Exception:
            scheduler.density = None
            scheduler.flavor = None
        # Start reading a bounded window before the current cursor, not from seq 0.
        events, last_seq = [], max(0, int((live or {}).get("cursor") or 0) - 3000)
        tasks = set()
        failures = 0
        bell = Bell(self.limits)
        bells = getattr(controller, "bells", None)
        if bells is not None:
            bells[(owner, sid)] = bell
        scheduler.bell = bell
        try:
            while True:
                state, live = self.store.get(owner, sid), self.live.store.get(owner, sid)
                if not state or not controller.permitted(owner, sid, state["generation"]):
                    return
                live = self.live.upgrade_pending_profile(owner, sid, live) or live
                try:
                    events, last_seq, op_rev = self.tick(
                        owner, sid, state, live, scheduler, events, last_seq, op_rev, tasks
                    )
                    failures = 0
                except Exception:
                    # One bad tick (a plan document, a store hiccup) never ends the session's
                    # advice; back off and keep going.
                    failures += 1
                    log.exception("advice v2 tick failed (%s in a row)", failures)
                    await asyncio.sleep(min(30, 0.5 * 2**failures))
                    continue
                await bell.wait()
        finally:
            bell.close()
            if bells is not None and bells.get((owner, sid)) is bell:
                bells.pop((owner, sid), None)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if controller.tasks.get((owner, sid)) is asyncio.current_task():
                controller.tasks.pop((owner, sid), None)

    def tick(self, owner, sid, state, live, scheduler, events, last_seq, op_rev, tasks):
        controller = self.controller
        from .advice_money import SESSION_PLATFORM

        room_platform = str(((live or {}).get("room") or {}).get("platform") or "")
        SESSION_PLATFORM.set(room_platform or None)
        fresh = self.fetch(owner, sid, last_seq)
        if fresh:
            last_seq = fresh[-1]["seq"]
            events.extend(fresh)
        current = datetime.now(UTC)
        floor = current - timedelta(seconds=KEEP_SECONDS)
        events = [e for e in events if (v2.parse_time(e.get("received_at")) or current) >= floor]
        scheduler.prune(events)
        revision = controller.live.operator.revision(owner, sid)
        if revision > op_rev:
            self.operator_actions(owner, sid, scheduler, revision - op_rev)
            op_rev = revision
        if state["paused"] or live["status"] != "running":
            return events, last_seq, op_rev
        effective = self.effective_live(owner, live)
        self.refresh_memory(owner, sid, scheduler, events, current)
        # Rounds see one gift once even when the owner-login feed sent it as a light and a
        # full frame (live_gifts.without_light_twins); ``events`` itself keeps every frame.
        view = scheduler.gift_view(events)
        if controller.plan_node_card(owner, sid, state, effective):
            state = self.store.get(owner, sid)
        if scheduler.scene_due(view, current):
            scheduler.mark_scene_call(view, current)
            self.spawn(
                tasks,
                self.scene_round(owner, sid, state, effective, list(view), current, scheduler),
            )
        # with no interaction channel, no 弹幕 is not a cold room.
        scheduler.interactions_missing = interactions_unavailable(live)
        checked = getattr(scheduler, "online_checked_at", None)
        if checked is None or (current - checked).total_seconds() >= ONLINE_CHECK_SECONDS:
            # 0–2 people online switches the stage card to the cold-room playbook
            scheduler.online_checked_at = current
            try:
                scheduler.online = v2.online_of(
                    {"online": controller.audience.online_value(owner, sid, max_age=ONLINE_MAX_AGE)}
                )
            except Exception:  # noqa: BLE001 - no online count: the old rule (nobody typing)
                scheduler.online = None
        # the streamer asked for a rewrite of a reply card (no pacing, no cap:
        # she tapped it; the operator store allows FLAVOR_MAX per card).
        while getattr(scheduler, "flavor_queue", None):
            action = scheduler.flavor_queue.pop(0)
            self.spawn(
                tasks,
                self.flavor_round(owner, sid, state, effective, list(view), action, scheduler),
            )
        # 回复流: reply calls run beside the stage card, so one tick may start a few rounds.
        for _ in range(4):
            trigger = scheduler.card_trigger(view, current, state.get("scene"))
            if not trigger:
                break
            scheduler.mark_card_call(trigger, current)
            self.spawn(
                tasks,
                self.card_round(owner, sid, state, effective, list(view), trigger, scheduler),
            )
        return events, last_seq, op_rev

    def refresh_memory(self, owner, sid, scheduler, events, now):
        """跨场记住大哥: earlier sessions' gifts of the viewers in the window (hashed
        audience memory), refreshed every 30 s for the scheduler and the card writer."""
        last = getattr(scheduler, "memory_at", None)
        if last is not None and (now - last).total_seconds() < 30:
            return
        scheduler.memory_at = now
        try:
            authors = {
                str(e.get("author_id"))
                for e in events
                if e.get("author_id")
                and e.get("kind") in {"chat", "gift", "enter", "fanclub", "social"}
            }
            reader = getattr(self.controller.audience, "gift_memory", None)
            memory = dict(reader(owner, sid, authors) if reader else {})
        except Exception:
            log.exception("audience gift memory read failed; cards go without it")
            memory = {}
        try:
            # the latest 在线贡献前三 lives on the audience ledger (stats events are
            # not fetched for the card writer); it rides along under a reserved key.
            from .advice_money import BOARD_KEY

            board = (self.controller.audience.get(owner, sid) or {}).get("top_viewers")
            if isinstance(board, list) and board:
                memory[BOARD_KEY] = board
        except Exception:
            log.exception("audience board read failed; cards go without it")
        try:
            # 跨场观众记忆: earlier sessions' notes of the viewers in the window.
            from .advice_money import NOTES_KEY

            reader = getattr(self.controller.audience, "viewer_notes", None)
            notes = reader(owner, sid, authors) if reader else {}
            if notes:
                memory[NOTES_KEY] = notes
        except Exception:
            log.exception("viewer notes read failed; cards go without them")
        scheduler.memory = memory

    @staticmethod
    def _recall_view(scheduler, author, profiles, target, events):
        """(notes the card was written with, what this viewer said here lately)."""
        from .advice_money import NOTES_KEY, profile_of

        if profiles is not None:  # the round's own rows: never notes the card did not see
            row = profile_of(profiles, target) if target else None
            notes = (row or {}).get("notes") or []
        else:
            notes_map = (getattr(scheduler, "memory", None) or {}).get(NOTES_KEY)
            notes = (notes_map.get(author) if isinstance(notes_map, dict) else None) or []
        current = " ".join(
            [
                str(e.get("text") or "")
                for e in events or ()
                if e.get("kind") == "chat" and str(e.get("author_id") or "") == author
            ][-20:]
        )
        return notes, current

    def repeat_recall(self, scheduler, card, trigger, profiles, events):
        """A card bringing up the past of a viewer whose notes another lane already used this
        session (both rounds started before the first was published)."""
        try:
            target, author = self._card_author(card, trigger)
            if not author or author not in getattr(scheduler, "notes_recalled", set()):
                return False
            notes, current = self._recall_view(scheduler, author, profiles, target, events)
            return v2.recalls_notes(
                card.get("say"), notes, str((target or {}).get("nickname") or ""), current
            )
        except Exception:
            return False

    @staticmethod
    def _card_author(card, trigger):
        event_id = ((card or {}).get("target") or {}).get("event_id")
        target = next(
            (e for e in trigger.get("events") or [] if event_id and e.get("id") == event_id),
            None,
        )
        author = str((target or {}).get("author_id") or "")
        return target, ("" if author in v2.MASKED_AUTHOR_IDS else author)

    def mark_recalled(
        self, owner, sid, scheduler, author, say, profiles=None, target=None, events=()
    ):
        """同一观众本场只提一次: a published card that brought up this viewer's
        earlier-session notes (v2.recalls_notes on the notes the card was written with) →
        recorded on the session ledger (refresh_memory leaves them out from then on), dropped
        from the scheduler's copy at once, and remembered on the scheduler so a round already
        in flight on the other lane does not bring them up again."""
        try:
            from .advice_money import NOTES_KEY

            notes, current = self._recall_view(scheduler, author, profiles, target, events)
            nickname = str((target or {}).get("nickname") or "")
            if not v2.recalls_notes(say, notes, nickname, current):
                return False
            notes_map = (getattr(scheduler, "memory", None) or {}).get(NOTES_KEY)
            if isinstance(notes_map, dict):
                notes_map.pop(author, None)
            try:
                scheduler.notes_recalled = getattr(scheduler, "notes_recalled", set()) | {author}
            except Exception:
                pass
            marker = getattr(self.controller.audience, "recalled", None)
            if marker:
                marker(owner, sid, author)
            return True
        except Exception:
            log.exception("viewer notes recall mark failed")
            return False

    @staticmethod
    def spawn(tasks, coroutine):
        task = asyncio.create_task(coroutine)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    def operator_actions(self, owner, sid, scheduler, count):
        """Streamer buttons: 优先回应 answers that comment now; 不合适 replaces the card."""
        view = self.live.operator.view(owner, sid)
        for action in view["actions"][-count:]:
            if action.get("kind") == "priority" and action.get("event_seq"):
                with self.live.service.store.connection() as db:
                    row = db.execute(
                        "SELECT payload FROM live_events WHERE owner=? AND session_id=? AND seq=?",
                        (owner, sid, int(action["event_seq"])),
                    ).fetchone()
                if row:
                    scheduler.force(
                        {
                            "type": "弹幕",
                            "events": [json.loads(row[0])],
                            "note": "主播手动标记了这条，要优先接住它。",
                        }
                    )
            elif action.get("kind") == "flavor" and action.get("advice_id"):
                # 「更撩／更逗」 runs in tick (it needs the event window).
                queue = getattr(scheduler, "flavor_queue", None)
                if queue is None:
                    queue = scheduler.flavor_queue = []
                queue.append(dict(action))
            elif action.get("kind") == "density" and action.get("density") in v2.DENSITY:
                scheduler.density = action["density"]  # 多/标准/少 for this session
            elif action.get("kind") == "feedback" and action.get("value") == "unsuitable":
                scheduler.force(
                    {
                        "type": "冷场",
                        "events": [],
                        "note": "主播觉得上一条建议不合适，换个角度重新给一句贴合此刻的话。",
                    }
                )
        self.phase = view.get("phase")
        # 本场味道: the server's own derivation (last 「更撩／更逗」 or 「改回默认」, else the
        # flavor carried in), so no tap is missed however many actions came in at once.
        scheduler.flavor = live_tone.clean(view.get("flavor"))

    async def scene_round(self, owner, sid, state, live, events, current, scheduler):
        try:
            constraints = self.constraints(live, self.store.get(owner, sid) or state)
            material, ids, _finals = v2.scene_material(
                events=events,
                now=current,
                previous_scene=state.get("scene"),
                persona_brief=persona_brief(live.get("profile_snapshot")),
                constraints=constraints,
                plan_brief=plan_brief(self.controller.plan_view(live)),
                room=self.room(owner, live),
                limits=self.limits,
                labeled=((state.get("scene") or {}).get("speech_labels") or {}).keys(),
                hall=v2.is_hall(live),
                r5=r5_material(live.get("profile_snapshot"), live),
            )
            if not material["lines"]:
                return
            scene, usage, seconds = await v2.understand(self.flash(), material, ids, self.limits)
            scene = v2.settle_scene(
                scene,
                events,
                current,
                hall=v2.is_hall(live),
                previous=state.get("scene"),
            )
            scene = v2.fix_opponent_names(scene, events, current)
            scene["sang_evidence"] = v2.sang_evidence(scene, scene["speech_labels"])
            previous = (state.get("scene") or {}).get("speech_labels") or {}
            scene["speech_labels"] = {**previous, **scene["speech_labels"]}
            scene["host_style"] = v2.carry_host_style(
                (state.get("scene") or {}).get("host_style"),
                scene.get("host_style"),
                v2.host_style_text(events, scene["speech_labels"]),
                self.controller.banned_entries(owner, sid),
            )
            if len(scene["speech_labels"]) > 400:
                scene["speech_labels"] = dict(list(scene["speech_labels"].items())[-400:])
            scene.update(
                updated_at=now_iso(),
                seconds=round(seconds, 2),
                input_chars=len(json.dumps(material, ensure_ascii=False)),
            )
            self.store.save_scene(owner, sid, state["generation"], scene, usage)
        except asyncio.CancelledError:
            raise
        except v2.V2Error as exc:
            log.warning("live scene understanding failed: %s", exc.code)
            if exc.usage:
                self.store.save_scene(
                    owner, sid, state["generation"], state.get("scene"), exc.usage
                )
        except Exception:
            log.exception("live scene understanding crashed")
        finally:
            scheduler.scene_done()

    async def card_round(self, owner, sid, state, live, events, trigger, scheduler):
        lane = trigger.get("lane") or "card"
        if lane == "reply" and trigger.get("merge_into") and not trigger.get("rewrite"):
            # ⑫ the same viewer's same gift again within the merge window, same tier: update
            # the card that thanked it (count / total) — no model call.
            try:
                merged = self.store.merge_gift(
                    owner,
                    sid,
                    state["generation"],
                    trigger["merge_into"],
                    {"gift_merge": dict(trigger.get("gift_merge") or {})},
                )
            except Exception:
                log.exception("reply gift merge failed; writing a new card")
                merged = False
            if merged:
                scheduler.note_reply(trigger, trigger["merge_into"], datetime.now(UTC), merged=True)
                scheduler.card_done(datetime.now(UTC), True, lane="reply", merged=True)
                return
            # The card is locked (read already, or older than the lock): a new card for this
            # gift alone — if the reply cap still has room.
            trigger = locked_merge(trigger)
            if scheduler.capped(datetime.now(UTC), lane="reply", smooth=False):
                scheduler.note_reply(trigger, None, datetime.now(UTC))
                scheduler.card_done(datetime.now(UTC), False, lane="reply")
                return
        controller = self.controller
        rid = uuid4().hex
        started = datetime.now(UTC)
        item = dict(
            id=rid,
            engine="v2",
            status="running",
            started_at=started.isoformat(),
            trigger=trigger["type"],
            trigger_ids=[e.get("id") for e in trigger.get("events") or []],
            from_seq=min((e["seq"] for e in events), default=0),
            to_seq=max((e["seq"] for e in events), default=0),
            epoch=live.get("epoch"),
            attempts=[],
        )
        card, skip, published = None, None, False
        profiles = None  # the round's viewer rows (往场记得 as the card saw them)
        pending = None  # the rest of a reply read after its card went out
        deadline = None
        try:
            current = self.store.get(owner, sid) or state
            scene = current.get("scene")
            constraints = self.constraints(live, self.store.get(owner, sid) or state)
            profile = live.get("profile_snapshot")
            entries = confirmed_entries(profile)
            room = self.room(owner, live)
            history = current.get("advice_history", [])
            if lane == "reply":
                # repeats are judged against the reply list too (套话 across the stream)
                history = sorted(
                    [*history, *(current.get("reply_cards") or [])],
                    key=lambda c: str(c.get("created_at") or ""),
                )[-12:]
            # 「更撩／更逗」: the card being rewritten is not a repeat of itself (its own
            # versions are judged by `versions` below, its own question may stay).
            versions = list(trigger.get("flavor_versions") or ())
            if trigger.get("flavor"):
                history = [c for c in history if c.get("id") != trigger.get("flavor_card")]
            reader = controller.knowledge(owner, sid)  # this session's pinned manifest
            if reader:
                from .knowledge_pin import manifest_digest

                # Which manifest this round read (rolling releases keep it per session).
                item["knowledge_manifest"] = (manifest_digest(reader) or "")[:12]
            lean_mode = self.limits.get("knowledge_mode", "lean") == "lean"
            hints = []
            lean = None
            overrides = fact_overrides(controller.settings)
            if reader and lean_mode:
                stats = None
                if self.limits.get("technique_stats"):
                    stats = await streamer_stats(
                        controller, owner, live.get("account_id"), sid, reader
                    )
                try:
                    lean = lean_knowledge(
                        reader,
                        events,
                        scene,
                        trigger,
                        live,
                        datetime.now(UTC),
                        started_at=v2.parse_time(live.get("started_at")),
                        ledger=controller.audience.get(owner, sid),
                        stats=stats,
                        fact_overrides=overrides,
                    )
                except Exception:
                    log.exception("lean knowledge failed; card goes without technique cards")
                    lean = dict(
                        block=playbook.lean_block(playbook.card_facts(reader, overrides=overrides)),
                        techniques=[],
                        tags=[],
                        ids=[],
                        lines=[],
                    )
                if stats and stats.get("keys") and lean["ids"]:
                    item["technique_stats"] = True  # this round's cards were reranked
                item["technique_ids"] = lean["ids"]
                item["technique_tags"] = lean["tags"]
            elif reader:
                try:
                    hints = knowledge_excerpts(
                        reader,
                        controller.knowledge_hints(
                            [e for e in events if e.get("kind") not in {"asr_final", "enter"}][-40:]
                            + (
                                [{"kind": "cold_room"}]
                                if trigger["type"] in {"冷场", "陪伴带播"}
                                else []
                            ),
                            self.live.store.transcripts(owner, sid, limit=6),
                            live,
                            controller.audience.get(owner, sid),
                            owner=owner,
                        ),
                    )
                except Exception:
                    hints = []
            if reader is None:
                # Without the banned-word list no card may be shown (same as engine v1).
                raise v2.V2Error("knowledge_unavailable")
            brief = plan_brief(controller.plan_view(live)) or {}
            if getattr(self, "phase", None):
                brief["streamer_marked_phase"] = self.phase
            memory = dict(getattr(scheduler, "memory", None) or {})
            layer_of = self.layer_of(owner, sid)
            # per-session facts + 小心心 / 灯牌 limits across both card lanes
            r5_session = r5_material(
                profile, live, self.advice_style(owner, live), library=style_library(reader)
            )
            r5_ctx = r5_card_context(
                events,
                trigger,
                datetime.now(UTC),
                sorted(
                    [
                        *(current.get("advice_history") or []),
                        *(current.get("reply_cards") or []),
                    ],
                    key=lambda c: str(c.get("created_at") or ""),
                ),
                scene,
            )
            material, ids = v2.card_material(
                events=events,
                now=datetime.now(UTC),
                scene=scene,
                labels=(scene or {}).get("speech_labels"),
                trigger=trigger,
                persona_card=for_live(profile),
                constraints=constraints,
                plan_brief=brief or None,
                room=room,
                recent_cards=history,
                guidance_due=controller.guidance_due(live, current),
                knowledge=hints,
                limits=self.limits,
                host_style=(scene or {}).get("host_style"),
                playbook=None if lean else playbook.playbook_block(),
                focus=() if lean else playbook_focus(trigger, events, scene, history),
                lean=lean["block"] if lean else None,
                facts_now=(lean or {}).get("facts_now"),
                techniques=lean["techniques"] if lean else None,
                hall=v2.is_hall(live),
                memory=memory,
                layer_of=layer_of,
                r5={**r5_session, "support_rules": r5_ctx["rules"]},
            )
            if audio_interrupted(live):
                material["audio_status"] = AUDIO_INTERRUPTED_MATERIAL
            if interactions_missing(live):
                material["interaction_status"] = INTERACTIONS_MISSING_MATERIAL
            elif interactions_down(live):
                material["interaction_status"] = INTERACTIONS_DOWN_MATERIAL
            # 本场味道: the streamer's 「更撩／更逗」 is the tone of every later card (a
            # rewrite carries its own, stronger direction instead).
            tone = live_tone.clean(getattr(scheduler, "flavor", None))
            if tone and not trigger.get("flavor"):
                material["session_tone"] = live_tone.tone_note(tone)
                if self.limits.get("cache_order"):
                    material = v2.cache_ordered(material)  # stable for the session: in the head
                item["tone"] = tone
            banned = controller.banned_entries(owner, sid)
            templates = (
                persona_templates(profile)
                + (lean["lines"] if lean else playbook.example_lines())
                + style_copy_lines(r5_session.get("style_library"))
            )
            facts = fact_checker(
                events,
                trigger,
                datetime.now(UTC),
                live,
                lean["techniques"] if lean else (),
                reader=reader,
                fact_overrides=overrides,
            )
            recent_says = [c.get("say", "") for c in history[-10:]]
            # the 关注 / 灯牌 / 粉丝团 cap counts the cards of both lanes (each
            # list is capped in the store, so a very fast stretch may see under 10 minutes; the
            # replay keeps the full history)
            ask_cards = [
                *(current.get("advice_history") or []),
                *(current.get("reply_cards") or []),
            ]

            scripts = persona_script_lines(profile)
            used_questions = list(current.get("used_questions") or [])
            used_phrases = list(current.get("used_phrases") or [])
            if versions:
                own_q, own_p = [], []
                for line in versions:
                    v2.remember_card(line, own_q, own_p, scripts)
                used_questions = [q for q in used_questions if q not in own_q]
                used_phrases = [x for x in used_phrases if x not in own_p]
            support = v2.self_support_text(persona_brief(profile, 6000), events, scene)
            now_card = datetime.now(UTC)
            profiles, spoken, prepare, r3 = r3_context(
                events,
                trigger,
                now_card,
                memory,
                r5={"ctx": r5_ctx, "gender": r5_session["gender"]},
            )
            support = v2.with_spoken(support, spoken)

            support_for = notes_support(support, profiles, candidate_target(events, trigger))

            def check(candidate):
                return (
                    v2.hard_check(
                        candidate["say"],
                        banned=banned,
                        entries=entries,
                        constraints=constraints,
                        room=room,
                        recent_says=recent_says,
                        templates=templates,
                        live=live,
                    )
                    or facts(candidate["say"], candidate.get("target_event_id"))
                    or v2.session_check(
                        candidate,
                        self_support=support_for(candidate),
                        used_questions=used_questions,
                        used_phrases=used_phrases,
                        templates=scripts,
                        recent_says=recent_says,
                        scene=scene,
                        recent_cards=ask_cards,
                        now=now_card,
                        trigger_type=trigger.get("type"),
                    )
                    or r3(candidate)
                    or (
                        "duplicate"  # a rewrite must really differ from every earlier version
                        if any(v2.overlap(candidate["say"], line) >= 0.85 for line in versions)
                        else None
                    )
                )

            early = None
            if lane == "reply" and self.limits.get("reply_early"):
                early = lambda c: True  # noqa: E731 - write_cards decides; no extra condition
            deadline = time.monotonic() + self.limits["card_timeout_seconds"] * v2.ROUND_BOUND
            try:
                result = await asyncio.wait_for(
                    v2.write_cards(
                        self.flash(),
                        material,
                        ids,
                        self.limits,
                        check=check,
                        prepare=prepare,
                        # 「更撩／更逗」: one call (no rewrite round), plus the direction.
                        rewrite=not trigger.get("flavor"),
                        note=trigger.get("flavor_note"),
                        early=early,
                    ),
                    timeout=self.limits["card_timeout_seconds"] * v2.ROUND_BOUND,
                )
            except TimeoutError:
                raise v2.V2Error("card_round_timeout") from None
            pending = result.get("pending")
            if pending is not None:
                item["early_seconds"] = round(result["seconds"], 2)
            item.update(
                candidates=result["candidates"],
                usage=result["usage"],
                seconds=round(result["seconds"], 2),
                rewrites=result["rewrites"],
                input_chars=len(json.dumps(material, ensure_ascii=False)),
            )
            if result["chosen"]:
                item["aimed"] = result["chosen"].get("target_event_id")  # flavor check
                card = v2.build_card(
                    v2.borrow_bridge(result["chosen"], result["candidates"], trigger),
                    session=live,
                    trigger_events=trigger.get("events") or [],
                    now=datetime.now(UTC),
                    limits=self.limits,
                    plan_source=controller.plan_source(live),
                    layer_of=layer_of,
                    pace=trigger.get("pace"),
                    angle=trigger.get("angle"),
                    events=events,
                    profiles=profiles,
                    lane=trigger.get("lane"),
                    spoken=trigger.get("spoken"),
                )
                clean_companion(card, banned, facts, support_for(result["chosen"]), room)
                clean_bridge(card, check)
                card["round_id"] = rid
                if item.get("tone"):
                    card["tone"] = item["tone"]  # written under this session flavor
                if lean and lean["ids"]:
                    # Only when the round offered cards: an empty list then means "followed
                    # none of them" and the card still counts in the stats.
                    card["techniques"] = v2.used_techniques(result["chosen"], lean["ids"])
                v2.remember_card(card["say"], used_questions, used_phrases, scripts)
                item["used_questions"], item["used_phrases"] = used_questions, used_phrases
                from .live_knowledge import banned_decision

                if banned_decision(card["why"], banned)[0] == "drop":
                    card["why"] = ""  # the explanation is model text too
            else:
                skip = result["skip"]
        except asyncio.CancelledError:
            if pending is not None:
                pending.cancel()
            raise
        except v2.V2Error as exc:
            skip = exc.code
            item["usage"] = exc.usage
        except Exception:
            log.exception("live card round crashed")
            skip = "card_round_failed"
        if trigger.get("flavor"):
            return dict(
                card=card, skip=skip, usage=item.get("usage") or {}, aimed=item.get("aimed")
            )
        if card is not None and self.repeat_recall(scheduler, card, trigger, profiles, events):
            card, skip = None, "notes_repeat"  # the other lane already brought this past up
        if (
            card is not None
            and lane == "reply"
            and self.became_chant(owner, sid, events, trigger, card)
        ):
            card, skip = None, "chant_line"  # copies came in while it was written
        if (
            card is None
            and skip
            and skip not in {"knowledge_unavailable", "chant_line"}
            and trigger["type"] == "弹幕"
        ):
            card = self.smooth_fallback(live, trigger, rid, owner=owner, sid=sid)
        mark_basis(card, live)
        item.update(
            status="completed" if card else "failed",
            finished_at=now_iso(),
            reason=None if card else skip,
            decision="suggest" if card else "none",
            completed=bool(card),
        )
        skip_value = (
            {"code": skip, "message": v2.skip_message(skip), "at": now_iso()}
            if skip and not card
            else None
        )
        if card and lane == "reply":
            reply_fields(card, trigger)
        merged = False
        published = False
        try:
            if lane == "reply":
                published, merged = self.publish_reply(owner, sid, state, item, card, trigger)
                scheduler.note_reply(
                    trigger,
                    (trigger.get("merge_into") if merged else (card or {}).get("id"))
                    if published
                    else None,
                    datetime.now(UTC),
                    merged=merged,
                )
            else:
                published = self.store.publish_v2(
                    owner,
                    sid,
                    state["generation"],
                    item,
                    card,
                    dwell_seconds=self.limits["dwell_seconds"],
                    skip=skip_value,
                )
            if published and card and card.get("target"):
                author = next(
                    (
                        e.get("author_id")
                        for e in trigger.get("events") or []
                        if e.get("id") == card["target"]["event_id"]
                    ),
                    None,
                )
                if author and str(author) not in v2.MASKED_AUTHOR_IDS:
                    controller.audience.suggested(owner, sid, [author])
                    target = next(
                        (
                            e
                            for e in trigger.get("events") or []
                            if e.get("id") == card["target"]["event_id"]
                        ),
                        None,
                    )
                    self.mark_recalled(
                        owner,
                        sid,
                        scheduler,
                        str(author),
                        card.get("say"),
                        profiles,
                        target,
                        events,
                    )
        except Exception:
            log.exception("advice v2 card publish failed")
            published = False
        finally:
            try:
                if pending is not None:
                    # The reply slot stays taken until the model is done, as before: the card
                    # only went out sooner.
                    await self.settle_reply_tail(owner, sid, state, item, pending, deadline)
            finally:
                if lane == "reply" and trigger.get("merge_key"):
                    scheduler.reply_gifts_inflight.pop(trigger["merge_key"], None)
                scheduler.card_done(
                    datetime.now(UTC),
                    bool(card and published),
                    failed=not card,
                    lane=lane,
                    merged=merged,
                    say=(card or {}).get("say"),
                )
                bell = getattr(scheduler, "bell", None)
                if bell is not None:
                    bell.ring()  # a slot is free: a waiting reply may start now

    async def settle_reply_tail(self, owner, sid, state, item, pending, deadline):
        """read the rest of a reply whose card went out early (bounded by the
        round's own deadline), then record the round's real usage and time."""
        try:
            left = max(0.0, (deadline or time.monotonic()) - time.monotonic())
            tail = await asyncio.wait_for(pending, timeout=left)
        except TimeoutError:
            tail = {"error": "tail_timeout"}
        except asyncio.CancelledError:
            pending.cancel()
            raise
        except Exception:
            log.exception("reply tail failed")
            tail = {"error": "tail_failed"}
        # a call that was made is counted even when its usage never arrived
        usage = dict(tail.get("usage") or {"requests": 1})
        # 第二版: the round record keeps the early review's usage too; the store still
        # gets only the tail's delta (the review was counted when the card went out)
        item["usage"] = v2.add_usage(dict(item.get("usage") or {}), usage)
        if tail.get("seconds") is not None:
            item["seconds"] = round(tail["seconds"], 2)
        if tail.get("error"):
            item["tail_error"] = tail["error"]
        try:
            self.store.finish_reply_round(owner, sid, state["generation"], item, usage)
        except Exception:
            log.exception("reply tail record failed")

    async def flavor_round(self, owner, sid, state, live, events, action, scheduler):
        """rewrite reply card ``action.advice_id`` 「更撩」 or 「更逗」 with the card
        prompt (one model call; the same material and checks as the card's own round, the
        direction as an extra note) and write it into the same card (revision + 1). A gift merge
        goes first: the card changed meanwhile → written once more on the new version, time
        allowing. Everything ends within FLAVOR_DEADLINE_SECONDS of the tap (the page waits a
        little longer, so it never shows 「没改成」 and then the line changes). Read meanwhile,
        no line passed, aimed at someone else, or too late: the card keeps its line
        (flavor_state failed)."""
        card_id, flavor = action.get("advice_id"), action.get("flavor")
        tapped = v2.parse_time(action.get("created_at")) or datetime.now(UTC)
        deadline = tapped + timedelta(seconds=FLAVOR_DEADLINE_SECONDS)
        generation = (self.store.get(owner, sid) or state).get("generation")
        usage = {}
        reason = "late"
        try:
            for attempt in (1, 2):
                left = (deadline - datetime.now(UTC)).total_seconds()
                if left <= (0 if attempt == 1 else FLAVOR_RETRY_MIN_SECONDS):
                    break
                current = self.store.get(owner, sid) or state
                card = next(
                    (c for c in current.get("reply_cards") or [] if c.get("id") == card_id), None
                )
                if not card or flavor not in v2.FLAVOR_NOTES:
                    return
                if int(card.get("flavor_count") or 0) >= FLAVOR_MAX:
                    reason = "limit"  # no model call for a card that is done
                    break
                base = (
                    int(action.get("base_revision") or 0)
                    if attempt == 1
                    else int(card.get("revision") or 0)
                )
                target = (card.get("target") or {}).get("event_id")
                wanted = {
                    str(x)
                    for x in [target, *((card.get("source") or {}).get("event_ids") or [])]
                    if x
                }
                picked = [e for e in events if str(e.get("id")) in wanted]
                gift = (
                    bool(card.get("gift_merge")) or (card.get("source") or {}).get("kind") == "gift"
                )
                versions = [card.get("say"), *(card.get("flavor_history") or [])]
                trigger = {
                    "type": card.get("trigger_type")
                    or ("礼物" if gift else "弹幕" if picked else "冷场"),
                    "lane": "reply",
                    "events": picked,
                    "source": card.get("source"),
                    "gift_merge": card.get("gift_merge"),
                    "flavor": flavor,
                    "flavor_card": card_id,
                    "flavor_versions": [v for v in versions if v],
                    "flavor_note": v2.flavor_note(flavor, versions),
                    "note": "主播要把屏幕上这一句换个味道重写，接的人和事不变。",
                }
                try:
                    result = await asyncio.wait_for(
                        self.card_round(owner, sid, current, live, events, trigger, scheduler),
                        timeout=left,
                    )
                except TimeoutError:
                    reason = "late"
                    break
                v2.add_usage(usage, (result or {}).get("usage") or {})
                written = (result or {}).get("card")
                if not written:
                    reason = (result or {}).get("skip") or "no_line"
                    break
                aimed = (result or {}).get("aimed") or (written.get("target") or {}).get("event_id")
                if target and aimed and str(aimed) not in wanted:
                    reason = "other_viewer"  # the rewrite answered someone else
                    break
                patch = {"say": written["say"], "why": written.get("why", "")}
                if written.get("bridge"):
                    patch["bridge"] = written["bridge"]
                # the knowledge cards this version used (none → none), never the old line's.
                patch["techniques"] = list(written.get("techniques") or [])
                outcome = self.store.rewrite_flavor(
                    owner,
                    sid,
                    current["generation"],
                    card_id,
                    patch,
                    flavor=flavor,
                    base_revision=base,
                    usage=usage,
                )
                usage = {}  # counted by rewrite_flavor
                if outcome == "ok":
                    return
                reason = outcome
                if outcome != "stale":
                    break
            self.store.flavor_failed(
                owner, sid, generation, card_id, flavor=flavor, reason=reason, usage=usage
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("flavor rewrite failed")
            try:
                self.store.flavor_failed(
                    owner, sid, generation, card_id, flavor=flavor, reason="crashed", usage=usage
                )
            except Exception:
                log.exception("flavor failure could not be recorded")

    def became_chant(self, owner, sid, events, trigger, card):
        """a reply card answers one comment; when the same line came in
        from more people while the card was being written (福袋口令 floods arrive within
        seconds), the card is dropped instead of answering a 口令. Judged on the comment the
        card answers (else on every comment of the trigger); reads only the comments that
        arrived after the round's snapshot; any read error keeps the card."""
        if trigger.get("type") != "弹幕":
            return False
        chats = [e for e in trigger.get("events") or [] if e.get("kind") == "chat"]
        target = (card.get("target") or {}).get("event_id")
        lines = [e for e in chats if e.get("id") == target] or chats
        if not lines:
            return False
        try:
            after = max((int(e.get("seq") or 0) for e in events), default=0)
            fresh = [e for e in self.fetch(owner, sid, after) if e.get("kind") == "chat"]
            pool, now = [*events, *fresh], datetime.now(UTC)
            return all(v2.chant_hit(e.get("text"), pool, now) for e in lines)
        except Exception:
            log.exception("chant re-check failed; keeping the card")
            return False

    def publish_reply(self, owner, sid, state, item, card, trigger):
        """(published, merged). A merge trigger updates the card it names (线 0's
        merge_gift): with the rewritten line when the model wrote one, else the counts only
        (a failed rewrite keeps the gift counted). The round itself is always recorded
        (publish_reply with card=None when the card went into an existing one). A locked
        card — or a store error on the merge — gets the new line as a card of its own."""
        generation = state["generation"]
        if trigger.get("merge_into"):
            patch = {"gift_merge": dict(trigger.get("gift_merge") or {})}
            if card:
                patch.update(say=card["say"], why=card.get("why", ""))
                if "techniques" in card:  # the rewritten line's own card
                    patch["techniques"] = card["techniques"]
                if card.get("bridge"):
                    patch["bridge"] = card["bridge"]
            try:
                merged = self.store.merge_gift(owner, sid, generation, trigger["merge_into"], patch)
            except Exception:
                log.exception("reply gift merge failed; writing a new card")
                merged = False
            if merged:
                # the round's card went into an existing one: not a 「没出卡」 round in review
                item["publication_status"] = "merged"
                self.store.publish_reply(owner, sid, generation, item, None)
                return True, True
            if card:
                fresh = locked_merge(trigger)
                card["gift_merge"] = dict(fresh.get("gift_merge") or {})
                trigger.update(
                    gift_merge=fresh.get("gift_merge"), merge_groups=fresh.get("merge_groups")
                )
                trigger.pop("merge_into", None)
        return bool(self.store.publish_reply(owner, sid, generation, item, card)), False

    def smooth_fallback(self, live, trigger, rid, *, owner=None, sid=None):
        """Program card when the model failed on a privacy question: never leave it hanging."""
        event = next(
            (e for e in trigger.get("events") or [] if "问到私人信息" in v2.chat_flags(e)), None
        )
        if not event:
            return None
        from .advice import FALLBACK_LINE
        from .live_knowledge import banned_decision

        banned = self.controller.banned_entries(owner, sid)
        lines = [
            str(e.get("value"))
            for e in confirmed_entries(live.get("profile_snapshot"))
            if e["slot"] == "taboo_fallback"
            and banned_decision(str(e.get("value", "")), banned)[0] == "keep"
        ]
        say = lines[0] if lines else FALLBACK_LINE
        card = v2.build_card(
            {
                "kind": "smooth",
                "target_event_id": event["id"],
                "say": say,
                "why": "观众问到私人信息，用你自己的兜底话轻松岔开，不透露也不冷场。",
                "hook": "none",
                "meme": "none",
            },
            session=live,
            trigger_events=[event],
            now=datetime.now(UTC),
            limits=self.limits,
            pace=trigger.get("pace"),
        )
        card["round_id"] = rid
        card["program"] = "smooth_fallback"
        return card


def public_scene(scene):
    if not scene:
        return None
    return {
        "summary": list(scene.get("summary") or [])[:5],
        "topic": scene.get("topic") or "",
        "mood": scene.get("mood") or "平",
        "streamer_intent": scene.get("streamer_intent") or "",
        "activity": scene.get("activity") or "",
        "threads": [
            {k: t.get(k) for k in ("viewer", "story", "waiting_reply")}
            for t in (scene.get("threads") or [])[:8]
        ],
        "open_questions": [
            {k: q.get(k) for k in ("viewer", "question")}
            for q in (scene.get("open_questions") or [])[:6]
        ],
        "speech_labels": dict(scene.get("speech_labels") or {}),
        # F10: 多人厅 — the page says 「厅里有人说」 instead of 「我们主播」.
        "hall": bool(scene.get("hall")),
        "updated_at": scene.get("updated_at"),
    }

"""The only consumer entrance: a sectioned Chinese persona card per use, safety kept whole."""

from .schema import BOUNDARY_SLOTS, callable_entry

MAX_BOUNDARY_CHARS = 2400
MAX_ENTRIES = 200

# (heading, slots, max lines) in reading order. Statistics never enter on-air cards.
LIVE_SECTIONS = (
    ("人设", ("tone", "real_identity", "dialect_region"), 4),
    ("说话方式", ("speech_do", "speech_dont", "particles", "emoji"), 10),
    ("本人原话", ("catchphrase", "sentence_pattern", "memes", "dialect_words"), 8),
    ("能聊的话题与玩法", ("topic", "interaction_game", "talent"), 10),
    (
        "按粉丝分层说",
        (
            "stranger_strategy",
            "follower_strategy",
            "fanclub_strategy",
            "gift_small",
            "gift_medium",
            "gift_large",
        ),
        8,
    ),
    (
        "场景话术",
        ("praise_template", "question_template", "song_template", "negative_template"),
        8,
    ),
    (
        "直播间话术",
        (
            "rescue",
            "retention",
            "follow_guide",
            "fanclub_guide",
            "gift_thanks",
            "follow_thanks",
            "welcome",
            "live_opening",
            "live_closing",
        ),
        12,
    ),
    ("粉丝常问", ("questions", "reply_preference"), 4),
    ("碰到禁区时的兜底话术", ("taboo_fallback",), 3),
)
PREP_EXTRA = (
    "粉丝数据",
    (
        "demographics",
        "gift_capacity",
        "fanclub_share",
        "active_time",
        "comment_keywords",
        "growth_stage",
        "growth_trend",
        "interaction_baseline",
    ),
    10,
)
SLOT_LABEL = {
    "stranger_strategy": "路人观众",
    "follower_strategy": "普通粉丝",
    "fanclub_strategy": "核心铁粉",
    "gift_small": "小礼物",
    "gift_medium": "中档礼物",
    "gift_large": "大礼物",
    "praise_template": "被夸时",
    "question_template": "被提问时",
    "song_template": "点歌/玩法",
    "negative_template": "被抬杠时",
    "live_opening": "开场",
    "live_closing": "下播",
    "gift_thanks": "谢礼物",
    "follow_thanks": "谢关注",
    "welcome": "欢迎进场",
    "retention": "留人",
    "follow_guide": "引导关注",
    "fanclub_guide": "引导加粉丝团",
    "rescue": "冷场救场",
    "speech_do": "要",
    "speech_dont": "不要",
    "taboo_fallback": "兜底",
}
PER_SLOT = 2


def confirmed_entries(persona, account=None):
    """``account`` (when the caller has it): its current follower count decides the fan sample
    (D9), as on the page; without it the portrait's own record does."""
    # A draft snapshot (live started before confirmation, behind live_draft_profile_enabled)
    # already carries only the promoted draft entries; see draft_snapshot().
    if (
        not persona
        or persona.get("schema_version") != 3
        or not (
            persona.get("persona_revision")
            or persona.get("draft_snapshot") is True
            or persona.get("profile_pending") is True
        )
    ):
        return []
    from .audience_gate import drop_audience_entries, small_sample
    from .store import migrate_entries  # v3.1 slots map onto v4 ones (deferred: store imports us)

    entries = [
        e
        for e in migrate_entries(persona.get("entries", []))
        if e.get("status") == "confirmed" and callable_entry(e)
    ]
    # D9: with too few fans the audience conclusions never reach a prompt.
    return drop_audience_entries(entries) if small_sample(persona, account) else entries


def draft_snapshot(persona):
    """Freeze an unconfirmed AI draft persona for one live session.

    Only used when the streamer starts live before confirming and the
    live_draft_profile_enabled switch is on. Rejected entries and weak hints stay out;
    the remaining drafts are treated as confirmed inside this snapshot only. The stored
    persona document is not touched, and the session is marked so the page can say so.
    """
    if not persona or persona.get("schema_version") != 3:
        return None
    entries = [
        {**e, "status": "confirmed"}
        for e in persona.get("entries", [])
        if e.get("status") == "confirmed"
        or (e.get("status") == "draft" and e.get("strength") != "hint")
    ]
    # A homepage without works has only program facts until its first live: that base portrait
    # is still enough to start, so the first session can produce the live portrait (E2).
    if not any(e.get("origin") != "data" for e in entries) and not (
        persona.get("material_basis") == "no_works"
        and any(e.get("slot") == "basic_info" for e in entries)
    ):
        return None
    return {**persona, "entries": entries, "persona_revision": None, "draft_snapshot": True}


def pending_snapshot(persona, account_id):
    """Start live before the first portrait is ready.

    A streamer who just connected and is already on air should not miss the opening while the
    first portrait (about 1–2 minutes) is written. The session starts from the system
    boundaries plus program facts already read from the homepage; the live scene carries the
    rest. Once the portrait takes effect the session switches to it (LiveController
    .upgrade_pending_profile). The stored persona document is not touched.
    """
    from .store import empty

    base = persona if persona and persona.get("schema_version") == 3 else empty(account_id)
    if not any(str(e.get("id", "")).startswith("system-") for e in base.get("entries", [])):
        base = {**base, "entries": [*empty(account_id)["entries"], *base.get("entries", [])]}
    entries = [
        {**e, "status": "confirmed"}
        for e in base.get("entries", [])
        if e.get("origin") == "data"
        and e.get("status") in {"confirmed", "draft"}
        and e.get("strength") != "hint"
    ]
    # Whitelist: a portrait not yet in effect may carry AI tags, stage and
    # audience guesses nobody accepted; only the streamer's own tag choices come along.
    return {
        "schema_version": 3,
        "slot_titles": base.get("slot_titles") or empty(account_id)["slot_titles"],
        "module_titles": base.get("module_titles") or empty(account_id)["module_titles"],
        "account_id": account_id,
        "entries": entries,
        "tag_overrides": base.get("tag_overrides") or {},
        "persona_revision": None,
        "profile_pending": True,
    }


def with_live_drafts(snapshot, persona):
    """A confirmed persona plus the live portrait drafts not yet confirmed.

    The live portrait is written from the streamer's own live speech after a companion session
    and is used at the next start before the streamer reviews it; it stays labelled AI 草稿 on
    the page and in the session. Rejected entries and weak hints stay out.
    """
    if not snapshot or not persona:
        return snapshot
    confirmed_slots = {
        (e["module"], e["slot"])
        for e in snapshot.get("entries", [])
        if e.get("origin") == "streamer"
    }
    drafts = [
        {**e, "status": "confirmed", "live_draft": True}
        for e in persona.get("entries", [])
        if e.get("origin") == "live_session"
        and e.get("status") == "draft"
        and e.get("strength") != "hint"
        and (e["module"], e["slot"]) not in confirmed_slots
    ]
    if not drafts:
        return snapshot
    used = {e["id"] for e in drafts}
    return {
        **snapshot,
        "entries": [e for e in snapshot.get("entries", []) if e["id"] not in used] + drafts,
        "live_draft_entries": len(drafts),
    }


def _line(e):
    label = SLOT_LABEL.get(e["slot"])
    return f"[{e['id']}] " + (f"{label}：" if label else "") + str(e["value"])


def validate_budget(entries):
    if len(entries) > MAX_ENTRIES:
        raise ValueError("persona_entry_limit")
    boundaries = [
        e for e in entries if e.get("slot") in BOUNDARY_SLOTS and e.get("status") != "rejected"
    ]
    if sum(len(_line(e)) + 1 for e in boundaries) > MAX_BOUNDARY_CHARS:
        raise ValueError("persona_boundary_budget_exceeded")


def _rank(e):
    # The streamer's own words beat AI drafts for the same slot.
    origin = {"streamer": 0, "live_session": 1}.get(e.get("origin"), 2)
    form = {"quote": 0, "observed": 1, "drafted": 2}.get(e.get("form", "observed"), 1)
    return (origin, form)


def build_card(persona, sections, budget, *, on_air=False, account=None):
    entries = confirmed_entries(persona, account)
    validate_budget(entries)
    if on_air:
        # Program statistics (city, counts, emoji tallies) are noise for on-air wording.
        entries = [e for e in entries if e.get("origin") != "data" or e["slot"] in BOUNDARY_SLOTS]
    boundaries = [e for e in entries if e["slot"] in BOUNDARY_SLOTS]
    used = sum(len(_line(e)) + 1 for e in boundaries) + 20
    blocks, ids = [], [e["id"] for e in boundaries]
    for heading, slots, cap in sections:
        lines = []
        # Round-robin across slots so every scenario gets a line before any gets a second.
        ranked = [
            sorted((e for e in entries if e["slot"] == slot), key=_rank)[:PER_SLOT]
            for slot in slots
        ]
        ordered = [group[i] for i in range(PER_SLOT) for group in ranked if len(group) > i]
        for entry in ordered:
            if len(lines) >= cap:
                break
            line = _line(entry)
            if used + len(line) + 1 > budget:
                continue
            lines.append(line)
            ids.append(entry["id"])
            used += len(line) + 1
        if lines:
            blocks.append(f"【{heading}】\n" + "\n".join(lines))
    if boundaries:
        blocks.append("【禁区（绝不触碰）】\n" + "\n".join(_line(e) for e in boundaries))
    goal = next((e for e in entries if e["slot"] == "goal"), None)
    if goal:
        blocks.append(f"【当前目标】\n[{goal['id']}] {goal['value']}")
        ids.append(goal["id"])
    return "\n\n".join(blocks), ids


def policy_block(persona, account=None):
    from . import reply_policy

    if not confirmed_entries(persona, account):
        return ""
    return reply_policy.render(reply_policy.compile(persona, account))


def for_live(persona):
    card = build_card(persona, LIVE_SECTIONS, 4600, on_air=True)[0]
    block = policy_block(persona)
    return block + "\n\n" + card if block and card else card


def live_entry_ids(persona):
    return build_card(persona, LIVE_SECTIONS, 4600, on_air=True)[1]


def _with_policy(persona, card, account=None):
    block = policy_block(persona, account)
    return block + "\n\n" + card if block and card else card


def for_prelive(persona, account=None):
    """``account`` only for model context built on the spot (the assistant); fingerprints and
    stored inputs always use the stored portrait as it is (no account)."""
    card = build_card(persona, LIVE_SECTIONS + (PREP_EXTRA,), 6000, account=account)[0]
    return _with_policy(persona, card, account)


def for_review(persona):
    return _with_policy(persona, build_card(persona, LIVE_SECTIONS + (PREP_EXTRA,), 6000)[0])


def for_preparation(persona):
    sections = (LIVE_SECTIONS[0], LIVE_SECTIONS[3], PREP_EXTRA)
    return _with_policy(persona, build_card(persona, sections, 6000)[0])


def topics(persona):
    out = []
    for e in confirmed_entries(persona):
        if e["slot"] not in {"topic", "interaction_game"}:
            continue
        title, _, opening = str(e["value"]).partition("：")
        out.append(
            {
                "id": e["id"],
                "title": title if opening else e["value"],
                "opening": opening,
                "outline": [],
                "question": "",
                "evidence_ids": e.get("evidence_ids", []),
                "evidence_snapshot_id": (persona or {}).get("evidence_snapshot_id"),
            }
        )
    return out

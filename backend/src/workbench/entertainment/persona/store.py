"""Atomic persona edits, confirmations and synthesis merge."""

import hashlib
import json
import re
from contextlib import nullcontext

from . import dossier
from .controversy import accept as accept_controversy
from .projections import validate_budget
from .schema import (
    CONTROVERSY_UNKNOWN,
    GOALS,
    MODULE_TITLES,
    NUMBER_CLAIM,
    SLOT_TITLES,
    SLOTS,
    SYSTEM_BOUNDARIES,
    Entry,
    callable_entry,
)


def empty(account_id):
    return {
        "schema_version": 3,
        "slot_titles": SLOT_TITLES,
        "module_titles": MODULE_TITLES,
        "account_id": account_id,
        "entries": system_entries(),
        "revision": 0,
        "persona_revision": None,
        "unknowns": [],
        "controversy_candidates": [],
        "citations": {},
        "stage": "empty",
    }


def system_entries():
    return [
        {
            "id": "system-" + slot,
            "module": 3,
            "slot": slot,
            "value": value,
            "origin": "data",
            "strength": "solid",
            "status": "confirmed",
            "evidence_ids": [],
        }
        for slot, value in SYSTEM_BOUNDARIES.items()
    ]


def current_unknowns(entries, unknowns):
    # Goal selection is mutable user state, not a model inference to retain forever.
    values = [
        text
        for text in unknowns
        if "运营目标" not in text and "当前目标" not in text and not NUMBER_CLAIM.search(text)
    ]
    if not any(e.get("slot") == "goal" and e.get("status") == "confirmed" for e in entries):
        values.append("当前运营目标待选择")
    if any(
        e.get("slot") == "controversy_boundary"
        and e.get("origin") == "streamer"
        and e.get("status") == "confirmed"
        for e in entries
    ):
        values = [text for text in values if text != CONTROVERSY_UNKNOWN]
    return list(dict.fromkeys(values))


# v3.1 slots removed in v4. Speech/reply habits keep their meaning under a v4 slot; the
# persona/personality/interest items became library labels (persona["tags"]), so free text in
# those slots cannot be carried over and is dropped instead of blocking every later save.
LEGACY_SLOT_MAP = {
    "pace": (2, "speech_do"),
    "voice": (2, "speech_do"),
    "distance_rules": (2, "speech_dont"),
    "opening_ending": (5, "live_opening"),
    "gift_strategy": (5, "gift_thanks"),
    "reply_style": (5, "reply_preference"),
}


def migrate_entries(entries):
    """Move or drop entries whose (module, slot) no longer exists in the v4 schema."""
    home = {slot: module for module, slots in SLOTS.items() for slot in slots}
    out = []
    for entry in entries:
        module, slot = entry.get("module"), entry.get("slot")
        if slot in SLOTS.get(module, ()):
            out.append(entry)
        elif slot in home:
            out.append({**entry, "module": home[slot]})
        elif slot in LEGACY_SLOT_MAP:
            module, slot = LEGACY_SLOT_MAP[slot]
            out.append({**entry, "module": module, "slot": slot})
    return out


# v3.1 label-like slots → v4 tag field. Only library values found verbatim carry over.
LEGACY_TAG_FIELD = {
    "primary_persona": "core_style",
    "secondary_persona": "supplementary",
    "personality": "personality",
    "emotional_scale": "emotion",
    "distance": "distance",
    "copy_style": "copy_style",
    "content_lane": "content_interest",
    "content_elements": "content_interest",
    "audience_needs": "fan_needs",
}


NEGATION = re.compile(r"[不没别非無无](?:太|怎么|做|是|算|会|那么)?$|不太$|并不$")


def _legacy_tags(entries, overrides):
    """Streamer-confirmed v3.1 label text → tag_overrides, library values only."""
    from .taglib import FIELD_LIMITS, TAG_FIELDS

    picks = {}
    for e in entries:
        field = LEGACY_TAG_FIELD.get(e.get("slot"))
        if not field or field in overrides or e.get("status") == "rejected":
            continue
        if e.get("origin") != "streamer":
            continue  # tag_overrides are shown as 主播本人: only the streamer's own text
        text = str(e.get("value") or "")
        for tag in sorted(TAG_FIELDS[field], key=len, reverse=True):
            at = text.find(tag)
            if at < 0 or tag in picks.get(field, []):
                continue
            if NEGATION.search(text[max(0, at - 3) : at]):
                continue  # "不温柔""不做美食" deny the label
            picks.setdefault(field, []).append(tag)
    return {f: tags[: FIELD_LIMITS.get(f, 1)] for f, tags in picks.items()}


def migrate(persona):
    if not persona or not persona.get("entries"):
        return persona
    entries = migrate_entries(persona["entries"])
    if len(entries) == len(persona["entries"]) and all(
        a is b for a, b in zip(entries, persona["entries"], strict=True)
    ):
        return persona
    ids = {e.get("id") for e in entries}
    dropped = [e for e in persona["entries"] if e.get("id") not in ids]
    overrides = dict(persona.get("tag_overrides") or {})
    overrides.update(_legacy_tags(dropped, overrides))
    return {
        **persona,
        "entries": entries,
        "tag_overrides": overrides,
        # Kept for transparency (and the revisions table keeps the full v3.1 document).
        "legacy_dropped": [
            {"slot": e.get("slot"), "value": e.get("value")}
            for e in dropped
            if e.get("origin") == "streamer" or e.get("status") == "confirmed"
        ][:20],
    }


def fit_budget(entries, limit=200):
    """Stay under the entry budget by dropping live-portrait items, never the streamer's own.

    Order of removal: live drafts that are weak hints, other live drafts, then the oldest
    confirmed live items. Anything else is left for validate_budget to report.
    """
    entries = list(entries)
    if len(entries) <= limit:
        return entries
    live = [e for e in entries if e["id"].startswith("live-") and e.get("origin") == "live_session"]
    order = (
        [e for e in live if e.get("status") == "draft" and e.get("strength") == "hint"]
        + [e for e in live if e.get("status") == "draft" and e.get("strength") != "hint"]
        + [e for e in live if e.get("status") != "draft"]
    )
    drop = {id(e) for e in order[: len(entries) - limit]}
    return [e for e in entries if id(e) not in drop]


def merge_generated(previous, generated):
    previous = migrate(previous or {})
    protected = [
        e
        for e in previous.get("entries", [])
        if e.get("origin") in {"streamer", "live_session"}
        or (
            e.get("origin") != "data"
            and e.get("status") in {"confirmed", "rejected"}
            # Saved automatically (auto_accept): a later re-read may still rewrite it.
            and not e.get("auto")
        )
    ]
    # An automatically saved model entry is rewritten by a re-read whose pass for that module
    # completed (a conclusion the deep read no longer supports is dropped). Where the pass
    # failed or did not run, it stays, so a failed re-read never wipes the portrait in effect.
    completed = {
        module
        for item in generated.get("model_coverage", {}).get("passes", [])
        if item.get("status") == "complete"
        for module in item.get("modules", [])
    }
    # A slot the re-read only has a weak guess for keeps its saved entry too: a hint is not
    # used downstream, so replacing would leave the slot empty on air.
    solid = {
        (e["module"], e["slot"])
        for e in generated.get("entries", [])
        if e.get("strength") != "hint" or e.get("origin") == "data"
    }
    hinted = {(e["module"], e["slot"]) for e in generated.get("entries", [])}
    kept_auto = [
        e
        for e in previous.get("entries", [])
        if e.get("auto")
        and e.get("origin") == "model"
        and e.get("status") == "confirmed"
        and (
            e.get("module") not in completed
            or (
                (e.get("module"), e.get("slot")) in hinted
                and (e.get("module"), e.get("slot")) not in solid
            )
        )
    ]
    protected += kept_auto
    # live_session drafts come from the streamer's own live speech (persona.live_portrait): a
    # homepage re-read cannot replace them; only the next live portrait or the streamer can.
    protected = [e for e in protected if not e["id"].startswith("system-") and callable_entry(e)]
    failed_modules = {
        module
        for item in generated.get("model_coverage", {}).get("passes", [])
        if item["status"] == "failed"
        for module in item["modules"]
    }
    retained = []
    if previous.get("analysis_job_id") and previous.get("analysis_job_id") == generated.get(
        "analysis_job_id"
    ):
        retained = [
            e
            for e in previous.get("entries", [])
            if e.get("origin") == "model"
            and callable_entry(e)
            and e.get("status") == "draft"
            and e.get("module") in failed_modules
        ]
        protected.extend(retained)
    # Live-portrait drafts are kept but do not occupy a slot: a homepage re-read may still add
    # its own draft next to them.
    slots = {
        (e["module"], e["slot"])
        for e in protected
        if not (e.get("origin") == "live_session" and e.get("status") == "draft")
    }
    streamer_slots = {(e["module"], e["slot"]) for e in protected if e.get("origin") == "streamer"}
    values = [
        e
        for e in generated.get("entries", [])
        if (e["module"], e["slot"]) not in streamer_slots
        and (e.get("origin") == "data" or (e["module"], e["slot"]) not in slots)
        and not e["id"].startswith("system-")
    ]
    # Preserve immutable evidence for protected entries; new conflicting evidence
    # receives a content-addressed id and only new entries are rebound to it.
    citations = dict(previous.get("citations", {}))
    remap = {}
    for ref, citation in generated.get("citations", {}).items():
        target = ref
        if ref in citations and citations[ref] != citation:
            digest = hashlib.sha256(
                json.dumps(citation, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()[:16]
            target = ref + "@" + digest
            remap[ref] = target
        citations[target] = citation
    values = [
        {**e, "evidence_ids": [remap.get(r, r) for r in e.get("evidence_ids", [])]} for e in values
    ]
    candidates = [
        {
            **candidate,
            "evidence_ids": [remap.get(ref, ref) for ref in candidate["evidence_ids"]],
            "supports": [
                {
                    **support,
                    "evidence_id": remap.get(support["evidence_id"], support["evidence_id"]),
                }
                for support in candidate["supports"]
            ],
            "status": "accepted"
            if any(
                e["id"] == "accepted-" + candidate["id"] and e["origin"] == "streamer"
                for e in protected
            )
            else "draft",
        }
        for candidate in generated.get("controversy_candidates", [])
    ]
    tags = generated.get("tags") or {}
    tags = {
        side: {
            field: [
                {**row, "evidence_ids": [remap.get(r, r) for r in row.get("evidence_ids", [])]}
                for row in rows
            ]
            for field, rows in fields.items()
        }
        for side, fields in tags.items()
    }
    entries = fit_budget(system_entries() + protected + values)
    validate_budget(entries)
    coverage = {
        **generated.get("model_coverage", {}),
        "retained_entry_ids": [e["id"] for e in retained + kept_auto],
    }
    unknowns = list(generated.get("unknowns", []))
    if previous.get("live_portrait"):
        # The live portrait already filled what a homepage without works could not tell.
        unknowns = [u for u in unknowns if not u.startswith("主页还没有公开作品")]
    if retained or (kept_auto and failed_modules):
        unknowns.insert(0, "部分条目沿用本任务前一阶段的有效稿，尚未由本次深读更新。")
    return {
        **generated,
        "model_coverage": coverage,
        "inherited_entry_sources": {
            e["id"]: (previous.get("inherited_entry_sources") or {}).get(e["id"])
            or {
                "evidence_snapshot_id": previous.get("evidence_snapshot_id"),
                "persona_document_revision": previous.get("revision"),
                "source_collection_revision": previous.get("source_collection_revision"),
                "input_fingerprint": (previous.get("input_manifest") or {}).get(
                    "input_fingerprint"
                ),
            }
            for e in protected
        },
        "slot_titles": SLOT_TITLES,
        "module_titles": MODULE_TITLES,
        **({"live_portrait": previous["live_portrait"]} if previous.get("live_portrait") else {}),
        "citations": citations,
        "tags": tags,
        # 人设档案：引用跟着改名；这次第三步没写出来时沿用上一版的文字栏。
        **(
            {
                # Carried-over words go through today's gender too.
                "dossier": dossier.regendered(
                    dossier.merged(dossier.remap(generated.get("dossier"), remap), previous),
                    previous.get("gender_override") or (generated.get("gender") or {}).get("value"),
                )
            }
            if generated.get("dossier") or previous.get("dossier")
            else {}
        ),
        "tag_overrides": previous.get("tag_overrides") or {},
        **(
            {"account_type_override": previous["account_type_override"]}
            if previous.get("account_type_override")
            else {}
        ),
        **(
            {"gender_override": previous["gender_override"]}
            if previous.get("gender_override")
            else {}
        ),
        "entries": entries,
        "controversy_candidates": candidates,
        "evidence_ids": sorted(
            {
                ref
                for e in entries + candidates
                if e["status"] != "rejected"
                for ref in e.get("evidence_ids", [])
            }
        ),
        "unknowns": current_unknowns(entries, unknowns),
        "persona_revision": None,
    }


def usable(persona):
    """Enough to work from: something beyond program facts, or a no-works base portrait.

    Same bar as projections.draft_snapshot, so a portrait that takes effect can also be used.
    """
    entries = [
        e
        for e in (persona or {}).get("entries", [])
        if e.get("status") != "rejected" and not str(e.get("id", "")).startswith("system-")
    ]
    # A weak AI guess (a hint still in draft) is not used downstream, so it does not count.
    return any(
        e.get("origin") != "data"
        and (e.get("status") == "confirmed" or e.get("strength") != "hint")
        for e in entries
    ) or (
        (persona or {}).get("material_basis") == "no_works"
        and any(e.get("slot") == "basic_info" for e in entries)
    )


def _content_key(persona):
    entries = sorted(
        (e["id"], e.get("slot"), e.get("value"), e.get("status"))
        for e in persona.get("entries", [])
    )
    return json.dumps(
        [entries, persona.get("tags") or {}, persona.get("tag_overrides") or {}],
        ensure_ascii=False,
        sort_keys=True,
    )


def auto_accept(previous, persona):
    """The portrait takes effect as soon as it is written (默认直接保存).

    Drafts become saved entries marked ``auto`` (a later re-read may rewrite them; what the
    streamer edits or keeps is protected by merge_generated). Weak hints stay drafts and are
    not used downstream. The effective revision only moves when the content changed, so an
    unchanged refresh does not make plans and openings stale.
    """
    previous = previous or {}
    # A portrait not yet in effect waits for usable content. Once in effect it stays in effect
    # (a failed re-read or the streamer deleting the AI items must not block live and prelive).
    if not usable(persona) and not previous.get("persona_revision"):
        return persona
    from ..store import now

    entries = [
        {**e, "status": "confirmed", "auto": True}
        if e.get("status") == "draft" and e.get("strength") != "hint"
        else e
        for e in persona.get("entries", [])
    ]
    tags = persona.get("pending_tags") or persona.get("tags") or {}
    out = {
        **persona,
        "entries": entries,
        "tags": tags,
        "pending_tags": {},
        **(
            {"live_portrait": {**persona["live_portrait"], "status": "confirmed"}}
            if persona.get("live_portrait")
            else {}
        ),
    }
    if previous.get("persona_revision") and _content_key(previous) == _content_key(out):
        return {
            **out,
            "persona_revision": previous["persona_revision"],
            "confirmed_at": previous.get("confirmed_at"),
        }
    # confirmed_at marks when the portrait first took effect. The host voiceprint is keyed to
    # it (live_voiceprint): automatic saves and edits must not throw the print away after every
    # refresh or live portrait; only an explicit confirmation (calibration) still renews it.
    return {
        **out,
        "persona_revision": previous.get("revision", 0) + 1,
        "confirmed_at": previous.get("confirmed_at") or now(),
    }


def edit(previous, patch):
    from ..store import now

    previous = migrate(previous)
    entries = [dict(e) for e in previous.get("entries", [])]
    for raw in patch.operations:
        op = raw.model_dump() if hasattr(raw, "model_dump") else raw
        found = next((e for e in entries if e["id"] == op.get("id")), None)
        if op["op"] == "add":
            if op.get("slot") == "controversy_boundary":
                raise ValueError("persona_controversy_manual_accept_required")
            entry = Entry(
                id="u-"
                + hashlib.sha256(
                    json.dumps(
                        [
                            previous.get("account_id"),
                            previous.get("revision", 0),
                            len(entries),
                            op.get("module"),
                            op.get("slot"),
                            op.get("value"),
                        ],
                        ensure_ascii=False,
                        sort_keys=True,
                    ).encode()
                ).hexdigest()[:20],
                module=op.get("module"),
                slot=op.get("slot"),
                value=op.get("value"),
                origin="streamer",
                status="confirmed",
            ).model_dump()
            entries.append(entry)
        else:
            if not found:
                raise ValueError("persona_entry_not_found")
            if found["id"].startswith("system-"):
                raise ValueError("persona_system_boundary_locked")
            if (
                found["slot"] == "controversy_boundary"
                and found["origin"] != "streamer"
                and op["op"] != "delete"
            ):
                raise ValueError("persona_controversy_manual_accept_required")
            # Once the streamer touches an entry it is theirs: no longer rewritable by a re-read.
            found.pop("auto", None)
            if op["op"] == "delete":
                # Rejecting legacy model risk content must not grant it manual provenance.
                # Otherwise a later confirm/update could launder it into a hard boundary.
                if found["slot"] == "controversy_boundary" and found["origin"] != "streamer":
                    found["status"] = "rejected"
                else:
                    found.update(status="rejected", origin="streamer")
            elif op["op"] == "confirm":
                found["status"] = "confirmed"
            elif op["op"] == "update":
                found.update(value=op.get("value"), origin="streamer", status="confirmed")
                Entry.model_validate(found)
    if patch.boundaries is not None:
        entries = [e for e in entries if e["id"] != "user-boundary"]
        if patch.boundaries.strip():
            # Boundaries are separate entries to keep each callable entry bounded.
            if len(patch.boundaries) > 600:
                raise ValueError("persona_boundary_entry_too_long")
            entries.append(
                Entry(
                    id="user-boundary",
                    module=3,
                    slot="persona_boundary",
                    value=patch.boundaries,
                    origin="streamer",
                    status="confirmed",
                ).model_dump()
            )
    if patch.goal:
        entries = [e for e in entries if e["slot"] != "goal"]
        entries.append(
            Entry(
                id="user-goal",
                module=6,
                slot="goal",
                value=patch.goal,
                origin="streamer",
                status="confirmed",
            ).model_dump()
        )
    candidates = accept_controversy(previous, entries, patch.accepted_controversy_ids)
    overrides = dict(previous.get("tag_overrides") or {})
    for field, tags in (getattr(patch, "tag_overrides", None) or {}).items():
        if tags:
            overrides[field] = list(dict.fromkeys(tags))
        else:
            overrides.pop(field, None)
    account_kind = getattr(patch, "account_type", None)
    gender = getattr(patch, "gender", None)
    if gender:
        # an AI sentence calling the streamer the other gender (御姐 for a man) is
        # withdrawn together with the correction; the streamer's own words stay.
        from . import gender as gender_rules

        for e in entries:
            if (
                e.get("origin") not in ("streamer",)
                and e.get("slot") in gender_rules.IDENTITY_SLOTS
                and e.get("status") != "rejected"
                and gender_rules.contradicts(e.get("value"), gender)
            ):
                e["status"] = "rejected"
                e.pop("auto", None)
    if patch.confirm:
        if not any(e["slot"] == "goal" and e["status"] != "rejected" for e in entries):
            raise ValueError("persona_goal_required")
        for e in entries:
            if e["status"] == "draft":
                e["status"] = "confirmed"
    validate_entries(entries)
    out = {
        **previous,
        "schema_version": 3,
        "entries": entries,
        "controversy_candidates": candidates,
        "evidence_ids": sorted(
            {
                ref
                for e in entries + candidates
                if e["status"] != "rejected"
                for ref in e.get("evidence_ids", [])
            }
        ),
        "unknowns": current_unknowns(entries, previous.get("unknowns", [])),
        "tag_overrides": overrides,
        **(
            {
                "dossier": dossier.apply_edits(
                    dossier.regendered(previous.get("dossier"), gender),
                    getattr(patch, "dossier_edits", None),
                )
            }
            if (gender and previous.get("dossier")) or getattr(patch, "dossier_edits", None)
            else {}
        ),
        **(
            {
                "gender_override": gender,
                "gender": {
                    "value": gender,
                    "source": "streamer",
                    "label": {"male": "男", "female": "女"}[gender],
                },
            }
            if gender
            else {}
        ),
        **(
            {
                "account_type_override": account_kind,
                "account_type": {
                    **(previous.get("account_type") or {}),
                    "kind": account_kind,
                    "label": "多人厅 / 公会账号" if account_kind == "group" else "个人主播",
                    "source": "streamer",
                },
            }
            if account_kind
            else {}
        ),
        **(
            {"tags": previous["pending_tags"], "pending_tags": {}}
            if patch.confirm and previous.get("pending_tags")
            else {}
        ),
        **(
            {"live_portrait": {**previous["live_portrait"], "status": "confirmed"}}
            if patch.confirm and previous.get("live_portrait")
            else {}
        ),
        "persona_revision": previous.get("revision", 0) + 1 if patch.confirm else None,
        "confirmed_at": now() if patch.confirm else None,
    }
    if patch.confirm:
        return out
    # there is no separate confirmation any more. An edit is saved and in effect at
    # once (a goal is optional); a portrait with nothing usable yet simply stays unsaved.
    out = auto_accept(previous, out)
    validate_entries(out["entries"])
    return out


def save(store, owner, key, patch, *, connection=None):
    from ..store import encode, now

    with store.connection(True) if connection is None else nullcontext(connection) as conn:
        rows = {
            r["kind"]: json.loads(r["payload"])
            for r in conn.execute(
                "SELECT kind,payload FROM documents WHERE owner=? AND id=? "
                "AND kind IN ('account','persona','job')",
                (owner, key),
            )
        }
        if "account" not in rows:
            raise ValueError("account_not_found")
        # Edits and confirmation stay open while the portrait is still being deepened (
        # E2): the running job merges its result onto the newest version and keeps a
        # confirmation made meanwhile (Service._portrait).
        prior = rows.get("persona") or empty(key)
        if prior.get("revision", 0) != patch.expected_revision:
            raise ValueError("revision_conflict")
        result = {
            **edit(prior, patch),
            "account_id": key,
            "revision": patch.expected_revision + 1,
            "updated_at": now(),
        }
        # D13：「以前的画像」每版只写这一版改了什么，保存时就记下来。
        result["change_note"] = change_note(result["revision"], describe_changes(prior, result))
        conn.execute(
            "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
            "DO UPDATE SET payload=excluded.payload",
            (owner, "persona", key, encode(result)),
        )
        conn.execute(
            "INSERT INTO revisions VALUES(?,?,?,?,?)",
            (owner, "persona", key, result["revision"], encode(result)),
        )
        return result


def undo(store, owner, key, revision):
    """-4「已更新 · 撤销」: put back the version just before ``revision``.

    Only the newest change can be undone (CAS on ``revision``); the restored content is saved
    as a new revision, so history keeps both and plans see a normal change.
    """
    from ..store import encode, now

    with store.connection(True) as conn:
        row = conn.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind='persona' AND id=?",
            (owner, key),
        ).fetchone()
        current = json.loads(row[0]) if row else None
        if not current or current.get("revision", 0) != revision:
            raise ValueError("revision_conflict")
        prior = conn.execute(
            "SELECT payload FROM revisions WHERE owner=? AND kind='persona' AND id=? "
            "AND revision=?",
            (owner, key, revision - 1),
        ).fetchone()
        if not prior:
            raise ValueError("persona_undo_unavailable")
        target = json.loads(prior[0])
        restored = auto_accept(current, {**target, "persona_revision": None, "confirmed_at": None})
        result = {
            **restored,
            "account_id": key,
            "revision": revision + 1,
            "updated_at": now(),
            "restored_from_revision": revision - 1,
        }
        result["change_note"] = change_note(
            result["revision"], ["撤销了上一次改动", *describe_changes(current, result)][:12]
        )
        conn.execute(
            "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
            "DO UPDATE SET payload=excluded.payload",
            (owner, "persona", key, encode(result)),
        )
        conn.execute(
            "INSERT INTO revisions VALUES(?,?,?,?,?)",
            (owner, "persona", key, result["revision"], encode(result)),
        )
        return current, result


def change_note(revision, lines):
    """What one saved version changed, kept on that version (D13). ``revision`` ties it to the
    version: a later writer that copies the document (a re-read) does not inherit it."""
    return {"revision": revision, "lines": [str(line) for line in lines][:12]}


def version_label(at):
    """「11月11日 14:05」 in Beijing time, for 「恢复到 … 的版本」."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    try:
        when = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    except ValueError:
        return "早先"
    if when.tzinfo is None:
        from datetime import UTC

        when = when.replace(tzinfo=UTC)
    when = when.astimezone(ZoneInfo("Asia/Shanghai"))
    return f"{when.month}月{when.day}日 {when:%H:%M}"


# D13: 「恢复到这一版」 waits while a portrait job may still merge its results into the persona.
RESTORE_BLOCKING_JOBS = frozenset({"running", "queued", "pending"})


def restore(store, owner, key, revision, expected_revision):
    """D13「恢复到这一版」: save an earlier version's content as a new version.

    Nothing is deleted: the history keeps every version, the restored one included. CAS on
    ``expected_revision`` (the version on screen) so a change made meanwhile is not lost.
    """
    from ..store import encode, now

    with store.connection(True) as conn:
        # Checked inside the write transaction: a portrait job that is still running would merge
        # its results over the restored version afterwards.
        job = conn.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind='job' AND id=?", (owner, key)
        ).fetchone()
        if job and (json.loads(job[0]) or {}).get("status") in RESTORE_BLOCKING_JOBS:
            raise ValueError("persona_restore_busy")
        row = conn.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind='persona' AND id=?",
            (owner, key),
        ).fetchone()
        current = json.loads(row[0]) if row else None
        if not current or current.get("revision", 0) != expected_revision:
            raise ValueError("revision_conflict")
        if revision >= expected_revision:
            raise ValueError("persona_restore_unavailable")
        prior = conn.execute(
            "SELECT payload FROM revisions WHERE owner=? AND kind='persona' AND id=? "
            "AND revision=?",
            (owner, key, revision),
        ).fetchone()
        if not prior:
            raise ValueError("persona_restore_unavailable")
        target = json.loads(prior[0])
        restored = auto_accept(current, {**target, "persona_revision": None, "confirmed_at": None})
        result = {
            **restored,
            "account_id": key,
            "revision": expected_revision + 1,
            "updated_at": now(),
            "restored_from_revision": revision,
        }
        result["change_note"] = change_note(
            result["revision"], [f"恢复到 {version_label(target.get('updated_at'))} 的版本"]
        )
        conn.execute(
            "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
            "DO UPDATE SET payload=excluded.payload",
            (owner, "persona", key, encode(result)),
        )
        conn.execute(
            "INSERT INTO revisions VALUES(?,?,?,?,?)",
            (owner, "persona", key, result["revision"], encode(result)),
        )
        return current, result


# Lines a saved note says about the action itself (not about the content).
ACTION_LINES = ("恢复到 ", "撤销了")


def history_changes(items, account=None):
    """Each history item (newest first) with ``changes``: the lines saved with it, or worked
    out against the version before it; ``None`` when neither is known (D13).

    With too few fans (D9, judged with ``account`` as on the page) the versions are compared
    without the fan-statistics conclusions, and a saved note keeps only the lines that still
    hold after that (so 「粉丝里 31–40 岁的最多」 never shows up here either).
    """
    from .audience_gate import gate_persona, small_sample

    few = any(small_sample(item, account) for item in items if isinstance(item, dict))
    seen = [gate_persona(item, account) if few else item for item in items]
    out = []
    for index, item in enumerate(items):
        note = item.get("change_note") if isinstance(item, dict) else None
        worked = describe_changes(seen[index + 1], seen[index]) if index + 1 < len(items) else None
        if isinstance(note, dict) and note.get("revision") == item.get("revision"):
            changes = list(note.get("lines") or [])
            if few:
                allowed = set(worked or [])
                changes = [
                    line for line in changes if line.startswith(ACTION_LINES) or line in allowed
                ]
        else:
            changes = worked
        out.append({**seen[index], "changes": changes})
    return out


def validate_entries(entries):
    validate_budget(entries)
    if len({e["id"] for e in entries}) != len(entries):
        raise ValueError("persona_duplicate_id")
    if sum(e["slot"] == "goal" and e["status"] != "rejected" for e in entries) > 1:
        raise ValueError("persona_goal_limit")
    for e in entries:
        Entry.model_validate(e)
        if e["slot"] == "goal" and e["status"] != "rejected" and e["value"] not in GOALS:
            raise ValueError("persona_goal_invalid")
        if e["slot"] in SYSTEM_BOUNDARIES and (
            e["id"] != "system-" + e["slot"]
            or e["value"] != SYSTEM_BOUNDARIES[e["slot"]]
            or e["status"] != "confirmed"
        ):
            raise ValueError("persona_system_boundary_locked")


def effective_tags(persona):
    """Scored tags with the streamer's own library picks taking precedence per field."""
    from . import gender as gender_rules
    from .taglib import CONTENT_FIELDS, FAN_FIELDS

    tags = {side: dict(fields) for side, fields in ((persona or {}).get("tags") or {}).items()}
    for field, picks in ((persona or {}).get("tag_overrides") or {}).items():
        side = "content" if field in CONTENT_FIELDS else "fans" if field in FAN_FIELDS else "traits"
        tags.setdefault(side, {})[field] = [
            {
                "tag": tag,
                "score": None,
                "streamer": True,
                "sources": [],
                "source_labels": ["主播本人"],
            }
            for tag in picks
        ]
    # type labels follow the gender in effect, and opposite types never show
    # together; the streamer's own picks are kept as they are.
    return gender_rules.clean_sides(
        tags, gender_rules.current(persona), by_gender=gender_rules.recorded(persona)
    )


def flat_tags(persona):
    """field -> [tag] over all sides, after overrides."""
    return {
        field: [row["tag"] for row in rows]
        for fields in effective_tags(persona).values()
        for field, rows in fields.items()
    }


def _short(text, size=24):
    text = " ".join(str(text or "").split())
    return text[:size] + ("…" if len(text) > size else "")


def describe_changes(before, after):
    """What a save changed, in the streamer's words (助理改完要说明改了什么).

    Compares two persona documents; one line per change, at most 12.
    """
    before = migrate(before or {})
    after = after or {}
    titles = {**SLOT_TITLES, **(after.get("slot_titles") or {})}

    def live(doc):
        return {
            e["id"]: e
            for e in doc.get("entries", [])
            if e.get("status") != "rejected" and not e["id"].startswith("system-")
        }

    old, new = live(before), live(after)
    lines = []
    for key, e in new.items():
        name = titles.get(e["slot"], "画像")
        if e["slot"] == "goal":
            prior = next((x["value"] for x in old.values() if x["slot"] == "goal"), None)
            if prior != e["value"]:
                lines.append(f"运营目标改成「{e['value']}」")
        elif key not in old:
            lines.append(f"加了「{name}」：{_short(e['value'])}")
        elif old[key].get("value") != e.get("value"):
            lines.append(f"改了「{name}」：{_short(old[key]['value'])} → {_short(e['value'])}")
    for key, e in old.items():
        if key not in new and e["slot"] != "goal":
            lines.append(f"删掉了「{titles.get(e['slot'], '画像')}」：{_short(e['value'])}")
    if any(e["slot"] == "goal" for e in old.values()) and not any(
        e["slot"] == "goal" for e in new.values()
    ):
        lines.append("运营目标改成不选")
    before_tags = before.get("tag_overrides") or {}
    after_tags = after.get("tag_overrides") or {}
    for field in dict.fromkeys([*before_tags, *after_tags]):
        if before_tags.get(field) != after_tags.get(field):
            lines.append(
                f"标签改成：{'、'.join(after_tags[field])}"
                if after_tags.get(field)
                # style tags have no automatic version to fall back to.
                else "风格标签已清空"
                if field == "host_style"
                else "标签恢复自动识别"
            )
    sex = after.get("gender_override")
    if sex and sex != before.get("gender_override"):
        lines.append("性别改成「" + {"male": "男", "female": "女"}.get(sex, sex) + "」")
    lines += dossier.describe(before.get("dossier"), after.get("dossier"))
    kind = after.get("account_type_override")
    if kind and kind != before.get("account_type_override"):
        lines.append(
            "账号类型改成「" + ("多人厅 / 公会账号" if kind == "group" else "个人主播") + "」"
        )
    return lines[:12]

"""Same-connection business adapter for the narrow V2 preparation controller.

No connection, transaction, model, collector or service is started here. The
controller owns the transaction; the injected hooks own cycle applicability.
"""

from __future__ import annotations

import json
from copy import deepcopy
from uuid import uuid4

from .data_progress import project as project_progress
from .persona.projections import for_preparation
from .persona.projections import topics as persona_topics
from .persona.schema import PersonaPatch
from .persona.store import edit as edit_persona
from .persona.store import empty
from .planning import normalize_segments, opening_binding, persona_inputs, plan_inputs, project_plan
from .prelive_agent import (
    PLAN_FIELDS,
    PROFILE_FIELDS,
    AgentError,
    ConfirmedItem,
    PreparationProjection,
    build_preview,
    content_fingerprint,
    digest,
    runtime_projections,
    snapshot_binding,
)
from .preparation_suggestions import (
    SuggestionOutput,
)
from .preparation_suggestions import (
    fingerprint as suggestion_fingerprint,
)
from .preparation_suggestions import (
    validate_output as validate_suggestion,
)
from .profile_view import has_count_claim
from .provenance import input_provenance
from .store import encode, now
from .workspace_reset import WorkspaceResetError

_MATERIAL = (
    "text",
    "transcript",
    "visual_observation",
    "expression_observation",
    "media_status",
    "asr_status",
    "audio_complete",
    "media_limitations",
)
_SOURCE_META = (
    "created_at",
    "origin_preparation_scope_id",
    "origin_anchored_at",
    "origin_timezone",
)
_DEFAULT_PLAN = {
    "has_talent": False,
    "talents": [],
    "other_talent": "",
    "tonight": "",
    "boundaries": "",
    "tone": "自然聊天",
    "topic_ids": [],
    "review_focuses": [],
    "segments": [
        {"role": role, "title": title, "minutes": minutes}
        for role, title, minutes in (
            ("welcome", "欢迎暖场", 5),
            ("chat", "聊天互动", 15),
            ("topic", "话题延展", 20),
            ("closing", "感谢收尾", 5),
        )
    ],
}


def _read(db, owner, kind, key):
    kind = "persona" if kind == "profile" else kind
    row = db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?", (owner, kind, key)
    ).fetchone()
    return json.loads(row[0]) if row else None


def _rows(db, owner, kind):
    return [
        (row[0], json.loads(row[1]))
        for row in db.execute(
            "SELECT id,payload FROM documents WHERE owner=? AND kind=? ORDER BY id", (owner, kind)
        )
    ]


def _write(db, owner, kind, key, value):
    kind = "persona" if kind == "profile" else kind
    previous = _read(db, owner, kind, key) or {}
    result = {**deepcopy(value), "revision": previous.get("revision", 0) + 1, "updated_at": now()}
    db.execute(
        "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
        "DO UPDATE SET payload=excluded.payload",
        (owner, kind, key, encode(result)),
    )
    db.execute(
        "INSERT INTO revisions VALUES(?,?,?,?,?)",
        (owner, kind, key, result["revision"], encode(result)),
    )
    return result


def _scoped(value, owner, key, epoch, *, account_required=False):
    if not isinstance(value, dict):
        return False
    if value.get("owner", owner) != owner or value.get("owner_epoch", epoch) != epoch:
        return False
    return value.get("account_id", None if account_required else key) == key


def _source(kind, value, key, metadata=None):
    body = {"kind": kind, "value": deepcopy(value), "key": key, **(metadata or {})}
    return {"id": "src-" + digest(body), **body}


class PreliveAgentBusinessAdapter:
    def __init__(self, store, *, state_loader, cycle_committer):
        self.store = store  # Kept for wiring identity only; never opens a connection.
        self.state_loader, self.cycle_committer = state_loader, cycle_committer

    @staticmethod
    def _lease(db, owner, lease):
        if not db.in_transaction:
            raise AgentError("agent_transaction_required")
        if getattr(lease, "owner", None) != owner or type(getattr(lease, "epoch", None)) is not int:
            raise WorkspaceResetError("workspace_lease_required")
        row = db.execute(
            "SELECT epoch,phase FROM workspace_control WHERE owner=?", (owner,)
        ).fetchone()
        epoch, phase = tuple(row) if row else (0, "ready")
        if epoch != lease.epoch or phase != "ready":
            raise WorkspaceResetError("workspace_epoch_expired")

    def _materials(self, db, owner, key, epoch):
        snapshots, records = {}, []
        for sid, raw in _rows(db, owner, "evidence-snapshot:" + key):
            if (
                not _scoped(raw, owner, key, epoch, account_required=True)
                or type(raw.get("revision")) is not int
                or raw["revision"] < 1
            ):
                continue
            items = raw.get("items")
            if not isinstance(items, list):
                continue
            indexed = {}
            for item in items:
                if (
                    not _scoped(item, owner, key, epoch)
                    or not isinstance(item.get("id"), str)
                    or not item["id"]
                    or item["id"] in indexed
                ):
                    indexed = None
                    break
                indexed[item["id"]] = item
            if indexed is None:
                continue
            snapshots[sid] = {"raw": raw, "items": indexed}
            for eid, item in indexed.items():
                body = {name: deepcopy(item[name]) for name in _MATERIAL if name in item}
                if not any(body.get(name) for name in _MATERIAL[:4]):
                    continue
                records.append(
                    {
                        "key": "d:evidence:" + sid + ":" + eid,
                        "kind": "public_evidence",
                        "value": {
                            "evidence_snapshot_id": sid,
                            "evidence_id": eid,
                            "kind": item.get("kind"),
                            "revision": item.get("revision"),
                            "material": body,
                        },
                        **({"created_at": raw["created_at"]} if raw.get("created_at") else {}),
                    }
                )
        return snapshots, records

    @staticmethod
    def _originals(value, snapshots, fallback=None):
        sid = value.get("evidence_snapshot_id") or fallback
        original = snapshots.get(sid, {}).get("items", {})
        refs = value.get("evidence_ids")
        if (
            not isinstance(refs, list)
            or not refs
            or any(not isinstance(ref, str) or ref not in original for ref in refs)
            or len(refs) != len(set(refs))
        ):
            return None
        items = [original[ref] for ref in refs]
        if any(not any(item.get(name) for name in _MATERIAL[:4]) for item in items):
            return None
        return [
            {
                "id": item["id"],
                "kind": item.get("kind"),
                "revision": item.get("revision"),
                **{name: deepcopy(item[name]) for name in _MATERIAL if name in item},
            }
            for item in items
        ]

    def _analysis(self, raw, snapshots, owner, key, epoch):
        if not raw or not _scoped(raw, owner, key, epoch, account_required=True):
            return None
        sid, refs = raw.get("evidence_snapshot_id"), raw.get("read_evidence_ids")
        originals = snapshots.get(sid, {}).get("items", {})
        if (
            not isinstance(refs, list)
            or not refs
            or any(not isinstance(r, str) for r in refs)
            or len(refs) != len(set(refs))
            or any(ref not in originals for ref in refs)
        ):
            return None
        if any(not isinstance(raw.get(field, []), list) for field in ("traits", "topics")):
            return None
        result = deepcopy(raw)
        for field in ("traits", "topics"):
            result[field] = [
                value
                for value in raw.get(field, [])
                if isinstance(value, dict)
                and not has_count_claim(value)
                and self._originals(value, snapshots, sid) is not None
                and set(value["evidence_ids"]).issubset(refs)
            ]
        return result

    def _i9(self, db, owner, key, lease, snapshot, snapshots):
        """Only currently bound, readable I9 results; no ensure/generate call."""
        profile, plan, analysis = (
            snapshot.get(name) or {} for name in ("profile", "plan", "analysis")
        )
        if not profile.get("revision") or not plan.get("revision"):
            return []
        records = []
        for jid, job in _rows(db, owner, "preparation-suggestion"):
            binding = job.get("input_binding") or {}
            if not isinstance(binding, dict):
                continue
            if (
                type(job.get("revision")) is not int
                or job["revision"] < 1
                or not _scoped(job, owner, key, lease.epoch, account_required=True)
                or job.get("id") != jid
                or job.get("status") != "ready"
                or job.get("owner_epoch") != lease.epoch
                or job.get("plan_id") != plan.get("id")
                or any(
                    binding.get(name) != value
                    for name, value in {
                        "owner_epoch": lease.epoch,
                        "account_id": key,
                        "account_revision": snapshot["account"].get("revision", 0),
                        "plan_id": plan.get("id"),
                        "plan_revision": plan["revision"],
                        "profile_revision": profile["revision"],
                        "analysis_revision": analysis.get("revision", 0),
                    }.items()
                )
            ):
                continue
            context, sources, result = (
                job.get("input_context"),
                job.get("sources"),
                job.get("result"),
            )
            if (
                not isinstance(context, dict)
                or not isinstance(sources, dict)
                or not isinstance(result, dict)
            ):
                continue
            if (
                binding.get("context_fingerprint") != suggestion_fingerprint(context)
                or job.get("input_token") != suggestion_fingerprint({"owner": owner, **binding})
                or context.get("sources") != list(sources.values())
                or result.get("sources") != sources
            ):
                continue
            if not all(
                self._i9_original(source, sources, snapshot, snapshots)
                for source in sources.values()
            ):
                continue
            try:
                pure = SuggestionOutput.model_validate(
                    {name: result[name] for name in SuggestionOutput.model_fields}
                )
                checked = validate_suggestion(pure.model_dump(), sources)
            except (KeyError, ValueError, TypeError):
                continue
            if checked != result:
                continue
            records.append(
                {
                    "key": f"a:i9:{jid}:{job.get('revision')}",
                    "kind": "i9_suggestion",
                    "value": {
                        "suggestion_id": jid,
                        "suggestion_version": job.get("revision"),
                        "input_token": job["input_token"],
                        "result": deepcopy(result),
                    },
                    **({"created_at": job["created_at"]} if job.get("created_at") else {}),
                }
            )
        return records

    def _i9_original(self, source, sources, snapshot, snapshots):
        if not isinstance(source, dict) or sources.get(source.get("id")) != source:
            return False
        text, kind = source.get("text"), source.get("kind")
        profile, plan, analysis = (
            snapshot.get(name) or {} for name in ("profile", "plan", "analysis")
        )
        if not isinstance(text, str) or not text:
            return False
        if kind == "user_confirmed":
            if source.get("focus_id"):
                return any(
                    f.get("id") == source["focus_id"] and str(f.get("text", "")).strip() == text
                    for f in plan.get("review_focuses", [])
                )
            return bool(
                source.get("label") == "已确认人设话题与玩法"
                and source.get("profile_revision") == profile.get("revision")
                and for_preparation(profile).strip() == text
            )
        if kind == "user_plan":
            return str(plan.get("tonight", "")).strip() == text
        if kind == "public_observation":
            if not source.get("evidence_snapshot_id"):
                return (
                    source.get("label") == "公开简介（不证明真实经历）"
                    and str(snapshot["account"].get("bio", "")).strip() == text
                )
            item = (
                snapshots.get(source["evidence_snapshot_id"], {})
                .get("items", {})
                .get(source.get("evidence_id"))
            )
            return bool(
                item and encode({name: item[name] for name in _MATERIAL if name in item}) == text
            )
        if kind == "model_observation":
            tid = source.get("topic_id")
            candidates = [*analysis.get("topics", []), *plan.get("topics_snapshot", [])]
            if isinstance(tid, str) and tid.startswith("trait-"):
                try:
                    trait = analysis.get("traits", [])[int(tid[6:])]
                    candidates.append(
                        {
                            "id": tid,
                            "title": trait["text"],
                            "evidence_ids": trait["evidence_ids"],
                            "evidence_snapshot_id": analysis.get("evidence_snapshot_id"),
                        }
                    )
                except (IndexError, ValueError, KeyError):
                    return False
            refs = source.get("original_source_ids")
            if not isinstance(refs, list) or not refs or any(r not in sources for r in refs):
                return False
            for topic in candidates:
                if topic.get("id") != tid or has_count_claim(topic):
                    continue
                sid = topic.get("evidence_snapshot_id") or analysis.get("evidence_snapshot_id")
                if (
                    self._originals(topic, snapshots, sid) is not None
                    and text
                    == encode(
                        {
                            name: topic[name]
                            for name in ("title", "outline", "question")
                            if name in topic
                        }
                    )
                    and {
                        (sources[r].get("evidence_snapshot_id"), sources[r].get("evidence_id"))
                        for r in refs
                    }
                    == {(sid, eid) for eid in topic["evidence_ids"]}
                ):
                    return True
        return False

    def snapshot_loader(self, db, owner, account_id, lease):
        self._lease(db, owner, lease)
        snapshot = {
            name: _read(db, owner, name, account_id) for name in ("account", "profile", "plan")
        }
        account = snapshot["account"]
        if not account or account.get("id") != account_id:
            raise AgentError("account_not_found", status=404)
        for raw in snapshot.values():
            if raw is not None and (
                not _scoped(raw, owner, account_id, lease.epoch)
                or type(raw.get("revision")) is not int
                or raw["revision"] < 1
            ):
                raise AgentError("agent_snapshot_invalid")
        snapshots, sources = self._materials(db, owner, account_id, lease.epoch)
        public_account = {
            name: deepcopy(account[name])
            for name in ("platform", "nickname", "display_name", "bio")
            if name in account
        }
        if public_account:
            sources.append(
                {
                    "key": "b:account:public",
                    "kind": "public_evidence",
                    "value": {"account_revision": account["revision"], **public_account},
                }
            )
        raw_analysis = snapshot["profile"]
        analysis = {**(raw_analysis or {}), "topics": persona_topics(raw_analysis)}
        snapshot["analysis"] = analysis
        draft = {
            "values": snapshot["profile"] or empty(account_id),
            "token": digest(snapshot["profile"] or {}),
            "sources": {},
        }
        if not snapshot["profile"]:
            draft["token"] = digest(
                {
                    "draft": draft["token"],
                    "originals": {
                        sid: value["raw"]
                        for sid, value in snapshots.items()
                        if analysis and sid == analysis.get("evidence_snapshot_id")
                    },
                }
            )
        snapshot["profile_draft"] = draft
        snapshot["plan_defaults"] = deepcopy(_DEFAULT_PLAN)
        topics, ambiguous = {}, set()
        for topic in [
            *(analysis or {}).get("topics", []),
            *(snapshot["plan"] or {}).get("topics_snapshot", []),
        ]:
            if (
                not isinstance(topic, dict)
                or not isinstance(topic.get("id"), str)
                or not topic["id"]
                or not isinstance(topic.get("evidence_snapshot_id"), str)
                or not topic["evidence_snapshot_id"]
                or has_count_claim(topic)
                or self._originals(topic, snapshots, (analysis or {}).get("evidence_snapshot_id"))
                is None
            ):
                continue
            tid = topic["id"]
            if tid in topics and topics[tid] != topic:
                ambiguous.add(tid)
            topics[tid] = deepcopy(topic)
        snapshot["available_topics"] = [
            topic for tid, topic in topics.items() if tid not in ambiguous
        ]
        # Retain addressable old analysis sources for original proposal rechecks.
        analyses = {raw_analysis.get("revision"): raw_analysis} if raw_analysis else {}
        for row in db.execute(
            "SELECT payload FROM revisions WHERE owner=? AND kind='persona' AND id=?",
            (owner, account_id),
        ):
            value = json.loads(row[0])
            analyses.setdefault(value.get("revision"), value)
        for revision, raw in analyses.items():
            if type(revision) is not int or not 0 < revision <= 2**63 - 1:
                continue
            verified = (
                {
                    "topics": persona_topics(raw),
                    "traits": [],
                    "evidence_snapshot_id": raw.get("evidence_snapshot_id"),
                }
                if _scoped(raw, owner, account_id, lease.epoch)
                else None
            )
            if not verified:
                continue
            for field in ("traits", "topics"):
                for index, value in enumerate(verified[field]):
                    sources.append(
                        {
                            "key": f"c:analysis:{2**63 - 1 - revision:019d}:{field}:{index}",
                            "kind": "model_inference",
                            "value": {
                                "analysis_revision": revision,
                                field[:-1]: deepcopy(value),
                                "originals": self._originals(
                                    value, snapshots, verified.get("evidence_snapshot_id")
                                ),
                            },
                            **({"created_at": raw["created_at"]} if raw.get("created_at") else {}),
                        }
                    )
        sources.extend(self._i9(db, owner, account_id, lease, snapshot, snapshots))
        snapshot["source_records"] = sources
        collection = _read(db, owner, "collection", account_id)
        job = _read(db, owner, "job", account_id)
        for value in (collection, job):
            if value is not None and not _scoped(value, owner, account_id, lease.epoch):
                raise AgentError("agent_snapshot_invalid")
        evidence = [
            value
            for _, value in _rows(db, owner, "evidence:" + account_id)
            if _scoped(value, owner, account_id, lease.epoch)
        ]
        frozen = None
        snapshot_items = snapshots.get(analysis.get("evidence_snapshot_id"), {}).get("items")
        if snapshot_items is not None:
            frozen = [
                snapshot_items[eid]
                for eid in analysis.get("read_evidence_ids", [])
                if eid in snapshot_items
            ]
        progress = project_progress(
            account,
            collection,
            evidence,
            analysis,
            frozen,
            job,
            source_manifest=(analysis or {}).get("source_manifest"),
        )
        counts = (progress.get("published_analysis") or {}).get("input_counts") or {}
        status = (job or {}).get("status")
        snapshot["progress"] = {
            "state": status
            if status in {"running", "paused", "partial", "complete", "failed"}
            else "not_started"
            if not job and not raw_analysis
            else "unknown",
            "phase": job.get("phase")
            if job and isinstance(job.get("phase"), str) and len(job["phase"]) <= 200
            else None,
            "message": (progress.get("latest_attempt") or {}).get("message"),
            "job_id": job.get("id") if job else None,
            "counts": {
                "indexed_works": progress["collection"]["counts"]["works"],
                "analyzed_works": counts.get("works"),
                "comments_read": counts.get("comments"),
                "replies_read": counts.get("replies"),
            },
        }
        state = self.state_loader(db, owner, account_id, lease)
        if not isinstance(state, dict) or set(state) != {"cycle", "preparation", "live"}:
            raise AgentError("agent_state_projection_invalid")
        cycle = state["cycle"]
        if cycle is not None and (
            not _scoped(cycle, owner, account_id, lease.epoch, account_required=True)
            or cycle.get("owner_epoch") != lease.epoch
        ):
            raise AgentError("agent_scope_changed")
        snapshot.update(deepcopy(state))
        runtime_projections(snapshot)
        return snapshot

    def _validate_sources(self, db, owner, key, lease, snapshot, bundle):
        records = {r["key"]: r for r in snapshot["source_records"]}
        sessions = [
            s
            for _, s in _rows(db, owner, "prelive-agent-session-v2")
            if _scoped(s, owner, key, lease.epoch, account_required=True)
            and s.get("owner_epoch") == lease.epoch
            and s.get("scope") == bundle["scope"]
        ]
        for ref, source in bundle["sources"].items():
            if not isinstance(source, dict) or source.get("id") != ref:
                raise AgentError("agent_source_invalid")
            kind, skey = source.get("kind"), source.get("key")
            metadata = {name: source[name] for name in _SOURCE_META if name in source}
            if source != _source(
                kind,
                source.get("value"),
                skey,
                {**metadata, **({"revision": source["revision"]} if "revision" in source else {})},
            ):
                raise AgentError("agent_source_invalid")
            if kind in {"public_evidence", "model_inference", "i9_suggestion"}:
                record = records.get(skey)
                if not record or source != _source(
                    kind,
                    record["value"],
                    skey,
                    {name: record[name] for name in _SOURCE_META if name in record},
                ):
                    raise AgentError("agent_source_changed")
            elif kind in {"confirmed_profile", "saved_plan", "saved_opening"}:
                doc_kind = "persona" if kind == "confirmed_profile" else "plan"
                row = db.execute(
                    "SELECT payload FROM revisions "
                    "WHERE owner=? AND kind=? AND id=? AND revision=?",
                    (owner, doc_kind, key, source.get("revision")),
                ).fetchone()
                if not row:
                    raise AgentError("agent_source_changed")
                value = json.loads(row[0])
                if not _scoped(value, owner, key, lease.epoch) or value.get(
                    "revision"
                ) != source.get("revision"):
                    raise AgentError("agent_source_changed")
                if kind == "confirmed_profile":
                    expected = persona_inputs(value)
                elif kind == "saved_plan":
                    expected = {
                        field: value.get(field, [] if field == "review_focuses" else None)
                        for field in PLAN_FIELDS
                    }
                else:
                    from .prelive_agent import opening_projection

                    expected = opening_projection({"plan": value, "profile": snapshot["profile"]})
                if source["value"] != expected:
                    raise AgentError("agent_source_changed")
            elif kind in {"profile_draft", "plan_draft"}:
                expected = (
                    persona_inputs(snapshot["profile_draft"]["values"])
                    if kind == "profile_draft"
                    else snapshot["plan_defaults"]
                )
                if source.get("revision") != 0 or source["value"] != expected:
                    raise AgentError("agent_source_changed")
            elif kind == "user_statement":
                if not any(
                    source
                    == _source(
                        kind,
                        msg["text"],
                        "message:" + msg["id"],
                        {
                            "created_at": msg["created_at"],
                            "origin_preparation_scope_id": s["scope"]["preparation_scope_id"],
                            "origin_anchored_at": s["scope"]["anchored_at"],
                            "origin_timezone": s["scope"].get("timezone"),
                        },
                    )
                    for s in sessions
                    for msg in s.get("messages", [])
                ):
                    raise AgentError("agent_source_changed")
            elif kind == "user_correction":
                if not any(
                    source
                    == _source(
                        kind,
                        item["value"],
                        f"edit:{s['id']}:{s['proposal_version']}:{item['target']}:{item['field']}",
                        {
                            "created_at": s.get("selection_created_at", s["scope"]["anchored_at"]),
                            "origin_preparation_scope_id": s["scope"]["preparation_scope_id"],
                            "origin_anchored_at": s["scope"]["anchored_at"],
                            "origin_timezone": s["scope"].get("timezone"),
                        },
                    )
                    for s in sessions
                    for item in bundle["items"]
                    if item["mode"] == "user_edit" and ref in item["source_ids"]
                ):
                    raise AgentError("agent_source_changed")
            else:
                raise AgentError("agent_source_invalid")

    def committer(self, db, owner, account_id, lease, bundle):
        snapshot = self.snapshot_loader(db, owner, account_id, lease)
        if not isinstance(bundle, dict) or bundle.get("snapshot_binding") != snapshot_binding(
            snapshot
        ):
            raise AgentError("agent_inputs_changed")
        # The bundle must be the exact latest persisted confirmation card, not a
        # caller-created object with merely plausible values/source identifiers.
        selected = None
        for _, session in _rows(db, owner, "prelive-agent-session-v2"):
            if (
                not _scoped(session, owner, account_id, lease.epoch, account_required=True)
                or session.get("owner_epoch") != lease.epoch
                or session.get("scope") != bundle.get("scope")
                or (session.get("latest_preview") or {}).get("selection_token")
                != bundle.get("selection_token")
            ):
                continue
            try:
                items = [
                    {name: item[name] for name in ConfirmedItem.model_fields}
                    for item in bundle["items"]
                ]
                expected = build_preview(owner, lease.epoch, session, items)
            except (KeyError, TypeError, ValueError):
                continue
            if expected == bundle:
                selected = session
                break
        if selected is None:
            raise AgentError("agent_selection_changed")
        profile, plan = (
            deepcopy(snapshot["profile"] or snapshot["profile_draft"]["values"]),
            deepcopy(snapshot["plan"] or _DEFAULT_PLAN),
        )
        if plan.get("review_focuses") is None:
            plan["review_focuses"] = []
        profile_patch, plan_patch, opening = {}, {}, None
        seen, refs = set(), set()
        for raw in bundle.get("items", []):
            if not isinstance(raw, dict) or set(raw) != set(ConfirmedItem.model_fields) | {
                "old_value",
                "source_ids",
            }:
                raise AgentError("agent_confirmation_invalid", status=422)
            item = ConfirmedItem.model_validate(
                {name: raw[name] for name in ConfirmedItem.model_fields}
            ).model_dump()
            pair = item["target"], item["field"]
            if pair in seen:
                raise AgentError("agent_confirmation_duplicate", status=422)
            seen.add(pair)
            old = (
                profile.get(item["field"])
                if item["target"] == "profile"
                else plan.get(item["field"])
                if item["target"] == "plan"
                else (plan.get("opening") or {}).get("text", "")
            )
            if (
                raw["old_value"] != old
                or not isinstance(raw["source_ids"], list)
                or not raw["source_ids"]
            ):
                raise AgentError("agent_confirmation_changed")
            refs.update(raw["source_ids"])
            if item["target"] == "profile":
                profile_patch[item["field"]] = item["value"]
                profile = edit_persona(
                    profile,
                    PersonaPatch(
                        expected_revision=profile.get("revision", 0), operations=item["value"]
                    ),
                )
            elif item["target"] == "plan":
                plan_patch[item["field"]] = plan[item["field"]] = item["value"]
            else:
                opening = bundle.get("opening")
                if (
                    not isinstance(opening, dict)
                    or opening.get("text") != item["value"]
                    or opening.get("mode") != item["mode"]
                    or opening.get("clear") != (item["value"] == "")
                ):
                    raise AgentError("agent_opening_dependencies_changed")
        if not seen or refs != set(bundle.get("sources", {})):
            raise AgentError("agent_confirmation_required", status=422)
        if profile_patch and not snapshot["profile"] and set(profile_patch) != set(PROFILE_FIELDS):
            raise AgentError("agent_full_profile_confirmation_required", status=422)
        if (
            (plan_patch or opening)
            and (not snapshot["plan"] or bundle["scope"].get("requires_reconfirmation"))
            and set(plan_patch) != set(PLAN_FIELDS)
        ):
            raise AgentError("agent_full_plan_confirmation_required", status=422)
        if "topic_ids" in plan_patch:
            available = {t["id"]: t for t in snapshot["available_topics"]}
            if any(tid not in available for tid in plan_patch["topic_ids"]):
                raise AgentError("agent_topic_source_changed")
            plan_patch["topics_snapshot"] = plan["topics_snapshot"] = [
                deepcopy(available[tid]) for tid in plan_patch["topic_ids"]
            ]
        if "review_focuses" in plan_patch:
            original = {f["id"]: f for f in (snapshot["plan"] or {}).get("review_focuses", [])}
            if any(
                f["id"] not in original or f["text"] != f["text"].strip()
                for f in plan_patch["review_focuses"]
            ):
                raise AgentError("agent_review_focus_invalid", status=422)
            plan_patch["review_focuses"] = plan["review_focuses"] = [
                {**original[f["id"]], "text": f["text"]} for f in plan_patch["review_focuses"]
            ]
        if plan_patch:
            if plan["has_talent"]:
                if not plan["talents"] or (
                    "其他" in plan["talents"] and not plan["other_talent"].strip()
                ):
                    raise AgentError("agent_talent_required", status=422)
            elif plan["talents"] or plan["other_talent"]:
                raise AgentError("agent_talent_dependencies", status=422)
            try:
                normalized = normalize_segments(plan["segments"], has_talent=plan["has_talent"])
            except (ValueError, KeyError):
                raise AgentError("agent_segments_invalid", status=422) from None
            if "segments" in plan_patch and normalized != plan["segments"]:
                raise AgentError("agent_segments_normalization_required", status=422)
        if (
            profile_patch != bundle.get("profile_patch")
            or plan_patch != bundle.get("plan_patch")
            or profile != bundle.get("final_profile")
            or plan != bundle.get("final_plan")
        ):
            raise AgentError("agent_confirmation_changed")
        if opening is not None and opening.get("candidate_fingerprint") != content_fingerprint(
            profile, plan
        ):
            raise AgentError("agent_opening_dependencies_changed")
        self._validate_sources(db, owner, account_id, lease, snapshot, bundle)
        saved_profile, saved_plan = snapshot["profile"], snapshot["plan"]
        if profile_patch:
            # a saved portrait is enough; the operating goal is optional.
            if not saved_profile or not saved_profile.get("persona_revision"):
                raise AgentError("agent_profile_confirmation_required")
            origins = deepcopy((saved_profile or {}).get("agent_field_origins") or {})
            for item in bundle["items"]:
                if item["target"] == "profile":
                    origins[item["field"]] = {
                        "value_fingerprint": digest(item["value"]),
                        "confirmed_at": now(),
                        "source_ids": deepcopy(item["source_ids"]),
                        "sources": {
                            ref: deepcopy(bundle["sources"][ref]) for ref in item["source_ids"]
                        },
                    }
            saved_profile = _write(
                db,
                owner,
                "profile",
                account_id,
                {
                    **(saved_profile or {}),
                    **profile,
                    "persona_revision": (saved_profile or {}).get("revision", 0) + 1,
                    "source": "user_confirmed",
                    "agent_field_origins": origins,
                    "input_provenance": input_provenance(
                        saved_profile or {}, snapshot["account"], {"source": "user_confirmed"}
                    ),
                },
            )
        if plan_patch or opening:
            saved_plan = _write(
                db,
                owner,
                "plan",
                account_id,
                {
                    **(
                        saved_plan
                        or {"id": uuid4().hex, "account_id": account_id, "tonight_intent": "unset"}
                    ),
                    **plan_patch,
                },
            )
        hook_result = self.cycle_committer(
            db,
            owner,
            account_id,
            lease,
            bundle=deepcopy(bundle),
            saved_profile=deepcopy(saved_profile),
            saved_plan=deepcopy(saved_plan),
        )
        PreparationProjection.model_validate(hook_result)
        saved_profile, saved_plan = (
            _read(db, owner, "persona", account_id),
            _read(db, owner, "plan", account_id),
        )
        if saved_plan:
            values = deepcopy(saved_plan)
            inputs_changed = persona_inputs(saved_profile or {}) != persona_inputs(
                snapshot["profile"] or {}
            ) or plan_inputs(saved_plan) != plan_inputs(snapshot["plan"] or {})
            if opening is not None:
                if not saved_profile:
                    raise AgentError("profile_not_confirmed", status=422)
                values["opening"] = (
                    None
                    if opening["clear"]
                    else {
                        "text": opening["text"],
                        "source": "user_confirmed_prelive_agent",
                        "created_at": now(),
                        "input_binding": opening_binding(saved_profile, saved_plan),
                    }
                )
                values["opening_state"] = "cleared" if opening["clear"] else "ready"
            elif inputs_changed and (
                values.get("opening") or values.get("opening_state", "").startswith("invalidated")
            ):
                values.update(opening=None, opening_state="invalidated_inputs")
            if values != saved_plan:
                saved_plan = _write(db, owner, "plan", account_id, values)
        state = self.state_loader(db, owner, account_id, lease)
        preparation = PreparationProjection.model_validate(state["preparation"]).model_dump()
        return {
            "saved_profile": deepcopy(saved_profile),
            "saved_plan": project_plan(saved_plan, saved_profile) if saved_plan else None,
            "resulting_revisions": {
                "profile": (saved_profile or {}).get("revision", 0),
                "plan": (saved_plan or {}).get("revision", 0),
            },
            "preparation_state": preparation,
        }

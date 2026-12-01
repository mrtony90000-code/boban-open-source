"""Versioned, owner-bound post-live reports and explicit adoption transactions."""

from __future__ import annotations

import json
from uuid import uuid4

from .planning import fingerprint, plan_inputs
from .provenance import input_provenance
from .store import encode, now
from .workspace_reset import install_schema


class ReviewStore:
    def __init__(self, store):
        self.store = store
        with store.connection(True) as db:
            for statement in """
              CREATE TABLE IF NOT EXISTS live_reviews(
                owner TEXT NOT NULL, session_id TEXT NOT NULL, id TEXT NOT NULL,
                version INTEGER NOT NULL, request_id TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(owner,id), UNIQUE(owner,session_id,version),
                UNIQUE(owner,session_id,request_id));
              CREATE TABLE IF NOT EXISTS review_applications(
                owner TEXT NOT NULL, session_id TEXT NOT NULL, kind TEXT NOT NULL,
                request_id TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(owner,session_id,kind,request_id));
            """.split(";"):
                if statement.strip():
                    db.execute(statement)
            install_schema(db)

    @staticmethod
    def _save(db, owner, value):
        db.execute(
            "UPDATE live_reviews SET payload=? WHERE owner=? AND id=?",
            (encode(value), owner, value["id"]),
        )

    def get(self, owner, sid, review_id=None):
        with self.store.connection() as db:
            if review_id:
                row = db.execute(
                    "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? AND id=?",
                    (owner, sid, review_id),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? "
                    "ORDER BY version DESC LIMIT 1",
                    (owner, sid),
                ).fetchone()
            return json.loads(row[0]) if row else None

    def versions(self, owner, sid):
        with self.store.connection() as db:
            return [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? "
                    "ORDER BY version DESC",
                    (owner, sid),
                )
            ]

    def recover(self, owner):
        with self.store.connection(True) as db:
            for row in db.execute(
                "SELECT owner,payload FROM live_reviews WHERE owner=?", (owner,)
            ).fetchall():
                value = json.loads(row[1])
                if value["status"] in {"pending", "running"}:
                    value.update(status="cancelled", error="service_restart", finished_at=now())
                    self._save(db, row[0], value)

    def create(
        self, owner, sid, account_id, request_id, snapshot, metrics=None, frozen_transcripts=None
    ):
        with self.store.connection(True) as db:
            rows = db.execute(
                "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? "
                "ORDER BY version DESC",
                (owner, sid),
            ).fetchall()
            previous = [json.loads(row[0]) for row in rows]
            same = next((v for v in previous if v["request_id"] == request_id), None)
            if same:
                return same, False
            running = next((v for v in previous if v["status"] in {"pending", "running"}), None)
            if running:
                return running, False
            value = dict(
                id=uuid4().hex,
                session_id=sid,
                account_id=account_id,
                request_id=request_id,
                version=len(previous) + 1,
                status="pending",
                created_at=now(),
                started_at=None,
                finished_at=None,
                input_fingerprint=fingerprint(snapshot),
                snapshot=snapshot,
                metrics=metrics if metrics is not None else snapshot.get("metrics", {}),
                frozen_transcripts=frozen_transcripts or snapshot.get("transcripts", []),
                coverage=snapshot["coverage"],
                result=None,
                attempts=[],
                usage={},
                trace=[],
                error=None,
            )
            db.execute(
                "INSERT INTO live_reviews VALUES(?,?,?,?,?,?)",
                (owner, sid, value["id"], value["version"], request_id, encode(value)),
            )
            return value, True

    def running(self, owner, sid, rid):
        value = self.get(owner, sid, rid)
        return bool(value and value["status"] in {"pending", "running"})

    def start(self, owner, sid, rid):
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? AND id=?",
                (owner, sid, rid),
            ).fetchone()
            if row:
                value = json.loads(row[0])
                if value["status"] == "pending":
                    value.update(status="running", started_at=now())
                    self._save(db, owner, value)
                    return True
        return False

    def reserve(self, owner, sid, rid, attempt, limits):
        with self.store.connection(True) as db:
            values = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM live_reviews WHERE owner=? AND session_id=?", (owner, sid)
                )
            ]
            value = next((v for v in values if v["id"] == rid), None)
            if not value or value["status"] != "running":
                raise ValueError("review_cancelled")
            requests = sum(len(v.get("attempts", [])) for v in values)
            charged = sum(
                v.get("usage", {}).get("total_tokens", 0)
                + v.get(
                    "unknown_reserved_tokens",
                    sum(a["reserved_tokens"] for a in v.get("attempts", [])),
                )
                for v in values
            )
            units = int(
                attempt.get(
                    "reservation_units",
                    attempt.get("input_chars", 0) + attempt.get("max_output_tokens", 0),
                )
            )
            if (
                units <= 0
                or requests >= limits["session_max_requests"]
                or charged + units > limits["session_max_tokens"]
            ):
                raise ValueError("review_session_budget")
            value["attempts"].append(dict(reserved_tokens=units, at=now()))
            value["unknown_reserved_tokens"] = value.get("unknown_reserved_tokens", 0) + units
            self._save(db, owner, value)

    def complete(
        self,
        owner,
        sid,
        rid,
        *,
        status,
        result=None,
        usage=None,
        trace=None,
        coverage=None,
        error=None,
    ):
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? AND id=?",
                (owner, sid, rid),
            ).fetchone()
            if not row:
                return
            value = json.loads(row[0])
            usage = dict(usage or value.get("usage", {}))
            attempts = value.get("attempts", [])
            known = max(0, len(attempts) - int(usage.get("unknown_usage_requests", len(attempts))))
            retained = sum(a["reserved_tokens"] for a in attempts) - sum(
                sorted(a["reserved_tokens"] for a in attempts)[:known]
            )
            value.update(
                usage=usage, unknown_reserved_tokens=retained, trace=trace or [], finished_at=now()
            )
            # A late model result after cancel cannot turn a cancelled report into success.
            if value["status"] in {"pending", "running"}:
                value.update(status=status, result=result, error=error)
                if coverage:
                    value["coverage"] = {**value["coverage"], **coverage}
            self._save(db, owner, value)

    def record_response(self, owner, sid, rid, response):
        """Keep provider usage even if cancellation happens after a response arrives."""
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? AND id=?",
                (owner, sid, rid),
            ).fetchone()
            if not row:
                return
            value = json.loads(row[0])
            attempt = response["attempt"] - 1
            if not 0 <= attempt < len(value.get("attempts", [])):
                return
            value["attempts"][attempt]["response_received"] = True
            value["attempts"][attempt]["usage"] = response.get("usage")
            reported = [a.get("usage") for a in value["attempts"] if a.get("usage")]
            value["usage"] = {
                "requests": len(value["attempts"]),
                "total_tokens": sum(u["total_tokens"] for u in reported),
                "prompt_tokens": sum(u["prompt_tokens"] for u in reported),
                "completion_tokens": sum(u["completion_tokens"] for u in reported),
                "unknown_usage_requests": len(value["attempts"]) - len(reported),
            }
            value["unknown_reserved_tokens"] = sum(
                a["reserved_tokens"] for a in value["attempts"] if not a.get("usage")
            )
            self._save(db, owner, value)

    def cancel(self, owner, sid, rid, reason="user_cancelled"):
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? AND id=?",
                (owner, sid, rid),
            ).fetchone()
            if not row:
                return False
            value = json.loads(row[0])
            if value["status"] in {"pending", "running"}:
                value.update(status="cancelled", finished_at=now(), error=reason)
                self._save(db, owner, value)
            return True

    def apply(self, owner, sid, request, *, kind):
        """One writer lock spans idempotence, report ownership, revision check and adoption."""
        with self.store.connection(True) as db:
            previous = db.execute(
                "SELECT payload FROM review_applications WHERE owner=? AND session_id=? "
                "AND kind=? AND request_id=?",
                (owner, sid, kind, request.request_id),
            ).fetchone()
            if previous:
                application = json.loads(previous[0])
                if application["request_fingerprint"] != fingerprint(request.model_dump()):
                    raise ValueError("idempotency_mismatch")
                row = db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                    (owner, "persona" if kind == "profile" else kind, application["account_id"]),
                ).fetchone()
                return json.loads(row[0]), application
            row = db.execute(
                "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? AND id=?",
                (owner, sid, request.review_id),
            ).fetchone()
            if not row:
                raise ValueError("review_not_found")
            review = json.loads(row[0])
            if review["version"] != request.expected_review_version:
                raise ValueError("revision_conflict")
            if review["status"] not in {"succeeded", "partial"} or not review.get("result"):
                raise ValueError("review_not_ready")
            key = review["account_id"]
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, "persona" if kind == "profile" else kind, key),
            ).fetchone()
            if not row:
                raise ValueError("preparation_missing")
            value = json.loads(row[0])
            expected = (
                request.expected_plan_revision
                if kind == "plan"
                else request.expected_profile_revision
            )
            if value["revision"] != expected:
                raise ValueError("revision_conflict")
            available = {
                item["id"]: item
                for item in review["result"][
                    "improvements" if kind == "plan" else "profile_suggestions"
                ]
            }
            if len({item.id for item in request.items}) != len(request.items) or any(
                item.id not in available or not item.text.strip() for item in request.items
            ):
                raise ValueError("review_selection_invalid")
            adopted_text = {}
            for row in db.execute(
                "SELECT payload FROM review_applications WHERE owner=? AND session_id=? AND kind=?",
                (owner, sid, kind),
            ):
                receipt = json.loads(row[0])
                for selected in receipt.get("items", []):
                    adopted_text.setdefault(
                        (receipt["review_id"], selected["id"]), selected["text"]
                    )
            for item in request.items:
                old_text = adopted_text.get((review["id"], item.id))
                if old_text is not None and old_text != item.text.strip():
                    raise ValueError("review_action_already_applied")
            changed = False
            if kind == "plan":
                before = fingerprint(plan_inputs(value))
                focuses = list(value.get("review_focuses", []))
                adopted = set(adopted_text) | {
                    (f["source_review_id"], f["improvement_id"]) for f in focuses
                }
                for item in request.items:
                    if (review["id"], item.id) in adopted:
                        continue
                    source = available[item.id]
                    focuses.append(
                        dict(
                            id=uuid4().hex,
                            text=item.text.strip(),
                            original_text=source["text"],
                            # For the prep page / assistant card 「来自上场复盘」 (B1 / H):
                            # short title, why, and which session it came from.
                            title=str(source.get("title") or "")[:40] or None,
                            basis=str(source.get("basis") or "")[:160] or None,
                            source_session_started_at=(review.get("snapshot") or {})
                            .get("session", {})
                            .get("started_at"),
                            source_review_id=review["id"],
                            source_session_id=sid,
                            improvement_id=item.id,
                            applied_at=now(),
                        )
                    )
                    changed = True
                if len(focuses) > 30:
                    raise ValueError("review_focus_limit")
                value["review_focuses"] = focuses
                if fingerprint(plan_inputs(value)) != before:
                    had_opening = bool(value.get("opening")) or value.get(
                        "opening_state", ""
                    ).startswith("invalidated")
                    value.update(
                        opening=None,
                        opening_state="invalidated_inputs" if had_opening else "not_generated",
                    )
            else:
                from .persona.schema import LIVE_UPDATE_SLOTS, Entry
                from .persona.store import validate_entries

                if not value.get("persona_revision"):
                    raise ValueError("persona_not_confirmed")
                entries = list(value.get("entries", []))
                evidence = {
                    e.get("id"): e
                    for e in review.get("snapshot", {}).get("events", [])
                    + review.get("frozen_transcripts", [])
                }
                for selected in request.items:
                    if (review["id"], selected.id) in adopted_text:
                        continue
                    proposal = available[selected.id]
                    if proposal["slot"] not in LIVE_UPDATE_SLOTS:
                        raise ValueError("review_persona_slot_invalid")
                    op = proposal.get("op", "add")
                    entry_id = (
                        proposal.get("entry_id") or "live-" + review["id"][:12] + "-" + selected.id
                    )
                    existing = next((e for e in entries if e["id"] == entry_id), None)
                    if op in {"update", "delete"} and not existing:
                        raise ValueError("persona_entry_not_found")
                    if op == "add" and existing:
                        raise ValueError("persona_entry_exists")
                    if existing and (
                        existing.get("slot") not in LIVE_UPDATE_SLOTS
                        or (existing.get("module"), existing.get("slot"))
                        != (proposal["module"], proposal["slot"])
                    ):
                        raise ValueError("review_persona_target_mismatch")
                    if existing and (
                        existing.get("origin") == "streamer" or entry_id.startswith("system-")
                    ):
                        raise ValueError("review_streamer_entry_protected")
                    text = selected.text.strip()
                    if op == "delete":
                        entry = {**existing, "status": "rejected", "origin": "streamer"}
                    else:
                        entry = Entry(
                            id=entry_id,
                            module=proposal["module"],
                            slot=proposal["slot"],
                            value=text,
                            evidence_ids=proposal["evidence_ids"],
                            origin="live_session" if text == proposal["value"] else "streamer",
                            status="confirmed",
                            # Live-session text is the streamer's real on-air wording.
                            form="quote" if text == proposal["value"] else "observed",
                        ).model_dump()
                    entries = [e for e in entries if e["id"] != entry_id] + [entry]
                    citation_refs = []
                    for ref in proposal["evidence_ids"]:
                        raw = evidence.get(ref)
                        if raw is None:
                            row = db.execute(
                                "SELECT payload FROM live_events WHERE owner=? AND session_id=? AND json_extract(payload,'$.id')=?",
                                (owner, sid, ref),
                            ).fetchone()
                            raw = json.loads(row[0]) if row else None
                        if raw is None:
                            raise ValueError("review_evidence_missing")
                        citation = {
                            "kind": "live_session",
                            "session_id": sid,
                            "review_id": review["id"],
                            "text": raw.get("text", ""),
                            "received_at": raw.get("received_at"),
                            "speaker_verified": False,
                        }
                        citations = value.setdefault("citations", {})
                        target_ref = ref
                        if ref in citations and citations[ref] != citation:
                            target_ref = ref + "@" + fingerprint(citation)[:16]
                        citations[target_ref] = citation
                        citation_refs.append(target_ref)
                    if op != "delete":
                        entry["evidence_ids"] = citation_refs
                    changed = True
                # the operating goal is optional; adopting a review item never needs it.
                validate_entries(entries)
                value["entries"] = entries
                if changed:
                    value["persona_revision"] = value["revision"] + 1
            if changed:
                if kind == "profile":
                    value["input_provenance"] = input_provenance(
                        value, {"source": "user_confirmed"}
                    )
                    value["source"] = "user_confirmed"
                value.update(revision=value["revision"] + 1, updated_at=now())
                db.execute(
                    "UPDATE documents SET payload=? WHERE owner=? AND kind=? AND id=?",
                    (encode(value), owner, "persona" if kind == "profile" else kind, key),
                )
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?)",
                    (
                        owner,
                        "persona" if kind == "profile" else kind,
                        key,
                        value["revision"],
                        encode(value),
                    ),
                )
            application = dict(
                id=uuid4().hex,
                account_id=key,
                review_id=review["id"],
                session_id=sid,
                request_id=request.request_id,
                request_fingerprint=fingerprint(request.model_dump()),
                kind=kind,
                revision=value["revision"],
                changed=changed,
                already_applied=not changed,
                items=[item.model_dump() for item in request.items],
                created_at=now(),
            )
            db.execute(
                "INSERT INTO review_applications VALUES(?,?,?,?,?)",
                (owner, sid, kind, request.request_id, encode(application)),
            )
            return value, application


def carryover(store, owner, account_id, limit=10):
    """What the streamer carried from past reviews into the next session (read-only, no model).

    For the prep page and the assistant (H). Newest first:
    ``[{id, title, text, basis, from_session_id, from_session_started_at, applied_at, edited}]``;
    ``title`` / ``basis`` / ``from_session_started_at`` are None on items applied before
    (batch 4). ``text`` is what the streamer kept (possibly edited)."""
    plan = store.get(owner, "plan", account_id) or {}
    items = [x for x in plan.get("review_focuses") or [] if isinstance(x, dict) and x.get("text")]
    items.sort(key=lambda x: str(x.get("applied_at") or ""), reverse=True)
    return [
        dict(
            id=x.get("id"),
            title=x.get("title"),
            text=str(x["text"]).strip(),
            basis=x.get("basis"),
            from_session_id=x.get("source_session_id"),
            from_session_started_at=x.get("source_session_started_at"),
            applied_at=x.get("applied_at"),
            edited=bool(x.get("edited_at")),
        )
        for x in items[:limit]
    ]

"""Account scoped, append-only observation log for bounded live sessions."""

import json
from uuid import uuid4

from .prelive_dialogue import DialogueError
from .prelive_dialogue_controller import consume_cycle
from .store import encode, now
from .workspace_reset import check_lease, install_schema


def live_takes_plan(value):
    """Whether this live takes a session plan made after its start (attach_plan): an active
    session in no-plan mode on a confirmed portrait (no draft or pending snapshot). The prep
    page says 「同步后约 20 秒用上」 by the same rule."""
    profile = (value or {}).get("profile_snapshot") or {}
    return bool(
        (value or {}).get("status") in {"connecting", "running", "reconnecting"}
        and value.get("plan_mode") == "none"
        and profile.get("persona_revision")
        and not profile.get("draft_snapshot")
        and not profile.get("profile_pending")
    )


class LiveStore:
    def __init__(self, store):
        self.store = store
        with store.connection(True) as db:
            for statement in """
              CREATE TABLE IF NOT EXISTS live_sessions(
                owner TEXT NOT NULL,id TEXT NOT NULL,account_id TEXT NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(owner,id));
              CREATE TABLE IF NOT EXISTS live_events(
                owner TEXT NOT NULL,session_id TEXT NOT NULL,seq INTEGER NOT NULL,
                dedup_key TEXT NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(owner,session_id,seq),UNIQUE(owner,session_id,dedup_key));
              CREATE TABLE IF NOT EXISTS live_transcripts(
                owner TEXT NOT NULL,session_id TEXT NOT NULL,piece_id TEXT NOT NULL,
                payload TEXT NOT NULL,PRIMARY KEY(owner,session_id,piece_id));
              CREATE TABLE IF NOT EXISTS live_audio_assets(
                owner TEXT NOT NULL,session_id TEXT NOT NULL,epoch INTEGER NOT NULL,
                piece_id TEXT NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(owner,session_id,epoch,piece_id));
            """.split(";"):
                if statement.strip():
                    db.execute(statement)
            install_schema(db)

    def start_attempt(self, owner, account, *, client_id=None, client_at=None):
        """Record a server handling attempt before resolution; no start deduplication."""
        lease = check_lease(self.store)
        if lease.owner != owner:
            raise ValueError("live_diagnostic_owner_mismatch")
        created = now()
        value = {
            "id": uuid4().hex,
            "server_attempt_id": None,
            "client_start_attempt_id": client_id,
            "account_id": account,
            "workspace_epoch": lease.epoch,
            "session_id": None,
            "capture_epoch": None,
            "created_at": created,
            "server_received_at": created,
            "client_click_at": client_at,
            "client_time_missing": client_at is None,
            "status": "starting",
            "events": [],
            "omitted_count": 0,
            "current_stage": "start",
            "first_error": None,
            "stopped_at": None,
            "stop_reason": None,
            "stop_initiator": None,
            "_client_highwater": 0,
            "_client_streams": {},
        }
        value["server_attempt_id"] = value["id"]
        with self.store.connection(True) as db:
            db.execute(
                "INSERT INTO documents VALUES(?,?,?,?)",
                (owner, "live-start-attempt", value["id"], encode(value)),
            )
        self.diagnostic_append(
            owner,
            value["id"],
            [
                {
                    "stage": "start",
                    "event": "start_received",
                    "status": "starting",
                    **({"client_at": client_at} if client_at else {}),
                }
            ],
            origin="server",
        )
        return value["id"]

    def attempt_update(self, owner, attempt_id, **fields):
        lease = check_lease(self.store)
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, "live-start-attempt", attempt_id),
            ).fetchone()
            if not row:
                return False
            value = json.loads(row[0])
            if value["workspace_epoch"] != lease.epoch or lease.owner != owner:
                return False
            value.update(
                {k: v for k, v in fields.items() if k in {"session_id", "capture_epoch", "status"}}
            )
            db.execute(
                "UPDATE documents SET payload=? WHERE owner=? AND kind=? AND id=?",
                (encode(value), owner, "live-start-attempt", attempt_id),
            )
            return True

    def diagnostic_append(
        self, owner, attempt_id, events, *, origin, account=None, omitted_count=0
    ):
        from .live_diagnostics import normalize_event

        lease = check_lease(self.store)
        if origin not in {"server", "client"} or lease.owner != owner:
            raise ValueError("live_diagnostic_origin_invalid")
        if len(events) > 16 or len(encode(events).encode()) > 16 * 1024:
            raise ValueError("live_diagnostic_batch_limit")
        normalized = []
        for event in events:
            if len(encode(event).encode()) > 4096:
                raise ValueError("live_diagnostic_event_limit")
            item = normalize_event(event, origin=origin)
            if len(encode(item).encode()) > 4096:
                raise ValueError("live_diagnostic_event_limit")
            normalized.append(item)
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, "live-start-attempt", attempt_id),
            ).fetchone()
            if not row:
                raise ValueError("live_diagnostic_not_found")
            value = json.loads(row[0])
            if value["workspace_epoch"] != lease.epoch or (
                account and value["account_id"] != account
            ):
                raise ValueError("live_diagnostic_not_found")
            new_client_events = False
            for item in normalized:
                # A late capture cannot advance watermarks or replace current authority.
                if item.get("capture_epoch") not in (None, value.get("capture_epoch")):
                    continue
                if origin == "client":
                    seq = item.pop("client_seq", None)
                    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
                        raise ValueError("live_diagnostic_sequence_invalid")
                    stream = item.pop("client_stream_id", None)
                    streams = value.setdefault("_client_streams", {})
                    if stream is not None and stream not in streams and len(streams) >= 16:
                        value["omitted_count"] += 1
                        continue
                    highwater = (
                        streams.get(stream, 0) if stream else value.get("_client_highwater", 0)
                    )
                    if seq <= highwater:
                        continue
                    if stream:
                        streams[stream] = seq
                    else:
                        value["_client_highwater"] = seq
                    new_client_events = True
                observed_at = now()
                if origin == "server":
                    value["current_stage"] = item["stage"]
                    if item.get("primary") and value.get("first_error") is None:
                        value["first_error"] = {**item, "server_at": observed_at}
                    if item["event"] in {"stop_requested", "stopped"}:
                        value["status"] = item.get("status", value["status"])
                        value["stop_reason"] = item.get("reason_code")
                        value["stop_initiator"] = item.get("stop_initiator", "system")
                        value[
                            "stop_requested_at"
                            if item["event"] == "stop_requested"
                            else "stopped_at"
                        ] = observed_at
                if len(value["events"]) >= 256:
                    value["omitted_count"] += 1
                    continue
                value["events"].append(
                    {
                        **item,
                        "seq": len(value["events"]) + 1,
                        "origin": origin,
                        "server_at": observed_at,
                    }
                )
            if origin == "client" and new_client_events:
                value["omitted_count"] += omitted_count
            db.execute(
                "UPDATE documents SET payload=? WHERE owner=? AND kind=? AND id=?",
                (encode(value), owner, "live-start-attempt", attempt_id),
            )
            return True

    def diagnostics(self, owner, account, limit=20):
        lease = check_lease(self.store)
        if lease.owner != owner:
            raise ValueError("live_diagnostic_owner_mismatch")
        with self.store.connection() as db:
            rows = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? "
                "AND json_extract(payload,'$.account_id')=? "
                "AND json_extract(payload,'$.workspace_epoch')=? "
                "ORDER BY rowid DESC LIMIT ?",
                (owner, "live-start-attempt", account, lease.epoch, min(max(limit, 1), 20)),
            )
            items = [
                {
                    k: v
                    for k, v in json.loads(row[0]).items()
                    if k
                    not in {"_client_highwater", "_client_streams", "account_id", "workspace_epoch"}
                }
                for row in rows
            ]
        return {"schema_version": 1, "attempts": items}

    def get(self, owner, sid):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
            return json.loads(row[0]) if row else None

    def mutate_session(self, owner, sid, change, *, epoch=None, active=False):
        """Apply a session patch to the latest row under one writer transaction."""
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
            value = json.loads(row[0]) if row else None
            if value is None or (epoch is not None and value["epoch"] != epoch):
                return None
            if active and value["status"] not in {"connecting", "running", "reconnecting"}:
                return None
            change(value)
            db.execute(
                "UPDATE live_sessions SET payload=? WHERE owner=? AND id=?",
                (encode(value), owner, sid),
            )
            return value

    def latest(self, owner, account):
        with self.store.connection() as db:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND account_id=? "
                "ORDER BY rowid DESC LIMIT 1",
                (owner, account),
            ).fetchone()
            return json.loads(row[0]) if row else None

    def save(self, owner, value):
        with self.store.connection(True) as db:
            db.execute(
                "INSERT INTO live_sessions VALUES (?,?,?,?) ON CONFLICT(owner,id) "
                "DO UPDATE SET payload=excluded.payload",
                (owner, value["id"], value["account_id"], encode(value)),
            )

    def create_prepared(self, owner, account, selected_id, build):
        """Validate current input versions and freeze them under one writer lock."""
        with self.store.connection(True) as db:
            state, prepared = self.store.preparation_in_transaction(db, owner, account, selected_id)
            if state["status"] != "ready":
                return state, None
            value = build(prepared)
            context = prepared.get("plan_snapshot", {}).get("prelive_context")
            if context is not None:
                if context.get("version") != 2 or not context.get("preparation_scope_id"):
                    raise DialogueError("prelive_provenance_invalid")
                lease = check_lease(self.store)
                consume_cycle(
                    db,
                    owner,
                    account,
                    lease.epoch,
                    context["preparation_scope_id"],
                    prepared["id"],
                    value["id"],
                )
            db.execute(
                "INSERT INTO live_sessions VALUES (?,?,?,?)",
                (owner, value["id"], account, encode(value)),
            )
            return state, value

    def create_optional(
        self, owner, account, build, allow_draft=False, allow_pending=False, use_plan=True
    ):
        """Start without the legacy readiness gate: only a confirmed persona is required.

        With allow_draft (setting live_draft_profile_enabled, default off) an unconfirmed
        AI draft persona is frozen instead, marked draft_snapshot for the page to flag.
        With allow_pending (setting live_pending_profile_enabled, default on, D8) a streamer
        with no portrait in effect yet starts from pending_snapshot, marked profile_pending.

        A confirmed, unused prelive-ops session plan bound to the current plan revision is
        frozen into the snapshot and consumed in the same writer transaction (one plan, one
        live). Otherwise the session runs in no-plan mode. Returns (reason, value).
        With use_plan=False (AI advice is off) the plan is neither frozen nor
        consumed; it stays usable for the next live once advice is back.
        """
        from .planning import project_plan
        from .prelive_ops import BINDING_KIND, usable_session_plan

        with self.store.connection(True) as db:
            records = {
                row["kind"]: json.loads(row["payload"])
                for row in db.execute(
                    "SELECT CASE WHEN kind='persona' THEN 'profile' ELSE kind END AS kind,payload "
                    "FROM documents WHERE owner=? AND id=? "
                    "AND kind IN ('account','persona','plan')",
                    (owner, account),
                )
            }
            if "account" not in records:
                raise ValueError("account_not_found")
            profile = records.get("profile")
            if not (profile and profile.get("persona_revision")):
                from .persona.projections import draft_snapshot, pending_snapshot

                stored = profile
                profile = draft_snapshot(stored) if allow_draft else None
                if not profile and allow_pending:
                    # D8: on air before the first portrait — start now, switch when it is ready.
                    profile = pending_snapshot(stored, account)
                if not profile:
                    return "profile_not_confirmed", None
            elif allow_draft:
                from .persona.projections import with_live_drafts

                # Live portrait drafts from the last companion session are used before review.
                profile = with_live_drafts(profile, profile)
            plan = records.get("plan")
            # A draft-persona start never consumes a session plan: any confirmed plan was
            # made against a confirmed persona, not this draft (one plan, one live).
            session_plan = (
                None
                if not use_plan or profile.get("draft_snapshot") or profile.get("profile_pending")
                else usable_session_plan(plan)
            )
            binding = None
            if session_plan:
                row = db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                    (owner, BINDING_KIND, session_plan["ops_session_id"]),
                ).fetchone()
                binding = json.loads(row[0]) if row else None
                if binding and binding.get("used_live_session_id"):
                    session_plan = None
            if session_plan:
                plan = {k: v for k, v in plan.items() if k != "prelive_context"}  # R6 scope unused
            snapshot = (
                project_plan(plan, profile)
                if session_plan
                else {
                    "plan_mode": "none",
                    "account_id": account,
                    "revision": (plan or {}).get("revision", 0),
                    "segments": [],
                }
            )
            value = build(profile, snapshot)
            if session_plan:
                used = {
                    "id": session_plan["ops_session_id"],
                    "account_id": account,
                    "used_live_session_id": value["id"],
                    "plan_revision": plan["revision"],
                    "used_at": now(),
                    "revision": ((binding or {}).get("revision") or 0) + 1,
                }
                db.execute(
                    "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
                    "DO UPDATE SET payload=excluded.payload",
                    (owner, BINDING_KIND, used["id"], encode(used)),
                )
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?)",
                    (owner, BINDING_KIND, used["id"], used["revision"], encode(used)),
                )
            db.execute(
                "INSERT INTO live_sessions VALUES (?,?,?,?)",
                (owner, value["id"], account, encode(value)),
            )
            return "ready", value

    def attach_plan(self, owner, sid, *, takeover=False):
        """今晚卡: bind the plan made after the start to a live that began with none.

        One writer transaction, the same rules as create_optional: only an active session in
        no-plan mode on a confirmed portrait, and only a confirmed session plan bound to the
        current plan revision. One plan, one live — except a restart of the same account on the
        same day, which takes over tonight's plan: always for an automatic plan, and for the
        streamer's own with takeover=True (the caller checked the day).
        A live that ended before its automatic plan came still consumes it (bound, live left
        as it is), so no later live picks up a plan the streamer never confirmed.
        Returns the new value or None.
        """
        from .planning import project_plan
        from .prelive_ops import BINDING_KIND, usable_session_plan

        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT account_id,payload FROM live_sessions WHERE owner=? AND id=?",
                (owner, sid),
            ).fetchone()
            if not row:
                return None
            value = json.loads(row["payload"])
            found = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='plan' AND id=?",
                (owner, row["account_id"]),
            ).fetchone()
            plan = json.loads(found[0]) if found else None
            # a plan counts for the day this live started on
            session_plan = usable_session_plan(
                plan, value.get("started_at") or value.get("created_at")
            )
            if not session_plan:
                return None
            bound = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, BINDING_KIND, session_plan["ops_session_id"]),
            ).fetchone()
            binding = json.loads(bound[0]) if bound else None
            used_by = (binding or {}).get("used_live_session_id")
            auto = session_plan.get("auto_for_live")
            if used_by and used_by != sid and not (auto or takeover):
                return None
            profile = value.get("profile_snapshot") or {}
            takes_plan = live_takes_plan(value)
            if not takes_plan and not (auto == sid and not used_by):
                return None
            used = {
                "id": session_plan["ops_session_id"],
                "account_id": row["account_id"],
                "used_live_session_id": sid,
                "plan_revision": plan["revision"],
                "used_at": now(),
                "revision": ((binding or {}).get("revision") or 0) + 1,
            }
            db.execute(
                "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
                "DO UPDATE SET payload=excluded.payload",
                (owner, BINDING_KIND, used["id"], encode(used)),
            )
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?)",
                (owner, BINDING_KIND, used["id"], used["revision"], encode(used)),
            )
            if not takes_plan:
                return None  # consumed by the live it was made for, which has ended
            plan = {k: v for k, v in plan.items() if k != "prelive_context"}
            value["plan_snapshot"] = project_plan(plan, profile)
            value["plan_mode"] = "session_plan"
            value["plan_auto"] = bool(auto)
            value["plan_attached_at"] = now()
            db.execute(
                "UPDATE live_sessions SET payload=? WHERE owner=? AND id=?",
                (encode(value), owner, sid),
            )
            return value

    def upgrade_profile(self, owner, sid):
        """Swap a pending/draft snapshot for the portrait once it has taken effect (D8).

        One writer transaction: only an active session still on a snapshot without a
        persona_revision is changed, so a racing second call is a no-op. Returns the new
        session value, or None when nothing changed.
        """
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT account_id,payload FROM live_sessions WHERE owner=? AND id=?",
                (owner, sid),
            ).fetchone()
            if not row:
                return None
            value = json.loads(row["payload"])
            snapshot = value.get("profile_snapshot") or {}
            if (
                value.get("status") not in {"connecting", "running", "reconnecting"}
                or snapshot.get("persona_revision")
                or not (snapshot.get("profile_pending") or snapshot.get("draft_snapshot"))
            ):
                return None
            found = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='persona' AND id=?",
                (owner, row["account_id"]),
            ).fetchone()
            persona = json.loads(found[0]) if found else None
            if not (persona and persona.get("persona_revision")):
                return None
            value["profile_snapshot"] = persona
            value["profile_upgraded_from"] = (
                "pending" if snapshot.get("profile_pending") else "draft"
            )
            value["profile_upgraded_at"] = now()
            value["profile_pending"] = False
            value["profile_draft"] = False
            db.execute(
                "UPDATE live_sessions SET payload=? WHERE owner=? AND id=?",
                (encode(value), owner, sid),
            )
            return value

    def release_plan(self, owner, sid, reason):
        """Give a session plan back when its live failed early (it was never really used)."""
        from .prelive_ops import BINDING_KIND

        with self.store.connection(True) as db:
            for row in db.execute(
                "SELECT id,payload FROM documents WHERE owner=? AND kind=?", (owner, BINDING_KIND)
            ).fetchall():
                binding = json.loads(row[1])
                if binding.get("used_live_session_id") != sid:
                    continue
                released = {
                    **binding,
                    "used_live_session_id": None,
                    "released": {"live_session_id": sid, "reason": reason, "at": now()},
                    "revision": (binding.get("revision") or 0) + 1,
                }
                db.execute(
                    "UPDATE documents SET payload=? WHERE owner=? AND kind=? AND id=?",
                    (encode(released), owner, BINDING_KIND, row[0]),
                )
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?)",
                    (owner, BINDING_KIND, row[0], released["revision"], encode(released)),
                )
                return True
        return False

    def recover(self, owner, *, sids=None, keep=(), reason="service_restart"):
        """Mark unfinished sessions interrupted after a restart.

        P2 (live workers): ``keep`` are sessions a worker process still runs (the controller
        restarted alone); ``sids`` limits this to the sessions of a worker that went away.
        """
        lease = check_lease(self.store)
        keep = frozenset(keep)
        with self.store.connection(True) as db:
            rows = db.execute(
                "SELECT owner,id,payload FROM live_sessions WHERE owner=?", (owner,)
            ).fetchall()
            for owner, sid, payload in rows:
                if sid in keep or (sids is not None and sid not in sids):
                    continue
                value = json.loads(payload)
                if value["status"] in {"connecting", "running", "reconnecting", "stopping"}:
                    value.update(status="interrupted", stopped_at=now(), stop_reason=reason)
                    for branch in value["connections"].values():
                        branch.update(status="stopped", message="服务重启，需手动重新开始。")
                    for transcript_row in db.execute(
                        "SELECT piece_id,payload FROM live_transcripts "
                        "WHERE owner=? AND session_id=?",
                        (owner, sid),
                    ).fetchall():
                        item = json.loads(transcript_row[1])
                        if not item.get("is_final"):
                            # B-5: a rewrite gets the next transcript change number too.
                            value["transcript_seq"] = value.get("transcript_seq", 0) + 1
                            item.update(
                                kind="asr_incomplete",
                                reason=reason,
                                final_status="unfinished",
                                tseq=value["transcript_seq"],
                            )
                            db.execute(
                                "UPDATE live_transcripts SET payload=? "
                                "WHERE owner=? AND session_id=? AND piece_id=?",
                                (encode(item), owner, sid, transcript_row[0]),
                            )
                    db.execute(
                        "UPDATE live_sessions SET payload=? WHERE owner=? AND id=?",
                        (encode(value), owner, sid),
                    )
            attempts = [
                row[0]
                for row in db.execute(
                    "SELECT id,json_extract(payload,'$.session_id') FROM documents "
                    "WHERE owner=? AND kind='live-start-attempt' "
                    "AND json_extract(payload,'$.workspace_epoch')=? AND "
                    "json_extract(payload,'$.status') IN "
                    "('starting','connecting','running','reconnecting','stopping')",
                    (owner, lease.epoch),
                )
                if row[1] not in keep and (sids is None or row[1] in sids)
            ]
        for attempt in attempts:
            self.diagnostic_append(
                owner,
                attempt,
                [
                    {
                        "stage": "session",
                        "event": "stopped",
                        "status": "interrupted",
                        "reason_code": reason,
                        "stop_initiator": "system",
                    }
                ],
                origin="server",
            )

    def append(self, owner, sid, epoch, item, *, limit=50000):
        """Reject old generations before writing; dedup spans reconnects of one logical room."""
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
            value = json.loads(row[0]) if row else None
            if (
                not value
                or value["epoch"] != epoch
                or value["status"] not in {"connecting", "running", "reconnecting"}
            ):
                return None
            seq = value.get("cursor", 0) + 1
            if value.get("continuous") is not True and seq > limit:
                raise ValueError("live_event_limit")
            item = {**item, "epoch": epoch, "seq": seq, "id": f"{sid}:{seq}", "received_at": now()}
            key = item.pop("dedup_key", None) or f"local:{seq}"
            encoded = encode(item)
            if len(encoded.encode()) > 16000:
                raise ValueError("live_event_size_limit")
            result = db.execute(
                "INSERT OR IGNORE INTO live_events VALUES (?,?,?,?,?)",
                (owner, sid, seq, key, encoded),
            )
            if not result.rowcount:
                value["duplicates"] = value.get("duplicates", 0) + 1
                db.execute(
                    "UPDATE live_sessions SET payload=? WHERE owner=? AND id=?",
                    (encode(value), owner, sid),
                )
                return None
            value["cursor"] = seq
            value["received_count"] = value.get("received_count", 0) + 1
            kind = item.get("kind", "unknown")
            value["counts"][kind] = value["counts"].get(kind, 0) + 1
            value["last_event_at"] = item["received_at"]
            if kind == "pk_state" and isinstance(item.get("pk"), dict):
                # Current PK / 连麦 state for the live page and for a later reconnect.
                value["pk"] = {**item["pk"], "at": item["received_at"]}
            if kind in {"asr_partial", "asr_final", "asr_incomplete"}:
                piece = f"{epoch}:{item.get('piece_id', item.get('segment_id', 'unknown'))}"
                old = db.execute(
                    "SELECT payload FROM live_transcripts "
                    "WHERE owner=? AND session_id=? AND piece_id=?",
                    (owner, sid, piece),
                ).fetchone()
                old = json.loads(old[0]) if old else None
                if not old or (
                    not old.get("is_final")
                    and (
                        item.get("is_final")
                        # A failed formal transcript ends the piece whatever its revision
                        # (capacity / cancelled preview emit revision 1); a partial never
                        # replaces it. Its speaker / PK fields must reach the transcript.
                        or (
                            kind == "asr_incomplete"
                            and (
                                old.get("kind") != "asr_incomplete"
                                # marked unfinished at a stop / window end: the real
                                # failure event still brings its speaker / PK fields
                                or old.get("final_status") == "unfinished"
                            )
                        )
                        or (
                            item.get("revision", 0) > old.get("revision", 0)
                            and old.get("kind") != "asr_incomplete"
                        )
                    )
                ):
                    if kind == "asr_incomplete" and old and not item.get("text"):
                        item["text"] = old.get("text", "")
                    # B-5: per-session transcript change counter (the page's transcript
                    # cursor); every insert or rewrite of a piece gets the next value.
                    tseq = value["transcript_seq"] = value.get("transcript_seq", 0) + 1
                    db.execute(
                        "INSERT INTO live_transcripts VALUES (?,?,?,?) "
                        "ON CONFLICT(owner,session_id,piece_id) "
                        "DO UPDATE SET payload=excluded.payload",
                        (owner, sid, piece, encode({**item, "piece_id": piece, "tseq": tseq})),
                    )
            db.execute(
                "UPDATE live_sessions SET payload=? WHERE owner=? AND id=?",
                (encode(value), owner, sid),
            )
            return item

    def page(self, owner, sid, after=0, limit=300):
        from .live_gifts import attribute, session_host_uid

        with self.store.connection() as db:
            rows = db.execute(
                "SELECT payload FROM live_events WHERE owner=? AND session_id=? AND seq>? "
                "ORDER BY seq LIMIT ?",
                (owner, sid, after, limit),
            ).fetchall()
            host = session_host_uid(db, owner, sid) if rows else None
            # Gift rows stored before that the PK opponent received read as
            # ``peer_gift`` (the stored rows are not changed).
            return [attribute(json.loads(row[0]), host) for row in rows]

    def transcripts(self, owner, sid, limit=None):
        with self.store.connection() as db:
            if limit is not None:
                rows = db.execute(
                    "SELECT payload FROM live_transcripts WHERE owner=? AND session_id=? "
                    "ORDER BY rowid DESC LIMIT ?",
                    (owner, sid, min(max(int(limit), 1), 200)),
                ).fetchall()
                return [json.loads(row[0]) for row in reversed(rows)]
            rows = db.execute(
                "SELECT payload FROM live_transcripts WHERE owner=? AND session_id=? "
                "ORDER BY rowid",
                (owner, sid),
            ).fetchall()
            return [json.loads(row[0]) for row in rows]

    def transcripts_since(self, owner, sid, after, limit=500, tseq_after=None):
        """B-5: transcript pieces changed after the page's cursor, at most ``limit``.

        With ``tseq_after`` (the transcript change counter the page last saw) every insert or
        rewrite has its own number, so nothing is skipped or sent twice, also when many pieces
        are rewritten at once. Without it (older pages) the event-seq based change seq is used;
        ``delta_seq`` marks a piece rewritten without a new event (mark_unfinished). Payloads
        carry ``_tseq`` for the cursor (live_channel.slim removes it)."""
        tseq = "coalesce(CAST(json_extract(payload,'$.tseq') AS INTEGER),0)"
        with self.store.connection() as db:
            if tseq_after is not None:
                rows = db.execute(
                    f"SELECT payload, {tseq} AS t FROM live_transcripts "
                    "WHERE owner=? AND session_id=? AND t>? ORDER BY t LIMIT ?",
                    (owner, sid, int(tseq_after), min(max(int(limit), 1), 500)),
                ).fetchall()
            else:
                rows = db.execute(
                    f"SELECT payload, t FROM (SELECT payload, {tseq} AS t, max("
                    "coalesce(CAST(json_extract(payload,'$.seq') AS INTEGER),0),"
                    "coalesce(CAST(json_extract(payload,'$.delta_seq') AS INTEGER),0))"
                    " AS changed FROM live_transcripts WHERE owner=? AND session_id=?) "
                    "WHERE changed>? ORDER BY changed LIMIT ?",
                    (owner, sid, int(after), min(max(int(limit), 1), 500)),
                ).fetchall()
            return [{**json.loads(row[0]), "_tseq": row[1]} for row in rows]

    def mark_unfinished(self, owner, sid, reason, *, epoch=None):
        """Filter before loading; at most 200 unfinished rows are held at a time."""
        with self.store.connection(True) as db:
            where = (
                "owner=? AND session_id=? "
                "AND coalesce(json_extract(payload,'$.is_final'),0)=0 "
                "AND coalesce(json_extract(payload,'$.kind'),'')!='asr_incomplete' "
            )
            parameters = [owner, sid]
            if epoch is not None:
                where += "AND json_extract(payload,'$.epoch')=? "
                parameters.append(epoch)
            after = 0
            # B-5: a lite poll fetches pieces changed after its cursor; a piece rewritten here
            # keeps its event seq, so it also gets ``delta_seq`` = the next event seq.
            session = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
            state = json.loads(session[0]) if session else None
            delta_seq = (state.get("cursor", 0) if state else 0) + 1
            counter = state.get("transcript_seq", 0) if state else None
            while True:
                rows = db.execute(
                    "SELECT rowid,piece_id,payload FROM live_transcripts WHERE "
                    + where
                    + "AND rowid>? ORDER BY rowid LIMIT 200",
                    (*parameters, after),
                ).fetchall()
                if not rows:
                    break
                for rowid, pid, payload in rows:
                    after = rowid
                    item = json.loads(payload)
                    item.update(
                        kind="asr_incomplete",
                        reason=reason,
                        final_status="unfinished",
                        completion_status="window_closed_before_formal_transcript"
                        if epoch is not None
                        else "stopped_before_formal_transcript",
                        delta_seq=delta_seq,
                    )
                    if counter is not None:
                        counter += 1
                        item["tseq"] = counter
                    db.execute(
                        "UPDATE live_transcripts SET payload=? "
                        "WHERE owner=? AND session_id=? AND piece_id=?",
                        (encode(item), owner, sid, pid),
                    )
            if state is not None and counter != state.get("transcript_seq", 0):
                state["transcript_seq"] = counter
                db.execute(
                    "UPDATE live_sessions SET payload=? WHERE owner=? AND id=?",
                    (encode(state), owner, sid),
                )

    def audio_saved(self, owner, sid, epoch, data):
        """Register a tail and its cumulative clock in one epoch-fenced transaction."""
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
            value = json.loads(row[0]) if row else None
            if not value or value["epoch"] != epoch:
                return False
            db.execute(
                "INSERT OR IGNORE INTO live_audio_assets VALUES (?,?,?,?,?)",
                (owner, sid, epoch, data["piece_id"], encode({**data, "epoch": epoch})),
            )
            saved = db.execute(
                "SELECT payload FROM live_audio_assets "
                "WHERE owner=? AND session_id=? AND epoch=? AND piece_id=?",
                (owner, sid, epoch, data["piece_id"]),
            ).fetchone()
            end = json.loads(saved[0]).get("audio_end_ms") if saved else None
            if value.get("continuous") is True and type(end) is int and end >= 0:
                value["audio_offset_ms"] = max(value.get("audio_offset_ms", 0), end)
                db.execute(
                    "UPDATE live_sessions SET payload=? WHERE owner=? AND id=?",
                    (encode(value), owner, sid),
                )
            return True

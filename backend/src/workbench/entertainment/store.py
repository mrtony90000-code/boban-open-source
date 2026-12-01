"""Private local subject-scoped storage. Schema changes touch only this product DB."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import weakref
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from workbench.runtime.sqlite_runtime import journal_mode

from .account_lookup import SEC_UID
from .preparation import preparation_state
from .workspace_reset import (
    OperationRegistry,
    guard_connection,
    install_schema,
    register_connection,
    register_retained_connection,
)

# Versions of the lookup markers (douyin_lookup.VERSION / kuaishou_lookup.VERSION).
LOOKUP_VERSIONS = {"douyin": "douyin-lookup-v1", "kuaishou": "kuaishou-lookup-v1"}


def now():
    return datetime.now(UTC).isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class _RetainedConnection(sqlite3.Connection):
    """One thread's physical connection, kept between ``Store.connection`` checkouts.

    Opening a connection re-parses the whole schema (41 triggers) and closing the last one
    runs a WAL checkpoint; on the live hot path that was ~15% of the event loop. Only the
    physical handle is kept: every checkout still starts with no open transaction, the
    current lease snapshot, ``sqlite3.Row`` rows and ``query_only`` off.

    Cursors handed out during a checkout are tracked and closed at check-in. An unfinished
    SELECT keeps its read snapshot open; on a reused handle that would make the next
    checkout on this thread read stale data, which a closed connection never could.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cursors = weakref.WeakSet()
        self.busy = False

    def cursor(self, *args, **kwargs):
        value = super().cursor(*args, **kwargs)
        self.cursors.add(value)
        return value

    def execute(self, sql, parameters=(), /):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, parameters, /):
        return self.cursor().executemany(sql, parameters)

    def executescript(self, script, /):
        return self.cursor().executescript(script)

    def reset(self):
        """Return to the state of a fresh connection, or raise so the caller drops it."""
        for value in list(self.cursors):
            value.close()
        self.cursors.clear()
        if self.in_transaction:
            self.rollback()
        if self.isolation_level != "":
            raise sqlite3.ProgrammingError("retained_connection_isolation_changed")
        super().execute("PRAGMA query_only=OFF")
        self.lease_scope_holder[0] = None


def next_revision(conn, owner, kind, key, current=0):
    """The next revision number of one document: one past both the document's own revision and
    every revisions row already kept for it.

    A document can be deleted while its history rows stay (removing the last account deletes
    ``workspace/current`` but keeps its revisions; hotfix BB-ACC-2019). Counting from the
    document alone then restarts at 1 and collides with the kept rows on the revisions primary
    key, so every later write fails until someone edits the database."""
    row = conn.execute(
        "SELECT MAX(revision) FROM revisions WHERE owner=? AND kind=? AND id=?",
        (owner, kind, key),
    ).fetchone()
    kept = row[0] if row and isinstance(row[0], int) else 0
    return max(current if isinstance(current, int) else 0, kept) + 1


class Store:
    def __init__(self, root: Path):
        root = Path(root)
        if (
            not root.is_absolute()
            or root != root.resolve()
            or any(p.is_symlink() for p in (root, *root.parents))
        ):
            raise ValueError("absolute_unaliased_data_root_required")
        self.root = root
        self._local = threading.local()
        self._retained_lock = threading.Lock()
        self._retained = weakref.WeakSet()
        self._closed = False
        self.registry = OperationRegistry()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        root.chmod(0o700)
        self.path = root / "entertainment.sqlite3"
        if self.path.is_symlink():
            raise ValueError("database_symlink_forbidden")
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode=" + journal_mode())
        with self.connection(True) as conn:
            for statement in """
              CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS documents(
                owner TEXT NOT NULL,kind TEXT NOT NULL,id TEXT NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(owner,kind,id));
              CREATE TABLE IF NOT EXISTS revisions(
                owner TEXT NOT NULL,kind TEXT NOT NULL,id TEXT NOT NULL,revision INTEGER NOT NULL,
                payload TEXT NOT NULL, PRIMARY KEY(owner,kind,id,revision));
              CREATE TABLE IF NOT EXISTS calls(
                id TEXT PRIMARY KEY,owner TEXT,payload TEXT NOT NULL);
            """.split(";"):
                if statement.strip():
                    conn.execute(statement)
            install_schema(conn)
            if not conn.execute("SELECT 1 FROM metadata WHERE key='secret'").fetchone():
                conn.execute(
                    "INSERT INTO metadata VALUES ('secret',?)", (uuid4().hex + uuid4().hex,)
                )
        self.path.chmod(0o600)

    def _checkout(self):
        """This thread's retained connection, or a one-off one when it is already in use.

        Nested or interleaved checkouts on one thread (e.g. two coroutines on the event loop)
        and every checkout after ``close`` get a fresh connection exactly as before.
        """
        with self._retained_lock:
            conn = getattr(self._local, "conn", None)
            if not self._closed and conn is not None and not conn.busy:
                conn.busy = True
                conn.row_factory = sqlite3.Row
                register_connection(conn)
                return conn, True
            retain = not self._closed and conn is None
        if not retain:
            conn = sqlite3.connect(self.path, timeout=15)
            conn.row_factory = sqlite3.Row
            register_connection(conn)
            conn.execute("PRAGMA busy_timeout=15000")
            return conn, False
        # Shared by the closing thread only for close(); one owner thread uses it otherwise.
        conn = sqlite3.connect(
            self.path, timeout=15, factory=_RetainedConnection, check_same_thread=False
        )
        try:
            conn.row_factory = sqlite3.Row
            register_retained_connection(conn)
            register_connection(conn)
            conn.execute("PRAGMA busy_timeout=15000")
        except BaseException:
            conn.close()
            raise
        with self._retained_lock:
            if self._closed:
                conn.close()
                return self._checkout()
            conn.busy = True
            self._local.conn = conn
            self._retained.add(conn)
        return conn, True

    def _checkin(self, conn, clean):
        if clean:
            try:
                conn.reset()
            except BaseException:
                clean = False
        with self._retained_lock:
            conn.busy = False
            if clean and not self._closed:
                return
            if getattr(self._local, "conn", None) is conn:
                del self._local.conn
            self._retained.discard(conn)
        conn.close()

    def close(self):
        """Close every retained connection; later checkouts open one-off connections.

        A connection still checked out by its thread is closed by that thread at check-in.
        """
        with self._retained_lock:
            self._closed = True
            idle = [conn for conn in self._retained if not conn.busy]
            for conn in idle:
                self._retained.discard(conn)
        for conn in idle:
            conn.close()

    @contextmanager
    def connection(self, write=False):
        conn, retained = self._checkout()
        clean = False
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
                guard_connection(conn)
            yield conn
            if write:
                conn.commit()
            clean = True
        except BaseException:
            if write:
                conn.rollback()
            raise
        finally:
            if retained:
                # Any failure inside a checkout drops the handle; the next one starts fresh.
                self._checkin(conn, clean)
            else:
                conn.close()

    def secret(self):
        with self.connection() as conn:
            return conn.execute("SELECT value FROM metadata WHERE key='secret'").fetchone()[0]

    def confirm_account(
        self,
        owner,
        key,
        platform=None,
        *,
        verified_profile=None,
        expected_candidate=None,
        system_pick=False,
    ):
        """Confirm once and select atomically; existing documents remain unchanged.

        ``system_pick`` (account_origin.py): an account the system found for the user
        (系统帮找的体验账号). A new account is stored with ``account_source: "system_pick"``; an
        existing own account is never turned into one. Confirming a system-pick account as
        one's own (``system_pick=False``) clears the marker. Confirming an account that is
        being replaced (``replaced_at``, trial.py) again keeps it: the mark is cleared.
        """
        from .account_origin import is_system_pick, marker, without_marker

        with self.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='candidate' AND id=?",
                (owner, key),
            ).fetchone()
            if not row:
                raise ValueError("candidate_not_found")
            candidate = json.loads(row[0])
            if expected_candidate is not None and candidate != expected_candidate:
                raise ValueError("candidate_changed")
            verification = candidate.get("lookup_verification")
            if verification is not None:
                # Lookup candidates of both platforms (快手 since A 线) carry a versioned
                # marker; a search summary is replaced by its independent profile check.
                lookup_platform = candidate.get("platform")
                if lookup_platform not in LOOKUP_VERSIONS:
                    raise ValueError("candidate_unverified")
                version = LOOKUP_VERSIONS[lookup_platform]
                if not isinstance(verification, dict) or verification.get("version") != version:
                    raise ValueError("candidate_unverified")
                if verification.get("status") == "summary":
                    checked = verified_profile or {}
                    marker = checked.get("lookup_verification") or {}
                    if (
                        expected_candidate is None
                        or marker.get("status") != "verified"
                        or marker.get("version") != version
                        or checked.get("platform") != lookup_platform
                        or (
                            lookup_platform == "douyin"
                            and checked.get("sec_uid") != candidate.get("sec_uid")
                        )
                        or (
                            lookup_platform == "kuaishou"
                            and (not candidate.get("uid") or checked.get("uid") != candidate["uid"])
                        )
                        or candidate.get("uid")
                        and checked.get("uid") != candidate["uid"]
                    ):
                        raise ValueError("candidate_unverified")
                    candidate = dict(checked)
                elif verification.get("status") != "verified":
                    raise ValueError("candidate_unverified")
                uid = candidate.get("uid")
                prefix = "dy-" if lookup_platform == "douyin" else "ks-"
                if (
                    candidate.get("platform") != lookup_platform
                    or not isinstance(uid, str)
                    or not re.fullmatch(r"[0-9]{1,32}", uid)
                    or int(uid) <= 0
                    or candidate.get("id") != prefix + uid
                    or (
                        lookup_platform == "douyin"
                        and (
                            not isinstance(candidate.get("sec_uid"), str)
                            or not SEC_UID.fullmatch(candidate["sec_uid"])
                        )
                    )
                ):
                    raise ValueError("candidate_unverified")
                key = candidate["id"]
            if platform is not None and candidate["platform"] != platform:
                raise ValueError("candidate_platform_mismatch")
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='account' AND id=?",
                (owner, key),
            ).fetchone()
            account = json.loads(row[0]) if row else None
            if not account:
                account = {
                    **without_marker(candidate),
                    "confirmed_at": now(),
                    "revision": next_revision(db, owner, "account", key),
                    "updated_at": now(),
                    "binding_kind": "user_confirmation",
                    **(marker({"account_source": "system_pick"}) if system_pick else {}),
                }
                db.execute(
                    "INSERT INTO documents VALUES(?,?,?,?)",
                    (owner, "account", key, encode(account)),
                )
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?)",
                    (owner, "account", key, account["revision"], encode(account)),
                )
            elif (is_system_pick(account) and not system_pick) or account.get("replaced_at"):
                kept = without_marker(account) if not system_pick else dict(account)
                kept.pop("replaced_at", None)
                account = {
                    **kept,
                    **(marker(account) if system_pick else {}),
                    "confirmed_at": now(),
                    "revision": next_revision(
                        db, owner, "account", key, account.get("revision", 1)
                    ),
                    "updated_at": now(),
                }
                db.execute(
                    "UPDATE documents SET payload=? WHERE owner=? AND kind='account' AND id=?",
                    (encode(account), owner, key),
                )
                db.execute(
                    "INSERT INTO revisions VALUES(?,?,?,?,?)",
                    (owner, "account", key, account["revision"], encode(account)),
                )
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='workspace' AND id='current'",
                (owner,),
            ).fetchone()
            prior = json.loads(row[0]) if row else {}
            workspace = {
                "account_id": key,
                "revision": next_revision(
                    db, owner, "workspace", "current", prior.get("revision", 0)
                ),
                "updated_at": now(),
            }
            db.execute(
                "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
                "DO UPDATE SET payload=excluded.payload",
                (owner, "workspace", "current", encode(workspace)),
            )
            db.execute(
                "INSERT INTO revisions VALUES(?,?,?,?,?)",
                (owner, "workspace", "current", workspace["revision"], encode(workspace)),
            )
            return account

    def get(self, owner, kind, key):
        with self.connection() as conn:
            row = conn.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, kind, key),
            ).fetchone()
            return json.loads(row[0]) if row else None

    def list(self, owner, kind):
        with self.connection() as conn:
            return [
                json.loads(r[0])
                for r in conn.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind=? ORDER BY rowid",
                    (owner, kind),
                )
            ]

    def put(self, owner, kind, key, value, expected=None, require=None):
        """``require(conn) -> bool`` is checked inside the same write transaction; when it says
        no, nothing is written and None is returned (e.g. the session was archived meanwhile)."""
        with self.connection(True) as conn:
            if require is not None and not require(conn):
                return None
            row = conn.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, kind, key),
            ).fetchone()
            old = json.loads(row[0]) if row else None
            if expected is not None and (old or {}).get("revision", 0) != expected:
                raise ValueError("revision_conflict")
            value = {
                **value,
                "revision": next_revision(conn, owner, kind, key, (old or {}).get("revision", 0)),
                "updated_at": now(),
            }
            conn.execute(
                "INSERT INTO documents VALUES (?,?,?,?) ON CONFLICT(owner,kind,id) "
                "DO UPDATE SET payload=excluded.payload",
                (owner, kind, key, encode(value)),
            )
            conn.execute(
                "INSERT INTO revisions VALUES (?,?,?,?,?)",
                (owner, kind, key, value["revision"], encode(value)),
            )
        return value

    def create_once(self, owner, kind, key, value):
        with self.connection(True) as conn:
            row = conn.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, kind, key),
            ).fetchone()
            if row:
                return json.loads(row[0])
            value = {
                **value,
                "revision": next_revision(conn, owner, kind, key),
                "updated_at": now(),
            }
            conn.execute(
                "INSERT INTO documents VALUES (?,?,?,?)", (owner, kind, key, encode(value))
            )
            conn.execute(
                "INSERT INTO revisions VALUES (?,?,?,?,?)",
                (owner, kind, key, value["revision"], encode(value)),
            )
            return value

    def recover_jobs(self, owner):
        with self.connection(True) as conn:
            for row in conn.execute(
                "SELECT owner,id,payload FROM documents WHERE kind='job' AND owner=?", (owner,)
            ).fetchall():
                job = json.loads(row["payload"])
                if job.get("status") == "running":
                    job.update(
                        status="paused", message="上次服务停止，成功页已保存。点击继续补全可恢复。"
                    )
                    conn.execute(
                        "UPDATE documents SET payload=? WHERE owner=? AND kind='job' AND id=?",
                        (encode(job), row["owner"], row["id"]),
                    )

    def create_ready_session(
        self, owner, key, *, plan_revision, profile_revision, build, bind=None
    ):
        """Read, validate, and freeze the same versions under one SQLite writer lock."""
        if type(profile_revision) is not int or profile_revision < 1:
            raise ValueError("profile_revision_required")
        with self.connection(True) as conn:
            rows = {
                r["kind"]: json.loads(r["payload"])
                for r in conn.execute(
                    "SELECT CASE WHEN kind='persona' THEN 'profile' ELSE kind END AS kind,payload FROM documents WHERE owner=? AND id=? "
                    "AND kind IN ('account','persona','plan')",
                    (owner, key),
                )
            }
            if "account" not in rows:
                raise ValueError("account_not_found")
            if "profile" in rows:
                from .persona.store import migrate as migrate_persona

                # The live snapshot uses v4 slots even for a persona confirmed under v3.1.
                rows["profile"] = migrate_persona(rows["profile"])
            if "profile" not in rows or not rows["profile"].get("persona_revision"):
                raise ValueError("profile_not_confirmed")
            if rows.get("plan", {}).get("revision") != plan_revision:
                raise ValueError("revision_conflict")
            if rows["profile"]["revision"] != profile_revision:
                raise ValueError("revision_conflict")
            value = build(rows["account"], rows["profile"], rows["plan"])
            if bind is not None:
                bind(conn, value, rows["plan"])
            existing = conn.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='session' AND id=?",
                (owner, value["id"]),
            ).fetchone()
            if existing:
                return json.loads(existing[0])
            value = {**value, "revision": 1, "updated_at": now()}
            conn.execute(
                "INSERT INTO documents VALUES (?,?,?,?)",
                (owner, "session", value["id"], encode(value)),
            )
            conn.execute(
                "INSERT INTO revisions VALUES (?,?,?,?,?)",
                (owner, "session", value["id"], 1, encode(value)),
            )
            return value

    @staticmethod
    def preparation_in_transaction(conn, owner, key, selected_id=None):
        rows = conn.execute(
            "SELECT CASE WHEN kind='persona' THEN 'profile' ELSE kind END AS kind,payload FROM documents WHERE owner=? AND "
            "((id=? AND kind IN ('account','persona','plan')) OR "
            "(kind='session' AND json_extract(payload,'$.account_id')=?)) "
            "ORDER BY rowid",
            (owner, key, key),
        ).fetchall()
        records, sessions = {}, []
        for row in rows:
            value = json.loads(row["payload"])
            if row["kind"] == "session":
                sessions.append(value)
            else:
                records[row["kind"]] = value
        if "account" not in records:
            raise ValueError("account_not_found")
        state, prepared = preparation_state(
            key, records.get("profile"), records.get("plan"), sessions, selected_id
        )
        if state.get("reason") == "profile_not_confirmed":
            # Whether live could start on the AI draft (live_draft_profile_enabled); the page
            # only unlocks the start button when this is true.
            from .persona.projections import draft_snapshot

            state["profile_draft_usable"] = draft_snapshot(records.get("profile")) is not None
            # whether the portrait is still being written or has stopped (failed /
            # paused), so the live page does not say 「还在生成」 about one that is not running.
            job = conn.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='job' AND id=?",
                (owner, key),
            ).fetchone()
            state["profile_job_status"] = json.loads(job[0]).get("status") if job else None
        from .prelive_ops import BINDING_KIND, usable_session_plan

        session_plan = usable_session_plan(records.get("plan"))
        if session_plan:
            row = conn.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
                (owner, BINDING_KIND, session_plan["ops_session_id"]),
            ).fetchone()
            used = bool(row and json.loads(row[0]).get("used_live_session_id"))
            state["session_plan"] = {
                "status": "used" if used else "confirmed",
                "confirmed_at": session_plan.get("confirmed_at"),
                "summary": (session_plan.get("plan") or {}).get("summary"),
            }
        else:
            state["session_plan"] = None
        context = (records.get("plan") or {}).get("prelive_context")
        if context is not None:
            row = conn.execute(
                "SELECT payload FROM documents WHERE owner=? "
                "AND kind='prelive-preparation-cycle' AND id=?",
                (owner, context.get("preparation_scope_id", "")),
            ).fetchone()
            cycle = json.loads(row[0]) if row else None
            state["prelive_scope"] = {
                "id": context.get("preparation_scope_id"),
                "status": cycle.get("status") if cycle else "unknown",
            }
            if (
                context.get("version") != 2
                or not cycle
                or cycle.get("status") in {"used", "superseded", "draft"}
            ):
                state.update(
                    status="stale",
                    reason="prelive_scope_consumed",
                    message="本场说明需重新逐项复核后才能用于新一场。",
                )
                prepared = None
        return state, prepared

    def preparation(self, owner, key, selected_id=None):
        with self.connection() as conn:
            state, _ = self.preparation_in_transaction(conn, owner, key, selected_id)
            return state

    def put_plan_opening(self, owner, key, *, plan_revision, profile_revision, opening):
        # The two input versions and the output write share one write transaction.
        # Another tab cannot change a profile between the check and publication.
        with self.connection(True) as conn:
            rows = {
                r["kind"]: json.loads(r["payload"])
                for r in conn.execute(
                    "SELECT CASE WHEN kind='persona' THEN 'profile' ELSE kind END AS kind,payload FROM documents WHERE owner=? AND id=? "
                    "AND kind IN ('persona','plan')",
                    (owner, key),
                )
            }
            plan = rows.get("plan", {})
            profile = rows.get("profile", {})
            if plan.get("revision") != plan_revision or profile.get("revision") != profile_revision:
                raise ValueError("opening_inputs_changed")
            value = {
                **plan,
                "opening": opening,
                "opening_state": "ready",
                "revision": plan_revision + 1,
                "updated_at": now(),
            }
            conn.execute(
                "UPDATE documents SET payload=? WHERE owner=? AND kind='plan' AND id=?",
                (encode(value), owner, key),
            )
            conn.execute(
                "INSERT INTO revisions VALUES (?,?,?,?,?)",
                (owner, "plan", key, value["revision"], encode(value)),
            )
            return value, profile

    def history(self, owner, kind, key):
        with self.connection() as conn:
            return [
                json.loads(r[0])
                for r in conn.execute(
                    "SELECT payload FROM revisions WHERE owner=? AND kind=? AND id=? "
                    "ORDER BY revision DESC LIMIT 30",
                    (owner, kind, key),
                )
            ]

    def receipt(self, owner, data):
        with self.connection(True) as conn:
            conn.execute(
                "INSERT INTO calls VALUES (?,?,?)",
                (uuid4().hex, owner, encode({"at": now(), **data})),
            )

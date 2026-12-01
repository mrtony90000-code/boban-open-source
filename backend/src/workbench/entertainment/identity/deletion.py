"""Account deletion.

Life of one request (table ``account_deletions`` in ``identity.sqlite3``)::

    user: SMS re-verification ──► deleting (15-day cooling-off; the user may cancel)
          │  users.status = workspaces.status = 'deleting': every business route answers
          │  workspace_unavailable, background jobs and the plugin skip the owner, other
          │  sessions are revoked, running work is stopped gracefully (data kept).
          ├─► cancelled (user, before cooling_until): statuses restored, nothing deleted
          ▼  cooling-off over: on the console's to-delete list
    super admin (TOTP confirm token + typed id) ──► purging_business ─► purging_files
          ─► purging_identity ─► deleted

Phase 1 never deletes on its own (P4: a super admin confirms each one). Every step is
resumable: a failure keeps the state and ``last_error``; the console retries from that step and
repeating a finished step is harmless (business journal ``workspace_purges``, conditional
identity updates). The identity step runs in one transaction.

What stays: the ``users`` row as a tombstone (user_id, status 'deleted',
no phone), the ``workspaces`` row (status 'deleted', so the owner string is never reused), this
table's row (requested/confirmed/finished times, executor) and the phone hash for 30 days
(``phone_hash_retained``; ``sweep_retention`` clears it). Audit rows are append-only and stay.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets

from ..brand import brand
from . import service as _service
from .errors import IdentityError
from .service import DAY, Auth, Client, IdentityService, ip_prefix


def now() -> int:
    # Looked up at call time: tests replace ``service.now`` with a fake clock.
    return _service.now()


log = logging.getLogger("workbench.entertainment.identity.deletion")

COOLING_SECONDS = 15 * DAY
PHONE_HASH_RETENTION = 30 * DAY
PURGING = ("purging_business", "purging_files", "purging_identity")
OPEN = ("deleting", *PURGING)
# Workspace statuses a deletion may take over (system workspaces are refused outright).
# A workspace an admin disabled is left to the admin: the user is told to contact us.
DELETABLE_WORKSPACE = ("active", "unclaimed")


def purge_id(deletion_id: str, owner: str) -> str:
    """Stable per (deletion, owner): the business journal resumes under the same id."""
    return hashlib.sha256(f"{deletion_id}:{owner}".encode()).hexdigest()[:32]


class AccountDeletion:
    def __init__(self, identity: IdentityService, *, cooling_seconds: int = COOLING_SECONDS):
        self.identity = identity
        self.store = identity.store
        self.cooling_seconds = cooling_seconds
        # Bound by the app (controller role only); None → deletions cannot be executed here.
        self.purger = None
        # () -> set of owners that can never be deleted.
        self.protected_owners = lambda: set()
        # (text) -> None: best-effort group notice; never raises into the state machine.
        self.notify = None
        self.tasks: dict[str, asyncio.Task] = {}

    # ------------------------------------------------------------------ helpers

    def _job(self, conn, deletion_id: str):
        if not isinstance(deletion_id, str) or len(deletion_id) != 32:
            return None
        return conn.execute(
            "SELECT * FROM account_deletions WHERE deletion_id=?", (deletion_id,)
        ).fetchone()

    def _open_job(self, conn, user_id: str):
        return conn.execute(
            "SELECT * FROM account_deletions WHERE user_id=? AND state IN "
            f"({','.join('?' * len(OPEN))}) ORDER BY requested_at DESC LIMIT 1",
            (user_id, *OPEN),
        ).fetchone()

    @staticmethod
    def _owners(job) -> list[dict]:
        return json.loads(job["owners_json"])

    def public(self, job) -> dict | None:
        """What the user may see about their own request."""
        if job is None:
            return None
        current = now()
        return {
            "state": job["state"],
            "requested_at": job["requested_at"],
            "cooling_until": job["cooling_until"],
            "can_cancel": job["state"] == "deleting" and current < job["cooling_until"],
        }

    def for_user(self, user_id: str | None) -> dict | None:
        if not user_id:
            return None
        with self.store.connection() as conn:
            return self.public(self._open_job(conn, user_id))

    def _blocked(self, conn, user_id: str) -> tuple[str | None, list[dict]]:
        """(reason or None, [{owner, prev_status}]) for a request by ``user_id``."""
        rows = conn.execute(
            "SELECT w.owner, w.status FROM memberships m JOIN workspaces w USING(owner) "
            "WHERE m.user_id=? AND w.status!='deleted' ORDER BY w.owner",
            (user_id,),
        ).fetchall()
        owners = [{"owner": row[0], "prev_status": row[1]} for row in rows]
        protected = set(self.protected_owners() or ())
        for row in rows:
            if row[1] == "system" or row[0] in protected:
                return "system", owners
            if row[1] not in DELETABLE_WORKSPACE:
                return "unavailable", owners
            others = conn.execute(
                "SELECT 1 FROM memberships WHERE owner=? AND user_id!=? LIMIT 1", (row[0], user_id)
            ).fetchone()
            if others:
                return "shared", owners
        return None, owners

    def _phase_ready(self, owners: list[dict]) -> bool:
        return all(self.identity._phase(item["owner"]) == "ready" for item in owners)

    @staticmethod
    def _require_user(auth: Auth) -> str:
        if auth.state != "user" or auth.user_id is None or auth.error == "account_disabled":
            raise IdentityError("login_required")
        return auth.user_id

    def _require_active(self, auth: Auth) -> str:
        user_id = self._require_user(auth)
        if auth.extra.get("deletion") is not None:
            raise IdentityError("deletion_exists")
        return user_id

    # ------------------------------------------------------------------ user side

    def overview(self, auth: Auth) -> dict:
        """GET: the current request, or what a request would delete and whether it may."""
        self.identity._require_login()
        user_id = self._require_user(auth)
        with self.store.connection() as conn:
            job = self._open_job(conn, user_id)
            if job is not None:
                return {"deletion": self.public(job), "preview": None}
            reason, owners = self._blocked(conn, user_id)
        if reason is None and not self._phase_ready(owners):
            reason = "resetting"
        accounts, lives = 0, 0
        for item in owners:
            summary = self.identity.owner_summary(item["owner"])
            accounts += summary["account_count"]
            lives += summary["live_count"]
        return {
            "deletion": None,
            "preview": {
                "blocked": reason,
                "cooling_days": self.cooling_seconds // DAY,
                "workspaces": len(owners),
                "account_count": accounts,
                "live_count": lives,
            },
        }

    def send_code(self, auth: Auth, client: Client) -> dict:
        """SMS re-verification to the account's own number (purpose ``reverify``)."""
        self.identity._require_login()
        user_id = self._require_active(auth)
        phone = self.identity.reveal_phone(user_id)
        result = self.identity.send_code(phone, client, purpose="reverify")
        return {**result, "phone_masked": (auth.user or {}).get("phone_masked")}

    async def request(self, auth: Auth, challenge_id, code, client: Client) -> dict:
        self.identity._require_login()
        user_id = self._require_active(auth)
        phone = self.identity.reveal_phone(user_id)
        # Strong authentication: a fresh code sent to this account's number.
        self.identity.check_code(challenge_id, phone, code, client, "reverify")
        current = now()
        deletion_id = secrets.token_hex(16)
        with self.store.connection() as conn:
            reason, owners = self._blocked(conn, user_id)
        if reason is None and not self._phase_ready(owners):
            raise IdentityError("workspace_not_ready")
        if reason is not None:
            raise IdentityError("deletion_blocked", details={"reason": reason})
        with self.store.connection(write=True) as conn:
            if self._open_job(conn, user_id) is not None:
                raise IdentityError("deletion_exists")
            again, locked = self._blocked(conn, user_id)
            if again is not None or [o["owner"] for o in locked] != [o["owner"] for o in owners]:
                raise IdentityError("deletion_blocked", details={"reason": again or "changed"})
            cursor = conn.execute(
                "UPDATE users SET status='deleting', deleting_at=?, updated_at=? "
                "WHERE user_id=? AND status='active'",
                (current, current, user_id),
            )
            if cursor.rowcount != 1:
                raise IdentityError("account_disabled")
            for item in locked:
                updated = conn.execute(
                    "UPDATE workspaces SET status='deleting', purge_step='deleting' "
                    "WHERE owner=? AND status=?",
                    (item["owner"], item["prev_status"]),
                ).rowcount
                if updated != 1:
                    raise IdentityError("deletion_blocked", details={"reason": "changed"})
                conn.execute(
                    "INSERT OR IGNORE INTO legacy_device_revocations VALUES (?,?,?)",
                    (item["owner"], current, "deleting"),
                )
            conn.execute(
                "INSERT INTO account_deletions(deletion_id,user_id,owners_json,state,"
                "requested_at,cooling_until,updated_at) VALUES (?,?,?,?,?,?,?)",
                (
                    deletion_id,
                    user_id,
                    json.dumps(locked, sort_keys=True),
                    "deleting",
                    current,
                    current + self.cooling_seconds,
                    current,
                ),
            )
            # Every other device loses the account at once; this one stays signed in, but
            # its session can only see the cancel page (the workspace is unavailable).
            hashes = self.identity._revoke(
                conn,
                "user_id=? AND token_hash!=?",
                (user_id, auth.session_hash or ""),
                "deletion",
            )
            self.identity.audit.append(
                "user",
                conn,
                user_id=user_id,
                action="deletion_requested",
                target_kind="deletion",
                target_id=deletion_id,
                ip_prefix=ip_prefix(client.host),
                detail={
                    "workspaces": [self.identity.workspace_id(o["owner"]) for o in locked],
                    "cooling_until": current + self.cooling_seconds,
                },
            )
            job = self._job(conn, deletion_id)
        self.identity._notify(hashes)
        if self.identity.quiesce is not None:
            for item in locked:
                try:
                    # Product's own graceful stop: running live coaching ends, data kept.
                    await self.identity.quiesce(item["owner"])
                except Exception:  # noqa: BLE001 - the request stands; the purge drains again
                    log.warning("deletion quiesce failed deletion=%s", deletion_id)
        log.warning("account_deletion requested deletion=%s user=%s", deletion_id, user_id)
        return {"deletion": self.public(job)}

    def cancel(self, auth: Auth, client: Client) -> dict:
        self.identity._require_login()
        user_id = self._require_user(auth)
        current = now()
        with self.store.connection(write=True) as conn:
            job = self._open_job(conn, user_id)
            if job is None:
                raise IdentityError("deletion_not_cancellable")
            cursor = conn.execute(
                "UPDATE account_deletions SET state='cancelled', cancelled_at=?, updated_at=? "
                "WHERE deletion_id=? AND state='deleting' AND cooling_until>?",
                (current, current, job["deletion_id"], current),
            )
            if cursor.rowcount != 1:
                raise IdentityError("deletion_not_cancellable")
            conn.execute(
                "UPDATE users SET status='active', deleting_at=NULL, updated_at=? "
                "WHERE user_id=? AND status='deleting'",
                (current, user_id),
            )
            for item in self._owners(job):
                conn.execute(
                    "UPDATE workspaces SET status=?, purge_step=NULL "
                    "WHERE owner=? AND status='deleting'",
                    (item["prev_status"], item["owner"]),
                )
                # Only the row this request wrote (a claim's own revocation stays).
                conn.execute(
                    "DELETE FROM legacy_device_revocations WHERE owner=? AND reason='deleting'",
                    (item["owner"],),
                )
            # Sessions that pointed nowhere (signed in during the cooling-off) get the workspace.
            conn.execute(
                "UPDATE sessions SET current_owner=? WHERE user_id=? AND revoked_at IS NULL "
                "AND current_owner IS NULL",
                (self.identity._default_owner(conn, user_id), user_id),
            )
            self.identity.audit.append(
                "user",
                conn,
                user_id=user_id,
                action="deletion_cancelled",
                target_kind="deletion",
                target_id=job["deletion_id"],
                ip_prefix=ip_prefix(client.host),
            )
            job = self._job(conn, job["deletion_id"])
        log.warning("account_deletion cancelled deletion=%s", job["deletion_id"])
        return {"deletion": self.public(job)}

    # ------------------------------------------------------------------ console

    def sweep_retention(self) -> int:
        """Clear phone hashes kept past their 30 days."""
        with self.store.connection(write=True) as conn:
            return conn.execute(
                "UPDATE account_deletions SET phone_hash_retained=NULL "
                "WHERE phone_hash_retained IS NOT NULL AND retained_until<=?",
                (now(),),
            ).rowcount

    def _row(self, job, conn) -> dict:
        current = now()
        user = conn.execute(
            "SELECT phone_masked, status FROM users WHERE user_id=?", (job["user_id"],)
        ).fetchone()
        owners = self._owners(job)
        workspaces = []
        for item in owners:
            entry = {
                "workspace_id": self.identity.workspace_id(item["owner"]),
                "status": (
                    conn.execute(
                        "SELECT status FROM workspaces WHERE owner=?", (item["owner"],)
                    ).fetchone()
                    or [None]
                )[0],
            }
            if self.purger is not None:
                try:
                    entry["progress"] = self.purger.status(item["owner"])
                except Exception:  # noqa: BLE001 - progress is informative only
                    entry["progress"] = None
            workspaces.append(entry)
        running = job["deletion_id"] in self.tasks and not self.tasks[job["deletion_id"]].done()
        return {
            "deletion_id": job["deletion_id"],
            "user_id": job["user_id"],
            "phone_masked": user["phone_masked"] if user else "",
            "user_status": user["status"] if user else None,
            "state": job["state"],
            "requested_at": job["requested_at"],
            "cooling_until": job["cooling_until"],
            "due": job["state"] == "deleting" and current >= job["cooling_until"],
            "cancelled_at": job["cancelled_at"],
            "confirmed_at": job["confirmed_at"],
            "confirmed_by": job["confirmed_by"],
            "finished_at": job["finished_at"],
            "attempts": job["attempts"],
            "last_error": job["last_error"],
            "running": running,
            "can_execute": job["state"] == "deleting" and current >= job["cooling_until"],
            "can_retry": job["state"] in PURGING and not running,
            "can_abort": job["state"] == "purging_business" and not running,
            "workspaces": workspaces,
            "counts": json.loads(job["counts_json"]),
        }

    def list(self, state: str | None = None) -> dict:
        self.sweep_retention()
        states = {
            None: OPEN,
            "open": OPEN,
            "due": ("deleting",),
            "deleting": ("deleting",),
            "purging": PURGING,
            "deleted": ("deleted",),
            "cancelled": ("cancelled",),
        }
        if state not in states:
            raise IdentityError("invalid_request")
        wanted = states[state]
        with self.store.connection() as conn:
            jobs = conn.execute(
                "SELECT * FROM account_deletions WHERE state IN "
                f"({','.join('?' * len(wanted))}) ORDER BY requested_at DESC LIMIT 200",
                wanted,
            ).fetchall()
            rows = [self._row(job, conn) for job in jobs]
        if state == "due":
            rows = [row for row in rows if row["due"]]
        return {"deletions": rows}

    def detail(self, deletion_id: str) -> dict:
        with self.store.connection() as conn:
            job = self._job(conn, deletion_id)
            if job is None:
                raise IdentityError("deletion_not_found")
            return self._row(job, conn)

    def execute(self, deletion_id: str, admin_id: str, confirm_text: object) -> dict:
        """Super admin confirmed (role, reason and the TOTP token checked by the caller)."""
        if self.purger is None:
            raise IdentityError("deletion_unavailable")
        if not isinstance(confirm_text, str) or confirm_text.strip() != deletion_id[:8]:
            raise IdentityError("deletion_confirm_mismatch")
        current = now()
        protected = set(self.protected_owners() or ())
        with self.store.connection(write=True) as conn:
            job = self._job(conn, deletion_id)
            if job is None:
                raise IdentityError("deletion_not_found")
            if job["state"] != "deleting":
                raise IdentityError("deletion_state_invalid")
            if current < job["cooling_until"]:
                raise IdentityError("deletion_not_due")
            self._verify_locked(conn, job, protected)
            cursor = conn.execute(
                "UPDATE account_deletions SET state='purging_business', confirmed_at=?, "
                "confirmed_by=?, last_error=NULL, updated_at=? "
                "WHERE deletion_id=? AND state='deleting' AND cooling_until<=?",
                (current, admin_id, current, deletion_id, current),
            )
            if cursor.rowcount != 1:
                raise IdentityError("deletion_state_invalid")
            for item in self._owners(job):
                conn.execute(
                    "UPDATE workspaces SET purge_step='purging_business' WHERE owner=?",
                    (item["owner"],),
                )
        self._launch(deletion_id)
        self._say(brand(f"播伴AI 账号注销：管理员已确认执行删除（编号 {deletion_id[:8]}）。"))
        return {"deletion_id": deletion_id, "state": "purging_business"}

    def retry(self, deletion_id: str) -> dict:
        with self.store.connection() as conn:
            job = self._job(conn, deletion_id)
        if job is None:
            raise IdentityError("deletion_not_found")
        if job["state"] not in PURGING:
            raise IdentityError("deletion_state_invalid")
        if deletion_id in self.tasks and not self.tasks[deletion_id].done():
            raise IdentityError("deletion_running")
        if self.purger is None:
            raise IdentityError("deletion_unavailable")
        self._launch(deletion_id)
        return {"deletion_id": deletion_id, "state": job["state"]}

    def abort(self, deletion_id: str) -> dict:
        """Super admin: back to the to-delete list (state 'deleting', unconfirmed) while
        nothing has been deleted yet, e.g. a check that keeps failing."""
        with self.store.connection() as conn:
            job = self._job(conn, deletion_id)
        if job is None:
            raise IdentityError("deletion_not_found")
        if job["state"] != "purging_business":
            raise IdentityError("deletion_state_invalid")
        if deletion_id in self.tasks and not self.tasks[deletion_id].done():
            raise IdentityError("deletion_running")
        if self.purger is None:
            raise IdentityError("deletion_unavailable")
        for item in self._owners(job):
            try:
                self.purger.abort(item["owner"], purge_id(deletion_id, item["owner"]))
            except Exception as error:  # noqa: BLE001 - too late: only retry is left
                raise IdentityError("deletion_state_invalid") from error
        current = now()
        with self.store.connection(write=True) as conn:
            cursor = conn.execute(
                "UPDATE account_deletions SET state='deleting', confirmed_at=NULL, "
                "confirmed_by=NULL, updated_at=? WHERE deletion_id=? AND state='purging_business'",
                (current, deletion_id),
            )
            if cursor.rowcount != 1:
                raise IdentityError("deletion_state_invalid")
            for item in self._owners(job):
                conn.execute(
                    "UPDATE workspaces SET purge_step='deleting' "
                    "WHERE owner=? AND status='deleting'",
                    (item["owner"],),
                )
        return {"deletion_id": deletion_id, "state": "deleting"}

    def pending_owners(self) -> list[str]:
        """Owners in the cooling-off or being deleted (startup re-quiesce, review M3)."""
        with self.store.connection() as conn:
            return [
                row[0]
                for row in conn.execute("SELECT owner FROM workspaces WHERE status='deleting'")
            ]

    def _verify_locked(self, conn, job, protected: set) -> None:
        """Defence in depth before anything is deleted: every owner is still this user's,
        still 'deleting', and not a shared/system login workspace."""
        user = conn.execute(
            "SELECT status FROM users WHERE user_id=?", (job["user_id"],)
        ).fetchone()
        if user is None or user[0] != "deleting":
            raise IdentityError("deletion_state_invalid")
        for item in self._owners(job):
            owner = item["owner"]
            row = conn.execute("SELECT status FROM workspaces WHERE owner=?", (owner,)).fetchone()
            members = {
                r[0]
                for r in conn.execute("SELECT user_id FROM memberships WHERE owner=?", (owner,))
            }
            if row is None or row[0] != "deleting" or members != {job["user_id"]}:
                raise IdentityError("deletion_state_invalid")
            if owner in protected:
                raise IdentityError("deletion_blocked", details={"reason": "system"})

    # ------------------------------------------------------------------ state machine

    def _launch(self, deletion_id: str) -> None:
        task = self.tasks.get(deletion_id)
        if task is not None and not task.done():
            return
        self.tasks[deletion_id] = asyncio.create_task(self.run(deletion_id))

    def _say(self, text: str) -> None:
        if self.notify is None:
            return
        try:
            self.notify(text)
        except Exception:  # noqa: BLE001 - a notice never blocks the deletion
            log.warning("deletion notice failed")

    def _audit(self, job, action: str, **detail) -> None:
        self.identity.audit.append(
            "admin",
            admin_id=job["confirmed_by"] or "system",
            action=action,
            target_kind="deletion",
            target_id=job["deletion_id"],
            detail=detail,
        )

    def _advance(self, job, frm: str, to: str, *, counts: dict | None = None) -> None:
        current = now()
        with self.store.connection(write=True) as conn:
            cursor = conn.execute(
                "UPDATE account_deletions SET state=?, last_error=NULL, updated_at=?, "
                "counts_json=COALESCE(?, counts_json) WHERE deletion_id=? AND state=?",
                (
                    to,
                    current,
                    json.dumps(counts, sort_keys=True) if counts is not None else None,
                    job["deletion_id"],
                    frm,
                ),
            )
            if cursor.rowcount != 1:
                raise IdentityError("deletion_state_invalid")
            for item in self._owners(job):
                conn.execute(
                    "UPDATE workspaces SET purge_step=? WHERE owner=? AND status='deleting'",
                    (to, item["owner"]),
                )
            self.identity.audit.append(
                "admin",
                conn,
                admin_id=job["confirmed_by"] or "system",
                action="deletion_step",
                target_kind="deletion",
                target_id=job["deletion_id"],
                detail={"done": frm, "next": to},
            )

    async def run(self, deletion_id: str) -> str:
        """Drive the deletion from its recorded step to the end. Returns the final state."""
        state = None
        try:
            while True:
                with self.store.connection() as conn:
                    job = self._job(conn, deletion_id)
                    if job is None:
                        raise IdentityError("deletion_not_found")
                    state = job["state"]
                    if state not in PURGING:
                        return state
                    self._verify_step(conn, job)
                if state == "purging_business":
                    counts = {}
                    for item in self._owners(job):
                        result = await self.purger.purge_business(
                            item["owner"], purge_id(deletion_id, item["owner"])
                        )
                        counts[self.identity.workspace_id(item["owner"])] = result
                    self._advance(job, state, "purging_files", counts=counts)
                elif state == "purging_files":
                    for item in self._owners(job):
                        self.purger.purge_files(item["owner"], purge_id(deletion_id, item["owner"]))
                    self._advance(job, state, "purging_identity")
                else:
                    self._purge_identity(job)
                    log.warning("account_deletion completed deletion=%s", deletion_id)
                    self._say(brand(f"播伴AI账号注销：删除已完成（编号 {deletion_id[:8]}）。"))
                    return "deleted"
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - recorded, retried from the console
            failure = str(getattr(error, "code", None) or "deletion_step_failed")[:64]
            current = now()
            with self.store.connection(write=True) as conn:
                conn.execute(
                    "UPDATE account_deletions SET last_error=?, attempts=attempts+1, "
                    "updated_at=? WHERE deletion_id=?",
                    (failure, current, deletion_id),
                )
                job = self._job(conn, deletion_id)
            if job is not None:
                self._audit(job, "deletion_failed", step=state, code=failure)
            log.warning(
                "account_deletion failed deletion=%s step=%s failure=%s",
                deletion_id,
                state,
                failure,
            )
            self._say(
                brand(f"播伴AI 账号注销：删除在「{state}」这一步没完成（编号 {deletion_id[:8]}，"
                f"程序码 {failure[:40]}），请到后台重试。")
            )
            return state or "unknown"

    def _verify_step(self, conn, job) -> None:
        if job["confirmed_at"] is None or not job["confirmed_by"]:
            raise IdentityError("deletion_state_invalid")
        if job["state"] == "purging_business":
            # Nothing deleted yet in this attempt: check ownership again.
            self._verify_locked(conn, job, set(self.protected_owners() or ()))
        if job["state"] in ("purging_business", "purging_files") and self.purger is None:
            raise IdentityError("deletion_unavailable")

    def _purge_identity(self, job) -> None:
        """Last step, one transaction: personal data gone, tombstones left."""
        current = now()
        user_id = job["user_id"]
        with self.store.connection(write=True) as conn:
            fresh = self._job(conn, job["deletion_id"])
            if fresh is None or fresh["state"] != "purging_identity":
                raise IdentityError("deletion_state_invalid")
            user = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            if user is None:
                raise IdentityError("user_not_found")
            phone_hash = user["phone_hash"]
            removed = {}
            for table, where, arg in (
                ("sessions", "user_id=?", user_id),
                ("memberships", "user_id=?", user_id),
                ("identities", "user_id=?", user_id),
                ("consents", "user_id=?", user_id),
                ("sms_challenges", "phone_hash=?", phone_hash),
            ):
                removed[table] = conn.execute(f"DELETE FROM {table} WHERE {where}", (arg,)).rowcount
            conn.execute(
                "UPDATE users SET status='deleted', phone_cipher=X'', phone_key_id='', "
                "phone_hash=?, phone_masked='', last_login_at=NULL, disabled_reason=NULL, "
                "updated_at=? WHERE user_id=?",
                ("deleted:" + user_id, current, user_id),
            )
            for item in self._owners(job):
                conn.execute(
                    "UPDATE workspaces SET status='deleted', purge_step='deleted', "
                    "claimed_by=NULL, claim_basis=NULL, disabled_reason=NULL "
                    "WHERE owner=? AND status='deleting'",
                    (item["owner"],),
                )
            conn.execute(
                "UPDATE account_deletions SET state='deleted', finished_at=?, updated_at=?, "
                "last_error=NULL, phone_hash_retained=?, retained_until=? "
                "WHERE deletion_id=? AND state='purging_identity'",
                (
                    current,
                    current,
                    phone_hash if not str(phone_hash).startswith("deleted:") else None,
                    current + PHONE_HASH_RETENTION,
                    job["deletion_id"],
                ),
            )
            self.identity.audit.append(
                "admin",
                conn,
                admin_id=job["confirmed_by"] or "system",
                action="deletion_completed",
                target_kind="deletion",
                target_id=job["deletion_id"],
                detail={"user_id": user_id, "identity_rows": removed},
            )

    async def shutdown(self) -> None:
        tasks = [task for task in self.tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

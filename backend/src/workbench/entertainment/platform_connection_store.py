"""Single-table state, explicit owner/epoch reads and transactional attempt fences."""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from datetime import UTC, datetime
from uuid import uuid4

from .platform_connection_crypto import Envelope
from .platform_connection_models import (
    CONSENT_VERSION,
    CREATOR_DATA_CONSENTS,
    EXTENSION_VERSION,
    PENDING,
    PROTOCOL,
    SCOPE_VERSION,
    ConnectionError,
    scope,
    visible_handle_conflict,
)
from .workspace_reset import check_lease, install_schema


def iso(value):
    return datetime.fromtimestamp(value, UTC).isoformat()


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def retry_blocked(row, identity_available=False):
    # Scope-bound capability limit, not a permanent account ban. Future identity
    # support or a new diagnostic scope can explicitly lift this restriction.
    return bool(
        row
        and not identity_available
        and row["attempt_state"] == "identity_unverified"
        and row["purpose"] == "verify_only"
        and row["scope_version"] == SCOPE_VERSION
    )


class ConnectionStore:
    def __init__(self, store, extension_id=None):
        self.store, self.extension_id = store, extension_id
        with store.connection(True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS platform_connections(
              owner TEXT NOT NULL,epoch INTEGER NOT NULL CHECK(epoch>=0),
              account_id TEXT NOT NULL,platform TEXT NOT NULL CHECK(platform='douyin'),
              connection_id TEXT NOT NULL UNIQUE,fence_revision INTEGER NOT NULL DEFAULT 0,
              credential_revision INTEGER NOT NULL DEFAULT 0,
              connection_state TEXT NOT NULL DEFAULT 'not_connected'
                CHECK(connection_state IN
                  ('not_connected','connected','reconnect_required','disconnected')),
              identity_state TEXT NOT NULL DEFAULT 'unverified'
                CHECK(identity_state IN ('unverified','matched','mismatched')),
              credential_scope_version TEXT,verified_identity_json TEXT,
              key_id TEXT,aead_nonce BLOB,ciphertext BLOB,
              attempt_id TEXT UNIQUE,attempt_state TEXT,
              purpose TEXT CHECK(purpose IN ('verify_only','connect_verified')),
              account_revision INTEGER,issued_at REAL,expires_at REAL,consumed_at REAL,
              validation_deadline REAL,receipt_id TEXT,capability_digest TEXT UNIQUE,
              scope_version TEXT,consent_version TEXT,result_code TEXT,evidence_json TEXT,
              credential_consent_version TEXT,
              PRIMARY KEY(owner,epoch,account_id),
              CHECK(attempt_state IS NULL OR attempt_state IN
                ('awaiting_confirmation','validating','verified','identity_unverified',
                 'failed','cancelled','expired','interrupted')),
              CHECK((key_id IS NULL AND aead_nonce IS NULL AND ciphertext IS NULL) OR
                (key_id IS NOT NULL AND length(aead_nonce)=12 AND ciphertext IS NOT NULL)),
              CHECK(connection_state!='connected' OR
                (identity_state='matched' AND ciphertext IS NOT NULL)))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS connection_nonce_active
                          ON platform_connections(key_id,aead_nonce) WHERE key_id IS NOT NULL""")
            install_schema(db)
            # The shared guard deliberately permits reset DELETE of older-epoch rows.
            for op in ("INSERT", "UPDATE"):
                immutable = (
                    (
                        "OLD.owner IS NOT NEW.owner OR OLD.epoch IS NOT NEW.epoch OR "
                        "OLD.account_id IS NOT NEW.account_id OR "
                        "OLD.connection_id IS NOT NEW.connection_id OR "
                        "OLD.platform IS NOT NEW.platform OR "
                    )
                    if op == "UPDATE"
                    else ""
                )
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS connection_binding_{op.lower()}
                  BEFORE {op} ON platform_connections WHEN {immutable}
                  workspace_lease_mode()!='normal' OR NEW.epoch IS NOT workspace_lease_epoch()
                  BEGIN SELECT RAISE(ABORT,'connection_binding_denied'); END""")

    def lease(self, owner):
        lease = check_lease(self.store)
        if lease.owner != owner:
            raise ConnectionError("connection_owner_mismatch", 403)
        return lease

    def account(self, db, lease, account_id):
        row = db.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind='account' AND id=?",
            (lease.owner, account_id),
        ).fetchone()
        if not row:
            raise ConnectionError("connection_account_missing", 404)
        value = json.loads(row[0])
        if value.get("platform") != "douyin":
            raise ConnectionError("connection_platform_unsupported", 400)
        return value

    @staticmethod
    def row(db, lease, account_id):
        return db.execute(
            "SELECT * FROM platform_connections WHERE owner=? AND epoch=? AND account_id=?",
            (lease.owner, lease.epoch, account_id),
        ).fetchone()

    def read(
        self,
        owner,
        account_id,
        *,
        enabled=False,
        attempt_id=None,
        installation=None,
        identity_available=False,
    ):
        lease = self.lease(owner)
        with self.store.connection(True) as db:
            account = self.account(db, lease, account_id)
            row = self.row(db, lease, account_id)
            if attempt_id is not None and (not row or row["attempt_id"] != attempt_id):
                raise ConnectionError("connection_attempt_gone", 410)
            if row and row["attempt_state"] in PENDING:
                deadline = (
                    row["validation_deadline"]
                    if row["attempt_state"] == "validating"
                    else row["expires_at"]
                )
                if deadline is not None and deadline <= time.time():
                    db.execute(
                        """UPDATE platform_connections SET attempt_state='expired',
                        capability_digest=NULL,fence_revision=fence_revision+1,result_code='attempt_expired'
                        WHERE owner=? AND epoch=? AND account_id=?""",
                        (owner, lease.epoch, account_id),
                    )
                    row = self.row(db, lease, account_id)
            return self.view(
                account, row, enabled, installation, identity_available=identity_available
            )

    @staticmethod
    def view(account, row, enabled, installation=None, *, identity_available=False):
        attempt = None
        if row and row["attempt_id"]:
            attempt = dict(
                id=row["attempt_id"],
                state=row["attempt_state"],
                purpose=row["purpose"],
                expires_at=iso(row["expires_at"]),
                receipt_id=row["receipt_id"],
                result_code=row["result_code"],
                result_detail="new_connection_available"
                if identity_available and row["purpose"] == "verify_only"
                else "identity_verification_unavailable"
                if retry_blocked(row, identity_available)
                else None,
                evidence=json.loads(row["evidence_json"]) if row["evidence_json"] else None,
            )
        return dict(
            enabled=enabled,
            can_start=enabled and identity_available and not retry_blocked(row, identity_available),
            protocol=PROTOCOL,
            installation=installation
            or dict(
                extension_id=None, version=EXTENSION_VERSION, download_url=None, sha256=None
            ),
            account=dict(
                id=account["id"],
                revision=account.get("revision", 1),
                platform="douyin",
                nickname=account.get("nickname", ""),
                handle=account.get("handle"),
                url=account.get("url"),
            ),
            scope=scope(),
            connection=dict(
                id=row["connection_id"] if row else None,
                state=row["connection_state"] if row else "not_connected",
                fence_revision=row["fence_revision"] if row else 0,
                credential_revision=row["credential_revision"] if row else 0,
                identity_state=row["identity_state"] if row else "unverified",
                verified_account=json.loads(row["verified_identity_json"])
                if row and row["verified_identity_json"]
                else None,
                creator_data=(
                    dict(zip(("consent_version", "basis"), consent, strict=True))
                    if (consent := ConnectionStore.creator_data_consent(row))
                    else None
                ),
            ),
            attempt=attempt,
        )

    def create(
        self, owner, account_id, request, *, identity_available=False, purpose="connect_verified"
    ):
        lease = self.lease(owner)
        capability, attempt_id, issued = secrets.token_urlsafe(32), uuid4().hex, time.time()
        with self.store.connection(True) as db:
            account = self.account(db, lease, account_id)
            if account.get("revision", 1) != request.expected_account_revision:
                raise ConnectionError("connection_revision_conflict", 409)
            row = self.row(db, lease, account_id)
            if (row["fence_revision"] if row else None) != request.expected_fence_revision:
                raise ConnectionError("connection_revision_conflict", 409)
            if retry_blocked(row, identity_available):
                raise ConnectionError("connection_identity_unavailable", 409)
            if not row:
                db.execute(
                    """INSERT INTO platform_connections
                    (owner,epoch,account_id,platform,connection_id) VALUES(?,?,?,'douyin',?)""",
                    (owner, lease.epoch, account_id, uuid4().hex),
                )
            db.execute(
                """UPDATE platform_connections SET fence_revision=fence_revision+1,
                attempt_id=?,attempt_state='awaiting_confirmation',purpose=?,
                account_revision=?,issued_at=?,expires_at=?,consumed_at=NULL,validation_deadline=NULL,
                receipt_id=NULL,capability_digest=?,scope_version=?,consent_version=?,
                result_code=NULL,evidence_json=NULL WHERE owner=? AND epoch=? AND account_id=?""",
                (
                    attempt_id,
                    purpose,
                    request.expected_account_revision,
                    issued,
                    issued + 600,
                    digest(capability),
                    SCOPE_VERSION,
                    CONSENT_VERSION,
                    owner,
                    lease.epoch,
                    account_id,
                ),
            )
        return dict(
            capability=capability,
            attempt_id=attempt_id,
            expires_at=iso(issued + 600),
            protocol=PROTOCOL,
            extension_id=self.extension_id,
            extension_version=request.extension_version or EXTENSION_VERSION,
            scope=scope(purpose),
        )

    def locate(self, capability):
        # Only this internal lookup is allowed without an already-bound owner lease.
        with self.store.connection() as db:
            row = db.execute(
                """SELECT owner,epoch,account_id,attempt_id,fence_revision
                FROM platform_connections WHERE capability_digest=?""",
                (digest(capability),),
            ).fetchone()
            if not row:
                raise ConnectionError("connection_attempt_gone", 410)
            return dict(row)

    def consume(self, locator, request, *, busy=False):
        lease = self.lease(locator["owner"])
        conflict = False
        with self.store.connection(True) as db:
            row = self.row(db, lease, locator["account_id"])
            if (
                not row
                or row["attempt_id"] != request.attempt_id
                or row["fence_revision"] != locator["fence_revision"]
                or row["capability_digest"] != digest(request.capability)
            ):
                raise ConnectionError("connection_attempt_gone", 410)
            if row["consumed_at"] is not None:
                raise ConnectionError("connection_capability_consumed", 409)
            if row["expires_at"] <= time.time() or row["attempt_state"] != "awaiting_confirmation":
                raise ConnectionError("connection_attempt_gone", 410)
            account = self.account(db, lease, locator["account_id"])
            if account.get("revision", 1) != row["account_revision"]:
                raise ConnectionError("connection_revision_conflict", 409)
            if (
                row["purpose"] != "connect_verified"
                or row["scope_version"] != SCOPE_VERSION
                or row["consent_version"] != CONSENT_VERSION
            ):
                raise ConnectionError("connection_identity_unconfigured", 409)
            conflict = bool(
                visible_handle_conflict(
                    account.get("handle"), request.preview.handle if request.preview else None
                )
            )
            receipt = uuid4().hex
            code = (
                "connection_handle_conflict" if conflict else "verification_busy" if busy else None
            )
            db.execute(
                """UPDATE platform_connections SET consumed_at=?,validation_deadline=?,
                receipt_id=?,attempt_state=?,result_code=?
                WHERE owner=? AND epoch=? AND account_id=?""",
                (
                    time.time(),
                    time.time() + 20,
                    receipt,
                    "failed" if busy or conflict else "validating",
                    code,
                    lease.owner,
                    lease.epoch,
                    locator["account_id"],
                ),
            )
            snapshot = dict(self.row(db, lease, locator["account_id"]))
        # Commit the bounded failure before returning a safe code. No provider is started.
        if conflict:
            raise ConnectionError("connection_handle_conflict", 409)
        return snapshot

    def active(self, snapshot):
        lease = self.lease(snapshot["owner"])
        with self.store.connection() as db:
            row = self.row(db, lease, snapshot["account_id"])
            account = self.account(db, lease, snapshot["account_id"])
            if (
                not row
                or row["attempt_id"] != snapshot["attempt_id"]
                or row["fence_revision"] != snapshot["fence_revision"]
                or row["attempt_state"] != "validating"
                or row["validation_deadline"] <= time.time()
                or account.get("revision", 1) != snapshot["account_revision"]
            ):
                raise ConnectionError("connection_attempt_gone", 410)
            return lease

    def finish(self, snapshot, result_code, evidence=None, *, failed=False):
        self.active(snapshot)
        lease = self.lease(snapshot["owner"])
        with self.store.connection(True) as db:
            # No await between active() and this transaction; recheck every durable fence anyway.
            row = self.row(db, lease, snapshot["account_id"])
            account = self.account(db, lease, snapshot["account_id"])
            if (
                not row
                or row["attempt_id"] != snapshot["attempt_id"]
                or row["fence_revision"] != snapshot["fence_revision"]
                or row["attempt_state"] != "validating"
                or row["purpose"] not in ("verify_only", "connect_verified")
                or row["validation_deadline"] <= time.time()
                or account.get("revision", 1) != snapshot["account_revision"]
            ):
                raise ConnectionError("connection_attempt_gone", 410)
            db.execute(
                """UPDATE platform_connections SET attempt_state=?,result_code=?,evidence_json=?
                WHERE owner=? AND epoch=? AND account_id=?""",
                (
                    "failed" if failed else "identity_unverified",
                    result_code,
                    json.dumps(evidence, separators=(",", ":")) if evidence else None,
                    lease.owner,
                    lease.epoch,
                    snapshot["account_id"],
                ),
            )

    def commit_verified(self, snapshot, identity, cookie, crypto):
        self.active(snapshot)
        lease = self.lease(snapshot["owner"])
        with self.store.connection(True) as db:
            row = self.row(db, lease, snapshot["account_id"])
            account = self.account(db, lease, snapshot["account_id"])
            if (
                not row
                or row["attempt_id"] != snapshot["attempt_id"]
                or row["fence_revision"] != snapshot["fence_revision"]
                or row["attempt_state"] != "validating"
                or row["purpose"] != "connect_verified"
                or row["scope_version"] != SCOPE_VERSION
                or row["consent_version"] != CONSENT_VERSION
                or row["validation_deadline"] <= time.time()
                or account.get("revision", 1) != snapshot["account_revision"]
            ):
                raise ConnectionError("connection_attempt_gone", 410)
            if (
                not isinstance(account.get("uid"), str)
                or identity["uid"] != account["uid"]
                or (
                    identity.get("sec_uid") is not None
                    and identity["sec_uid"] != account.get("sec_uid")
                )
            ):
                raise ConnectionError("connection_identity_mismatch", 409)
            revision = row["credential_revision"] + 1
            envelope = crypto.encrypt(
                cookie,
                owner=lease.owner,
                epoch=lease.epoch,
                account_id=snapshot["account_id"],
                connection_id=row["connection_id"],
                credential_revision=revision,
                scope_version=SCOPE_VERSION,
            )
            verified = {
                "uid": identity["uid"],
                "nickname": account.get("nickname"),
                "handle": account.get("handle"),
            }
            db.execute(
                """UPDATE platform_connections SET credential_revision=?,
                connection_state='connected',identity_state='matched',credential_scope_version=?,
                credential_consent_version=?,
                verified_identity_json=?,key_id=?,aead_nonce=?,ciphertext=?,attempt_state='verified',
                result_code='connected',capability_digest=NULL,evidence_json=NULL
                WHERE owner=? AND epoch=? AND account_id=?""",
                (
                    revision,
                    SCOPE_VERSION,
                    row["consent_version"],
                    json.dumps(verified, separators=(",", ":")),
                    envelope.key_id,
                    envelope.nonce,
                    envelope.ciphertext,
                    lease.owner,
                    lease.epoch,
                    snapshot["account_id"],
                ),
            )

    def credential(self, owner, account_id, request, crypto):
        lease = self.lease(owner)
        with self.store.connection() as db:
            row = self.row(db, lease, account_id)
            account = self.account(db, lease, account_id)
            if (
                not row
                or row["connection_id"] != request.expected_connection_id
                or row["fence_revision"] != request.expected_fence_revision
                or row["credential_revision"] != request.expected_credential_revision
                or row["connection_state"] != "connected"
                or row["identity_state"] != "matched"
                or row["attempt_state"] in PENDING
                or row["account_revision"] != account.get("revision", 1)
            ):
                raise ConnectionError("connection_conflict", 409)
            if not row["verified_identity_json"] or json.loads(row["verified_identity_json"]).get(
                "uid"
            ) != account.get("uid"):
                raise ConnectionError("connection_identity_mismatch", 409)
            snapshot = dict(row)
            value = crypto.decrypt(
                Envelope(row["key_id"], row["aead_nonce"], row["ciphertext"]),
                owner=owner,
                epoch=lease.epoch,
                account_id=account_id,
                connection_id=row["connection_id"],
                credential_revision=row["credential_revision"],
                scope_version=row["credential_scope_version"],
            )
            return snapshot, account, value

    @staticmethod
    def creator_data_consent(row):
        """(version, basis) under which this saved login may be used, or None.

        Only a login saved under the current consent text counts; there is no fallback.
        """
        if not row or row["connection_state"] != "connected" or not row["ciphertext"]:
            return None
        version = row["credential_consent_version"]
        basis = CREATOR_DATA_CONSENTS.get(version)
        return (version, basis) if basis else None

    def authorized_credential(self, owner, account_id, crypto):
        """Cookie for the streamer's own creator data, or None when not connected.

        Same identity checks as credential(); used for the account's own creator statistics
        and for its own live room. Disconnecting clears the ciphertext, so both stop.
        """
        lease = self.lease(owner)
        with self.store.connection() as db:
            row = self.row(db, lease, account_id)
            if (
                not row
                or row["connection_state"] != "connected"
                or row["identity_state"] != "matched"
                or row["attempt_state"] in PENDING
                or not row["ciphertext"]
                or not self.creator_data_consent(row)
            ):
                return None
            account = self.account(db, lease, account_id)
            if row["account_revision"] != account.get("revision", 1):
                return None
            if not row["verified_identity_json"] or json.loads(row["verified_identity_json"]).get(
                "uid"
            ) != account.get("uid"):
                return None
            value = crypto.decrypt(
                Envelope(row["key_id"], row["aead_nonce"], row["ciphertext"]),
                owner=owner,
                epoch=lease.epoch,
                account_id=account_id,
                connection_id=row["connection_id"],
                credential_revision=row["credential_revision"],
                scope_version=row["credential_scope_version"],
            )
            return dict(row), value

    def check_credential_current(
        self, snapshot, *, expired=False, code="connection_session_expired"
    ):
        lease = self.lease(snapshot["owner"])
        with self.store.connection(True) as db:
            row = self.row(db, lease, snapshot["account_id"])
            account = self.account(db, lease, snapshot["account_id"])
            if (
                not row
                or row["connection_id"] != snapshot["connection_id"]
                or row["fence_revision"] != snapshot["fence_revision"]
                or row["credential_revision"] != snapshot["credential_revision"]
                or row["connection_state"] != "connected"
                or account.get("revision", 1) != snapshot["account_revision"]
            ):
                raise ConnectionError("connection_conflict", 409)
            if expired:
                db.execute(
                    """UPDATE platform_connections SET connection_state='reconnect_required',
                    attempt_state='failed',result_code=?,key_id=NULL,
                    aead_nonce=NULL,ciphertext=NULL,credential_revision=credential_revision+1,
                    fence_revision=fence_revision+1 WHERE owner=? AND epoch=? AND account_id=?""",
                    (code, lease.owner, lease.epoch, snapshot["account_id"]),
                )

    def cancel(self, owner, account_id, attempt_id, request):
        lease = self.lease(owner)
        with self.store.connection(True) as db:
            self.account(db, lease, account_id)
            row = self.row(db, lease, account_id)
            if not row or row["attempt_id"] != attempt_id:
                raise ConnectionError("connection_attempt_gone", 410)
            if row["fence_revision"] != request.expected_fence_revision:
                raise ConnectionError("connection_revision_conflict", 409)
            if row["attempt_state"] not in PENDING:
                raise ConnectionError("connection_attempt_finished", 409)
            db.execute(
                """UPDATE platform_connections SET fence_revision=fence_revision+1,
                attempt_state='cancelled',capability_digest=NULL,result_code='cancelled'
                WHERE owner=? AND epoch=? AND account_id=?""",
                (owner, lease.epoch, account_id),
            )

    def disconnect(self, owner, account_id, request):
        lease = self.lease(owner)
        with self.store.connection(True) as db:
            self.account(db, lease, account_id)
            row = self.row(db, lease, account_id)
            expected = (
                request.expected_connection_id,
                request.expected_fence_revision,
                request.expected_credential_revision,
            )
            if not row and expected == (None, None, None):
                return
            if not row or expected != (
                row["connection_id"],
                row["fence_revision"],
                row["credential_revision"],
            ):
                raise ConnectionError("connection_revision_conflict", 409)
            db.execute(
                """UPDATE platform_connections SET fence_revision=fence_revision+1,
                credential_revision=credential_revision+1,connection_state='disconnected',
                identity_state='unverified',key_id=NULL,aead_nonce=NULL,ciphertext=NULL,
                credential_scope_version=NULL,credential_consent_version=NULL,
                verified_identity_json=NULL,
                attempt_state=CASE WHEN attempt_state='identity_unverified' THEN attempt_state
                  WHEN attempt_id IS NULL THEN NULL ELSE 'cancelled' END,
                capability_digest=NULL,result_code=CASE WHEN attempt_state='identity_unverified'
                  THEN result_code ELSE 'disconnected' END
                WHERE owner=? AND epoch=? AND account_id=?""",
                (owner, lease.epoch, account_id),
            )

    def recover(self, owner):
        lease = self.lease(owner)
        with self.store.connection(True) as db:
            db.execute(
                """UPDATE platform_connections SET attempt_state='interrupted',
                fence_revision=fence_revision+1,capability_digest=NULL,result_code='interrupted'
                WHERE owner=? AND epoch=?
                AND attempt_state IN ('awaiting_confirmation','validating')""",
                (owner, lease.epoch),
            )

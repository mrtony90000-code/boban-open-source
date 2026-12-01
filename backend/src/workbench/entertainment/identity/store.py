"""``identity.sqlite3``: schema and connections."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from workbench.runtime.sqlite_runtime import journal_mode

SCHEMA_VERSION = "1"
FILENAME = "identity.sqlite3"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  user_id TEXT PRIMARY KEY,
  status TEXT NOT NULL CHECK(status IN ('active','disabled','deleting','deleted')),
  phone_cipher BLOB NOT NULL, phone_key_id TEXT NOT NULL,
  phone_hash TEXT NOT NULL UNIQUE, phone_masked TEXT NOT NULL,
  created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, last_login_at INTEGER,
  deleting_at INTEGER, disabled_reason TEXT);
CREATE TABLE IF NOT EXISTS identities(
  user_id TEXT NOT NULL REFERENCES users(user_id),
  kind TEXT NOT NULL CHECK(kind IN ('wechat')),
  subject_hash TEXT NOT NULL UNIQUE, subject_cipher BLOB NOT NULL, openid_cipher BLOB,
  key_id TEXT NOT NULL, created_at INTEGER NOT NULL, PRIMARY KEY(user_id, kind));
CREATE TABLE IF NOT EXISTS workspaces(
  owner TEXT PRIMARY KEY, workspace_id TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK(status IN
    ('unclaimed','active','system','disabled','deleting','deleted')),
  origin TEXT NOT NULL CHECK(origin IN ('beta','created')),
  registered_at INTEGER NOT NULL, claimed_at INTEGER, claimed_by TEXT, claim_basis TEXT,
  disabled_reason TEXT, purge_step TEXT);
CREATE TABLE IF NOT EXISTS memberships(
  user_id TEXT NOT NULL REFERENCES users(user_id),
  owner TEXT NOT NULL REFERENCES workspaces(owner),
  role TEXT NOT NULL CHECK(role IN ('owner','operator','viewer')),
  created_at INTEGER NOT NULL, PRIMARY KEY(user_id, owner));
CREATE INDEX IF NOT EXISTS memberships_owner ON memberships(owner);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY, session_ref TEXT NOT NULL UNIQUE,
  user_id TEXT NOT NULL REFERENCES users(user_id), current_owner TEXT,
  created_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL,
  idle_expires_at INTEGER NOT NULL, absolute_expires_at INTEGER NOT NULL,
  ip_prefix TEXT NOT NULL, ua_summary TEXT NOT NULL,
  revoked_at INTEGER, revoked_reason TEXT);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS legacy_device_revocations(
  owner TEXT PRIMARY KEY, revoked_at INTEGER NOT NULL, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sms_challenges(
  challenge_id TEXT PRIMARY KEY, phone_hash TEXT NOT NULL,
  purpose TEXT NOT NULL CHECK(purpose IN ('login','admin_login','reverify')),
  code_mac TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, consumed_at INTEGER, superseded_at INTEGER,
  send_status TEXT NOT NULL DEFAULT 'pending');
CREATE INDEX IF NOT EXISTS sms_challenges_phone ON sms_challenges(phone_hash, created_at);
CREATE TABLE IF NOT EXISTS captchas(
  captcha_id TEXT PRIMARY KEY, answer_mac TEXT NOT NULL,
  created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, consumed_at INTEGER);
CREATE TABLE IF NOT EXISTS rate_counters(
  scope TEXT NOT NULL, key TEXT NOT NULL, window_start INTEGER NOT NULL, count INTEGER NOT NULL,
  PRIMARY KEY(scope, key, window_start));
CREATE TABLE IF NOT EXISTS rate_locks(
  scope TEXT NOT NULL, key TEXT NOT NULL, until INTEGER NOT NULL, PRIMARY KEY(scope, key));
CREATE TABLE IF NOT EXISTS consents(
  user_id TEXT NOT NULL REFERENCES users(user_id),
  doc TEXT NOT NULL CHECK(doc IN ('terms','privacy')), version TEXT NOT NULL,
  agreed_at INTEGER NOT NULL, ip_prefix TEXT NOT NULL, PRIMARY KEY(user_id, doc, version));
CREATE TABLE IF NOT EXISTS admins(
  admin_id TEXT PRIMARY KEY, phone_hash TEXT NOT NULL UNIQUE, phone_cipher BLOB NOT NULL,
  phone_key_id TEXT NOT NULL, phone_masked TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('super','support')),
  totp_cipher BLOB NOT NULL, totp_last_step INTEGER, recovery_hashes TEXT NOT NULL,
  failed_count INTEGER NOT NULL DEFAULT 0, locked_until INTEGER,
  status TEXT NOT NULL CHECK(status IN ('active','disabled')), created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS admin_sessions(
  token_hash TEXT PRIMARY KEY, admin_id TEXT NOT NULL REFERENCES admins(admin_id),
  created_at INTEGER NOT NULL, last_seen_at INTEGER NOT NULL,
  idle_expires_at INTEGER NOT NULL, absolute_expires_at INTEGER NOT NULL,
  ip_prefix TEXT NOT NULL, revoked_at INTEGER);
CREATE TABLE IF NOT EXISTS admin_confirm_tokens(
  token_hash TEXT PRIMARY KEY, admin_id TEXT NOT NULL, created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL, consumed_at INTEGER);
CREATE TABLE IF NOT EXISTS admin_audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, admin_id TEXT NOT NULL,
  action TEXT NOT NULL, target_kind TEXT, target_id TEXT, reason TEXT, ip_prefix TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}', prev_hash TEXT NOT NULL, row_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS user_audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, user_id TEXT,
  action TEXT NOT NULL, target_kind TEXT, target_id TEXT, ip_prefix TEXT,
  detail_json TEXT NOT NULL DEFAULT '{}', prev_hash TEXT NOT NULL, row_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS account_deletions(
  deletion_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
  owners_json TEXT NOT NULL DEFAULT '[]',
  state TEXT NOT NULL CHECK(state IN
    ('deleting','cancelled','purging_business','purging_files','purging_identity','deleted')),
  requested_at INTEGER NOT NULL, cooling_until INTEGER NOT NULL,
  cancelled_at INTEGER, confirmed_at INTEGER, confirmed_by TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, updated_at INTEGER NOT NULL,
  finished_at INTEGER, counts_json TEXT NOT NULL DEFAULT '{}',
  phone_hash_retained TEXT, retained_until INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS account_deletions_open ON account_deletions(user_id)
  WHERE state NOT IN ('cancelled','deleted');
CREATE TRIGGER IF NOT EXISTS admin_audit_no_update BEFORE UPDATE ON admin_audit
  BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END;
CREATE TRIGGER IF NOT EXISTS admin_audit_no_delete BEFORE DELETE ON admin_audit
  BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END;
CREATE TRIGGER IF NOT EXISTS user_audit_no_update BEFORE UPDATE ON user_audit
  BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END;
CREATE TRIGGER IF NOT EXISTS user_audit_no_delete BEFORE DELETE ON user_audit
  BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END
"""


class IdentityStore:
    def __init__(self, data_root: Path):
        root = Path(data_root)
        self.path = root / FILENAME
        if self.path.is_symlink():
            raise ValueError("identity_database_symlink_forbidden")
        created = not self.path.exists()
        with self.connection(write=True) as conn:
            for statement in SCHEMA.split(";\n"):
                if statement.strip():
                    conn.execute(statement)
            conn.execute(
                "INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,)
            )
        if created:
            self.path.chmod(0o600)
        with self.connection() as conn:
            conn.execute("PRAGMA journal_mode=" + journal_mode())

    @contextmanager
    def connection(self, write: bool = False):
        conn = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                conn.execute("BEGIN IMMEDIATE")
            yield conn
            if write:
                conn.execute("COMMIT")
        except BaseException:
            if write and conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

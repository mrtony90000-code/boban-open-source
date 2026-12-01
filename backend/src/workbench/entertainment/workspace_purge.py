"""Account deletion, business side: remove ONE workspace owner's business
rows, its 一键初始化 archives and its owned files, for good.

Only the identity deletion state machine (``identity/deletion.py``) calls this, after a ``super``
admin confirmed the deletion in the console (P4: no automatic deletion in phase 1). No request
path reaches it.

Resumable: every step is journalled in ``workspace_purges`` (business database) and repeating a
step is harmless. The order matters:

1. ``draining``: ``workspace_control`` moves to phase ``purging`` with ``reset_id = purge_id``
   and ``epoch + 1`` (exactly like a reset accepting): no normal lease can be captured and the
   guard triggers deny every normal write for this owner from here on. Tasks are signalled,
   quiesced through the product's own stop path and drained.
2. ``staging``: the owned-file manifest is captured with the same inode/xattr identity as a
   reset (``WorkspaceResetManager._manifest``: only paths provably exclusive to this owner),
   plus the owner's ``workspace-archive/<reset_id>`` directories. Each item is moved under
   ``workspace-reset-trash/<purge_id>/items/<n>``; a move interrupted after the rename is
   recognised on resume (``OwnedFiles.move``).
3. ``rows_deleted``: ONE business transaction, under the restricted reset scope, deletes the
   owner's rows of every ``OWNER_TABLES`` table, of every archive mirror table, the
   archive index, the reset journal and the owner's rows of the server-wide session tables.
4. ``complete``: staged files are purged (fd based, identity checked), the journal drops the
   paths, and ``workspace_control`` stays as a tombstone in phase ``purged`` so that no lease for
   this owner can ever be captured again.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime

from .workspace_archive import ARCHIVE_FILES_ROOT, delete_owner_archives, owner_archive_ids
from .workspace_reset import OWNER_TABLES, WorkspaceResetError, _reset_scope, _state

PURGE_PHASE = "purging"
PURGED_PHASE = "purged"
PURGE_ID = re.compile(r"[a-f0-9]{32}")
OWNER = re.compile(r"[a-f0-9]{48}")
# Server-wide tables (no workspace guard) whose rows name the owner in a column.
SERVER_TABLES = (("live_assignments", "owner"),)

DDL = """CREATE TABLE IF NOT EXISTS workspace_purges(
    owner TEXT PRIMARY KEY, purge_id TEXT NOT NULL UNIQUE, phase TEXT NOT NULL,
    from_epoch INTEGER NOT NULL, to_epoch INTEGER NOT NULL,
    manifest_json TEXT NOT NULL DEFAULT '[]', counts_json TEXT NOT NULL DEFAULT '{}',
    error_code TEXT, started_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT)"""


class PurgeError(WorkspaceResetError):
    """Program code only (never a path, payload or credential)."""

    def __init__(self, code):
        super().__init__(code, "资料暂时没能删除完成，可以稍后再试一次。", 409)


def _now():
    return datetime.now(UTC).isoformat()


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class WorkspacePurger:
    """Wraps the running ``WorkspaceResetManager`` (its database helper, file identity,
    registry and quiesce path); holds no state of its own besides the journal table."""

    def __init__(self, resets, *, drain_timeout=None):
        self.resets = resets
        self.registry = resets.registry
        self.drain_timeout = drain_timeout or resets.drain_timeout

    # -- journal -------------------------------------------------------------------------

    @staticmethod
    def _journal(db, owner):
        """Journal row of ``owner`` or None; read-only (the table may not exist yet)."""
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_purges'"
        ).fetchone():
            return None
        row = db.execute("SELECT * FROM workspace_purges WHERE owner=?", (owner,)).fetchone()
        return dict(row) if row else None

    def status(self, owner):
        """Read-only progress for the console: phase, item counts, row counts (no paths)."""
        with self.resets._db() as db:
            row = self._journal(db, owner)
        if row is None:
            return None
        manifest = json.loads(row["manifest_json"])
        return {
            "phase": row["phase"],
            "files_total": len(manifest),
            "files_done": sum(1 for item in manifest if item.get("state") == "deleted"),
            "counts": json.loads(row["counts_json"]),
            "error_code": row["error_code"],
        }

    def _save(self, owner, purge_id, phase, *, manifest=None, counts=None, error=None):
        with self.resets._db(True) as db:
            row = self._journal(db, owner)
            if row is None or row["purge_id"] != purge_id:
                raise PurgeError("purge_journal_missing")
            db.execute(
                "UPDATE workspace_purges SET phase=?,manifest_json=?,counts_json=?,error_code=?,"
                "updated_at=? WHERE owner=?",
                (
                    phase,
                    _json(manifest) if manifest is not None else row["manifest_json"],
                    _json(counts) if counts is not None else row["counts_json"],
                    error,
                    _now(),
                    owner,
                ),
            )

    def _check(self, owner, purge_id):
        if not (isinstance(owner, str) and OWNER.fullmatch(owner)):
            raise PurgeError("purge_owner_invalid")
        if not (isinstance(purge_id, str) and PURGE_ID.fullmatch(purge_id)):
            raise PurgeError("purge_id_invalid")

    # -- step 1: fence ---------------------------------------------------------------------

    def _begin(self, owner, purge_id):
        """Journal row + control fence, idempotent. Returns the journal row."""
        with self.registry.registration_barrier():
            with self.resets._db(True) as db:
                db.execute(DDL)
                row = self._journal(db, owner)
                if row is not None:
                    if row["purge_id"] != purge_id:
                        raise PurgeError("purge_id_mismatch")
                    if row["phase"] in ("draining", "staging"):
                        epoch, phase, reset_id = _state(db, owner)
                        if phase != PURGE_PHASE or reset_id != purge_id:
                            raise PurgeError("purge_fence_lost")
                    return row
                epoch, phase, _ = _state(db, owner)
                if phase != "ready":
                    # A reset (or anything else) owns the workspace: never interleave.
                    raise PurgeError("purge_workspace_busy")
                db.execute(
                    """INSERT INTO workspace_control VALUES(?,?,?,?,?)
                    ON CONFLICT(owner) DO UPDATE SET epoch=excluded.epoch,phase=excluded.phase,
                    reset_id=excluded.reset_id,updated_at=excluded.updated_at""",
                    (owner, epoch + 1, PURGE_PHASE, purge_id, _now()),
                )
                db.execute(
                    "INSERT INTO workspace_purges(owner,purge_id,phase,from_epoch,to_epoch,"
                    "started_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                    (owner, purge_id, "draining", epoch, epoch + 1, _now(), _now()),
                )
                row = self._journal(db, owner)
            # Registration barrier held across the commit: no task registers in between.
            self.registry.fence(owner, row["to_epoch"])
        return row

    # -- step 2: drain + stage ---------------------------------------------------------------

    async def _drain(self, owner):
        self.registry.signal(owner)
        await asyncio.wait_for(self.resets.quiesce_owner(owner), timeout=self.drain_timeout)
        await self.registry.stop_and_drain(owner, self.drain_timeout)

    @staticmethod
    def _archive_dirs(db, owner):
        """``workspace-archive/<reset_id>`` of this owner's own archives (one owner per id)."""
        try:
            return [f"{ARCHIVE_FILES_ROOT}/{rid}" for rid in owner_archive_ids(db, owner)]
        except ValueError as error:
            raise PurgeError("purge_archive_id_invalid") from error

    def _stage(self, owner, purge_id, row):
        manifest = json.loads(row["manifest_json"])
        if row["phase"] == "draining":
            with self.resets._db() as db:
                extra = self._archive_dirs(db, owner)
            manifest = self.resets._manifest(owner, purge_id, False, extra)
            self._save(owner, purge_id, "staging", manifest=manifest)
        for item in manifest:
            if item.get("identity", {}).get("version") != 2:
                raise PurgeError("purge_file_identity_missing")
            if item["state"] == "pending":
                self.resets._stage_item(item)
                item["state"] = "staged"
                self._save(owner, purge_id, "staging", manifest=manifest)
            else:
                self.resets._source_absent(item)
                self.resets.files.validate(item["staged"], item["identity"], staged=True)
        return manifest

    # -- step 3: rows ---------------------------------------------------------------------

    def _delete_rows(self, owner, purge_id, row):
        counts = {}
        with _reset_scope(owner, row["to_epoch"], purge_id), self.resets._db(True) as db:
            # guard_connection (inside _db) re-checks the fence under the write lock.
            current = self._journal(db, owner)
            if current is None or current["purge_id"] != purge_id:
                raise PurgeError("purge_journal_missing")
            if current["phase"] != "staging":
                return json.loads(current["counts_json"])
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in OWNER_TABLES:
                if table in tables:
                    counts[table] = db.execute(
                        f"DELETE FROM {table} WHERE owner=?", (owner,)
                    ).rowcount
            counts.update(delete_owner_archives(db, owner))
            if "workspace_resets" in tables:
                counts["workspace_resets"] = db.execute(
                    "DELETE FROM workspace_resets WHERE owner=?", (owner,)
                ).rowcount
            for table, column in SERVER_TABLES:
                if table in tables:
                    counts[table] = db.execute(
                        f"DELETE FROM {table} WHERE {column}=?", (owner,)
                    ).rowcount
            db.execute(
                "UPDATE workspace_purges SET phase='rows_deleted',counts_json=?,error_code=NULL,"
                "updated_at=? WHERE owner=? AND purge_id=?",
                (_json(counts), _now(), owner, purge_id),
            )
        return counts

    async def purge_business(self, owner, purge_id):
        """Steps 1–3. Returns the deleted row counts per table. Safe to call again."""
        self._check(owner, purge_id)
        row = self._begin(owner, purge_id)
        if row["phase"] in ("draining", "staging"):
            with _reset_scope(owner, row["to_epoch"], purge_id):
                try:
                    await self._drain(owner)
                except (TimeoutError, Exception) as error:
                    raise PurgeError("purge_drain_incomplete") from error
                self._stage(owner, purge_id, row)
            with self.resets._db() as db:
                row = self._journal(db, owner)
            return self._delete_rows(owner, purge_id, row)
        return json.loads(row["counts_json"])

    def abort(self, owner, purge_id):
        """Undo the fence while nothing is gone yet (journal still 'draining', or 'staging'
        with every item still pending). Returns True when the workspace is back to 'ready'."""
        self._check(owner, purge_id)
        with self.registry.registration_barrier():
            with self.resets._db(True) as db:
                row = self._journal(db, owner)
                if row is None:
                    return True
                if row["purge_id"] != purge_id:
                    raise PurgeError("purge_id_mismatch")
                manifest = json.loads(row["manifest_json"])
                if row["phase"] not in ("draining", "staging") or any(
                    item.get("state") != "pending" for item in manifest
                ):
                    raise PurgeError("purge_abort_too_late")
                db.execute(
                    "UPDATE workspace_control SET phase='ready',updated_at=? "
                    "WHERE owner=? AND reset_id=? AND phase=?",
                    (_now(), owner, purge_id, PURGE_PHASE),
                )
                db.execute("DELETE FROM workspace_purges WHERE owner=?", (owner,))
                epoch = row["to_epoch"]
            self.registry.open(owner, epoch)
        return True

    # -- step 4: files ---------------------------------------------------------------------

    def purge_files(self, owner, purge_id):
        """Purge the staged files, then leave the tombstone. Safe to call again."""
        self._check(owner, purge_id)
        with self.resets._db() as db:
            row = self._journal(db, owner)
        if row is None or row["purge_id"] != purge_id:
            raise PurgeError("purge_journal_missing")
        if row["phase"] == "complete":
            return
        if row["phase"] != "rows_deleted":
            raise PurgeError("purge_rows_pending")
        manifest = json.loads(row["manifest_json"])
        files = self.resets.files
        for item in manifest:
            self.resets._source_absent(item)
            if item["state"] not in {"deleting", "deleted"}:
                files.validate(item["staged"], item["identity"], staged=True)
                item["state"] = "deleting"
                self._save(owner, purge_id, "rows_deleted", manifest=manifest)
            if item["state"] == "deleted":
                if files.validate(
                    item["staged"], item["identity"], staged=True, deleting=True, absent=True
                ):
                    raise PurgeError("purge_deleted_object_reappeared")
            else:
                self.resets._purge_item(item)
            item["state"] = "deleted"
            self._save(owner, purge_id, "rows_deleted", manifest=manifest)
        self._remove_trash_dirs(purge_id)
        # the owner's 问题反馈 records live outside the owned-file manifest.
        from .feedback import purge_owner as purge_feedback

        purge_feedback(self.resets.root, owner)
        with self.resets._db(True) as db:
            db.execute(
                "UPDATE workspace_purges SET phase='complete',manifest_json='[]',error_code=NULL,"
                "updated_at=?,completed_at=? WHERE owner=? AND purge_id=?",
                (_now(), _now(), owner, purge_id),
            )
            # Tombstone: never 'ready' again, so no lease and no guarded write for this owner.
            db.execute(
                "UPDATE workspace_control SET phase=?,updated_at=? WHERE owner=? AND reset_id=?",
                (PURGED_PHASE, _now(), owner, purge_id),
            )

    def _remove_trash_dirs(self, purge_id):
        """Best effort: the now empty ``workspace-reset-trash/<purge_id>/items`` folders."""
        base = self.resets.root / "workspace-reset-trash" / purge_id
        for path in (base / "items", base):
            try:
                if path.is_dir() and not path.is_symlink():
                    path.rmdir()
            except OSError:
                pass

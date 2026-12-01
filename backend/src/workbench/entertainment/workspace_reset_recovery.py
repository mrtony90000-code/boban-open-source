"""Offline maintenance for an already-confirmed reset. Never exposed by the HTTP API.

Requires an exclusive data-root lock and a process audit before clearing an orphan latch.
It schedules continuation on the next normal startup; it deletes no business data itself.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psutil

from .workspace_reset import (
    OWNER_TABLES,
    WorkspaceResetError,
    _reset_scope,
    guard_connection,
    register_connection,
)


def audit_processes(root):
    """Fail closed if a process still uses this exact root or relevant commands are unreadable."""
    root = Path(root)
    relevant_uids = {os.geteuid(), root.stat().st_uid}
    root = str(root)
    checked = 0
    # Our own launch chain (systemd, sudo, env, uv run, a shell) carries the data root in its
    # arguments but does not write to it; only unrelated processes count.
    try:
        own = {os.getpid(), *(parent.pid for parent in psutil.Process().parents())}
    except psutil.Error:
        raise WorkspaceResetError("reset_process_audit_incomplete") from None
    for process in psutil.process_iter(["pid", "uids"]):
        if process.pid in own:
            continue
        try:
            uids = process.info.get("uids")
            if uids is not None and uids.effective not in relevant_uids:
                continue
            if uids is None:
                raise WorkspaceResetError("reset_process_audit_incomplete")
            arguments = process.cmdline()
            checked += 1
        except psutil.NoSuchProcess:
            continue
        except (psutil.AccessDenied, psutil.ZombieProcess):
            raise WorkspaceResetError("reset_process_audit_incomplete") from None
        if any(root in argument for argument in arguments):
            raise WorkspaceResetError("reset_owned_process_still_running")
    return {"same_uid_processes_checked": checked}


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def resume_confirmed_reset(root, reset_id, *, process_audit=audit_processes):
    """Operator-only, stopped-service recovery. No lease is accepted from a browser."""
    root = Path(root)
    if (
        not root.is_absolute()
        or root != root.resolve()
        or any(p.is_symlink() for p in (root, *root.parents))
    ):
        raise WorkspaceResetError("reset_maintenance_root_invalid")
    lock = root / ".workspace-runtime.lock"
    db_path = root / "entertainment.sqlite3"
    if lock.is_symlink() or db_path.is_symlink() or not db_path.is_file():
        raise WorkspaceResetError("reset_maintenance_root_invalid")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    workers_fd = None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise WorkspaceResetError("workspace_runtime_already_running") from None
        # P2 live workers hold this one shared while they run (live_workers.WorkerLock).
        workers_fd = os.open(
            root / ".workspace-workers.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            fcntl.flock(workers_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(workers_fd)
            workers_fd = None
            raise WorkspaceResetError("workspace_runtime_already_running") from None
        audit = process_audit(root)
        db = sqlite3.connect(db_path)
        try:
            rows = db.execute(
                """SELECT owner,to_epoch,phase,accepted_at,orphan_check_required
                FROM workspace_resets WHERE reset_id=?""",
                (reset_id,),
            ).fetchall()
            if len(rows) != 1:
                raise WorkspaceResetError("workspace_reset_not_found")
            owner, epoch, phase, accepted, latched = rows[0]
            if not accepted or not latched or phase != "blocked_drain":
                raise WorkspaceResetError("reset_maintenance_not_required")
            current = db.execute(
                "SELECT epoch,reset_id FROM workspace_control WHERE owner=?", (owner,)
            ).fetchone()
            if current != (epoch, reset_id):
                raise WorkspaceResetError("reset_maintenance_binding_changed")
            # Audit again directly before the transaction. The service lock remains held.
            audit = process_audit(root)
            with _reset_scope(owner, epoch, reset_id):
                register_connection(db)
                db.execute("BEGIN IMMEDIATE")
                guard_connection(db)
                db.execute(
                    """UPDATE workspace_resets SET orphan_check_required=0,
                    phase='quiescing',error_code=NULL WHERE owner=? AND reset_id=?""",
                    (owner, reset_id),
                )
                db.execute(
                    "UPDATE workspace_control SET phase='quiescing' WHERE owner=? AND reset_id=?",
                    (owner, reset_id),
                )
                db.commit()
            receipt_dir = root / "workspace-maintenance"
            if receipt_dir.is_symlink():
                raise WorkspaceResetError("reset_maintenance_path_invalid")
            receipt_dir.mkdir(mode=0o700, exist_ok=True)
            receipt = {
                "reset_id": reset_id,
                "at": datetime.now(UTC).isoformat(),
                "action": "resume_already_confirmed_reset",
                **audit,
            }
            receipt_path = receipt_dir / (uuid4().hex + ".json")
            receipt_fd = os.open(
                receipt_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(receipt_fd, "w") as output:
                json.dump(receipt, output)
                output.flush()
                os.fsync(output.fileno())
            _sync(receipt_dir)
            marker = root / ".workspace-runtime-state.json"
            if marker.is_symlink():
                raise WorkspaceResetError("workspace_runtime_marker_invalid")
            temp = root / (".workspace-runtime-state-" + uuid4().hex + ".tmp")
            marker_fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(marker_fd, "w") as output:
                json.dump({"clean": True, "orphan_risk": False}, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp, marker)
            _sync(root)
            return {"reset_id": reset_id, "status": "ready_for_startup_resume"}
        finally:
            db.close()
    finally:
        if workers_fd is not None:
            os.close(workers_fd)
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _business_counts(db, owner):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    return {
        table: db.execute(f"SELECT count(*) FROM {table} WHERE owner=?", (owner,)).fetchone()[0]
        for table in OWNER_TABLES
        if table in tables
    }


def _inspect(db, reset_id, root):
    from .workspace_reset_state import cancellation_problem

    db.row_factory = sqlite3.Row
    rows = db.execute("SELECT * FROM workspace_resets WHERE reset_id=?", (reset_id,)).fetchall()
    if len(rows) != 1:
        return {"reset_id": reset_id, "problem": "workspace_reset_not_found"}, None
    row = rows[0]
    control = db.execute(
        "SELECT epoch,phase,reset_id FROM workspace_control WHERE owner=?", (row["owner"],)
    ).fetchone()
    manifest = json.loads(row["file_manifest_json"] or "[]")
    report = {
        "reset_id": reset_id,
        "owner_prefix": row["owner"][:8],
        "phase": row["phase"],
        "error_code": row["error_code"],
        "orphan_check_required": row["orphan_check_required"],
        "quiesce_state": row["quiesce_state"] if "quiesce_state" in row.keys() else None,
        "accepted_at": row["accepted_at"],
        "from_epoch": row["from_epoch"],
        "to_epoch": row["to_epoch"],
        "control": dict(control) if control else None,
        "manifest_states": sorted({item.get("state") for item in manifest}),
        "business_rows": _business_counts(db, row["owner"]),
        "problem": cancellation_problem(row, control, root),
    }
    return report, row


def cancel_stuck_resets(root, reset_ids, *, execute=False, backup_dir=None):
    """Operator-only, stopped-service cancellation of stuck resets.

    作废卡住的初始化、保留全部数据。

    Read-only preflight by default. With execute=True it requires the exclusive runtime lock
    (service stopped), takes a consistent SQLite backup first, then only changes
    workspace_resets / workspace_control rows. No business row and no file is deleted.
    """
    root = Path(root)
    if (
        not root.is_absolute()
        or root != root.resolve()
        or any(p.is_symlink() for p in (root, *root.parents))
    ):
        raise WorkspaceResetError("reset_maintenance_root_invalid")
    db_path = root / "entertainment.sqlite3"
    if db_path.is_symlink() or not db_path.is_file():
        raise WorkspaceResetError("reset_maintenance_root_invalid")
    marker = root / ".workspace-runtime-state.json"
    try:
        runtime_marker = json.loads(marker.read_text()) if marker.is_file() else None
    except (ValueError, OSError):
        runtime_marker = "unreadable"
    if not execute:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            db.execute("PRAGMA query_only=ON")
            # One read transaction: every count comes from the same snapshot.
            db.execute("BEGIN")
            reports = [_inspect(db, reset_id, root)[0] for reset_id in reset_ids]
            db.rollback()
        finally:
            db.close()
        return {"mode": "preflight", "runtime_marker": runtime_marker, "resets": reports}
    if backup_dir is None:
        raise WorkspaceResetError("reset_maintenance_backup_required")
    backup_dir = Path(backup_dir)
    if backup_dir.is_symlink() or backup_dir.resolve().is_relative_to(root):
        raise WorkspaceResetError("reset_maintenance_backup_path_invalid")
    lock = root / ".workspace-runtime.lock"
    if lock.is_symlink():
        raise WorkspaceResetError("reset_maintenance_root_invalid")
    fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise WorkspaceResetError("workspace_runtime_already_running") from None
        db = sqlite3.connect(db_path)
        try:
            before = {}
            for reset_id in reset_ids:
                report, _row = _inspect(db, reset_id, root)
                if report["problem"]:
                    raise WorkspaceResetError(report["problem"])
                before[reset_id] = report
            backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            backup = backup_dir / f"entertainment-before-reset-cancel-{stamp}.sqlite3"
            fd_backup = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            os.close(fd_backup)
            target = sqlite3.connect(backup)
            try:
                db.backup(target)
                ok = target.execute("PRAGMA integrity_check").fetchone()[0]
                copied = target.execute("SELECT count(*) FROM workspace_resets").fetchone()[0]
            finally:
                target.close()
            source = db.execute("SELECT count(*) FROM workspace_resets").fetchone()[0]
            if ok != "ok" or copied != source:
                raise WorkspaceResetError("reset_maintenance_backup_unverified")
            from .workspace_reset_state import cancel_rows, cancellation_problem

            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            for reset_id in before:
                row = db.execute(
                    "SELECT * FROM workspace_resets WHERE reset_id=?", (reset_id,)
                ).fetchone()
                control = db.execute(
                    "SELECT epoch,phase,reset_id FROM workspace_control WHERE owner=?",
                    (row["owner"],),
                ).fetchone()
                if cancellation_problem(row, control, root):
                    db.rollback()
                    raise WorkspaceResetError("reset_maintenance_binding_changed")
                cancel_rows(db, row["owner"], reset_id, reason="reset_cancelled_by_operator")
            # Verify inside the write transaction so a mismatch changes nothing.
            after = {reset_id: _inspect(db, reset_id, root)[0] for reset_id in reset_ids}
            for reset_id in reset_ids:
                if after[reset_id]["business_rows"] != before[reset_id]["business_rows"]:
                    db.rollback()
                    raise WorkspaceResetError("reset_maintenance_business_rows_changed")
            db.commit()
            try:
                receipt_path = _write_receipt(root, backup, before, after)
            except OSError as error:
                raise WorkspaceResetError(
                    "reset_maintenance_receipt_failed",
                    f"已作废并已备份（{backup}），但收据没有写成：{error}",
                ) from error
            return {
                "mode": "executed",
                "backup": str(backup),
                "receipt": str(receipt_path),
                "resets": list(after.values()),
            }
        finally:
            db.close()
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _write_receipt(root, backup, before, after):
    receipt_dir = root / "workspace-maintenance"
    if receipt_dir.is_symlink():
        raise OSError("workspace-maintenance is a symlink")
    receipt_dir.mkdir(mode=0o700, exist_ok=True)
    receipt = {
        "action": "cancel_stuck_resets",
        "at": datetime.now(UTC).isoformat(),
        "backup": str(backup),
        "before": before,
        "after": after,
    }
    receipt_path = receipt_dir / (uuid4().hex + ".json")
    receipt_fd = os.open(receipt_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(receipt_fd, "w") as output:
        json.dump(receipt, output, ensure_ascii=False)
        output.flush()
        os.fsync(output.fileno())
    _sync(receipt_dir)
    return receipt_path


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="停服维护已确认的工作区初始化（续跑或作废）；不提供HTTP入口"
    )
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--reset-id", required=True, action="append")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--resume-confirmed-reset", action="store_true")
    action.add_argument(
        "--cancel-stuck-reset",
        action="store_true",
        help="作废卡住的初始化、保留全部资料。默认只读预检；加 --execute 才执行（须先停服）",
    )
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--backup-dir", type=Path)
    args = parser.parse_args(argv)
    if args.resume_confirmed_reset:
        if len(args.reset_id) != 1 or args.execute or args.backup_dir:
            parser.error("--resume-confirmed-reset takes exactly one --reset-id")
        result = resume_confirmed_reset(args.data_root, args.reset_id[0])
    else:
        try:
            result = cancel_stuck_resets(
                args.data_root, args.reset_id, execute=args.execute, backup_dir=args.backup_dir
            )
        except WorkspaceResetError as error:
            # The operator must see the message too (e.g. the backup path when the receipt
            # could not be written after the cancellation committed).
            print(
                json.dumps({"error": error.code, "message": error.message}, ensure_ascii=False),
                file=sys.stderr,
            )
            raise SystemExit(1) from None
    print(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

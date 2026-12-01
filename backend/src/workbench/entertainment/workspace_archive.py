"""「一键初始化」归档：旧工作区的业务行与自有文件原样留档，新工作区读不到。

归档由 workspace_reset_state 在初始化的同一个写事务里调用；注销时 delete_owner_archives 整体删除；
每日清扫用 prune_archived_documents 让归档里的往场要点同样 90 天到期。不导入
workspace_reset，避免循环。

- 业务行：每张 OWNER_TABLES 表复制到镜像表 ``workspace_archive_<表名>``（多一列
  ``archive_reset_id``，列不声明类型，原值原样保存），然后原表照旧按 owner 删除。平台连接凭据
  （登录密文）在归档时置空，不保留。新工作区从不读镜像表。
  镜像表没有主键和工作区守卫触发器，应用代码从不读取，因此新工作区读不到旧数据。
- 自有文件：从原位置移到 ``workspace-archive/<reset_id>/items/<n>``，不再清除。
- 移除这个账号：只归档一个账号，同样的镜像表和文件位置，
  reset_id 以 ``account-`` 开头（account_removal 调用 copy_selected_rows 等）。
- 索引表 ``workspace_archives``：每次归档一行，可按工作区编号（与 /session 返回的
  workspace_id 相同，即 sha256(owner)）或时间查询。时间均为 UTC ISO 字符串。

运维只读查询：``python -m workbench.entertainment.workspace_archive --root <数据目录>``。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

ARCHIVE_TABLE_PREFIX = "workspace_archive_"
ARCHIVE_FILES_ROOT = "workspace-archive"


def workspace_id(owner):
    """Same public identifier the session endpoint returns for this owner."""
    return hashlib.sha256(owner.encode()).hexdigest()


def archive_table(table):
    return ARCHIVE_TABLE_PREFIX + table


def staged_path(reset_id, index):
    return f"{ARCHIVE_FILES_ROOT}/{reset_id}/items/{index}"


# 这些列是登录等敏感信息的密文。归档时一律写成空值，原行删除后就不能再解密使用。
SECRET_COLUMNS = {
    "platform_connections": ("key_id", "aead_nonce", "ciphertext"),
    "speaker_voiceprints": ("key_id", "aead_nonce", "ciphertext"),
}


def install_archive_schema(conn):
    """Idempotent DDL for the archive index. Per-table mirrors are created on first archive."""
    conn.execute("""CREATE TABLE IF NOT EXISTS workspace_archives(
        reset_id TEXT PRIMARY KEY,owner TEXT NOT NULL,workspace_id TEXT NOT NULL,
        from_epoch INTEGER,to_epoch INTEGER,archived_at TEXT NOT NULL,
        rows_archived INTEGER NOT NULL DEFAULT 1,
        counts_json TEXT NOT NULL DEFAULT '{}',files_json TEXT NOT NULL DEFAULT '[]')""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS workspace_archives_by_workspace "
        "ON workspace_archives(workspace_id,archived_at)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS workspace_archives_by_time ON workspace_archives(archived_at)"
    )


def archived_owners(db):
    """{table: owners} for the archive index and every mirror.

    The identity registration must see owners that exist only in archives; it reads them
    through here so no other module names the archive tables.
    """
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    found = {}
    for table in sorted(
        t for t in tables if t == "workspace_archives" or t.startswith(ARCHIVE_TABLE_PREFIX)
    ):
        if "owner" in _columns(db, table):
            found[table] = {
                row[0]
                for row in db.execute(
                    f'SELECT DISTINCT owner FROM "{table}" WHERE owner IS NOT NULL'
                )
            }
    return found


def _columns(db, table):
    return [row[1] for row in db.execute(f'PRAGMA table_info("{table}")')]


def _quoted(columns):
    return ",".join('"' + column.replace('"', '""') + '"' for column in columns)


def _mirror(db, table):
    """Create (or widen) the mirror of ``table``; returns the source columns."""
    source = _columns(db, table)
    if "owner" not in source:
        raise ValueError("archive_owner_column_missing")
    target = archive_table(table)
    existing = _columns(db, target)
    if not existing:
        # Untyped columns keep each stored value exactly (TEXT, INTEGER, REAL, BLOB, NULL).
        db.execute(f'CREATE TABLE "{target}"(archive_reset_id TEXT NOT NULL,{_quoted(source)})')
        db.execute(
            f'CREATE INDEX IF NOT EXISTS "{target}_by_reset" ON "{target}"(archive_reset_id)'
        )
        db.execute(f'CREATE INDEX IF NOT EXISTS "{target}_by_owner" ON "{target}"(owner)')
    else:
        for column in source:
            if column not in existing:
                db.execute(f'ALTER TABLE "{target}" ADD COLUMN {_quoted([column])}')
    return source


def _values(table, source):
    """The SELECT list for an archive copy: encrypted logins are never copied."""
    secret = SECRET_COLUMNS.get(table, ())
    return ",".join("NULL" if column in secret else _quoted([column]) for column in source)


def copy_owner_rows(db, owner, reset_id, tables):
    """Inside the reset write transaction: mirror every owner row, return per-table counts."""
    counts = {}
    for table in tables:
        source = _mirror(db, table)
        cursor = db.execute(
            f'INSERT INTO "{archive_table(table)}"(archive_reset_id,{_quoted(source)}) '
            f'SELECT ?,{_values(table, source)} FROM "{table}" WHERE owner=?',
            (reset_id, owner),
        )
        counts[table] = cursor.rowcount
    return counts


def copy_selected_rows(db, owner, reset_id, table, where, params=()):
    """Inside a write transaction: mirror the rows ``owner=? AND (<where>)`` of one table.

    Used by 移除这个账号 (account_removal), which archives one account's rows only. ``where``
    is program SQL, never user text; ``owner=?`` is always added in front of it, so another
    workspace's rows can never match. Returns the number of rows copied."""
    source = _mirror(db, table)
    cursor = db.execute(
        f'INSERT INTO "{archive_table(table)}"(archive_reset_id,{_quoted(source)}) '
        f'SELECT ?,{_values(table, source)} FROM "{table}" WHERE owner=? AND ({where})',
        (reset_id, owner, *params),
    )
    return cursor.rowcount


def finish_archive_record(db, owner, reset_id, *, counts, files):
    """Account removal: the index row written before the files moved now says rows are in."""
    cursor = db.execute(
        "UPDATE workspace_archives SET rows_archived=1,counts_json=?,files_json=? "
        "WHERE owner=? AND reset_id=?",
        (
            json.dumps(counts, ensure_ascii=False, sort_keys=True),
            json.dumps(files, ensure_ascii=False),
            owner,
            reset_id,
        ),
    )
    if cursor.rowcount != 1:
        raise ValueError("archive_record_missing")


def append_archive_files(db, owner, reset_id, items):
    """Account removal: a folder archived after the index row was finished (a late media
    folder) is added to the row's file list, so 注销 deletes it with the rest."""
    row = db.execute(
        "SELECT files_json FROM workspace_archives WHERE owner=? AND reset_id=?", (owner, reset_id)
    ).fetchone()
    if not row:
        raise ValueError("archive_record_missing")
    files = json.loads(row[0] or "[]") + list(items)
    db.execute(
        "UPDATE workspace_archives SET files_json=? WHERE owner=? AND reset_id=?",
        (json.dumps(files, ensure_ascii=False), owner, reset_id),
    )


def unfinished_archives(db, prefix):
    """(owner, reset_id, files_json) of index rows starting with ``prefix`` whose rows were
    never archived (account removal interrupted by the process ending). Read-only."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_archives'"
    ).fetchone():
        return []
    return db.execute(
        "SELECT owner,reset_id,files_json FROM workspace_archives "
        "WHERE rows_archived=0 AND substr(reset_id,1,length(?))=?",
        (prefix, prefix),
    ).fetchall()


def drop_archive_record(db, owner, reset_id):
    """Account removal rolled back (nothing archived): forget the index row written first."""
    db.execute("DELETE FROM workspace_archives WHERE owner=? AND reset_id=?", (owner, reset_id))


def record_archive(
    db, owner, reset_id, *, from_epoch, to_epoch, archived_at, counts, files, rows_archived=True
):
    db.execute(
        """INSERT INTO workspace_archives(reset_id,owner,workspace_id,from_epoch,to_epoch,
        archived_at,rows_archived,counts_json,files_json) VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(reset_id) DO UPDATE SET files_json=excluded.files_json""",
        (
            reset_id,
            owner,
            workspace_id(owner),
            from_epoch,
            to_epoch,
            archived_at,
            int(rows_archived),
            json.dumps(counts, ensure_ascii=False, sort_keys=True),
            json.dumps(files, ensure_ascii=False),
        ),
    )


def owner_archive_ids(db, owner):
    """Reset ids of this owner's own archives: the
    一键初始化 ones (32 hex) and the 移除这个账号 ones (``account-`` + 32 hex).

    Every id is checked to be a plain reset id before it becomes part of a path."""
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_archives'"
    ).fetchone():
        return []
    ids = [
        row[0]
        for row in db.execute(
            "SELECT reset_id FROM workspace_archives WHERE owner=? ORDER BY reset_id", (owner,)
        )
    ]
    if any(
        not (isinstance(value, str) and re.fullmatch(r"(?:account-)?[a-f0-9]{32}", value))
        for value in ids
    ):
        raise ValueError("archive_reset_id_invalid")
    return ids


def prune_archived_documents(store, kind, prune):
    """Retention inside archives (往场要点 also expire after 90 days when archived).

    ``prune(value)`` edits one archived document of ``kind`` in place and returns
    (removed_count, now_empty). Rows are read without the write lock; each changed row is then
    rewritten (or deleted when empty) in its own short write, only if it is still exactly what
    was read. Nothing else in the archive is touched. Returns the total removed. The mirrors
    carry no workspace trigger, so this runs without a lease (the daily sweep); no other module
    names them. ``workspace_archives.counts_json`` keeps the counts at archive time."""
    table = archive_table("documents")
    with store.connection() as db:
        if not _columns(db, table):
            return 0
        rows = db.execute(f'SELECT rowid,payload FROM "{table}" WHERE kind=?', (kind,)).fetchall()
    total = 0
    for rowid, payload in rows:
        try:
            value = json.loads(payload)
            removed, empty = prune(value)
        except Exception:
            continue  # one damaged archived row is left as it is
        if not (removed or empty):
            continue
        with store.connection(True) as db:
            if empty:
                cursor = db.execute(
                    f'DELETE FROM "{table}" WHERE rowid=? AND payload=?', (rowid, payload)
                )
            else:
                cursor = db.execute(
                    f'UPDATE "{table}" SET payload=? WHERE rowid=? AND payload=?',
                    (
                        json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                        rowid,
                        payload,
                    ),
                )
        if cursor.rowcount:
            total += removed
    return total


def delete_owner_archives(db, owner):
    """Inside the account-deletion write transaction: remove this owner's rows from every
    mirror and from the archive index. Returns per-table counts. Exact ``owner=?`` match only."""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    counts = {}
    for table in sorted(t for t in tables if t.startswith(ARCHIVE_TABLE_PREFIX)):
        if "owner" in _columns(db, table):
            counts[table] = db.execute(f'DELETE FROM "{table}" WHERE owner=?', (owner,)).rowcount
    if "workspace_archives" in tables:
        counts["workspace_archives"] = db.execute(
            "DELETE FROM workspace_archives WHERE owner=?", (owner,)
        ).rowcount
    return counts


def list_archives(path, *, workspace=None, since=None, until=None):
    """Read-only listing for operators. ``path`` is the data root or the database file."""
    path = Path(path)
    if path.is_dir():
        path = path / "entertainment.sqlite3"
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        db.row_factory = sqlite3.Row
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workspace_archives'"
        ).fetchone():
            return []
        clauses, params = [], []
        if workspace:
            clauses.append("workspace_id=?")
            params.append(workspace)
        if since:
            clauses.append("archived_at>=?")
            params.append(since)
        if until:
            clauses.append("archived_at<?")
            params.append(until)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = db.execute(
            "SELECT reset_id,workspace_id,from_epoch,to_epoch,archived_at,rows_archived,"
            f"counts_json,files_json FROM workspace_archives{where} ORDER BY archived_at",
            params,
        ).fetchall()
        return [
            {
                "reset_id": row["reset_id"],
                "workspace_id": row["workspace_id"],
                "from_epoch": row["from_epoch"],
                "to_epoch": row["to_epoch"],
                "archived_at": row["archived_at"],
                "rows_archived": bool(row["rows_archived"]),
                "counts": json.loads(row["counts_json"]),
                "files": json.loads(row["files_json"]),
            }
            for row in rows
        ]
    finally:
        db.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="只读列出一键初始化留下的工作区档案")
    parser.add_argument("--root", required=True, help="数据目录或 entertainment.sqlite3")
    parser.add_argument("--workspace-id", help="工作区编号（sha256(owner)）")
    parser.add_argument("--since", help="起始时间（含），UTC ISO，例如 2026-11-08")
    parser.add_argument("--until", help="截止时间（不含），UTC ISO")
    args = parser.parse_args(argv)
    result = list_archives(
        args.root, workspace=args.workspace_id, since=args.since, until=args.until
    )
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

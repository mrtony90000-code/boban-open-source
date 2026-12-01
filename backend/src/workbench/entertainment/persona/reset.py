"""Offline release reset preserving identity, workspace epochs and AEAD rows exactly.

Caller must hold RuntimeLock after quiescing this product. This is deliberately not
an HTTP endpoint or the ordinary user workspace reset (which removes connections).
"""

import hashlib
import json

from ..workspace_reset import OWNER_TABLES, bind_lease, capture_lease

KEEP_DOCUMENT_KINDS = ("account", "workspace")


def protected_snapshot(store):
    with store.connection() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = {}
        for table in ("metadata", "workspace_control", "workspace_resets", "platform_connections"):
            if table in tables:
                result[table] = [
                    list(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")
                ]
        for table in ("documents", "revisions"):
            result[table] = [
                list(row)
                for row in db.execute(
                    f"SELECT * FROM {table} WHERE kind IN ('account','workspace') ORDER BY rowid"
                )
            ]
        return result


def reset_content(store, *, expected_protected_digest, runtime_lock):
    if getattr(runtime_lock, "fd", None) is None or runtime_lock.root != store.root:
        raise ValueError("reset_runtime_lock_required")
    before = protected_snapshot(store)
    digest = hashlib.sha256(
        json.dumps(
            before,
            ensure_ascii=False,
            sort_keys=True,
            default=lambda v: {"bytes_hex": v.hex()} if isinstance(v, bytes) else str(v),
        ).encode()
    ).hexdigest()
    if digest != expected_protected_digest:
        raise ValueError("reset_protection_changed")
    if store.registry.owners():
        raise ValueError("reset_writers_active")
    with store.connection() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        owners = sorted(
            {
                row[0]
                for table in OWNER_TABLES
                if table in tables
                for row in db.execute(f"SELECT DISTINCT owner FROM {table} WHERE owner IS NOT NULL")
            }
        )
    counts = {}
    for owner in owners:
        with bind_lease(capture_lease(store, owner)), store.connection(True) as db:
            for table in OWNER_TABLES:
                if table not in tables or table == "platform_connections":
                    continue
                query = f"DELETE FROM {table} WHERE owner=?"
                if table in ("documents", "revisions"):
                    query += " AND kind NOT IN ('account','workspace')"
                counts[table] = counts.get(table, 0) + db.execute(query, (owner,)).rowcount
    after = protected_snapshot(store)
    if before != after:
        raise RuntimeError("reset_protected_rows_changed")
    return {
        "schema_version": 3,
        "deleted_rows": counts,
        "protected_digest": digest,
        "connections_preserved": True,
        "workspace_epochs_preserved": True,
    }

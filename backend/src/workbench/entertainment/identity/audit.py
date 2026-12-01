"""Append-only audit with a hash chain ."""

from __future__ import annotations

import hashlib
import json
import time

GENESIS = "0" * 64
TABLES = {"admin": "admin_audit", "user": "user_audit"}
COLUMNS = {
    "admin_audit": (
        "at",
        "admin_id",
        "action",
        "target_kind",
        "target_id",
        "reason",
        "ip_prefix",
        "detail_json",
    ),
    "user_audit": (
        "at",
        "user_id",
        "action",
        "target_kind",
        "target_id",
        "ip_prefix",
        "detail_json",
    ),
}


def canonical(values: dict) -> str:
    return json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def row_hash(prev_hash: str, values: dict) -> str:
    return hashlib.sha256((prev_hash + "\n" + canonical(values)).encode()).hexdigest()


class Audit:
    def __init__(self, store):
        self.store = store

    def append(self, table: str, conn=None, **fields) -> int:
        """Append one row. Pass ``conn`` to write inside the caller's IMMEDIATE transaction."""
        name = TABLES[table]
        detail = fields.pop("detail", None) or {}
        values = {column: fields.get(column) for column in COLUMNS[name]}
        values["at"] = int(fields.get("at") or time.time())
        values["detail_json"] = canonical(detail)
        unknown = set(fields) - set(COLUMNS[name])
        if unknown:
            raise ValueError("audit_unknown_field")
        if conn is None:
            with self.store.connection(write=True) as own:
                return self._insert(own, name, values)
        return self._insert(conn, name, values)

    @staticmethod
    def _insert(conn, name, values):
        last = conn.execute(f"SELECT row_hash FROM {name} ORDER BY id DESC LIMIT 1").fetchone()
        prev = last[0] if last else GENESIS
        columns = list(values)
        cursor = conn.execute(
            f"INSERT INTO {name}({','.join(columns)},prev_hash,row_hash) "
            f"VALUES ({','.join('?' * len(columns))},?,?)",
            [*values.values(), prev, row_hash(prev, values)],
        )
        return cursor.lastrowid

    def verify(self, table: str) -> dict:
        name = TABLES[table]
        prev, count = GENESIS, 0
        with self.store.connection() as conn:
            for row in conn.execute(f"SELECT * FROM {name} ORDER BY id"):
                values = {column: row[column] for column in COLUMNS[name]}
                if row["prev_hash"] != prev or row["row_hash"] != row_hash(prev, values):
                    return {"ok": False, "rows": count, "first_bad_id": row["id"]}
                prev, count = row["row_hash"], count + 1
        return {"ok": True, "rows": count, "first_bad_id": None}

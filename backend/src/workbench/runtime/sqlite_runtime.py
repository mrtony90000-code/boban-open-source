"""Pick a journal mode that is safe on the SQLite library in use.

Some SQLite releases have the WAL-reset defect (https://www.sqlite.org/wal.html#the_wal_reset_bug).
It only affects WAL mode, so those builds use the rollback journal instead: slower under
concurrent load, with the same durability.
"""

import sqlite3


def wal_is_safe(version: tuple[int, int, int] | None = None) -> bool:
    version = sqlite3.sqlite_version_info if version is None else version
    return (
        version >= (3, 51, 3)
        or (3, 50, 7) <= version < (3, 51, 0)
        or (3, 44, 6) <= version < (3, 45, 0)
    )


def journal_mode() -> str:
    return "WAL" if wal_is_safe() else "DELETE"

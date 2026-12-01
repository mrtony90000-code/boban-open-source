"""Fixed-window counters and locks in the identity database (server side only)."""

from __future__ import annotations

BEIJING = 8 * 3600


def window_start(now: int, seconds: int) -> int:
    return now - now % seconds


def day_start(now: int) -> int:
    """Start of the Beijing natural day containing ``now``."""
    return now - (now + BEIJING) % 86400


def count(conn, scope: str, key: str, start: int) -> int:
    row = conn.execute(
        "SELECT count FROM rate_counters WHERE scope=? AND key=? AND window_start=?",
        (scope, key, start),
    ).fetchone()
    return row[0] if row else 0


def incr(conn, scope: str, key: str, start: int, by: int = 1) -> int:
    conn.execute(
        "INSERT INTO rate_counters(scope,key,window_start,count) VALUES (?,?,?,?) "
        "ON CONFLICT(scope,key,window_start) DO UPDATE SET count=count+excluded.count",
        (scope, key, start, by),
    )
    return count(conn, scope, key, start)


def locked(conn, scope: str, key: str, now: int) -> int:
    """Seconds left on a lock, 0 when unlocked."""
    row = conn.execute(
        "SELECT until FROM rate_locks WHERE scope=? AND key=?", (scope, key)
    ).fetchone()
    return max(0, row[0] - now) if row else 0


def lock(conn, scope: str, key: str, until: int) -> None:
    conn.execute(
        "INSERT INTO rate_locks(scope,key,until) VALUES (?,?,?) "
        "ON CONFLICT(scope,key) DO UPDATE SET until=max(until, excluded.until)",
        (scope, key, until),
    )


def prune(conn, now: int) -> None:
    """Drop counters older than two days and expired locks (cheap; called on send)."""
    conn.execute("DELETE FROM rate_counters WHERE window_start < ?", (now - 2 * 86400,))
    conn.execute("DELETE FROM rate_locks WHERE until < ?", (now,))

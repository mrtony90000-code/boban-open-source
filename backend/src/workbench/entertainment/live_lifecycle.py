"""Logical session lifetime is independent of finite capture/operation windows."""

from datetime import UTC, datetime, timedelta

WINDOW_REASONS = frozenset({"live_window_time_limit", "live_window_byte_limit"})
PROTECTION_SECONDS = 7200


def session_deadline(value):
    continuous = value.get("continuous") is True
    raw = value.get("started_at") if continuous else value.get("deadline_at")
    try:
        deadline = datetime.fromisoformat(raw)
        if deadline.tzinfo is not None:
            return deadline + timedelta(seconds=PROTECTION_SECONDS) if continuous else deadline
    except (TypeError, ValueError):
        pass
    # Missing/corrupt timestamps must never acquire an unlimited lifetime.
    return datetime.min.replace(tzinfo=UTC)


def session_end_reason(value):
    return "protection_limit" if value.get("continuous") is True else "deadline"


def session_open(value):
    return datetime.now(UTC) < session_deadline(value)


def operation_seconds(value, maximum):
    """Every network/model operation remains finite, including continuous sessions."""
    deadline = session_deadline(value)
    return max(0.0, min(maximum, (deadline - datetime.now(UTC)).total_seconds()))

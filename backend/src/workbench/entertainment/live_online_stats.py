"""Pure, bounded time-weighted online statistics for one logical live session.

``at`` is the server's reception time, never a timestamp inferred from display
text. ISO timestamps with a timezone, aware datetimes, and integer Unix
milliseconds are accepted. All returned dictionaries are new, JSON-safe values;
no function mutates its arguments or reads the clock.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from math import isfinite

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
MAX_ONLINE_VALUE = 2**53 - 1
MAX_FRESHNESS_SECONDS = 7200
# B4: right after connecting, the different count sources disagree wildly
# (849 → 164 → 784 → 76 → 39 within 90 s). A session's numbers start counting at the first
# pair of consecutive readings that agree (within 30 %, or 5 viewers in a tiny room); a
# room that never agrees is taken as settled after WARMUP_MAX_SAMPLES readings or
# WARMUP_MAX_MS, from its latest reading on.
WARMUP_RELATIVE = 0.3
WARMUP_ABSOLUTE = 5
WARMUP_MAX_SAMPLES = 6
WARMUP_MAX_MS = 120_000


def _milliseconds(at):
    if type(at) is int:
        return at
    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("online_stats_timezone_required")
    delta = at.astimezone(UTC) - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def _freshness_ms(seconds):
    if type(seconds) not in (int, float):
        raise ValueError("online_stats_freshness_invalid")
    try:
        valid = 0 < seconds <= MAX_FRESHNESS_SECONDS and isfinite(seconds)
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError("online_stats_freshness_invalid")
    milliseconds = int(seconds * 1000)
    if milliseconds < 1:
        raise ValueError("online_stats_freshness_invalid")
    return milliseconds


def _numeric(metric):
    if not isinstance(metric, Mapping) or metric.get("stale"):
        return None
    value = metric.get("value")
    if type(value) not in (int, float):
        return None
    try:
        valid = 0 <= value <= MAX_ONLINE_VALUE and isfinite(value)
    except OverflowError:
        valid = False
    return value if valid else None


def initialize(started_at):
    """Start an empty accumulator; use once for each new session id."""
    started_at_ms = _milliseconds(started_at)
    return {
        "version": 1,
        "started_at_ms": started_at_ms,
        "settled_at_ms": started_at_ms,
        "weighted_sum": 0,
        "covered_ms": 0,
        "sample_count": 0,
        "first_sample_at_ms": None,
        "last_sample_at_ms": None,
        "last_event_at_ms": None,
        "hold_value": None,
        "hold_until_ms": None,
        "approximate": False,
        "finalized_at_ms": None,
        "stable": False,
        "warmup_value": None,
        "warmup_count": 0,
        "warmup_started_ms": None,
    }


def readings_agree(a, b):
    """Two consecutive online readings close enough to trust (B4)."""
    return abs(a - b) <= max(WARMUP_ABSOLUTE, WARMUP_RELATIVE * max(a, b))


def _warming(result, value, at_ms):
    """Hold back unstable opening readings; return True while still warming up.

    States from before this rule have no ``stable`` key and count every sample.
    """
    if result.get("stable", True):
        return False
    previous = result.get("warmup_value")
    started = result.get("warmup_started_ms")
    count = result.get("warmup_count", 0) + 1
    if started is None:
        started = at_ms
    settled = (
        (previous is not None and readings_agree(previous, value))
        or count >= WARMUP_MAX_SAMPLES
        or at_ms - started >= WARMUP_MAX_MS
    )
    if settled:
        result.update(stable=True, warmup_value=None, warmup_count=count, warmup_started_ms=started)
        return False
    result.update(warmup_value=value, warmup_count=count, warmup_started_ms=started)
    result["last_event_at_ms"] = at_ms
    result["settled_at_ms"] = max(result["settled_at_ms"], at_ms)
    return True


def _advance(state, at_ms):
    result = dict(state)
    start_ms = result["settled_at_ms"]
    at_ms = max(start_ms, at_ms)
    if result["hold_value"] is not None:
        end_ms = min(at_ms, result["hold_until_ms"])
        if end_ms > start_ms:
            duration_ms = end_ms - start_ms
            result["covered_ms"] += duration_ms
            result["weighted_sum"] += result["hold_value"] * duration_ms
        if at_ms >= result["hold_until_ms"]:
            result.update(hold_value=None, hold_until_ms=None)
    result["settled_at_ms"] = at_ms
    return result


def observe(state, metric, at, *, freshness_seconds):
    """Accept a fresh numeric sample, or close coverage for missing/stale data.

    Display text and optional ``raw`` fields are deliberately not parsed.
    Older or same-time numeric observations are idempotently ignored. A valid
    zero is a sample; bool, negative, non-finite, non-numeric, and values above
    the JavaScript safe integer limit close coverage. Freshness outside
    [0.001, 7200] seconds raises ValueError without changing the input state.
    """
    at_ms = _milliseconds(at)
    freshness_ms = _freshness_ms(freshness_seconds)
    result = dict(state)
    if result["finalized_at_ms"] is not None:
        return result
    value = _numeric(metric)
    if value is None:
        return gap(result, at_ms)
    last_event_ms = result["last_event_at_ms"]
    if at_ms < result["started_at_ms"] or (last_event_ms is not None and at_ms <= last_event_ms):
        return result
    if _warming(result, value, at_ms):
        return result
    result = _advance(result, at_ms)
    result["last_event_at_ms"] = at_ms
    result["sample_count"] += 1
    if result["first_sample_at_ms"] is None:
        result["first_sample_at_ms"] = at_ms
    result["last_sample_at_ms"] = at_ms
    result["approximate"] = result["approximate"] or bool(metric.get("approximate", True))
    result.update(hold_value=value, hold_until_ms=at_ms + freshness_ms)
    return result


def gap(state, at):
    """Close coverage at a known gap without resetting this session's totals.

    A gap at the last sample's exact timestamp still closes its hold; it adds
    no duration. Older gaps cannot invalidate a newer accepted observation.
    """
    at_ms = _milliseconds(at)
    result = dict(state)
    if result["finalized_at_ms"] is not None:
        return result
    last_event_ms = result["last_event_at_ms"]
    if at_ms < result["started_at_ms"] or (last_event_ms is not None and at_ms < last_event_ms):
        return result
    result = _advance(result, at_ms)
    result.update(last_event_at_ms=at_ms, hold_value=None, hold_until_ms=None)
    return result


def finalize(state, at):
    """Settle the final bounded tail and permanently freeze this accumulator."""
    at_ms = _milliseconds(at)
    result = dict(state)
    if result["finalized_at_ms"] is not None:
        return result
    # A wall-clock regression must neither rewind settled time nor reopen it.
    at_ms = max(at_ms, result["settled_at_ms"])
    result = _advance(result, at_ms)
    result.update(
        finalized_at_ms=at_ms,
        last_event_at_ms=at_ms,
        hold_value=None,
        hold_until_ms=None,
    )
    return result


def summarize(state, at, *, active):
    """Project the public average without modifying or persisting state.

    Active projections include only the still-fresh held tail. Inactive
    projections never extend it; call ``finalize`` at the actual stop time.
    Legacy sessions without this state yield no inferred historical average.
    """
    at_ms = _milliseconds(at)
    if state is None:
        state = initialize(at_ms)
        state.update(started_at_ms=None, stable=True)
    result = dict(state)
    if active and result["finalized_at_ms"] is None:
        result = _advance(result, at_ms)
    covered_ms = result["covered_ms"]
    value = result["weighted_sum"] / covered_ms if covered_ms else None
    return {
        "value": value,
        "text": str(Decimal(str(value)).to_integral_value(rounding=ROUND_HALF_UP))
        if value is not None
        else "—",
        "covered_ms": covered_ms,
        "sample_count": result["sample_count"],
        "approximate": result["approximate"],
        "started_at_ms": result["started_at_ms"],
        "first_sample_at_ms": result["first_sample_at_ms"],
        "last_sample_at_ms": result["last_sample_at_ms"],
        "finalized_at_ms": result["finalized_at_ms"],
        # False while the opening readings still disagree: show 「—」, not a number (B4).
        "stable": bool(result.get("stable", True)),
    }

"""Gift adapter for the post-live review.

Prefers C's ledger (``live_gifts.review_ledger``) when it exists; until then reads ``gift``
events directly. Only gifts with a sender nickname are attributed; diamond totals come from the
gift list price (``gift_diamonds``) and are an estimate, never income.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime


def _time(value):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _int(value, default=None):
    return value if type(value) is int and value >= 0 else default


def from_events(events):
    """One item per gift combo, matching live_audience's grouping.

    Douyin repeats a combo as several frames whose ``repeat_count`` is a running total; a combo
    ends on ``repeat_end == 1`` or after a gap of more than 2 seconds. Only the last frame counts,
    with ``count = repeat_count × group_count``. Frames without a gift name and without a sender
    (unparsed light gifts) are left out.
    """
    current, combos = {}, []
    for e in events:
        if e.get("kind") != "gift":
            continue
        if not e.get("gift_name") and not e.get("nickname"):
            continue
        key = (
            str(e.get("author_id") or e.get("nickname") or "unknown"),
            str(e.get("gift_id") or e.get("gift_name") or "unknown"),
        )
        at = _time(e.get("received_at"))
        combo = current.get(key)
        gap = (at - combo["_at"]).total_seconds() if combo and at and combo["_at"] else 3
        if combo is None or combo["_ended"] or gap > 2:
            combo = {}
            current[key] = combo
            combos.append(combo)
        repeat = _int(e.get("repeat_count")) or _int(e.get("count")) or 1
        count = max(repeat, 1) * max(_int(e.get("group_count")) or 1, 1)
        unit = _int(e.get("gift_diamonds"))
        combo.update(
            nickname=(str(e.get("nickname") or "").strip() or None),
            author_id=e.get("author_id"),
            gift_name=e.get("gift_name"),
            count=count,
            diamonds=unit * count if unit is not None else None,
            at=e.get("received_at"),
            event_id=e.get("id"),
            _at=at,
            _ended=e.get("repeat_end") == 1,
        )
    items = [{k: v for k, v in c.items() if not k.startswith("_")} for c in combos]
    priced = [g["diamonds"] for g in items if g["diamonds"] is not None]
    kuaishou = any(e.get("gift_platform") == "kuaishou" for e in events if e.get("kind") == "gift")
    return dict(
        items=items,
        total_diamonds=sum(priced) if priced and len(priced) == len(items) else None,
        unit="快币" if kuaishou else "钻",  # same 1 元 = 10 scale, own unit
        source="live_events",
    )


def session_gifts(store, owner, session, events):
    """Ledger dict or None when nothing gift-like was recorded."""
    try:
        module = importlib.import_module("workbench.entertainment.live_gifts")
        ledger = getattr(module, "review_ledger", None)
    except ImportError:
        ledger = None
    if ledger is not None:
        try:
            value = ledger(store, owner, session)
            if value and value.get("items") is not None:
                return value
        except Exception:
            pass
    value = from_events(events)
    return value if value["items"] else None

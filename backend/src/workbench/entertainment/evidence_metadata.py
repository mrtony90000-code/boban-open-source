"""Pure evidence metadata projection: unknown values stay distinct from observed zero."""

import copy
import math
import re
from collections.abc import Mapping
from datetime import UTC, datetime

_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_KNOWN_LIKES = {"observed", "legacy_reported"}


def _count(value):
    if type(value) is int and value >= 0:
        return value
    if type(value) is float and math.isfinite(value) and value >= 0 and value.is_integer():
        return int(value)
    return None


def _id(value):
    if isinstance(value, str) and value != "0" and _ID.fullmatch(value):
        return value
    if type(value) is int and value > 0:
        return str(value)
    return None


def _first_present(raw, fields):
    for field in fields:
        if field in raw:
            return field, raw[field]
    return None, None


def _iso(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC).isoformat() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def normalize(raw: Mapping, *, platform: str, kind: str, request_context: Mapping | None = None):
    """Return scalar metadata only; the caller validates ownership and persists it."""
    if (
        not isinstance(raw, Mapping)
        or not isinstance(platform, str)
        or platform not in {"douyin", "kuaishou"}
    ):
        raise ValueError("evidence_platform_invalid")
    if not isinstance(kind, str) or kind not in {"work", "comment", "reply"}:
        raise ValueError("evidence_kind_invalid")
    context = request_context or {}
    if not isinstance(context, Mapping):
        raise ValueError("evidence_context_invalid")
    # Kuaishou comments say likedCount (app API), works like_count; both accepted.
    fields = (
        ("digg_count",)
        if platform == "douyin"
        else ("likeCount", "like_count", "likedCount", "digg_count")
    )
    metrics = raw
    prefix = ""
    if kind == "work" and isinstance(raw.get("statistics"), Mapping):
        metrics = raw["statistics"]
        prefix = "statistics."
    field, raw_likes = _first_present(metrics, fields)
    value = _count(raw_likes)
    missing = "missing" if field is None else "null" if raw_likes is None else "invalid"
    result = {
        "metadata_version": 1,
        "likes": value,
        "likes_status": "observed" if value is not None else "unavailable",
        "likes_missing_reason": None if value is not None else missing,
        "likes_source_field": prefix + field if field else None,
    }
    time_fields = (
        (("create_time", "seconds"),)
        if platform == "douyin"
        else (("timestamp", "milliseconds"), ("create_time", "seconds"), ("time", "seconds"))
    )
    time_field = next((entry for entry in time_fields if entry[0] in raw), None)
    raw_time = raw.get(time_field[0]) if time_field else None
    numeric_time = _count(raw_time)
    created_at = None
    if numeric_time is not None and numeric_time > 0:
        try:
            seconds = numeric_time / 1000 if time_field[1] == "milliseconds" else numeric_time
            created_at = datetime.fromtimestamp(seconds, UTC).isoformat()
        except (ValueError, OverflowError, OSError):
            pass
    result.update(
        platform_created_at=numeric_time if created_at else None,
        created_at=created_at,
        created_at_status="observed" if created_at else "unavailable",
        created_at_source_field=time_field[0] if time_field else None,
        created_at_unit=time_field[1] if time_field else None,
    )
    root = parent = None
    if kind in {"comment", "reply"}:
        own = _id(raw.get("cid") or raw.get("comment_id") or raw.get("commentId"))
        raw_root = _id(raw.get("root_comment_id"))
        context_root = _id(context.get("root_comment_id"))
        if kind == "reply" and context_root is None:
            context_root = _id(context.get("comment_id"))
        if raw_root and context_root and raw_root != context_root:
            raise ValueError("evidence_root_mismatch")
        root = (context_root or raw_root) if kind == "reply" else (own or raw_root)
        raw_parent = _id(raw.get("parent_comment_id") or raw.get("reply_to_reply_id"))
        context_parent = _id(context.get("direct_parent_id"))
        if raw_parent and context_parent and raw_parent != context_parent:
            raise ValueError("evidence_parent_mismatch")
        parent = (context_parent or raw_parent) if kind == "reply" else None
    result.update(root_comment_id=root, parent_comment_id=parent)
    return result


def project_legacy(item: Mapping, *, positive_source_verified: bool = False):
    """Copy a saved item; never promote legacy zero without its original observation.

    positive_source_verified is a caller-owned provenance decision. A familiar
    source label alone is not treated as proof by this function.
    """
    if not isinstance(item, Mapping) or type(positive_source_verified) is not bool:
        raise ValueError("evidence_legacy_invalid")
    result = copy.deepcopy(dict(item))
    value = _count(item.get("likes"))
    if item.get("metadata_version") == 1:
        status = item.get("likes_status")
        if status == "observed" and value is not None:
            result.update(likes=value, likes_missing_reason=None)
        elif status == "legacy_reported" and value is not None and value > 0:
            result.update(likes=value, likes_missing_reason=None)
        elif status == "legacy_unverified":
            result.update(likes=value)
        else:
            reason = item.get("likes_missing_reason")
            result.update(
                likes=None,
                likes_status="unavailable",
                likes_missing_reason=reason
                if reason in {"missing", "null", "invalid"}
                else "invalid",
            )
    else:
        result.update(
            metadata_version=1,
            likes=value,
            likes_status="legacy_reported"
            if value and positive_source_verified
            else "legacy_unverified",
            likes_missing_reason=None,
            likes_source_field=None,
        )
    created_at = _iso(item.get("created_at"))
    result["created_at"] = created_at
    time_status = item.get("created_at_status", "legacy_reported")
    result["created_at_status"] = (
        time_status
        if created_at
        and time_status in ("observed", "legacy_reported", "legacy_unverified", "unavailable")
        else "unavailable"
    )
    source_field = result.get("likes_source_field")
    if source_field not in (
        None,
        "digg_count",
        "likeCount",
        "like_count",
        "likedCount",
        "statistics.digg_count",
        "statistics.likeCount",
        "statistics.like_count",
    ):
        result["likes_source_field"] = None
    result.setdefault("root_comment_id", None)
    result.setdefault("parent_comment_id", None)
    return result


def sort_key(item: Mapping, sort: str, *, source_order: int = 0):
    """A stable key for sorting the entire filtered collection before pagination."""
    stable_id = item.get("id")
    if not isinstance(stable_id, str) or not stable_id:
        raise ValueError("evidence_id_required")
    if sort == "likes_desc":
        value = _count(item.get("likes"))
        status = item.get("likes_status")
        known = isinstance(status, str) and status in _KNOWN_LIKES and value is not None
        known = known and (status != "legacy_reported" or value > 0)
        return (0 if known else 1, -value if known else 0, stable_id)
    if sort == "recent_desc":
        status = item.get("created_at_status")
        value = _iso(item.get("created_at")) if status in ("observed", "legacy_reported") else None
        epoch = datetime.fromisoformat(value).timestamp() if value else None
        return (0 if epoch is not None else 1, -epoch if epoch is not None else 0, stable_id)
    if sort == "source_order":
        if type(source_order) is not int or source_order < 0:
            raise ValueError("evidence_order_invalid")
        return (source_order, stable_id)
    raise ValueError("evidence_sort_invalid")

"""Purpose-bound read cursors; current evidence changes invalidate an append."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

PURPOSE = b"boban-evidence-pagination-v1\0"
PAGE_SIZE = 20


class EvidenceCursorError(ValueError):
    pass


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def _sign(payload, secret):
    encoded = base64.urlsafe_b64encode(_encode(payload)).rstrip(b"=").decode()
    signature = hmac.new(secret.encode(), PURPOSE + encoded.encode(), hashlib.sha256).hexdigest()
    return encoded + "." + signature


def _read(token, secret):
    try:
        if not isinstance(token, str) or len(token) > 2048:
            raise ValueError()
        encoded, signature = token.split(".")
        wanted = hmac.new(secret.encode(), PURPOSE + encoded.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, wanted):
            raise ValueError()
        raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        payload = json.loads(raw)
        if not isinstance(payload, dict) or set(payload) != {
            "version",
            "scope",
            "dataset",
            "offset",
        }:
            raise ValueError()
        if payload["version"] != 1 or type(payload["offset"]) is not int or payload["offset"] < 0:
            raise ValueError()
        return payload
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise EvidenceCursorError("evidence_cursor_invalid") from None


def paginate_evidence(items, *, scope, secret, cursor=None, page=1):
    """`items` are already source-filtered, sorted and public-safe by the caller."""
    dataset = hashlib.sha256(_encode(items)).hexdigest()
    scope_hash = hashlib.sha256(_encode(scope)).hexdigest()
    offset = (page - 1) * PAGE_SIZE
    if cursor:
        if page != 1:
            raise EvidenceCursorError("evidence_cursor_invalid")
        saved = _read(cursor, secret)
        if saved["scope"] != scope_hash:
            raise EvidenceCursorError("evidence_cursor_invalid")
        if saved["dataset"] != dataset:
            raise EvidenceCursorError("evidence_dataset_changed")
        offset = saved["offset"]
    end = offset + PAGE_SIZE
    return {
        "items": items[offset:end],
        "total": len(items),
        "page": offset // PAGE_SIZE + 1,
        "dataset_revision": dataset,
        "has_more": end < len(items),
        "next_cursor": _sign(
            {"version": 1, "scope": scope_hash, "dataset": dataset, "offset": end}, secret
        )
        if end < len(items)
        else None,
    }

"""line 3a: page-facing channel views derived from the stored session.

- B-4 收音状态和提示同源: ``audio_status`` follows "did a transcript arrive in the last N
  seconds", the same source the transcript list shows, so a preview hiccup never says
  "speech recognition unavailable" while new sentences keep coming.
- B-5 陪跑中轮询流量: ``slim`` turns a full live view into a delta (only transcripts changed
  since the cursor; the large portrait / plan / preparation blocks only when their
  fingerprint changed).
- B-3 超限停止其他场次: ``running_entry`` is the public description of a running session of
  the same workspace (never another workspace's).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime

ACTIVE = {"connecting", "running", "reconnecting"}
QUIET_ASR = {"disabled", "unavailable", "not_connected"}
# Stored session keys that are large and only change when the portrait/plan changes.
STATIC_SESSION_KEYS = ("profile_snapshot", "plan_snapshot")


def _age(at, then):
    try:
        return (datetime.fromisoformat(at) - datetime.fromisoformat(then)).total_seconds()
    except (TypeError, ValueError):
        return None


def audio_status(value, at, *, fresh_seconds, asr_available):
    """``session.audio_status``: receiving | waiting | silent | off (see the 3a contract).

    ``off`` with ``cause == "no_audio"``: the stream has no audio track at all.
    """
    connections = value.get("connections") or {}
    stored = (connections.get("asr") or {}).get("status")
    last = value.get("last_transcript_at")
    base = {"last_transcript_at": last, "fresh_seconds": int(fresh_seconds), "cause": None}
    if value.get("status") in ACTIVE and value.get("audio_track") == "missing":
        # The pulled stream itself carries no sound: nothing to recognise, said plainly.
        return {**base, "state": "off", "cause": "no_audio"}
    if (
        value.get("status") not in ACTIVE
        or not value.get("asr_enabled", True)
        or not asr_available
        or stored in {"disabled", "not_connected"}
    ):
        return {**base, "state": "off"}
    age = _age(at, last) if last else None
    if age is not None and age <= fresh_seconds:
        return {**base, "state": "receiving"}
    since_start = _age(at, value.get("started_at"))
    if last is None and since_start is not None and since_start < fresh_seconds:
        return {**base, "state": "waiting"}
    media = (connections.get("media") or {}).get("status")
    pull_down = (
        value.get("status") == "reconnecting"
        or media in {"failed", "degraded", "reconnecting", "connecting"}
        or stored == "unavailable"
    )
    return {**base, "state": "silent", "cause": "pull" if pull_down else "recognition"}


def unified_asr_connection(stored, status):
    """The asr light/notice entry made consistent with ``audio_status``."""
    stored = dict(stored or {})
    if stored.get("status") in QUIET_ASR:
        return stored
    if status["state"] == "receiving":
        return {"status": "connected", "message": "语音识别已连接"}
    if status["state"] == "silent":
        seconds = status["fresh_seconds"]
        span = "一分钟" if seconds == 60 else f"{seconds}秒"
        return {"status": "reconnecting", "message": f"最近{span}没有收到语音"}
    if status["state"] == "waiting":
        return {"status": "connecting", "message": "正在接收语音"}
    return stored


TRANSCRIPT_DELTA_LIMIT = 500


def change_seq(item):
    """Event seq after which a transcript piece last changed (see LiveStore.mark_unfinished)."""
    values = [item.get(key) for key in ("seq", "delta_seq")]
    return max([v for v in values if type(v) is int] or [0])


def static_rev(session, preparation):
    """Fingerprint of the large, rarely changing blocks of a live view."""
    block = {key: session.get(key) for key in STATIC_SESSION_KEYS}
    block["preparation"] = preparation
    raw = json.dumps(block, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def advice_rev(advice):
    """Fingerprint of the advice block, ignoring the per-request ``snapshot_at`` clock."""
    if not isinstance(advice, dict):
        return None
    block = {k: v for k, v in advice.items() if k != "snapshot_at"}
    raw = json.dumps(block, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def parse_transcript_cursor(value):
    """The page's transcript cursor (a transcript change counter) → int, else None."""
    if not isinstance(value, str) or not value.isdigit() or len(value) > 18:
        return None
    return int(value)


def slim(result, after, known, advice_known=None, tseq_after=None, transcript_seq=0):
    """Delta form of a full live view (``lite=1``). Mutates and returns ``result``.

    Transcripts: the response carries ``transcript_cursor`` (the session's transcript change
    counter, or the last piece delivered when more are pending: ``transcripts_more``). A page
    that sends it back as ``transcript_cursor`` gets exactly the pieces inserted or rewritten
    since, each once. A page that does not keeps the older event-seq behaviour.
    """
    revision = advice_rev(result.get("advice"))
    if revision:
        result["advice_rev"] = revision
        if advice_known and advice_known == revision:
            result.pop("advice", None)
            result["advice_omitted"] = True
    session = result.get("session")
    rows = result.get("transcripts") or []
    marks = [item.pop("_tseq", None) for item in rows]
    if not isinstance(session, dict):
        result["lite"] = True
        return result
    revision = static_rev(session, result.get("preparation"))
    result["static_rev"] = revision
    result["lite"] = True
    truncated = len(rows) >= TRANSCRIPT_DELTA_LIMIT
    if tseq_after is not None:
        result["transcripts_delta"] = True
        if truncated:
            result["transcripts_more"] = True
            result["transcript_cursor"] = str(max(m or 0 for m in marks))
        else:
            result["transcript_cursor"] = str(
                max(transcript_seq, tseq_after, *(m or 0 for m in marks))
            )
    elif after > 0:
        kept = [item for item in rows if change_seq(item) > after]
        result["transcripts"] = kept
        result["transcripts_delta"] = True
        if len(kept) >= TRANSCRIPT_DELTA_LIMIT:
            # Older pages: never move the cursor past a piece not received yet; pieces can
            # share one change seq, so stop just before it (always moving forward).
            last = change_seq(kept[-1])
            safe = last - 1 if last - 1 > after else last
            result["cursor"] = min(result.get("cursor") or after, safe)
            result["transcripts_more"] = True
        else:
            result["transcript_cursor"] = str(transcript_seq)
    else:
        result["transcript_cursor"] = str(transcript_seq)
    if known and known == revision:
        result.pop("preparation", None)
        result["session"] = {k: v for k, v in session.items() if k not in STATIC_SESSION_KEYS}
        result["static_omitted"] = True
    return result


def running_entry(value, nickname=None):
    room = value.get("room") or {}
    return {
        "session_id": value["id"],
        "account_id": value["account_id"],
        "account_nickname": str(nickname or "")[:40] or None,
        "room_owner_nickname": str(room.get("owner_nickname") or "")[:40] or None,
        "started_at": value.get("started_at"),
        "status": value.get("status"),
    }

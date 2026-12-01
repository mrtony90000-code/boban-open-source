"""Doubao flash request and conservative response reading; no direct HTTP."""

import base64
import re

from workbench.execution import CallRequest
from workbench.execution.models import canonical

from .audio import inspect_wav
from .models import (
    NO_SPEECH_CODES,
    OPERATION,
    RESOURCE,
    AsrError,
    AsrParameters,
    AsrResult,
    Transcript,
)


def build_request(audio, parameters: AsrParameters, limit):
    # Recheck the actual bounded bytes outside a UoW before encoding. VerifiedAudio
    # is an internal value object, not proof that a caller supplied honest metadata.
    actual = inspect_wav(
        audio.data,
        max_bytes=limit.max_request_bytes,
        max_audio_ms=limit.request_audio_ms_limit,
    )
    if (actual.sha256, actual.samples, actual.duration_us) != (
        audio.sha256,
        audio.samples,
        audio.duration_us,
    ):
        raise AsrError("asr_verified_audio_mismatch")
    body = {
        "user": {"uid": "boban-open"},
        "audio": {
            "data": base64.b64encode(audio.data).decode("ascii"),
            "format": "wav",
            "rate": 16000,
            "bits": 16,
            "channel": 1,
        },
        "request": parameters.request_options,
    }
    request = CallRequest(
        "doubao",
        OPERATION,
        parameters.fingerprint,
        body=canonical(body),
        headers=(("X-Api-Resource-Id", RESOURCE), ("X-Api-Sequence", "-1")),
        audio_ms=audio.billable_bound_ms,
    )
    request.validate(limit)
    return request


def transcript(text, utterances, duration_us):
    issues, previous_start, previous_end = [], -1, -1
    speaker = False
    for i, item in enumerate(utterances):
        start, end = item.get("start_time"), item.get("end_time")
        if type(start) is not int or type(end) is not int:
            issues.append(f"utterance:{i}:non_integer_ms")
            continue
        if start < 0 or end <= start or end * 1000 > duration_us:
            issues.append(f"utterance:{i}:outside_audio")
        if start < previous_start:
            issues.append(f"utterance:{i}:start_order")
        if start < previous_end:
            issues.append(f"utterance:{i}:overlap")
        previous_start, previous_end = start, end
        additions = item.get("additions")
        speaker |= item.get("speaker") is not None or (
            isinstance(additions, dict) and additions.get("speaker") is not None
        )
    if text.strip() and not utterances:
        issues.append("utterances_missing")
    return Transcript(
        text=text,
        utterances=utterances,
        audio_duration_us=duration_us,
        timing_issues=tuple(issues),
        speaker_availability="provided_unverified" if speaker else "unknown",
    )


def decode(raw, *, audio, store_text=None, **_unused):
    """Read one answer. An empty text is never turned into "nobody spoke"."""
    code = raw.headers.get("x-api-status-code")
    code = code if isinstance(code, str) and re.fullmatch(r"[0-9]{8}", code) else None
    state, reason, parsed = "unknown", "asr_response_unclassified", None
    try:
        body = raw.json()
    except (ValueError, RuntimeError):
        body = None
    if not 200 <= raw.status < 300 or (code and code not in {"20000000", *NO_SPEECH_CODES}):
        state, reason = "failed", None
    elif code in NO_SPEECH_CODES:
        state, reason = "no_speech", None
    elif code == "20000000" and isinstance(body, dict):
        result = body.get("result")
        if isinstance(result, list) and len(result) == 1:
            result = result[0]
        if isinstance(result, dict):
            text, utterances = result.get("text"), result.get("utterances", [])
            if (
                isinstance(text, str)
                and isinstance(utterances, list)
                and all(isinstance(item, dict) for item in utterances)
            ):
                parsed = transcript(text, utterances, audio.duration_us)
                if text.strip():
                    state, reason = "success", None
                else:
                    reason = "empty_transcript_without_no_speech_evidence"
            else:
                reason = "asr_result_shape_invalid"
        elif "task_id" in body:
            state, reason = "processing", None
        else:
            reason = "asr_result_missing"
    elif code is None:
        reason = "asr_business_code_missing"
    if parsed is not None and store_text is not None:
        store_text(parsed)
    return AsrResult(state, raw.status, code, reason, audio.billable_bound_ms, parsed)

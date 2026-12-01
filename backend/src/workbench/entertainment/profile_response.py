"""Strict profile decoding and bounded, content-free failure diagnostics."""

from __future__ import annotations

from pydantic import ValidationError

from workbench.providers.deepseek.diagnostics import ERROR_TYPES
from workbench.providers.deepseek.spec import strict_json

from .models import ProfileOutput
from .profile_view import has_count_claim

REGENERATABLE = frozenset(
    {
        "model_output_json_invalid",
        "model_output_schema_invalid",
        "model_references_invalid",
        "model_duplicate_topic_id",
    }
)
FINISH_REASONS = frozenset({"stop", "length", "content_filter", "tool_calls", "function_call"})
PROFILE_PATHS = frozenset(
    {
        "summary",
        "traits",
        "traits.*",
        "traits.*.category",
        "traits.*.text",
        "traits.*.evidence_ids",
        "traits.*.evidence_ids.*",
        "topics",
        "topics.*",
        "topics.*.id",
        "topics.*.title",
        "topics.*.opening",
        "topics.*.outline",
        "topics.*.outline.*",
        "topics.*.question",
        "topics.*.evidence_ids",
        "topics.*.evidence_ids.*",
        "unknowns",
        "unknowns.*",
        "evidence_ids",
        "evidence_ids.*",
    }
)


class ProfileResponseError(ValueError):
    def __init__(self, code, *, diagnostic=None):
        self.code = code
        self.diagnostic = {"version": 1, "code": code, **(diagnostic or {})}
        super().__init__(code)


def response_metadata(result):
    """Only code-owned enums and bounded numbers may leave the envelope."""
    if not isinstance(result, dict):
        return {"finish_reason": "unknown", "usage": {}}
    choices = result.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    finish = choice.get("finish_reason") if isinstance(choice, dict) else None
    usage = result.get("usage")
    return {
        "finish_reason": finish
        if isinstance(finish, str) and finish in FINISH_REASONS
        else "unknown",
        "usage": {
            name: usage[name]
            for name in ("prompt_tokens", "completion_tokens", "total_tokens")
            if isinstance(usage, dict)
            and type(usage.get(name)) is int
            and 0 <= usage[name] <= 1_000_000_000
        },
    }


def decode_profile_response(result, allowed_ids):
    meta = response_metadata(result)
    if meta["finish_reason"] == "length":
        raise ProfileResponseError("model_output_truncated", diagnostic=meta)
    try:
        content = result["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            raise TypeError()
    except (KeyError, IndexError, TypeError):
        raise ProfileResponseError("model_envelope_invalid", diagnostic=meta) from None
    if meta["finish_reason"] not in {"stop", "unknown"}:
        raise ProfileResponseError("model_envelope_invalid", diagnostic=meta)
    try:
        value = strict_json(content)
    except (ValueError, TypeError, RecursionError):
        raise ProfileResponseError(
            "model_output_json_invalid",
            diagnostic={**meta, "output_bytes": len(content.encode("utf-8"))},
        ) from None
    try:
        output = ProfileOutput.model_validate(value).model_dump()
    except ValidationError as error:
        entries = []
        for item in error.errors(include_input=False, include_context=False, include_url=False)[
            :12
        ]:
            path = ".".join(
                "*" if type(v) is int else v for v in item["loc"] if isinstance(v, (str, int))
            )
            entries.append(
                {
                    "path": path if path in PROFILE_PATHS else "other_field",
                    "type": item["type"] if item["type"] in ERROR_TYPES else "other_error",
                }
            )
        raise ProfileResponseError(
            "model_output_schema_invalid",
            diagnostic={
                **meta,
                "error_count": min(error.error_count(), 1_000_000),
                "errors": entries,
            },
        ) from None
    used = set(output["evidence_ids"])
    for item in output["traits"] + output["topics"]:
        used.update(item["evidence_ids"])
    if not used.issubset(allowed_ids):
        raise ProfileResponseError("model_references_invalid", diagnostic=meta)
    if len({x["id"] for x in output["topics"]}) != len(output["topics"]):
        raise ProfileResponseError("model_duplicate_topic_id", diagnostic=meta)
    if any(has_count_claim(item) for item in output["traits"] + output["topics"]):
        raise ProfileResponseError("model_unsupported_count_claim", diagnostic=meta)
    return output

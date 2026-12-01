"""Bounds for one outgoing model or speech call."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import Field

from workbench.contracts.models import Contract, Identifier

Provider = Literal["deepseek", "doubao"]
Positive = Annotated[int, Field(gt=0, strict=True)]
NonNegative = Annotated[int, Field(ge=0, strict=True)]


class ExecutionDenied(RuntimeError):
    """Only a stable non-sensitive code is exposed, never provider text."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class OperationLimit(Contract):
    provider: Provider
    operation: Identifier
    max_calls: Positive
    max_request_bytes: Positive
    max_response_bytes: Positive
    timeout_seconds: Positive
    max_output_tokens: NonNegative = 0
    max_audio_ms: NonNegative = 0

    @property
    def request_audio_ms_limit(self) -> int:
        return self.max_audio_ms


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


# The only request headers a caller may set: Doubao's documented resource names.
DOUBAO_HEADERS = {
    "asr.flash": {"x-api-resource-id": "volc.bigasr.auc_turbo", "x-api-sequence": "-1"},
    "asr.stream": {"x-api-resource-id": "volc.seedasr.sauc.duration"},
}


@dataclass(frozen=True)
class CallRequest:
    provider: Provider
    operation: str
    revision: str
    body: bytes = field(default=b"", repr=False)
    output_tokens: int = 0
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    audio_ms: int = 0
    # A live audio feed object, set by the capture code only.
    live_audio: object | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        from workbench.runtime.types import identifier

        identifier(self.operation)
        identifier(self.revision)
        if type(self.output_tokens) is not int or type(self.audio_ms) is not int:
            raise ExecutionDenied("usage_units_require_integers")
        if not isinstance(self.body, bytes):
            raise ExecutionDenied("request_body_requires_bytes")

    def validate(self, limit: OperationLimit) -> None:
        if len(self.body) > limit.max_request_bytes:
            raise ExecutionDenied("request_size_limit")
        if not 0 <= self.output_tokens <= limit.max_output_tokens:
            raise ExecutionDenied("declared_usage_limit")
        if not 0 <= self.audio_ms <= limit.max_audio_ms:
            raise ExecutionDenied("declared_usage_limit")
        headers = {name.lower(): value for name, value in self.headers}
        if self.provider == "doubao":
            if self.operation not in DOUBAO_HEADERS or headers != DOUBAO_HEADERS[self.operation]:
                raise ExecutionDenied("doubao_resource_headers_required")
            if self.live_audio is not None and self.operation != "asr.stream":
                raise ExecutionDenied("live_audio_operation_invalid")
            return
        if headers or self.live_audio is not None:
            raise ExecutionDenied("request_header_not_allowed")
        try:
            body = json.loads(self.body)
            maximum = body.get("max_tokens")
            if type(maximum) is not int or maximum <= 0 or maximum != self.output_tokens:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ExecutionDenied("model_request_not_bounded") from None

"""Bounded numeric observations, never authority to retry or consume partial media."""

import math
from typing import Literal

from pydantic import Field, model_serializer

from workbench.contracts.models import Contract


def stamp(clock):
    try:
        value = clock()
        return value if type(value) in (float, int) and math.isfinite(value) else None
    except Exception:
        return None


def elapsed(clock, started):
    ended = stamp(clock)
    if started is None or ended is None or ended < started:
        return None
    value = ended - started
    return value if math.isfinite(value) else None


def add_seconds(previous, current):
    if previous is None or current is None:
        return None
    value = previous + current
    return value if math.isfinite(value) else None


class TransferNetworkEvidence(Contract):
    phase: Literal[
        "not_started",
        "authorization",
        "dns",
        "connect",
        "request",
        "headers",
        "body_read",
        "body_consumer",
    ]
    exception_kind: (
        Literal[
            "timeout",
            "connection_reset",
            "connection_aborted",
            "broken_pipe",
            "tls",
            "incomplete_read",
            "http_error",
            "os_error",
            "media_error",
            "authorization",
            "other",
        ]
        | None
    ) = None
    http_status: int | None = Field(default=None, ge=100, le=599, strict=True)
    bytes_received: int = Field(ge=0, strict=True)
    read_bytes: int = Field(ge=0, strict=True)
    read_calls: int = Field(ge=0, strict=True)
    redirects: int = Field(ge=0, le=5, strict=True)
    read_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    last_read_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    max_read_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    elapsed_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class RawTransferEvidence(Contract):
    network: TransferNetworkEvidence | None = None
    bytes_written: int = Field(ge=0, strict=True)
    write_calls: int = Field(ge=0, strict=True)
    write_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    seal_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    close_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    elapsed_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    writer_wall_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    writer_elapsed_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_serializer(mode="wrap")
    def preserve_original_observations(self, serialize):
        value = serialize(self)
        for key in ("writer_wall_seconds", "writer_elapsed_seconds"):
            if getattr(self, key) is None:
                value.pop(key, None)
        return value

    # An absent network receipt or clock measurement stays unknown. Observations
    # never prove closure, ownership, seal validity, or provider expenditure.

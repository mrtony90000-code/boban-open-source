"""Doubao request options and results."""

import hashlib
from dataclasses import dataclass, field
from typing import Literal

from pydantic import ConfigDict, Field

from workbench.contracts.models import Contract, Identifier
from workbench.execution.models import canonical

OPERATION = "asr.flash"
RESOURCE = "volc.bigasr.auc_turbo"
NO_SPEECH_CODES = frozenset({"20000003"})


class AsrError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class AsrParameters(Contract):
    """Every new request explicitly fixes these options; revisions are content, not time."""

    revision: Identifier = "doubao-wav-inline-v1"
    model_name: Literal["bigmodel"] = "bigmodel"
    enable_itn: bool = True
    enable_punc: bool = True
    enable_ddc: bool = False
    show_utterances: Literal[True] = True
    enable_channel_split: Literal[False] = False

    @property
    def request_options(self):
        return self.model_dump(exclude={"schema_version", "revision"})

    @property
    def fingerprint(self):
        return hashlib.sha256(canonical([RESOURCE, self.model_dump(mode="json")])).hexdigest()


class Transcript(Contract):
    # Provider text is evidence. Never strip whitespace or silently repair timestamps.
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)
    text: str
    utterances: list[dict]
    audio_duration_us: int = Field(gt=0, strict=True)
    timing_issues: tuple[str, ...] = ()
    speaker_availability: Literal["provided_unverified", "unknown"] = "unknown"


@dataclass(frozen=True)
class AsrResult:
    """``semantic_state``: success / no_speech / processing / failed / unknown."""

    semantic_state: str
    http_status: int
    business_code: str | None = None
    unknown_reason: str | None = None
    audio_ms: int = 0
    transcript: Transcript | None = field(default=None, repr=False)

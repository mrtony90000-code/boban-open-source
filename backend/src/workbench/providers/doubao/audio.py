"""Check that a WAV is exactly what will be sent: 16 kHz, mono, 16-bit, bounded."""

import hashlib
import io
import math
import wave
from dataclasses import dataclass, field

from .models import AsrError


@dataclass(frozen=True)
class VerifiedAudio:
    sha256: str
    data: bytes = field(repr=False)
    samples: int
    duration_us: int

    @property
    def billable_bound_ms(self):
        return math.ceil(self.duration_us / 1000)


def inspect_wav(data: bytes, *, max_bytes: int, max_audio_ms: int) -> VerifiedAudio:
    if not 0 < len(data) <= min(max_bytes, 100_000_000):
        raise AsrError("asr_audio_byte_limit")
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (
                1,
                2,
                16000,
                "NONE",
            ):
                raise AsrError("asr_wav_profile_invalid")
            samples = wav.getnframes()
            if samples <= 0 or samples * 1000 > min(max_audio_ms, 7_200_000) * 16000:
                raise AsrError("asr_audio_duration_limit")
            actual = sum(len(chunk) for chunk in iter(lambda: wav.readframes(32768), b""))
            if actual != samples * 2:
                raise AsrError("asr_wav_truncated")
    except (wave.Error, EOFError):
        raise AsrError("asr_wav_invalid") from None
    return VerifiedAudio(hashlib.sha256(data).hexdigest(), data, samples, samples * 125 // 2)

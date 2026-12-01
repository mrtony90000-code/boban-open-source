"""Byte-receipt and container facts, independent of decoding or business route epochs."""

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from workbench.media.types import MediaError


@dataclass(frozen=True)
class ReceiveAnchor:
    byte_start: int
    byte_end: int
    received_utc: datetime
    monotonic_ns: int
    clock_epoch: str
    origin: Literal["network_read", "controlled_local"] = "network_read"

    def __post_init__(self):
        if (
            type(self.byte_start) is not int
            or type(self.byte_end) is not int
            or self.byte_start < 0
            or self.byte_end <= self.byte_start
            or type(self.monotonic_ns) is not int
            or self.monotonic_ns < 0
            or self.received_utc.tzinfo is None
            or not self.clock_epoch
            or self.origin not in ("network_read", "controlled_local")
        ):
            raise MediaError("invalid_receive_anchor")


@dataclass(frozen=True)
class ReceivedChunk:
    data: bytes = field(repr=False)
    anchor: ReceiveAnchor

    def __post_init__(self):
        if (
            not isinstance(self.data, bytes)
            or not 0 < len(self.data) <= 65536
            or len(self.data) != self.anchor.byte_end - self.anchor.byte_start
        ):
            raise MediaError("invalid_received_chunk")


@dataclass(frozen=True)
class TimestampEvent:
    domain: Literal["input_tag", "decoded_source", "output_frame", "pipeline"]
    reason: str
    index: int
    previous: int | None = None
    current: int | None = None
    timebase_denominator: int | None = None


@dataclass(frozen=True)
class InputAudioTagObservation:
    index: int
    tag_index: int
    byte_start: int
    byte_end: int
    payload_start: int
    payload_end: int
    timestamp_raw_ms: int
    timestamp_unwrapped_ms: int
    timestamp_sequence: int
    codec_id: int
    packet_kind: Literal["audio", "configuration", "unsupported"]
    first_received: ReceiveAnchor
    payload_received: ReceiveAnchor
    validated_received: ReceiveAnchor


@dataclass(frozen=True)
class CompleteAudioTag:
    """Optional bounded media bytes, never a log/JSON fact or a decoded-frame identity."""

    observation: InputAudioTagObservation
    encoded_tag: bytes = field(repr=False)


@dataclass
class InputProgress:
    bytes_received: int = 0
    reads: int = 0
    tags: int = 0
    video_tags: int = 0
    audio_tags: int = 0
    audio_packets: int = 0
    audio_configurations: int = 0
    unsupported_audio_packets: int = 0
    last_received: ReceiveAnchor | None = None
    last_audio_received: ReceiveAnchor | None = None
    complete: bool = False


class FlvObserver:
    """Incremental FLV framing validation; at most 11 framing + 2 payload prefix bytes.

    Payload is skipped, not accumulated or decoded. Raw source bytes are never modified.
    Observations refer to the original read(s), even if parsing/decoding happens much later.
    """

    def __init__(
        self,
        *,
        max_tag_bytes=8 * 1024 * 1024,
        max_header_bytes=4096,
        forward_jump_ms=1000,
        capture_audio_tags=False,
        max_audio_capture_bytes=512 * 1024,
    ):
        if not (
            1 <= max_tag_bytes <= 0xFFFFFF
            and 9 <= max_header_bytes <= 65536
            and 1 <= forward_jump_ms <= 60000
            and type(capture_audio_tags) is bool
            and 4 <= max_audio_capture_bytes <= 8 * 1024 * 1024
        ):
            raise MediaError("invalid_flv_limits")
        self.max_tag_bytes, self.max_header_bytes = max_tag_bytes, max_header_bytes
        self.forward_jump_ms = forward_jump_ms
        self.progress = InputProgress()
        self._state, self._pending, self._remaining = "header", bytearray(), 9
        self._offset, self._clock_epoch, self._last_mono = 0, None, None
        self._tag_start, self._tag_header, self._prefix = 0, None, bytearray()
        self._first_anchor = self._payload_anchor = None
        self._last_pts, self._wraps, self._timestamp_sequence = None, 0, 0
        self._failed = False
        self.capture_audio_tags = capture_audio_tags
        self.max_audio_capture_bytes = max_audio_capture_bytes
        self._audio_raw = None

    def _timestamp(self, raw, index):
        events = []
        if self._last_pts is not None:
            if raw < self._last_pts:
                modular_delta = (raw - self._last_pts) % (1 << 32)
                if (
                    self._last_pts >= 0xF0000000
                    and raw <= 0x0FFFFFFF
                    and modular_delta <= self.forward_jump_ms
                ):
                    self._wraps += 1
                    reason = "input_pts_wrap_interpretation"
                else:
                    self._wraps = 0
                    self._timestamp_sequence += 1
                    reason = "input_pts_backstep_or_reset"
                events.append(TimestampEvent("input_tag", reason, index, self._last_pts, raw, 1000))
            elif raw - self._last_pts > self.forward_jump_ms:
                self._timestamp_sequence += 1
                events.append(
                    TimestampEvent(
                        "input_tag", "input_pts_forward_jump", index, self._last_pts, raw, 1000
                    )
                )
        self._last_pts = raw
        return self._wraps * (1 << 32) + raw, events

    def _complete_tag(self, validated_anchor):
        header = self._tag_header
        kind, length = header[0], int.from_bytes(header[1:4], "big")
        expected = 11 + length
        if int.from_bytes(self._pending, "big") != expected:
            raise MediaError("flv_previous_tag_size_mismatch")
        self.progress.tags += 1
        if kind == 9:
            self.progress.video_tags += 1
        events = []
        if kind == 8:
            if not self._prefix:
                raise MediaError("flv_empty_audio_tag")
            codec = self._prefix[0] >> 4
            packet = "audio"
            if codec == 10:
                if len(self._prefix) < 2:
                    raise MediaError("flv_aac_packet_header_missing")
                packet = {0: "configuration", 1: "audio"}.get(self._prefix[1], "unsupported")
            elif codec in (9, 12, 13, 15):
                packet = "unsupported"
            raw = int.from_bytes(header[4:7], "big") | (header[7] << 24)
            self.progress.audio_tags += 1
            index = self.progress.audio_tags
            unwrapped = self._wraps * (1 << 32) + raw
            if packet == "audio":
                unwrapped, events = self._timestamp(raw, index)
                self.progress.audio_packets += 1
                self.progress.last_audio_received = self._payload_anchor
            elif packet == "configuration":
                self.progress.audio_configurations += 1
            else:
                self.progress.unsupported_audio_packets += 1
            events.append(
                InputAudioTagObservation(
                    index,
                    self.progress.tags,
                    self._tag_start,
                    self._offset,
                    self._tag_start + 11,
                    self._tag_start + 11 + length,
                    raw,
                    unwrapped,
                    self._timestamp_sequence,
                    codec,
                    packet,
                    self._first_anchor,
                    self._payload_anchor,
                    validated_anchor,
                )
            )
            if self._audio_raw is not None:
                events.append(CompleteAudioTag(events[-1], bytes(self._audio_raw)))
        self._audio_raw = None
        return events

    def feed(self, chunk: ReceivedChunk):
        if self._failed or self.progress.complete:
            raise MediaError("flv_observer_closed")
        anchor = chunk.anchor
        if (
            anchor.byte_start != self._offset
            or (self._clock_epoch is not None and anchor.clock_epoch != self._clock_epoch)
            or (self._last_mono is not None and anchor.monotonic_ns < self._last_mono)
        ):
            self._failed = True
            raise MediaError("receive_sequence_mismatch")
        self._clock_epoch, self._last_mono = anchor.clock_epoch, anchor.monotonic_ns
        self.progress.bytes_received += len(chunk.data)
        self.progress.reads += 1
        self.progress.last_received = anchor
        emitted, at = [], 0
        try:
            while at < len(chunk.data):
                if self._state == "tag_header" and not self._pending:
                    self._tag_start, self._first_anchor = self._offset, anchor
                take = min(self._remaining, len(chunk.data) - at)
                data = chunk.data[at : at + take]
                if self._state == "payload":
                    self._prefix.extend(data[: max(0, 2 - len(self._prefix))])
                    self._payload_anchor = anchor
                    if self._audio_raw is not None:
                        self._audio_raw.extend(data)
                elif self._state != "header_extension":
                    self._pending.extend(data)
                    if self._state == "tag_previous" and self._audio_raw is not None:
                        self._audio_raw.extend(data)
                at += take
                self._offset += take
                self._remaining -= take
                if self._remaining:
                    continue
                if self._state == "header":
                    value = bytes(self._pending)
                    if value[:4] != b"FLV\x01" or value[4] & ~5:
                        raise MediaError("invalid_flv_header")
                    size = int.from_bytes(value[5:9], "big")
                    if not 9 <= size <= self.max_header_bytes:
                        raise MediaError("flv_header_size_limit")
                    self._state, self._remaining = (
                        ("header_extension", size - 9) if size > 9 else ("previous_zero", 4)
                    )
                elif self._state == "header_extension":
                    self._state, self._remaining = "previous_zero", 4
                elif self._state == "previous_zero":
                    if self._pending != b"\x00\x00\x00\x00":
                        raise MediaError("flv_initial_previous_size_invalid")
                    self._state, self._remaining = "tag_header", 11
                elif self._state == "tag_header":
                    header = bytes(self._pending)
                    if header[0] not in (8, 9, 18) or header[8:11] != b"\x00\x00\x00":
                        raise MediaError("unsupported_flv_tag")
                    size = int.from_bytes(header[1:4], "big")
                    if size > self.max_tag_bytes:
                        raise MediaError("flv_tag_size_limit")
                    if header[0] == 8 and self.capture_audio_tags:
                        if size > self.max_audio_capture_bytes:
                            raise MediaError("flv_audio_capture_limit")
                        self._audio_raw = bytearray(header)
                    self._tag_header, self._prefix = header, bytearray()
                    self._payload_anchor = anchor
                    self._state, self._remaining = (
                        ("payload", size) if size else ("tag_previous", 4)
                    )
                elif self._state == "payload":
                    self._state, self._remaining = "tag_previous", 4
                else:
                    emitted.extend(self._complete_tag(anchor))
                    self._state, self._remaining = "tag_header", 11
                self._pending.clear()
            return tuple(emitted)
        except MediaError:
            self._failed = True
            raise

    def finish(self):
        if self._failed or self._state != "tag_header" or self._pending:
            raise MediaError("incomplete_flv_container")
        self.progress.complete = True

    @property
    def at_tag_boundary(self):
        """Parsing fact only; it is not evidence that a broadcaster ended a session."""
        return self._state == "tag_header" and not self._pending and not self._failed


def receipt_anchor(byte_start, data, *, utc, monotonic_seconds, clock_epoch, origin="network_read"):
    if not math.isfinite(monotonic_seconds) or monotonic_seconds < 0:
        raise MediaError("invalid_receive_clock")
    return ReceiveAnchor(
        byte_start,
        byte_start + len(data),
        utc,
        int(monotonic_seconds * 1_000_000_000),
        clock_epoch,
        origin,
    )

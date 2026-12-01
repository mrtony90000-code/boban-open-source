"""Bounded official Doubao binary WebSocket I/O.

No implicit reconnect/retry: an uncertain paid connection is retained as such.
Protocol reference: official bidirectional-streaming ASR WebSocket documentation,
last updated 2026-09-28. This is an independent implementation, not the demo client.
"""

import asyncio
import base64
import gzip
import json
import logging
import struct
import time
import zlib

from .models import ExecutionDenied, canonical
from .transport import RawResponse

STREAM_URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async"
PCM_RATE = 16_000


def frame(payload, *, sequence, audio=False, last=False):
    """Official v1 header, signed sequence, gzip payload and explicit byte count."""
    data = gzip.compress(payload, mtime=0)
    flags = 3 if last else 1
    header = bytes((0x11, ((2 if audio else 1) << 4) | flags, 0x11, 0))
    return header + struct.pack(">iI", -sequence if last else sequence, len(data)) + data


def parse_frame(data, *, maximum):
    if not isinstance(data, bytes) or len(data) < 8 or len(data) > maximum:
        raise ExecutionDenied("asr_stream_frame_bound")
    version, size = data[0] >> 4, (data[0] & 15) * 4
    kind, flags, encoding, compression = data[1] >> 4, data[1] & 15, data[2] >> 4, data[2] & 15
    if version != 1 or size < 4 or size > len(data) or kind not in (9, 15):
        raise ExecutionDenied("asr_stream_frame_header")
    offset, sequence = size, None
    try:
        if flags & 1:
            sequence = struct.unpack_from(">i", data, offset)[0]
            offset += 4
        if flags & 4:
            offset += 4  # Optional protocol event is not a session identity.
        code = 0
        if kind == 15:
            code = struct.unpack_from(">I", data, offset)[0]
            offset += 4
        length = struct.unpack_from(">I", data, offset)[0]
        offset += 4
    except struct.error:
        raise ExecutionDenied("asr_stream_frame_truncated") from None
    if offset + length != len(data):
        raise ExecutionDenied("asr_stream_frame_length")
    payload = data[offset:]
    if compression == 1:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            payload = decoder.decompress(payload, maximum + 1)
        except zlib.error:
            raise ExecutionDenied("asr_stream_compression_invalid") from None
        if len(payload) > maximum or decoder.unconsumed_tail or not decoder.eof:
            raise ExecutionDenied("asr_stream_response_size_limit")
    elif compression != 0:
        raise ExecutionDenied("asr_stream_compression_invalid")
    if encoding != 1:
        if code:
            return {"code": code, "last": True, "sequence": sequence, "payload": {}}
        raise ExecutionDenied("asr_stream_serialization_invalid")
    try:
        payload = json.loads(payload)
    except (ValueError, UnicodeError):
        raise ExecutionDenied("asr_stream_json_invalid") from None
    if not isinstance(payload, dict):
        raise ExecutionDenied("asr_stream_payload_invalid")
    return {"code": code, "last": bool(flags & 2), "sequence": sequence, "payload": payload}


def request_audio(request):
    """Decode only the code-owned PCM envelope; none of its internal keys go on wire."""
    try:
        body = json.loads(request.body)
        if request.live_audio is None:
            pcm = base64.b64decode(body.pop("_workbench_pcm"), validate=True)
            measured_ms = (len(pcm) // 2 * 1000 + PCM_RATE - 1) // PCM_RATE
            if not pcm or len(pcm) % 2:
                raise ValueError
        else:
            from .streaming_audio import BoundedPcmFeed

            pcm = request.live_audio
            if type(pcm) is not BoundedPcmFeed or body.pop("_workbench_live_feed") != pcm.identity:
                raise ValueError
            measured_ms = pcm.maximum_ms
        packet_ms = body.pop("_workbench_packet_ms")
        if (
            type(packet_ms) is not int
            or packet_ms != 200
            or body.get("audio")
            != {"format": "pcm", "codec": "raw", "rate": PCM_RATE, "bits": 16, "channel": 1}
            or measured_ms != request.audio_ms
            or set(body) != {"user", "audio", "request"}
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ExecutionDenied("asr_stream_request_invalid") from None
    return body, pcm, packet_ms


async def send_doubao_stream(request, headers, limit, *, remaining, seconds, on_update=None):
    # Imported lazily so the established file-ASR fallback survives an uninstalled
    # optional client during a controlled code rollout. Production dependency is locked.
    from websockets.asyncio.client import connect
    from websockets.exceptions import InvalidStatus, SecurityError, WebSocketException

    class NoRedirectConnect(connect):
        def process_redirect(self, exc):
            if isinstance(exc, InvalidStatus) and 300 <= exc.response.status_code < 400:
                return SecurityError("Provider redirect rejected")
            return exc

    body, pcm, packet_ms = request_audio(request)
    if request.live_audio is not None:
        on_update = getattr(request.live_audio, "on_update", None)
    logger = logging.Logger("boban.quiet_stream", level=logging.CRITICAL + 1)
    started, count, total, last, first_text, first_stable = time.monotonic(), 0, 0, None, None, None
    audio_sent_at = None
    sent_audio_bytes, last_frame_sent = 0, False
    try:
        async with NoRedirectConnect(
            STREAM_URL,
            additional_headers=headers,
            proxy=None,
            compression=None,
            open_timeout=min(seconds, 10),
            close_timeout=1,
            ping_interval=10,
            ping_timeout=5,
            max_size=limit.max_response_bytes,
            max_queue=8,
            logger=logger,
        ) as socket:
            await socket.send(frame(canonical(body), sequence=1))

            async def send_audio():
                nonlocal audio_sent_at, sent_audio_bytes, last_frame_sent
                packet_bytes = PCM_RATE * 2 * packet_ms // 1000
                next_at = time.monotonic()

                async def packets():
                    if request.live_audio is not None:
                        async for packet in pcm.packets(remaining=remaining):
                            yield packet
                    else:
                        for offset in range(0, len(pcm), packet_bytes):
                            yield (
                                pcm[offset : offset + packet_bytes],
                                offset + packet_bytes >= len(pcm),
                            )

                index = 2
                async for chunk, last_packet in packets():
                    if remaining() <= 0:
                        raise ExecutionDenied("run_deadline")
                    if audio_sent_at is None:
                        audio_sent_at = time.monotonic()
                    await socket.send(
                        frame(
                            chunk,
                            sequence=index,
                            audio=True,
                            last=last_packet,
                        )
                    )
                    sent_audio_bytes += len(chunk)
                    last_frame_sent = last_packet
                    next_at += packet_ms / 1000
                    await asyncio.sleep(max(0, next_at - time.monotonic()))
                    index += 1

            async def receive():
                nonlocal count, total, last, first_text, first_stable
                async for message in socket:
                    if remaining() <= 0:
                        raise ExecutionDenied("run_deadline")
                    parsed = parse_frame(message, maximum=limit.max_response_bytes)
                    count += 1
                    total += len(message)
                    if total > limit.max_response_bytes:
                        raise ExecutionDenied("asr_stream_response_size_limit")
                    last = parsed
                    result = parsed["payload"].get("result", {})
                    if isinstance(result, list):
                        result = result[0] if len(result) == 1 else {}
                    if isinstance(result, dict) and result.get("text"):
                        elapsed = round((time.monotonic() - started) * 1000)
                        first_text = elapsed if first_text is None else first_text
                        utterances = result.get("utterances", [])
                        if any(
                            isinstance(u, dict) and u.get("definite") is True for u in utterances
                        ):
                            first_stable = elapsed if first_stable is None else first_stable
                        if on_update is not None:
                            on_update(
                                {"result": result, "elapsed_ms": elapsed, "last": parsed["last"]}
                            )
                    if parsed["code"] or parsed["last"]:
                        expected = (
                            pcm.accepted_bytes if request.live_audio is not None else len(pcm)
                        )
                        if not parsed["code"] and (
                            not last_frame_sent or sent_audio_bytes != expected
                        ):
                            raise ExecutionDenied("asr_stream_early_final")
                        break

            sender = asyncio.create_task(send_audio())
            receiver = asyncio.create_task(receive())
            try:
                pending = {sender, receiver}
                while not receiver.done():
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()  # Send failure cannot hide behind a stuck receiver.
                receiver.result()
            finally:
                for task in (sender, receiver):
                    task.cancel()
                await asyncio.gather(sender, receiver, return_exceptions=True)
            if last is None or (not last["code"] and not last["last"]):
                raise ExecutionDenied("asr_stream_final_missing")
            expected_bytes = pcm.accepted_bytes if request.live_audio is not None else len(pcm)
            if not last["code"] and (not last_frame_sent or sent_audio_bytes != expected_bytes):
                raise ExecutionDenied("asr_stream_early_final")
            metrics = {
                "response_count": count,
                "first_text_ms": first_text,
                "first_stable_ms": first_stable,
                "total_ms": round((time.monotonic() - started) * 1000),
                "audio_bytes": sent_audio_bytes,
                "last_frame_sent": last_frame_sent,
                "audio_packet_ms": packet_ms,
                "first_audio_sent_ms": (
                    round((audio_sent_at - started) * 1000) if audio_sent_at is not None else None
                ),
            }
            code = last["code"] or 20000000
            return RawResponse(
                200,
                canonical({**last["payload"], "stream_metrics": metrics}),
                {"x-api-status-code": str(code)},
            )
    except InvalidStatus as exc:
        # Do not retain the arbitrary upstream body, URL or headers. Authentication
        # diagnostics use an exact status and whitelisted numeric business code only.
        response = exc.response
        code = response.headers.get("x-api-status-code", "")
        safe = {"x-api-status-code": code} if code.isdigit() and len(code) <= 12 else {}
        return RawResponse(
            response.status_code, canonical({"stream_handshake_rejected": True}), safe
        )
    except (WebSocketException, OSError):
        raise ExecutionDenied("asr_stream_transport_error") from None

"""One protected media input -> local rolling HLS + PCM -> Doubao preview/final.

Media is fetched through the pinned public-network reader and enters ffmpeg on
stdin. Signed URLs never appear in process arguments, HLS or emitted events.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import struct
import threading
import time
import wave
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from workbench.execution.credentials import project_credentials
from workbench.execution.models import OperationLimit
from workbench.execution.streaming_audio import BoundedPcmFeed
from workbench.execution.transport import EndpointRegistry, GuardedTransport
from workbench.media.input_stop import InputAuthorizationError
from workbench.media.network import SafeMediaInput
from workbench.media.public_dns import SYSTEM_POLICY, select_resolver
from workbench.media.types import MediaError, MediaLimits, SourceLocator
from workbench.providers.doubao.adapter import build_request, decode
from workbench.providers.doubao.adapter import transcript as asr_transcript
from workbench.providers.doubao.audio import inspect_wav
from workbench.providers.doubao.models import AsrParameters
from workbench.providers.doubao.streaming import build_live_stream_request

from .live_asr_final import final_source, stream_final
from .live_media_policy import live_media_policy
from .live_domains import LIVE_DOMAINS
from .live_providers import LiveStopped, stamp, until_stopped
from .owned_process import owned_process
from .providers import ProviderError
from .workspace_reset import check_lease

PACKET_BYTES = 6400  # 200 ms at 16 kHz, signed PCM16, mono.
WINDOW_MS = 20_000
# 线 3a 后续: before ffmpeg starts, look at the first bytes of the FLV for an
# audio tag. A source without any audio track must not get the PCM output (ffmpeg refuses an
# output with no stream and exits, taking the picture with it); the page says so instead.
# Read at most this much (or until the end of the input) to decide.
AUDIO_PROBE_BYTES = 4 * 1024 * 1024
# after the audio decision, read on (at most this much) until the first video tag
# names the codec, so an H.265 source whose audio comes first is still re-encoded.
VIDEO_PROBE_BYTES = 256 * 1024
# "No audio" needs this much stream time (tag timestamps) and this many tags without a single
# audio tag. The FLV header's audio flag is not trusted (ffmpeg ignores it too).
AUDIO_PROBE_SPAN_MS = 3000
AUDIO_PROBE_MIN_TAGS = 10
NO_AUDIO_MESSAGE = "这场直播的拉流里没有声音，收不到主播说话；画面和互动照常。"


def flv_audio(prefix, *, final=False):
    """Does this FLV prefix carry audio? True / False, or None while still undecided.

    Unknown containers, truncated prefixes and anything short of the evidence below count as
    audio (the old behaviour; a false "no audio" would lose a whole show's transcript).
    "No audio" = at least AUDIO_PROBE_MIN_TAGS tags spanning AUDIO_PROBE_SPAN_MS of stream
    time and none of them audio.
    """
    data = bytes(prefix)
    if len(data) < 13:
        return True if final else None
    if data[:3] != b"FLV":
        return True
    offset = int.from_bytes(data[5:9], "big") + 4  # header + PreviousTagSize0
    tags, first, last = 0, None, None
    while offset + 11 <= len(data):
        kind = data[offset] & 0x1F
        if kind == 8:
            return True
        size = int.from_bytes(data[offset + 1 : offset + 4], "big")
        stamp_ms = int.from_bytes(data[offset + 4 : offset + 7], "big") | (data[offset + 7] << 24)
        # Video frames only: a sequence header (AVC/HEVC packet type 0) often has stamp 0
        # while the frames after it carry large absolute stamps.
        if kind == 9 and size >= 2 and offset + 13 <= len(data):
            header = (data[offset + 11] & 0x0F) in (7, 12) and data[offset + 12] == 0
            if not header:
                first = stamp_ms if first is None else first
                last = stamp_ms
                tags += 1
        end = offset + 11 + size + 4
        if end > len(data):
            break
        offset = end
    if tags >= AUDIO_PROBE_MIN_TAGS and first is not None and last - first >= AUDIO_PROBE_SPAN_MS:
        return False
    if final or len(data) >= AUDIO_PROBE_BYTES:
        return True
    return None


def flv_video_codec(prefix):
    """Video codec of the first FLV video tag in ``prefix``: ``h264``, ``hevc``, ``other``,
    or None when no video tag was seen (remuxing H.265 gives a picture most
    browsers cannot play, so such a source is re-encoded instead)."""
    data = bytes(prefix)
    if len(data) < 13 or data[:3] != b"FLV":
        return None
    offset = int.from_bytes(data[5:9], "big") + 4
    while offset + 12 <= len(data):
        kind = data[offset] & 0x1F
        size = int.from_bytes(data[offset + 1 : offset + 4], "big")
        if kind == 18:
            # onMetaData may name the codec before any video tag (the probe can stop at the
            # first audio tag): ``videocodecid`` is an AMF0 number, 7/12 or a FourCC value.
            body = data[offset + 11 : offset + 11 + min(size, 4096)]
            at = body.find(b"videocodecid")
            if at >= 0 and len(body) >= at + 21 and body[at + 12] == 0:
                value = struct.unpack(">d", body[at + 13 : at + 21])[0]
                named = {7.0: "h264", 12.0: "hevc", float(0x61766331): "h264"}
                named[float(0x68766331)] = "hevc"
                if value in named:
                    return named[value]
        if kind == 9 and size >= 1:
            first = data[offset + 11]
            if first & 0x80:  # enhanced FLV: a FourCC follows the packet type byte
                fourcc = data[offset + 12 : offset + 16]
                if len(fourcc) < 4:
                    return None
                return {b"avc1": "h264", b"hvc1": "hevc"}.get(fourcc, "other")
            # Legacy codec id; 12 is the H.265 extension Chinese CDNs use.
            return {7: "h264", 12: "hevc"}.get(first & 0x0F, "other")
        offset += 11 + size + 4
    return None


def wav_bytes(pcm):
    output = io.BytesIO()
    with wave.open(output, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16_000)
        target.writeframes(pcm)
    return output.getvalue()


def save_audio_piece(media_dir, private_root, piece_id, offset, pcm, *, asr_requested):
    """Publish an immutable WAV then its manifest; stop can save without any API call."""
    if not pcm or len(pcm) % 2 or len(pcm) > WINDOW_MS * 32:
        raise ProviderError("live_audio_piece_invalid")
    folder = media_dir / "audio"
    folder.mkdir(mode=0o700, exist_ok=True)
    wav = wav_bytes(pcm)
    path = folder / (piece_id + ".wav")
    metadata = {
        "piece_id": piece_id,
        "audio_start_ms": offset,
        "audio_end_ms": offset + len(pcm) // 32,
        "audio_ref": str(path.relative_to(private_root)),
        "audio_sha256": hashlib.sha256(wav).hexdigest(),
        "audio_format": "wav_pcm_s16le_16000_mono",
        "asr_requested": asr_requested,
        "saved_at": stamp(),
    }
    marker = folder / (piece_id + ".json")
    for destination, body in ((path, wav), (marker, json.dumps(metadata).encode())):
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as target:
            target.write(body)
            target.flush()
            os.fsync(target.fileno())
    return metadata


def next_chunk(iterator):
    try:
        return next(iterator)
    except StopIteration:
        return None


def preview_text(update):
    result = update.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        return None
    return result["text"][:16_000]


def operation_limit(operation, *, seconds=35):
    return OperationLimit(
        provider="doubao",
        operation=operation,
        max_calls=1,
        max_request_bytes=2 * 1024 * 1024,
        max_response_bytes=2 * 1024 * 1024,
        timeout_seconds=seconds,
        max_audio_ms=WINDOW_MS,
    )


def asr_transport():
    registry = EndpointRegistry()
    registry.declare_doubao_auth("X-Api-Key")
    return GuardedTransport(registry, mode="real")


def setting_int(settings, key, default, low, high):
    try:
        value = int(float(settings.get(key, default)))
    except (TypeError, ValueError, OverflowError):
        return default
    return value if low <= value <= high else default


REMUX_PLATFORMS = frozenset({"douyin"})


def video_mode(settings, platform="douyin"):
    """``copy`` (default for Douyin): remux the platform's H.264 into HLS without decoding
    the picture. ``transcode``: re-encode with the light profile below. Kuaishou always
    re-encodes: its play addresses may carry H.265, which most browsers cannot play from
    HLS, and its bitrate is not bounded by the Douyin tier order."""
    if platform not in REMUX_PLATFORMS:
        return "transcode"
    return "transcode" if str(settings.get("live_video_mode")).lower() == "transcode" else "copy"


def hevc_ffmpeg(settings):
    """ffmpeg for Kuaishou H.265 pictures (``live_ffmpeg_hevc_path``), or None.

    Kuaishou's live API only offers H.265 tiers, flagged with the legacy FLV codec id 12.
    The system ffmpeg on the server (6.1) cannot decode that and exits 234 within seconds,
    so a separate newer build is used for these sources only. An unset,
    relative or non-executable path means "none": the capture then keeps only the sound.
    """
    value = settings.get("live_ffmpeg_hevc_path")
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
        return None
    return str(path)


def kuaishou_picture_plan(settings, platform, codec, source_url, audio_only):
    """(ffmpeg binary or None for the default, picture_off) for one capture.

    Only Kuaishou H.265 changes anything: with a configured newer ffmpeg the picture is
    re-encoded by it; without one the capture keeps only the sound (transcript and advice
    carry on, the page says the picture is unavailable) instead of failing every window.
    """
    if audio_only or platform != "kuaishou":
        return None, False
    hevc = codec == "hevc"
    if codec is None:
        try:
            hevc = "hevc" in urlsplit(source_url or "").path.lower()
        except ValueError:
            hevc = False
    if not hevc:
        return None, False
    binary = hevc_ffmpeg(settings)
    return binary, binary is None


CAPTURE_THREADS = 2  # ffmpeg -threads for the input decoder and the picture encoder
CAPTURE_FILTER_THREADS = 1


def video_arguments(settings, platform="douyin", codec=None):
    """ffmpeg arguments for the rolling-HLS (picture) output; the PCM output is separate.

    Copying the picture uses far less CPU than encoding it again.
    """
    mapping = ["-map", "0:v:0", "-map", "0:a:0?"]
    audio = ["-c:a", "aac", "-b:a", "96k", "-ac", "2"]
    hevc = codec == "hevc" and settings.get("live_hevc_transcode", True) is not False
    if video_mode(settings, platform) == "copy" and not hevc:
        return [*mapping, "-c:v", "copy", *audio]
    width = setting_int(settings, "live_video_max_width", 960, 320, 1920)
    fps = setting_int(settings, "live_video_fps", 15, 5, 30)
    return [
        *mapping,
        "-c:v",
        "libx264",
        "-preset",
        "superfast",
        "-tune",
        "zerolatency",
        "-vf",
        f"scale=w='min({width},iw)':h=-2",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-g",
        str(fps * 2),
        "-keyint_min",
        str(fps * 2),
        "-sc_threshold",
        "0",
        "-crf",
        "26",
        "-maxrate",
        "900k",
        "-bufsize",
        "1800k",
        *audio,
    ]


def failure_code(error, stage):
    """Static reason code of an input failure (e.g. ``host_not_allowed``, ``media_http_403``)
    for the page's reconnect result and the reuse decision; never the URL or error text."""
    try:
        from .live_diagnostics import error_fields

        return error_fields(error, stage=stage).get("reason_code") or "unclassified"
    except Exception:
        return "unclassified"


async def capture(provider, room, stop, media_dir: Path):
    callback = room.get("_diagnostic")

    def diagnostic(stage, event, *, error=None, **fields):
        if callback is None:
            return
        try:
            if error is not None:
                from .live_diagnostics import error_fields

                fields.update(error_fields(error, stage=stage))
            callback(stage=stage, event=event, **fields)
        except Exception:
            pass

    store = room.get("_workspace_store")
    registry = room.get("_workspace_registry")
    if store is not None:
        check_lease(store)
    if not provider.settings.get("external_public_enabled", False):
        raise ProviderError("public_disabled")
    # 方案 B with live_capture_source=audio: pull only the audio tier; the page plays the
    # platform picture itself. Falls back to the picture tier when no audio tier exists.
    direct = room.get("direct_media") if isinstance(room.get("direct_media"), dict) else {}
    audio_only = room.get("_capture_source") == "audio" and bool(direct.get("audio"))
    source_url = direct["audio"] if audio_only else room.get("media_url")
    if room.get("status") != "live" or not source_url:
        raise ProviderError("live_media_unavailable")
    if stop.is_set():
        return
    # Only root-owned private paths may contain rolling playback data.
    resolved = media_dir.resolve()
    if resolved != media_dir.absolute() or not resolved.is_relative_to(provider.private_root):
        raise ProviderError("live_media_directory_invalid")
    resolved.mkdir(mode=0o700, parents=True, exist_ok=True)
    # An audio-only capture switched onto the picture tier (方案 B) restarts in the same
    # epoch directory, which already holds that capture's saved audio pieces.
    resumable = {"audio"} if room.get("_resume_audio_dir") is True else set()
    if any(entry.name not in resumable for entry in resolved.iterdir()):
        raise ProviderError("live_media_directory_not_empty")
    ai_enabled = bool(
        provider.settings.get("external_ai_enabled", False) and room.get("asr_enabled", True)
    )
    # 降本 1: where the formal transcript comes from ("flash" = file ASR for every piece).
    final_mode = final_source(provider.settings)
    seconds = min(max(int(provider.settings.get("live_max_seconds", 3600)), 10), 7200)
    deadline = time.monotonic() + seconds
    continuous = room.get("_continuous") is True
    session_authorize = room.get("_authorize")
    if not callable(session_authorize):
        raise ProviderError("live_media_authorization_missing")
    policy_id = provider.settings.get("media_dns_policy", SYSTEM_POLICY)
    resolver = select_resolver(
        policy_id,
        run_id="entertainment-live",
        diagnostics=lambda event: None,
        attempts=1 if policy_id == SYSTEM_POLICY else 2,
    )

    opening_stop = threading.Event()

    def authorize():
        if store is not None:
            check_lease(store)
        if stop.is_set() or opening_stop.is_set() or time.monotonic() >= deadline:
            raise InputAuthorizationError("live_media_authorization_expired")
        try:
            permitted = session_authorize()
        except InputAuthorizationError:
            raise
        except Exception:
            raise InputAuthorizationError("live_media_authorization_denied") from None
        if permitted is not True:
            raise InputAuthorizationError("live_media_authorization_denied")

    authorize()

    def open_stream():
        opened = SafeMediaInput(
            live_media_policy(LIVE_DOMAINS, allow_http=True),
            resolver=resolver,
            authorize=authorize,
            finite_read=True,
        ).open(
            SourceLocator("live-" + room["room_id"], source_url),
            MediaLimits(
                max_input_bytes=min(
                    max(int(provider.settings.get("live_input_max_bytes", 256 * 1024**2)), 1024**2),
                    1024**3,
                ),
                max_output_bytes=4 * 1024**3,
                wall_seconds=seconds,
                io_timeout_seconds=15,
            ),
        )
        if opening_stop.is_set() or stop.is_set():
            opened.cancel()
            raise InputAuthorizationError("live_media_authorization_expired")
        return opened

    diagnostic("media_open", "connecting", status="connecting", branch="media")
    opening = asyncio.create_task(
        registry.run_thread(open_stream, stop=opening_stop.set, kind="live_media_open")
        if registry
        else asyncio.to_thread(open_stream)
    )
    try:
        stream = await asyncio.shield(opening)
    except asyncio.CancelledError:
        opening_stop.set()
        try:
            opened = await asyncio.wait_for(asyncio.shield(opening), timeout=3)
            opened.cancel()
        except TimeoutError:
            # Retain the true task in the registry. Never reuse this capture as a clean window.
            def close_opened(task):
                if not task.cancelled():
                    try:
                        task.result().cancel()
                    except Exception:
                        pass

            opening.add_done_callback(close_opened)
        except Exception:
            pass
        raise
    if stop.is_set() or opening_stop.is_set():
        stream.cancel()
        return

    def spawn(coroutine):
        task = asyncio.create_task(coroutine)
        if registry:
            try:
                registry.track_task(task, kind="live_media_task")
            except BaseException:
                task.cancel()
                raise
        return task

    prefix, probe_error, has_audio = bytearray(), None, None

    def codec_pending():
        return (
            not audio_only
            and prefix[:3] == b"FLV"
            and len(prefix) < VIDEO_PROBE_BYTES
            and flv_video_codec(prefix) is None
        )

    while (has_audio is None or codec_pending()) and not stop.is_set():
        reading = asyncio.create_task(
            registry.run_thread(
                next_chunk, stream.iterator, stop=stream.cancel, kind="live_media_read"
            )
            if registry
            else asyncio.to_thread(next_chunk, stream.iterator)
        )
        try:
            # A stop during the probe aborts the owned read at once, like the feeder.
            chunk = await until_stopped(asyncio.shield(reading), stop)
        except (asyncio.CancelledError, LiveStopped) as interrupted:
            stream.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(reading), timeout=3)
            except BaseException:
                pass
            if isinstance(interrupted, LiveStopped):
                return
            raise
        except Exception as error:
            # The feeder raises it again so the usual media failure path reports it.
            probe_error, has_audio = error, True
            break
        if chunk is None:
            has_audio = flv_audio(prefix, final=True)
            break
        if not prefix:
            diagnostic(
                "input_next",
                "first_input_byte",
                status="connected",
                branch="media",
                bytes_received=len(chunk),
            )
        prefix.extend(chunk)
        if has_audio is None:
            has_audio = flv_audio(prefix)
    if stop.is_set():
        stream.cancel()
        return
    pcm_output = [
        "-map",
        "0:a:0",
        "-vn",
        "-acodec",
        "pcm_s16le",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-f",
        "s16le",
        "pipe:1",
    ]
    if not has_audio:
        diagnostic(
            "pcm",
            "error",
            status="unavailable",
            branch="media",
            reason_code="live_source_no_audio",
        )
        if audio_only:
            # An audio-only tier without audio leaves ffmpeg nothing to write; the
            # controller relaunches this session on the picture tier (方案 B).
            stream.cancel()
            raise ProviderError("live_media_unavailable")

    codec = flv_video_codec(prefix)
    if (
        codec == "hevc"
        and not audio_only
        and provider.settings.get("live_hevc_transcode", True) is not False
        and video_mode(provider.settings, room.get("platform") or "douyin") == "copy"
    ):
        # Internal log only: an H.265 source is re-encoded for the page.
        logging.getLogger(__name__).info(
            "live media hevc source: picture re-encoded instead of remuxed"
        )
    picture_binary, picture_off = kuaishou_picture_plan(
        provider.settings, room.get("platform") or "douyin", codec, source_url, audio_only
    )
    if picture_off:
        diagnostic(
            "ffmpeg",
            "degraded",
            status="degraded",
            branch="media",
            reason_code="live_picture_codec_unsupported",
        )
        logging.getLogger(__name__).info(
            "live media kuaishou h265 without a decoder: sound only (live_ffmpeg_hevc_path unset)"
        )
        if not has_audio:
            stream.cancel()
            raise ProviderError("live_media_unavailable")
    no_picture = audio_only or picture_off
    # ffmpeg has no network protocols; provider media cannot inject nested URLs.
    arguments = [
        picture_binary or provider.settings.get("ffmpeg", "ffmpeg"),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostats",
        # 容量第一阶段: ffmpeg sizes its decoder/encoder/filter pools by the
        # machine's cores (dozens of threads each on the 32-core server); one capture needs
        # very little, so the pools are capped.
        "-filter_threads",
        str(CAPTURE_FILTER_THREADS),
        "-threads",
        str(CAPTURE_THREADS),
        "-protocol_whitelist",
        "pipe",
        "-i",
        "pipe:0",
        *(
            []
            if no_picture
            else [
                "-threads",
                str(CAPTURE_THREADS),
                *video_arguments(provider.settings, room.get("platform") or "douyin", codec),
                "-f",
                "hls",
                "-hls_time",
                "2",
                "-hls_list_size",
                "6",
                "-hls_delete_threshold",
                "2",
                "-hls_flags",
                "delete_segments+independent_segments+temp_file+omit_endlist",
                "-hls_segment_filename",
                str(resolved / "segment-%06d.ts"),
                str(resolved / "index.m3u8"),
            ]
        ),
        *(pcm_output if has_audio else []),
    ]
    # The ffmpeg process is tracked on the store's registry directly; tag it with this
    # capture's session like every other capture resource (per-session fence).
    tag = getattr(registry, "tag", None)
    async with owned_process(
        store,
        *arguments,
        kind=tag("live_media_process") if callable(tag) else "live_media_process",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        umask=0o077,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "en_US.UTF-8"},
    ) as process:
        queue, finished = asyncio.Queue(maxsize=128), asyncio.Event()
        asr_tasks: set[asyncio.Task] = set()
        transport = asr_transport()
        credential = None
        if ai_enabled:
            try:
                credential = project_credentials().load("doubao", mode="real")
            except Exception:
                # Media and interaction may keep working when ASR credentials are unavailable.
                ai_enabled = False
        active_feed = None
        feed_task = None
        source_error = None
        window_reason = None
        window_started_at = None
        read_tasks = set()

        def read_settled(task):
            read_tasks.discard(task)
            if not task.cancelled():
                task.exception()

        stderr_classes = set()
        input_bytes = 0
        first_pcm = False
        diagnostic("ffmpeg", "ffmpeg_started", status="running", branch="media")
        offset = max(0, int(room.get("_audio_offset_ms", 0)))
        buffered, piece_id = bytearray(), uuid4().hex
        saved_pieces = {}

        def save_current_piece():
            if store is not None:
                check_lease(store)
            if piece_id not in saved_pieces:
                saved_pieces[piece_id] = save_audio_piece(
                    resolved,
                    provider.private_root,
                    piece_id,
                    offset,
                    bytes(buffered),
                    asr_requested=ai_enabled,
                )
                callback = room.get("_on_audio_saved")
                if callable(callback):
                    try:
                        callback(dict(saved_pieces[piece_id]))
                    except Exception:
                        # Never replace the media/stop exception with an optional
                        # registration failure. The immutable JSON remains repairable.
                        saved_pieces[piece_id]["audio_registration"] = "pending"
            return saved_pieces[piece_id]

        async def emit(event):
            await queue.put({**event, "received_at": stamp()})

        async def read_stderr():
            from .live_diagnostics import classify_stderr

            tail = ""
            reader = getattr(process, "stderr", None)
            if reader is None:
                return
            while True:
                try:
                    chunk = await reader.read(4096)
                except (OSError, ValueError):
                    return
                if not chunk:
                    return
                # Drain remains independent of diagnostic parser success.
                tail = (tail + chunk.decode("utf-8", errors="replace"))[-8192:]
                try:
                    stderr_classes.update(classify_stderr(tail))
                except Exception:
                    pass

        async def feeder():
            nonlocal source_error, input_bytes, window_reason, window_started_at
            pending_read = None
            stage = "input_next"
            try:
                if probe_error is not None:
                    input_bytes += len(prefix)  # what was received before the failure
                    raise probe_error
                if prefix:
                    input_bytes += len(prefix)
                    stage = "ffmpeg_write"
                    process.stdin.write(bytes(prefix))
                    stage = "ffmpeg_drain"
                    await process.stdin.drain()
                    prefix.clear()
                while not stop.is_set() and not finished.is_set():
                    stage = "input_next"
                    pending_read = spawn(
                        registry.run_thread(
                            next_chunk, stream.iterator, stop=stream.cancel, kind="live_media_read"
                        )
                        if registry
                        else asyncio.to_thread(next_chunk, stream.iterator)
                    )
                    read_tasks.add(pending_read)
                    pending_read.add_done_callback(read_settled)
                    # Cancellation must first abort the owned network read, then join
                    # its worker. A cancelled to_thread future alone leaves it alive.
                    chunk = await asyncio.shield(pending_read)
                    pending_read = None
                    if chunk is None:
                        break
                    if input_bytes == 0:
                        diagnostic(
                            "input_next",
                            "first_input_byte",
                            status="connected",
                            branch="media",
                            bytes_received=len(chunk),
                        )
                    input_bytes += len(chunk)
                    stage = "ffmpeg_write"
                    process.stdin.write(chunk)
                    stage = "ffmpeg_drain"
                    await process.stdin.drain()
            except asyncio.CancelledError:
                stream.cancel()
                # Registry retains the true thread completion after coroutine cancellation.
                # A timeout or cancelled proxy is not a joined network read.
                raise
            except MediaError as exc:
                boundary = (
                    "live_window_byte_limit"
                    if exc.code == "input_byte_limit"
                    else "live_window_time_limit"
                    if exc.code in {"media_deadline", "live_media_authorization_expired"}
                    and time.monotonic() >= deadline
                    else None
                )
                if continuous and boundary and (first_pcm or not has_audio) and not stop.is_set():
                    window_reason, window_started_at = boundary, stamp()
                    # Close the observation hold when input ends, not after a
                    # potentially slow formal-ASR drain. The controller still
                    # waits for this capture and its real resources to finish
                    # before launching the next epoch.
                    await emit(
                        {
                            "kind": "connection",
                            "branch": "media",
                            "status": "reconnecting",
                            "reason": boundary,
                            "gap": True,
                            "gap_started_at": window_started_at,
                            "gap_coverage": "not_proven_recovered",
                        }
                    )
                else:
                    source_error = {
                        "input_byte_limit": "live_media_byte_limit",
                        "media_timeout": "live_media_time_limit",
                    }.get(exc.code, "live_media_input_failed")
                    diagnostic(
                        stage,
                        "failed",
                        error=exc,
                        status="failed",
                        branch="media",
                        primary=True,
                        bytes_received=input_bytes,
                    )
                    await emit(
                        {
                            "kind": "connection",
                            "branch": "media",
                            "status": "failed",
                            "reason": source_error,
                            "failure_code": failure_code(exc, stage),
                        }
                    )
            except Exception as exc:
                source_error = "live_media_input_failed"
                diagnostic(
                    stage,
                    "failed",
                    error=exc,
                    status="failed",
                    branch="media",
                    primary=True,
                    bytes_received=input_bytes,
                )
                await emit(
                    {
                        "kind": "connection",
                        "branch": "media",
                        "status": "failed",
                        "reason": source_error,
                        "failure_code": failure_code(exc, stage),
                    }
                )
            finally:
                process.stdin.close()
                try:
                    await process.stdin.wait_closed()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        async def watch_media():
            if picture_off:
                # Kuaishou H.265 without a decoder that reads it: sound only, said plainly.
                await emit(
                    {
                        "kind": "connection",
                        "branch": "media",
                        "status": "connected",
                        "picture": "unavailable",
                        "message": "这场画面暂时看不到，声音和建议照常",
                    }
                )
                return
            if audio_only:
                # No server picture by design: the page plays the platform's own address.
                diagnostic("hls", "audio_only", status="ready", branch="media")
                await emit(
                    {
                        "kind": "connection",
                        "branch": "media",
                        "status": "connected",
                        "audio_only": True,
                    }
                )
                return
            await emit({"kind": "connection", "branch": "media", "status": "reconnecting"})
            while not stop.is_set() and not finished.is_set():
                if (resolved / "index.m3u8").is_file():
                    diagnostic("hls", "playlist_ready", status="ready", branch="media")
                    await emit(
                        {
                            "kind": "connection",
                            "branch": "media",
                            "status": "connected",
                            "playlist": "index.m3u8",
                            "latency_note": "segmented_playback",
                        }
                    )
                    return
                if process.returncode is not None:
                    return
                await asyncio.sleep(0.1)

        async def live_preview(feed, piece_id, offset):
            """Stream one piece; returns (revision, streamed final or None).

            The streamed final is only kept with ``live_asr_final_source = "stream"`` (降本 1).
            """
            revision, previous, streamed = 0, None, None

            def on_update(update):
                nonlocal revision, previous
                text_value = preview_text(update)
                if (
                    text_value is None
                    or text_value == previous
                    or stop.is_set()
                    or finished.is_set()
                ):
                    return
                previous, revision = text_value, revision + 1
                event = {
                    "kind": "asr_partial",
                    "source": "speech_stream",
                    "piece_id": piece_id,
                    "revision": revision,
                    "is_final": False,
                    "text": text_value,
                    "audio_start_ms": offset,
                    "audio_end_ms": offset + feed.accepted_bytes // 32,
                    "audio_format": "pcm_s16le_16000_mono",
                    "received_at": stamp(),
                }
                try:
                    if revision == 1:
                        queue.put_nowait(
                            {
                                "kind": "connection",
                                "branch": "asr",
                                "status": "connected",
                                "received_at": stamp(),
                            }
                        )
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    # Interim text can be superseded. Final text uses await emit, never this branch.
                    pass

            feed.on_update = on_update
            started = time.monotonic()
            limit = operation_limit("asr.stream", seconds=35)
            try:
                if store is not None:
                    check_lease(store)
                if stop.is_set() or not session_authorize():
                    return revision, None
                request = build_live_stream_request(feed, limit)
                if store is not None:
                    check_lease(store)
                response = await transport.send(
                    request,
                    credential,
                    limit,
                    remaining=lambda: (
                        (35 - (time.monotonic() - started))
                        if continuous
                        else min(deadline - time.monotonic(), 35 - (time.monotonic() - started))
                    ),
                    attempt_id=piece_id + "-preview",
                )
                ok = (
                    response.status == 200
                    and response.headers.get("x-api-status-code") == "20000000"
                )
                if ok and final_mode == "stream":
                    try:
                        streamed = stream_final(response.json(), feed.accepted_bytes // 32)
                    except Exception:
                        streamed = None  # unreadable final: the piece falls back to file ASR
                    if streamed is not None:
                        streamed = (*streamed, feed.accepted_bytes)
                if not ok:
                    await emit(
                        {
                            "kind": "connection",
                            "branch": "asr",
                            "status": "failed",
                            "reason": "live_asr_preview_failed",
                            "message": "实时预览暂未连接，正式转写将单独核验",
                            "piece_id": piece_id,
                        }
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                if not stop.is_set():
                    await emit(
                        {
                            "kind": "connection",
                            "branch": "asr",
                            "status": "failed",
                            "reason": "live_asr_preview_failed",
                            "message": "实时预览暂未连接，正式转写将单独核验",
                            "piece_id": piece_id,
                        }
                    )
            return revision, streamed

        async def formalize(pcm, piece_id, offset, preview, audio_metadata):
            """Final file ASR replaces the same piece; streamed text stays a preview.

            With ``live_asr_final_source = "stream"`` the stream's own final frame is the formal
            transcript when it covers exactly this piece; file ASR only runs as the fallback.
            """
            revision, streamed = 0, None
            try:
                try:
                    revision, streamed = await preview
                except asyncio.CancelledError:
                    if stop.is_set() or finished.is_set():
                        raise
                    # Preview backpressure is independent of the saved audio/file ASR.
                    revision, streamed = 0, None
                if stop.is_set() or finished.is_set():
                    return
                flash_tag = {"final_engine": "flash"} if final_mode == "stream" else {}
                if streamed is not None and streamed[2] == len(pcm):
                    text_value, utterances, _ = streamed
                    transcript_value = asr_transcript(text_value, utterances, len(pcm) // 32 * 1000)
                    await emit(
                        {
                            "kind": "asr_final",
                            "source": "speech_file",
                            "piece_id": piece_id,
                            "revision": revision + 1,
                            "is_final": True,
                            "text": text_value,
                            "utterances": utterances,
                            "audio_start_ms": offset,
                            "audio_end_ms": offset + len(pcm) // 32,
                            "timing_issues": list(transcript_value.timing_issues),
                            **audio_metadata,
                            "final_status": "success",
                            "final_engine": "stream",
                        }
                    )
                    return
                audio = inspect_wav(
                    wav_bytes(pcm), max_bytes=2 * 1024 * 1024, max_audio_ms=WINDOW_MS
                )
                limit = operation_limit("asr.flash", seconds=30)
                if stop.is_set() or not session_authorize():
                    return
                request = build_request(audio, AsrParameters(), limit)
                started = time.monotonic()
                if store is not None:
                    check_lease(store)
                response = await transport.send(
                    request,
                    credential,
                    limit,
                    remaining=lambda: (
                        (30 - (time.monotonic() - started))
                        if continuous
                        else min(deadline - time.monotonic(), 30 - (time.monotonic() - started))
                    ),
                    attempt_id=piece_id + "-formal",
                )
                if stop.is_set():
                    return
                parsed = []
                result = decode(
                    response,
                    audio=audio,
                    sampled_at=stamp(),
                    store_text=lambda value: parsed.append(value) or "live-in-memory",
                )
                if result.semantic_state not in ("success", "no_speech"):
                    raise ProviderError("live_asr_final_failed")
                transcript = parsed[0] if parsed else None
                await emit(
                    {
                        "kind": "asr_final",
                        "source": "speech_file",
                        "piece_id": piece_id,
                        "revision": revision + 1,
                        "is_final": True,
                        "text": transcript.text[:16_000] if transcript else "",
                        "utterances": transcript.utterances if transcript else [],
                        "audio_start_ms": offset,
                        "audio_end_ms": offset + len(pcm) // 32,
                        "timing_issues": list(transcript.timing_issues) if transcript else [],
                        **audio_metadata,
                        "final_status": result.semantic_state,
                        **flash_tag,
                    }
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                if not stop.is_set():
                    await emit(
                        {
                            "kind": "asr_incomplete",
                            "source": "speech_file",
                            "piece_id": piece_id,
                            "revision": revision + 1,
                            "is_final": False,
                            "audio_start_ms": offset,
                            "audio_end_ms": offset + len(pcm) // 32,
                            "reason": "live_asr_final_incomplete",
                            **audio_metadata,
                        }
                    )

        async def read_pcm():
            nonlocal active_feed, feed_task, offset, buffered, piece_id, first_pcm
            preview_window_failed = False
            if not has_audio:
                # No audio track: no PCM output exists. Say so plainly; the picture and the
                # interactions go on until ffmpeg's input ends like any other window.
                await emit(
                    {
                        "kind": "connection",
                        "branch": "asr",
                        "status": "unavailable",
                        "reason": "live_source_no_audio",
                        "message": NO_AUDIO_MESSAGE,
                    }
                )
                await process.wait()
                return
            await emit(
                {
                    "kind": "connection",
                    "branch": "asr",
                    "status": "waiting" if ai_enabled else "not_connected",
                    "reason": None if ai_enabled else "live_asr_disabled_or_unavailable",
                }
            )
            while not stop.is_set() and (continuous or time.monotonic() < deadline):
                try:
                    chunk = await process.stdout.readexactly(PACKET_BYTES)
                except asyncio.IncompleteReadError as exc:
                    chunk = exc.partial
                if not chunk:
                    break
                if len(chunk) % 2:
                    raise ProviderError("live_pcm_alignment_invalid")
                if not first_pcm:
                    first_pcm = True
                    diagnostic("pcm", "first_pcm", status="connected", branch="media")
                buffered.extend(chunk)
                if ai_enabled and not preview_window_failed:
                    if active_feed is None:
                        active_feed = BoundedPcmFeed(piece_id, maximum_ms=WINDOW_MS)
                        feed_task = spawn(live_preview(active_feed, piece_id, offset))
                        asr_tasks.add(feed_task)
                        diagnostic("asr", "connecting", status="connecting", branch="asr")
                    try:
                        active_feed.push(chunk)
                    except Exception:
                        active_feed.close(discard_pending=True)
                        feed_task.cancel()
                        await emit(
                            {
                                "kind": "connection",
                                "branch": "asr",
                                "status": "failed",
                                "reason": "live_asr_input_backpressure",
                                "piece_id": piece_id,
                            }
                        )
                        preview_window_failed = True
                if len(buffered) == WINDOW_MS * 32:
                    audio_metadata = save_current_piece()
                    if ai_enabled:
                        active_feed.close()
                        pending = [task for task in asr_tasks if not task.done()]
                        if len(pending) >= 4:
                            await emit(
                                {
                                    "kind": "asr_incomplete",
                                    "source": "speech_file",
                                    "piece_id": piece_id,
                                    "revision": 1,
                                    "is_final": False,
                                    "reason": "live_asr_processing_capacity",
                                    **audio_metadata,
                                }
                            )
                        else:
                            task = spawn(
                                formalize(
                                    bytes(buffered), piece_id, offset, feed_task, audio_metadata
                                )
                            )
                            asr_tasks.add(task)
                        asr_tasks.difference_update(
                            task for task in asr_tasks.copy() if task.done()
                        )
                    else:
                        await emit({"kind": "audio_saved", **audio_metadata})
                    offset += WINDOW_MS
                    buffered.clear()
                    piece_id = uuid4().hex
                    if ai_enabled:
                        preview_window_failed = False
                        active_feed = None
                        feed_task = None
                if len(chunk) < PACKET_BYTES:
                    break
            if active_feed is not None:
                active_feed.close(discard_pending=stop.is_set())
            if buffered:
                audio_metadata = save_current_piece()
                if ai_enabled and not stop.is_set():
                    task = spawn(
                        formalize(bytes(buffered), piece_id, offset, feed_task, audio_metadata)
                    )
                    asr_tasks.add(task)
                elif not stop.is_set():
                    await emit({"kind": "audio_saved", **audio_metadata})

        async def supervise():
            try:
                await read_pcm()
                if not stop.is_set() and source_error is None and window_reason is None:
                    # EOF is a media failure even if ASR is still draining. Give
                    # the already-owned stderr reader a bounded chance to finish
                    # so its safe classification/exit code can be retained.
                    try:
                        await asyncio.wait_for(process.wait(), timeout=0.2)
                        await asyncio.wait_for(asyncio.shield(stderr_task), timeout=0.1)
                    except TimeoutError:
                        pass
                    reason = (
                        "live_media_processing_failed"
                        if process.returncode not in (None, 0)
                        else "live_media_ended"
                    )
                    diagnostic(
                        "ffmpeg",
                        "failed",
                        status="failed",
                        branch="media",
                        primary=True,
                        reason_code=next(iter(sorted(stderr_classes)), reason),
                        **(
                            {"exit_code": process.returncode}
                            if process.returncode is not None
                            else {}
                        ),
                    )
                    await emit(
                        {
                            "kind": "connection",
                            "branch": "media",
                            "status": "failed",
                            "reason": reason,
                        }
                    )
                # Primary media evidence is persisted/emitted before waiting
                # on secondary ASR work, including ffmpeg/PCM EOF failures.
                if not stop.is_set() and asr_tasks:
                    await asyncio.wait_for(
                        asyncio.gather(*asr_tasks, return_exceptions=True), timeout=65
                    )
                if window_reason and not stop.is_set():
                    await emit(
                        {
                            "kind": "connection",
                            "branch": "media",
                            "status": "reconnecting",
                            "reason": window_reason,
                            "message": "直播片段自动续接中，这一场照常陪跑。",
                            "gap": True,
                            "gap_started_at": window_started_at,
                            "gap_coverage": "not_proven_recovered",
                            "audio_end_ms": offset + len(buffered) // 32,
                        }
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not stop.is_set():
                    diagnostic(
                        "pcm", "failed", error=exc, status="failed", branch="media", primary=True
                    )
                    await emit(
                        {
                            "kind": "connection",
                            "branch": "media",
                            "status": "failed",
                            "reason": "live_media_processing_failed",
                        }
                    )
            finally:
                finished.set()

        stderr_task = spawn(read_stderr())
        feeder_task = spawn(feeder())
        watcher_task = spawn(watch_media())
        supervisor_task = spawn(supervise())
        try:
            while not stop.is_set():
                if finished.is_set() and queue.empty():
                    break
                try:
                    yield await until_stopped(asyncio.wait_for(queue.get(), 0.3), stop)
                except TimeoutError:
                    continue
                except LiveStopped:
                    break
        finally:
            finished.set()
            stream.cancel()
            if active_feed is not None:
                active_feed.close(discard_pending=True)
            for task in (feeder_task, watcher_task, supervisor_task, *asr_tasks):
                task.cancel()
            # The teardown below awaits. If it is itself cancelled (the stop flow gives a
            # capture only a few seconds, a workspace stop cancels it outright), times out
            # (live_media_cleanup_incomplete) or fails, the last audio piece must still be
            # saved and the inputs closed: those two steps sit in a finally of their own and
            # never await, so nothing can interrupt them.
            teardown_finished = False
            try:
                if process.returncode is None:
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except TimeoutError:
                    process.kill()
                    await process.wait()
                try:
                    await asyncio.wait_for(asyncio.shield(stderr_task), timeout=1)
                except (TimeoutError, asyncio.CancelledError):
                    stderr_task.cancel()
                await asyncio.gather(
                    feeder_task,
                    watcher_task,
                    supervisor_task,
                    stderr_task,
                    *asr_tasks,
                    return_exceptions=True,
                )
                if read_tasks:
                    try:
                        await asyncio.wait_for(
                            asyncio.shield(asyncio.gather(*read_tasks, return_exceptions=True)),
                            timeout=3,
                        )
                    except TimeoutError:
                        raise ProviderError("live_media_cleanup_incomplete") from None
                diagnostic(
                    "cleanup",
                    "cleanup",
                    status="stopped",
                    branch="media",
                    **({"exit_code": process.returncode} if process.returncode is not None else {}),
                )
                teardown_finished = True
            finally:
                try:
                    # A stopped tail is still evidence, but stopping never starts a new
                    # supplier request. Root reconciles these immutable manifests after stop.
                    if buffered and piece_id not in saved_pieces:
                        try:
                            save_current_piece()
                        except ValueError:
                            pass
                        except Exception:
                            # Never replace a cancellation/cleanup error already on its way
                            # out (callers rely on it); after a clean teardown it propagates.
                            if teardown_finished:
                                raise
                            logging.getLogger(__name__).warning(
                                "live tail piece not saved during interrupted teardown",
                                exc_info=True,
                            )
                finally:
                    # ffmpeg's input: normally closed by the feeder, but a feeder cancelled
                    # before its first step never reaches its own finally.
                    try:
                        if process.stdin is not None and not process.stdin.is_closing():
                            process.stdin.close()
                    except (OSError, RuntimeError, AttributeError):
                        pass
                    # The iterator may be finishing an interrupted read in its owned
                    # worker. SafeMediaInput.cancel aborts that connection before closure
                    # is attempted.
                    try:
                        stream.iterator.close()
                    except ValueError:
                        pass

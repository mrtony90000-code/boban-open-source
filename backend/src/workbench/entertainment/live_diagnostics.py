"""Pure, bounded diagnostic projection. No IO, persistence or exception text.

The caller owns scope, server timestamps, sequence numbers and capacity. Client
observations never receive server authority merely by passing this projection.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import ssl
from datetime import UTC, datetime
from http.client import HTTPException
from uuid import UUID


from workbench.media.types import MediaError

from .providers import ProviderError
from .service import ServiceError

STAGES = frozenset(
    {
        "start",
        "room",
        "media_open",
        "input_next",
        "ffmpeg_write",
        "ffmpeg_drain",
        "ffmpeg",
        "pcm",
        "hls",
        "player",
        "events",
        "asr",
        "session",
        "cleanup",
    }
)
EVENTS = frozenset(
    {
        "ui_click",
        "start_received",
        "room_checked",
        "session_created",
        "first_input_byte",
        "ffmpeg_started",
        "first_pcm",
        "playlist_ready",
        "connecting",
        "connected",
        "reconnecting",
        "failed",
        "stop_requested",
        "stopped",
        "loadeddata",
        "playing",
        "first_frame",
        "waiting",
        "stalled",
        "ended",
        "error",
        "retry",
        "cleanup",
        "degraded",
        "recovered",
    }
)
STATUSES = frozenset(
    {
        "idle",
        "starting",
        "connecting",
        "connected",
        "running",
        "reconnecting",
        "stopping",
        "stopped",
        "failed",
        "ready",
        "waiting",
        "pending",
        "receiving",
        "not_connected",
        "disabled",
        "available",
        "unavailable",
        "degraded",
        "unsupported",
        "not_integrated",
        "expired",
        "interrupted",
        "completed",
        "ended",
        "live",
        "offline",
        "unknown",
    }
)
BRANCHES = frozenset({"media", "events", "asr"})
EXCEPTION_CLASSES = frozenset(
    {
        "MediaError",
        "ProviderError",
        "ServiceError",
        "TimeoutError",
        "BrokenPipeError",
        "ConnectionResetError",
        "ConnectionAbortedError",
        "PermissionError",
        "FileNotFoundError",
        "SSLError",
        "HTTPException",
        "OSError",
        "CancelledError",
        "ValueError",
        "RuntimeError",
        "Exception",
    }
)
REASON_CODES = frozenset(
    {
        "unclassified",
        "live_picture_codec_unsupported",  # Kuaishou H.265, sound kept only
        "invalid_request",
        "user_stop",
        "account_switch",
        "manual_reconnect",
        "deadline",
        "protection_limit",
        "system_maintenance",
        "unattended",
        "operator_stop",
        "platform_end_observed",
        "platform_offline",
        "live_window_time_limit",
        "live_window_byte_limit",
        "room_changed",
        "room_changed_or_offline",
        "service_restart",
        "service_shutdown",
        "media_reconnect_resolution_failed",
        "media_reconnect_status_unknown",
        "live_media_cleanup_incomplete",
        "live_media_cleanup_pending",
        "media_connection_ended",
        "cancelled",
        "timeout",
        "broken_pipe",
        "connection_reset",
        "connection_aborted",
        "file_not_found",
        "tls_failed",
        "http_error",
        "io_failed",
        "permission_denied",
        "ffmpeg_invalid_input",
        "no_audio",
        "no_video",
        "codec_unavailable",
        "player_aborted",
        "player_network_error",
        "player_decode_error",
        "player_source_unsupported",
        "player_system_pause",
        "network_error",
        "decode_error",
        "source_unsupported",
        "hls_network_fatal",
        "hls_media_fatal",
        "hls_other_fatal",
        "capture_source_authorization_failed",
        "capture_locator_expired",
        "planned_input_stop",
        "content_encoding_unsupported",
        "dns_answer_count_invalid",
        "dns_authentication_state_invalid",
        "dns_body_limit",
        "dns_body_truncated",
        "dns_chain_incomplete",
        "dns_clock_domain_mismatch",
        "dns_cname_conflict",
        "dns_cname_depth",
        "dns_cname_loop",
        "dns_content_encoding",
        "dns_content_type",
        "dns_deadline",
        "dns_diagnostic_failed",
        "dns_diagnostics_required",
        "dns_envelope_invalid",
        "dns_failed",
        "dns_http_age_invalid",
        "dns_http_status",
        "dns_json_invalid",
        "dns_name_invalid",
        "dns_policy_unregistered",
        "dns_port_invalid",
        "dns_question_mismatch",
        "dns_rcode_failed",
        "dns_record_invalid",
        "dns_resolution_invalid",
        "dns_resolution_expired",
        "dns_resolver_busy",
        "dns_retry_limit_invalid",
        "dns_retry_policy_invalid",
        "dns_timeout",
        "dns_timeout_invalid",
        "dns_tls_failed",
        "dns_transport_failed",
        "dns_truncated_or_checking_disabled",
        "dns_unrelated_answer",
        "finite_read_requires_unobserved_body",
        "finite_body_read_timeout",
        "helper_unconfigured",
        "host_not_allowed",
        "input_byte_limit",
        "invalid_address",
        "invalid_byte_limit",
        "invalid_input_stop_observation",
        "invalid_input_stop_plan",
        "invalid_locator",
        "invalid_time_limit",
        "invalid_redirect_limit",
        "live_account_identity_missing",
        "live_asr_final_failed",
        "live_asr_final_incomplete",
        "live_asr_preview_failed",
        "live_asr_input_backpressure",
        "live_asr_processing_capacity",
        "live_asr_disabled_or_unavailable",
        "live_asr_unavailable",
        "live_audio_piece_invalid",
        "live_bootstrap_invalid",
        "live_disabled",
        "live_duration_invalid",
        "live_identity_mismatch",
        "live_inactive",
        "live_media_authorization_denied",
        "live_media_authorization_expired",
        "live_media_authorization_missing",
        "live_media_directory_invalid",
        "live_media_directory_not_empty",
        "live_media_expired",
        "live_media_not_found",
        "live_media_not_ready",
        "live_media_unavailable",
        "live_media_byte_limit",
        "live_media_time_limit",
        "live_media_input_failed",
        "live_media_processing_failed",
        "live_media_ended",
        "live_no_frames",
        "live_not_found",
        "live_not_on_air",
        "live_operation_not_allowed",
        "live_pcm_alignment_invalid",
        "live_preparation_stale",
        "live_preparation_required",
        "prelive_scope_consumed",
        "live_event_limit",
        "live_event_size_limit",
        "live_provider_receipt_invalid",
        "live_provider_unavailable",
        "live_response_size_limit",
        "live_response_unrecognized",
        "live_room_ambiguous",
        "live_room_changed",
        "live_room_id_missing",
        "live_room_identity_mismatch",
        "live_room_identity_unverified",
        "live_room_not_verified",
        "live_status_ambiguous",
        "live_status_identity_mismatch",
        "live_status_unrecognized",
        "live_status_room_missing",
        "live_connection_failed",
        "live_connection_lost",
        "live_events_restart",
        "live_events_rate_limited",
        "live_parallel_limit",
        "live_resolve_timeout",
        "kuaishou_live_interaction_not_connected",
        "media_connect_failed",
        "media_network_cleanup_incomplete",
        "media_run_not_authorized",
        "media_transport_failed",
        "media_timeout",
        "media_deadline",
        "media_input_watchdog_failed",
        "nested_playlist_unsupported",
        "non_public_address",
        "observed_read_missing",
        "observed_read_not_consumed",
        "peer_address_mismatch",
        "plain_http_disabled",
        "public_business_failed",
        "public_credential_unavailable",
        "public_disabled",
        "public_rate_limited",
        "public_unavailable",
        "redirect_limit",
        "resolver_busy",
        "scoped_address_rejected",
        "tls_downgrade_rejected",
        "truncated_input",
    }
)
COMMON_KEYS = frozenset(
    {
        "stage",
        "event",
        "status",
        "reason_code",
        "client_at",
        "elapsed_ms",
        "branch",
        "capture_epoch",
        "host",
        "http_status",
        "exit_code",
        "bytes_received",
        "video_ready_state",
        "video_network_state",
        "cause_event_id",
        "client_seq",
        "client_stream_id",
    }
)
SERVER_KEYS = frozenset(
    {
        "primary",
        "stop_initiator",
        "exception_class",
        "errno",
        "source_host",
        "target_host",
        "source_scheme",
        "target_scheme",
        "source_port",
        "target_port",
        "redirect_hop",
        "target_kind",
        "target_matches_selected_address",
        "target_matches_connected_peer",
        "target_in_dns_answers",
    }
)
_INT_LIMITS = {
    "client_seq": (1, 2**31 - 1),
    "capture_epoch": (1, 1_000_000),
    "elapsed_ms": (0, 86_400_000),
    "bytes_received": (0, 2**40),
    "http_status": (100, 599),
    "exit_code": (-255, 255),
    "video_ready_state": (0, 4),
    "video_network_state": (0, 3),
    "errno": (0, 4095),
    "source_port": (1, 65535),
    "target_port": (1, 65535),
    "redirect_hop": (0, 5),
}
_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})\Z")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z", re.ASCII)
_CAUSE = re.compile(r"(?:[0-9a-f]{32}:)?[1-9][0-9]{0,9}\Z", re.ASCII)


def _reason(value):
    if type(value) is str:
        if value in REASON_CODES or re.fullmatch(r"media_http_[1-5][0-9]{2}", value):
            return value
    return "unclassified"


def _enum(value, values):
    if type(value) is not str or value not in values:
        raise ValueError("live_diagnostic_enum_invalid")
    return value


def _host(value):
    if type(value) is not str or not value.isascii() or len(value) > 253:
        raise ValueError("live_diagnostic_host_invalid")
    candidate = value.lower().removesuffix(".")
    if "." not in candidate or any(
        not _HOST_LABEL.fullmatch(part) for part in candidate.split(".")
    ):
        raise ValueError("live_diagnostic_host_invalid")
    try:
        ipaddress.ip_address(candidate)
    except ValueError:
        return candidate
    raise ValueError("live_diagnostic_host_invalid")


def _endpoint_host(value):
    if type(value) is not str:
        raise ValueError("live_diagnostic_host_invalid")
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return _host(value), "dns"
    if str(address) != value or not address.is_global or address.is_multicast:
        raise ValueError("live_diagnostic_host_invalid")
    return value, "public_ipv4" if address.version == 4 else "public_ipv6"


def normalize_event(value, *, origin):
    """Reject unsafe fields; project only bounded scalars from fixed vocabularies."""
    if type(origin) is not str or origin not in {"server", "client"} or type(value) is not dict:
        raise ValueError("live_diagnostic_event_invalid")
    allowed = COMMON_KEYS | SERVER_KEYS if origin == "server" else COMMON_KEYS
    if not set(value).issubset(allowed):
        raise ValueError("live_diagnostic_field_forbidden")
    if "stage" not in value or "event" not in value:
        raise ValueError("live_diagnostic_required_missing")
    result = {"stage": _enum(value["stage"], STAGES), "event": _enum(value["event"], EVENTS)}
    if origin == "client" and result["stage"] not in {"start", "player"}:
        raise ValueError("live_diagnostic_client_stage_invalid")
    if origin == "client" and "client_seq" not in value:
        raise ValueError("live_diagnostic_sequence_invalid")
    for key, item in value.items():
        if key in {"stage", "event"}:
            continue
        if item is None:
            if key == "client_seq" and origin == "client":
                raise ValueError("live_diagnostic_sequence_invalid")
            continue
        if key in _INT_LIMITS:
            low, high = _INT_LIMITS[key]
            if type(item) is not int or not low <= item <= high:
                raise ValueError("live_diagnostic_number_invalid")
            result[key] = item
        elif key == "status":
            result[key] = _enum(item, STATUSES)
        elif key == "branch":
            result[key] = _enum(item, BRANCHES)
        elif key == "reason_code":
            result[key] = _reason(item)
        elif key == "client_stream_id":
            if type(item) is not str:
                raise ValueError("live_diagnostic_stream_invalid")
            try:
                canonical = str(UUID(item))
            except (ValueError, AttributeError):
                raise ValueError("live_diagnostic_stream_invalid") from None
            if item != canonical:
                raise ValueError("live_diagnostic_stream_invalid")
            result[key] = canonical
        elif key == "host":
            result[key] = _host(item)
        elif key in {"source_host", "target_host"}:
            result[key] = _endpoint_host(item)[0]
        elif key in {"source_scheme", "target_scheme"}:
            result[key] = _enum(item, {"http", "https"})
        elif key == "target_kind":
            result[key] = _enum(
                item, {"dns", "public_ipv4", "public_ipv6", "non_public_or_invalid"}
            )
        elif key in {
            "target_matches_selected_address",
            "target_matches_connected_peer",
            "target_in_dns_answers",
        }:
            if type(item) is not bool:
                raise ValueError("live_diagnostic_boolean_invalid")
            result[key] = item
        elif key == "client_at":
            if type(item) is not str or not _ISO_TIME.fullmatch(item):
                raise ValueError("live_diagnostic_time_invalid")
            try:
                when = datetime.fromisoformat(item.replace("Z", "+00:00"))
                result[key] = (
                    when.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                )
            except (ValueError, OverflowError):
                raise ValueError("live_diagnostic_time_invalid") from None
        elif key == "cause_event_id":
            if type(item) is int and 1 <= item <= 2**31 - 1:
                result[key] = item
            elif (
                type(item) is str
                and _CAUSE.fullmatch(item)
                and int(item.rsplit(":", 1)[-1]) <= 2**31 - 1
            ):
                result[key] = item
            else:
                raise ValueError("live_diagnostic_cause_invalid")
        elif key == "primary":
            if type(item) is not bool:
                raise ValueError("live_diagnostic_primary_invalid")
            result[key] = item
        elif key == "stop_initiator":
            result[key] = _enum(item, {"user", "deadline", "platform", "system"})
        elif key == "exception_class":
            result[key] = _enum(item, EXCEPTION_CLASSES)
    return result


def error_fields(error, *, stage):
    """Read only typed static codes; never stringify an exception or its args."""
    _enum(stage, STAGES)
    code, category = None, "Exception"
    if isinstance(error, MediaError):
        code, category = error.code, "MediaError"
    elif isinstance(error, ProviderError):
        code = error.args[0] if len(error.args) == 1 else None
        category = "ProviderError"
    elif isinstance(error, ServiceError):
        code, category = error.code, "ServiceError"
    else:
        for kind, name, reason in (
            (asyncio.CancelledError, "CancelledError", "cancelled"),
            (TimeoutError, "TimeoutError", "timeout"),
            (BrokenPipeError, "BrokenPipeError", "broken_pipe"),
            (ConnectionResetError, "ConnectionResetError", "connection_reset"),
            (ConnectionAbortedError, "ConnectionAbortedError", "connection_aborted"),
            (PermissionError, "PermissionError", "permission_denied"),
            (FileNotFoundError, "FileNotFoundError", "file_not_found"),
            (ssl.SSLError, "SSLError", "tls_failed"),
            (HTTPException, "HTTPException", "http_error"),
            (OSError, "OSError", "io_failed"),
            (ValueError, "ValueError", "unclassified"),
            (RuntimeError, "RuntimeError", "unclassified"),
        ):
            if isinstance(error, kind):
                code, category = reason, name
                break
    reason = _reason(code)
    result = {"reason_code": reason, "exception_class": category}
    if isinstance(error, MediaError):
        # The network layer already retains a typed, URL-free rejection receipt.
        # Copy only the original DNS hostname and numeric status, never signed
        # path/query text or an arbitrary exception attribute.
        from workbench.media.network import origin_rejection_evidence

        rejected = origin_rejection_evidence(error)
        if rejected:
            status = rejected.get("http_status")
            if type(status) is int and 100 <= status <= 599:
                result["http_status"] = status
            source = rejected.get("request_origin") or rejected.get("origin") or {}
            try:
                result["host"] = _host(source.get("hostname"))
            except ValueError:
                pass
            hop = rejected.get("hop")
            if type(hop) is int and 0 <= hop <= 5:
                result["redirect_hop"] = hop
            for prefix, source in (
                ("source", rejected.get("request_origin")),
                ("target", rejected.get("origin")),
            ):
                if not isinstance(source, dict):
                    continue
                try:
                    host, kind = _endpoint_host(source.get("hostname"))
                except ValueError:
                    if prefix == "target":
                        result["target_kind"] = "non_public_or_invalid"
                    continue
                result[prefix + "_host"] = host
                if prefix == "target":
                    result["target_kind"] = kind
                if source.get("scheme") in {"http", "https"}:
                    result[prefix + "_scheme"] = source["scheme"]
                port = source.get("port")
                if type(port) is int and 1 <= port <= 65535:
                    result[prefix + "_port"] = port
            for key in (
                "target_matches_selected_address",
                "target_matches_connected_peer",
                "target_in_dns_answers",
            ):
                if type(rejected.get(key)) is bool:
                    result[key] = rejected[key]
    if isinstance(error, OSError) and type(error.errno) is int and 0 <= error.errno <= 4095:
        result["errno"] = error.errno
    if reason.startswith("media_http_"):
        result["http_status"] = int(reason.removeprefix("media_http_"))
    return result


def classify_stderr(text):
    """Fixed classes only. Raw text is never returned, quoted or persisted here."""
    if type(text) is bytes:
        text = text[-65536:].decode("utf-8", errors="replace")
    elif type(text) is str:
        text = text[-65536:]
    else:
        raise ValueError("live_diagnostic_stderr_invalid")
    text = text.lower()
    patterns = (
        (
            "ffmpeg_invalid_input",
            r"invalid data found|error opening input|"
            r"could not find codec parameters|does not contain any stream",
        ),
        (
            "no_audio",
            r"stream map[^\n]*0:a(?::[0-9]+)?[^\n]*matches no streams|"
            r"audio stream[^\n]*(?:not found|missing)",
        ),
        (
            "no_video",
            r"stream map[^\n]*0:v(?::[0-9]+)?[^\n]*matches no streams|"
            r"video stream[^\n]*(?:not found|missing)",
        ),
        ("codec_unavailable", r"unknown (?:encoder|decoder)|(?:encoder|decoder)[^\n]*not found"),
        ("permission_denied", r"permission denied|read-only file system"),
        ("io_failed", r"broken pipe|input/output error|error (?:writing|muxing)|i/o error"),
    )
    return [name for name, pattern in patterns if re.search(pattern, text)]

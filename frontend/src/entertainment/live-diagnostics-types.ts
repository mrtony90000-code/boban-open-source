/** Owner/account/workspace isolation and enum validation belong to the parent API. */
export interface DiagnosticEvent {
  id?: string;
  seq: number;
  origin: "server" | "client";
  stage: string;
  event: string;
  status?: string;
  reason_code?: string;
  server_at: string;
  client_at?: string;
  elapsed_ms?: number;
  branch?: string;
  capture_epoch?: number;
  host?: string;
  http_status?: number;
  exit_code?: number;
  errno?: number;
  source_host?: string;
  target_host?: string;
  source_scheme?: string;
  target_scheme?: string;
  source_port?: number;
  target_port?: number;
  redirect_hop?: number;
  target_kind?: string;
  target_matches_selected_address?: boolean;
  target_matches_connected_peer?: boolean;
  target_in_dns_answers?: boolean;
  bytes_received?: number;
  video_ready_state?: number;
  video_network_state?: number;
}

export interface LiveDiagnosticAttempt {
  id: string;
  client_start_attempt_id?: string | null;
  session_id?: string | null;
  created_at: string;
  status: string;
  server_received_at: string;
  client_click_at?: string | null;
  client_time_missing: boolean;
  capture_epoch?: number | null;
  omitted_count: number;
  current_stage?: string;
  first_error?: Partial<DiagnosticEvent> | null;
  stop_reason?: string | null;
  stop_initiator?: string | null;
  stopped_at?: string | null;
  events: DiagnosticEvent[];
}

export interface LiveDiagnosticsView {
  schema_version: 1;
  attempts: LiveDiagnosticAttempt[];
}

/** Mirrors the finite server diagnostic vocabulary; no arbitrary error strings. */
export const liveDiagnosticReasonCodes = [
  "account_switch",
  "broken_pipe",
  "cancelled",
  "capture_locator_expired",
  "capture_source_authorization_failed",
  "codec_unavailable",
  "connection_aborted",
  "connection_reset",
  "content_encoding_unsupported",
  "deadline",
  "decode_error",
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
  "dns_resolution_expired",
  "dns_resolution_invalid",
  "dns_resolver_busy",
  "dns_retry_limit_invalid",
  "dns_retry_policy_invalid",
  "dns_timeout",
  "dns_timeout_invalid",
  "dns_tls_failed",
  "dns_transport_failed",
  "dns_truncated_or_checking_disabled",
  "dns_unrelated_answer",
  "ffmpeg_invalid_input",
  "file_not_found",
  "finite_body_read_timeout",
  "finite_read_requires_unobserved_body",
  "helper_unconfigured",
  "hls_media_fatal",
  "hls_network_fatal",
  "hls_other_fatal",
  "host_not_allowed",
  "http_error",
  "input_byte_limit",
  "invalid_address",
  "invalid_byte_limit",
  "invalid_input_stop_observation",
  "invalid_input_stop_plan",
  "invalid_locator",
  "invalid_redirect_limit",
  "invalid_request",
  "invalid_time_limit",
  "io_failed",
  "kuaishou_live_interaction_not_connected",
  "live_account_identity_missing",
  "live_asr_disabled_or_unavailable",
  "live_asr_final_failed",
  "live_asr_final_incomplete",
  "live_asr_input_backpressure",
  "live_asr_preview_failed",
  "live_asr_processing_capacity",
  "live_asr_unavailable",
  "live_audio_piece_invalid",
  "live_bootstrap_invalid",
  "live_connection_failed",
  "live_connection_lost",
  "live_events_restart",
  "live_events_rate_limited",
  "live_parallel_limit",
  "live_resolve_timeout",
  "live_disabled",
  "live_duration_invalid",
  "live_event_limit",
  "live_event_size_limit",
  "live_identity_mismatch",
  "live_inactive",
  "live_media_authorization_denied",
  "live_media_authorization_expired",
  "live_media_authorization_missing",
  "live_media_byte_limit",
  "live_media_cleanup_incomplete",
  "live_media_cleanup_pending",
  "live_media_directory_invalid",
  "live_media_directory_not_empty",
  "live_media_ended",
  "live_media_expired",
  "live_media_input_failed",
  "live_media_not_found",
  "live_media_not_ready",
  "live_media_processing_failed",
  "live_media_time_limit",
  "live_window_time_limit",
  "live_window_byte_limit",
  "live_media_unavailable",
  "live_no_frames",
  "live_not_found",
  "live_not_on_air",
  "live_operation_not_allowed",
  "live_pcm_alignment_invalid",
  "live_preparation_required",
  "live_preparation_stale",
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
  "live_status_room_missing",
  "live_status_unrecognized",
  "manual_reconnect",
  "media_connect_failed",
  "media_connection_ended",
  "media_deadline",
  "media_input_watchdog_failed",
  "media_network_cleanup_incomplete",
  "media_reconnect_resolution_failed",
  "media_reconnect_status_unknown",
  "media_run_not_authorized",
  "media_timeout",
  "media_transport_failed",
  "nested_playlist_unsupported",
  "network_error",
  "no_audio",
  "no_video",
  "non_public_address",
  "observed_read_missing",
  "observed_read_not_consumed",
  "peer_address_mismatch",
  "permission_denied",
  "plain_http_disabled",
  "planned_input_stop",
  "platform_end_observed",
  "platform_offline",
  "protection_limit",
  "system_maintenance",
  "unattended",
  "operator_stop",
  "player_aborted",
  "player_decode_error",
  "player_network_error",
  "player_source_unsupported",
  "player_system_pause",
  "prelive_scope_consumed",
  "public_business_failed",
  "public_credential_unavailable",
  "public_disabled",
  "public_rate_limited",
  "public_unavailable",
  "redirect_limit",
  "resolver_busy",
  "room_changed",
  "room_changed_or_offline",
  "scoped_address_rejected",
  "service_restart",
  "service_shutdown",
  "source_unsupported",
  "timeout",
  "tls_downgrade_rejected",
  "tls_failed",
  "truncated_input",
  "unclassified",
  "user_stop"
] as const;

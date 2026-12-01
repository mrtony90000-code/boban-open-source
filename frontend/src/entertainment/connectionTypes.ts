/** The extension ID comes from the server: every installation builds its own extension. */
export const CONNECTION_PROTOCOL = "boban-open-connect/1" as const;
export const CONNECTION_EXTENSION_VERSION = "1.0.0" as const;
export type ExtensionVersion = typeof CONNECTION_EXTENSION_VERSION;
export const CONNECTION_CONSENT_VERSION = "open-connect-data-and-live-v1" as const;
export type ConnectionPurpose = "verify_only" | "connect_verified";
export type ConnectionState = "not_connected" | "connected" | "reconnect_required" | "disconnected";
export type ConnectionAttemptState = "awaiting_confirmation" | "validating" | "verified" | "identity_unverified" | "failed" | "cancelled" | "expired" | "interrupted";
export interface ConnectionAccount {id: string; revision: number; platform: "douyin"; nickname: string; handle: string | null; url: string | null}
export interface ConnectionScope {
  purpose: ConnectionPurpose; version: "creator-session-identity-v2"; consent_version: typeof CONNECTION_CONSENT_VERSION;
  capture_url: "https://creator.douyin.com/"; cookie_policy: "url_matching_set_v1"; operation: "creator_identity_v1";
}
export interface ConnectionPreview {nickname: string | null; handle: string | null; profile_url: string | null}
export interface ConnectionStructureEvidence {
  operation: "creator_identity_v1"; http_status: number | null;
  outcome: "response_received" | "upstream_rejected" | "empty" | "unavailable";
  fields: Array<{path: string; type: "object" | "array" | "number" | "string" | "boolean" | "null"; count: number | null}>;
}
export interface ConnectionAttempt {id: string; state: ConnectionAttemptState; purpose: ConnectionPurpose; expires_at: string; receipt_id: string | null; result_code: string | null; result_detail?: "identity_verification_unavailable" | "new_connection_available" | null; evidence: ConnectionStructureEvidence | null}
export interface ConnectionView {
  enabled: boolean; can_start: boolean; protocol: typeof CONNECTION_PROTOCOL;
  installation: {extension_id: string | null; version: typeof CONNECTION_EXTENSION_VERSION; download_url: string | null; sha256: string | null};
  account: ConnectionAccount; scope: ConnectionScope;
  connection: {id: string | null; state: ConnectionState; fence_revision: number; credential_revision: number; identity_state: "unverified" | "matched" | "mismatched"; verified_account?: {uid: string; nickname: string | null; handle: string | null} | null; creator_data?: {consent_version: string; basis: string} | null};
  attempt: ConnectionAttempt | null;
}
export interface ConnectionSubmission {capability: string; attempt_id: string; expires_at: string; protocol: typeof CONNECTION_PROTOCOL; extension_id: string; extension_version: ExtensionVersion; scope: ConnectionScope}
export interface ConnectionCreateRequest {expected_account_revision: number; expected_fence_revision: number | null; extension_version?: ExtensionVersion}
export interface ConnectionCreateResponse {view: ConnectionView; submission: ConnectionSubmission | null}
export interface ConnectionCancelRequest {expected_fence_revision: number}
export interface ConnectionDisconnectRequest {expected_connection_id: string | null; expected_fence_revision: number | null; expected_credential_revision: number | null}
export type ConnectionExternalMessage =
 | {type: "HELLO"; protocol: typeof CONNECTION_PROTOCOL; challenge: string}
 | {type: "OPEN"; protocol: typeof CONNECTION_PROTOCOL; challenge: string; submission: ConnectionSubmission; target: ConnectionAccount}
 | {type: "GET_PREVIEW" | "GET_STATUS" | "CANCEL"; protocol: typeof CONNECTION_PROTOCOL; challenge: string; attempt_id: string};
export type ConnectionExternalResponse =
 | {ok: false; error_code: string}
 | {ok: true; protocol: typeof CONNECTION_PROTOCOL; extension_id: string; extension_version: ExtensionVersion}
 | {ok: true; attempt_id: string}
 | {ok: true; attempt_id: string; preview: ConnectionPreview | null; preview_state: "ready" | "unavailable"}
 | {ok: true; attempt_id: string; state: "opened" | "preview_ready" | "confirming" | "submitted" | "cancelled" | "expired" | "unavailable"; error_code: string | null};
export interface ConnectionWorkspace {identity: string | undefined; epoch: number; ready: boolean}
export interface ConnectionTransport {
  read(accountId: string, attemptId?: string): Promise<ConnectionView>;
  create(accountId: string, body: ConnectionCreateRequest): Promise<ConnectionCreateResponse>;
  cancel(accountId: string, attemptId: string, body: ConnectionCancelRequest): Promise<ConnectionView>;
  disconnect(accountId: string, body: ConnectionDisconnectRequest): Promise<ConnectionView>;
  check?(accountId: string, body: ConnectionDisconnectRequest): Promise<{view: ConnectionView; valid: boolean}>;
  extension(extensionId: string, message: ConnectionExternalMessage): Promise<ConnectionExternalResponse>;
}
export interface DouyinConnectionPanelProps {
  account: ConnectionAccount | null; enabled: boolean; transport: ConnectionTransport;
  workspace: ConnectionWorkspace; currentWorkspace: () => ConnectionWorkspace;
  /** 账号接入页用 "row"——已连接只留一行状态 +「断开连接」，未连接先讲好处，点「去连接」再展开完整说明。 */
  variant?: "full" | "row";
}

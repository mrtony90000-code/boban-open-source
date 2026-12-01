/* 登录、账号和认领接口。独立于 client.ts 的 api()：不要求工作区已核对、
   不带工作区版本头，也不把这里的 401 报给 auth store（那是业务接口的事）。
   手机号只放在 POST 请求体里：不进地址、不进日志、不进浏览器存储。 */
import {APIError, readJson} from "../client";
import {publicText} from "../publicWording";
import {newTraceId, toNotice, validCode, type Notice} from "../notice";
import type {AuthUser, ConsentVersions} from "./authState";

export type CaptchaResult = {captcha_id: string; image: string; expires_in: number};
export type LegalDoc = {kind: "terms" | "privacy"; title: string; version: string; text: string};
export type SmsSendBody = {phone: string; captcha_id?: string; captcha_answer?: string};
export type SmsSendResult = {challenge_id: string; expires_in: number; resend_after: number};
export type SmsVerifyBody = {challenge_id: string; phone: string; code: string; consent: ConsentVersions & {agreed: true}};
export type SmsVerifyResult = {user: AuthUser; new_user: boolean; workspace: "ready" | "none" | "unavailable"; next: "claim_check" | "ready"; deletion?: DeletionInfo};
export type LogoutResult = {ok: boolean; revoked: number};
export type MeResult = {
 user: AuthUser & {created_at: number; status: string};
 sessions: {count: number; current_created_at: number};
 workspace: {workspace_id: string; role: string; origin: string; claimed_at: number | null} | null;
};
export type ClaimCandidate = {workspace_id: string; accounts: {nickname: string; platform: string; current?: boolean}[]; account_count: number; last_used_at: number | null};
export type ClaimCheckResult = {
 claimable: boolean;
 reason: "no_device" | "not_claimable" | "has_workspace" | "resetting" | "system" | null;
 candidate?: ClaimCandidate | null;
 user_workspace: "none" | "empty" | "has_content";
};
export type WorkspaceResult = {workspace_id: string; workspace_epoch: number; workspace_status: string; created?: boolean};

/* 注销（/api/auth/account/deletion*）。auth_mode=off 时后端一律答 login_disabled，入口也不显示。 */
export type DeletionInfo = {state: string; requested_at?: number; cooling_until?: number; can_cancel: boolean};
export type DeletionBlocked = "system" | "shared" | "unavailable" | "resetting";
export type DeletionOverview = {
 deletion: DeletionInfo | null;
 preview: {blocked: DeletionBlocked | null; cooling_days: number; workspaces: number; account_count: number; live_count: number} | null;
};
export type DeletionCodeResult = SmsSendResult & {phone_masked?: string | null};
export interface DeletionTransport {
 overview(): Promise<DeletionOverview>;
 sendCode(): Promise<DeletionCodeResult>;
 request(body: {challenge_id: string; code: string; confirmed: true}): Promise<{deletion: DeletionInfo}>;
 cancel(): Promise<{deletion: DeletionInfo}>;
}

/** 登录相关的全部接口。真实实现走网络；演示页和测试换成模拟实现。 */
export interface AuthTransport {
 captcha(): Promise<CaptchaResult>;
 /** 协议正文。演示和旧的模拟实现可以不提供。 */
 legal?(kind: "terms" | "privacy"): Promise<LegalDoc>;
 sendSms(body: SmsSendBody): Promise<SmsSendResult>;
 verifySms(body: SmsVerifyBody): Promise<SmsVerifyResult>;
 logout(): Promise<LogoutResult>;
 logoutAll(): Promise<LogoutResult>;
 me(): Promise<MeResult>;
 claimCheck(): Promise<ClaimCheckResult>;
 claim(body: {workspace_id: string; confirmed: true}): Promise<WorkspaceResult>;
 createWorkspace(): Promise<WorkspaceResult>;
}

/** 带 details（retry_after、attempts_left）的接口错误。 */
export class AuthError extends APIError {
 details: Record<string, unknown> = {};
}
export const retryAfter = (error: unknown) => {
 const value = error instanceof AuthError ? error.details.retry_after : undefined;
 return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.ceil(value) : undefined;
};
export const attemptsLeft = (error: unknown) => {
 const value = error instanceof AuthError ? error.details.attempts_left : undefined;
 return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : undefined;
};

function statusText(status: number) {
 if (status === 429) return "操作太频繁，请稍后再试。";
 if (status >= 500) return "服务暂时繁忙，请稍后再试。";
 return "暂时无法完成，请稍后再试。";
}

function authCall(fetchImpl: () => typeof fetch) {
 return async function call<T>(path: string, method: "GET" | "POST", body?: unknown): Promise<T> {
  const traceId = newTraceId();
  const headers: Record<string, string> = {"X-Request-ID": traceId};
  if (method === "POST") headers["Content-Type"] = "application/json";
  let response: Response;
  try {
   response = await fetchImpl()(path, {method, credentials: "same-origin", cache: "no-store", headers, body: method === "POST" ? JSON.stringify(body ?? {}) : undefined});
  } catch {
   const error = new AuthError("暂时连不上服务，请稍后重试。", "network_unavailable", undefined, "unknown");
   error.traceId = traceId;
   throw error;
  }
  let data: any;
  try {data = await readJson(response);}
  catch (cause) {
   const error = new AuthError(cause instanceof Error ? cause.message : statusText(response.status), cause instanceof APIError ? cause.code : "response_unreadable", response.status, "unknown");
   error.traceId = traceId;
   if (cause instanceof APIError && cause.publicCode) error.publicCode = cause.publicCode;
   throw error;
  }
  if (!response.ok) {
   const envelope = data?.error && typeof data.error === "object" ? data.error : {};
   const error = new AuthError(publicText(envelope.message, statusText(response.status)), typeof envelope.code === "string" ? envelope.code : undefined, response.status, "rejected");
   if (validCode(envelope.public_code)) error.publicCode = envelope.public_code;
   error.traceId = typeof envelope.trace_id === "string" && envelope.trace_id ? envelope.trace_id : traceId;
   if (envelope.details && typeof envelope.details === "object") error.details = {...envelope.details};
   throw error;
  }
  return data as T;
 };
}

export function createHttpAuthTransport(fetchImpl: () => typeof fetch = () => fetch): AuthTransport {
 const call = authCall(fetchImpl);
 return {
  captcha: () => call("/api/auth/captcha", "GET"),
  legal: kind => call(`/api/auth/legal/${kind}`, "GET"),
  sendSms: body => call("/api/auth/sms/send", "POST", body),
  verifySms: body => call("/api/auth/sms/verify", "POST", body),
  logout: () => call("/api/auth/logout", "POST", {}),
  logoutAll: () => call("/api/auth/logout-all", "POST", {}),
  me: () => call("/api/auth/me", "GET"),
  claimCheck: () => call("/api/entertainment/workspace/claim-check", "GET"),
  claim: body => call("/api/entertainment/workspace/claim", "POST", body),
  createWorkspace: () => call("/api/entertainment/workspace/create", "POST", {}),
 };
}

export function createHttpDeletionTransport(fetchImpl: () => typeof fetch = () => fetch): DeletionTransport {
 const call = authCall(fetchImpl);
 return {
  overview: () => call("/api/auth/account/deletion", "GET"),
  sendCode: () => call("/api/auth/account/deletion/code", "POST", {}),
  request: body => call("/api/auth/account/deletion", "POST", body),
  cancel: () => call("/api/auth/account/deletion/cancel", "POST", {}),
 };
}

/** 页面上显示的一句话；接口报错另带完整的错误提示（码 + 追踪号，E5），用 AuthMessage 显示。 */
export type AuthErrorText = {message: string; publicCode?: string; notice?: Notice};
export function authErrorText(error: unknown, fallback = "暂时无法完成，请稍后再试。", message?: string): AuthErrorText {
 if (error instanceof APIError) {
  const text = message ?? (error.message || fallback);
  return {message: text, publicCode: error.publicCode, notice: toNotice(error, {fallback, message: text})};
 }
 return {message: message ?? fallback};
}

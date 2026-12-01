import {chineseError} from "./errors";
import {expandProfilePayload, isProfileRead, PROFILE_PAYLOAD, profileStaticRef, type ProfileStatic} from "./profile-payload";
import {publicText} from "./publicWording";
import {newTraceId, validCode, validTraceId, type NoticeAction} from "./notice";
import {authStore, decideGate} from "./auth/authState";

/* Safari's Response.json() on a non-JSON body (a proxy error page, an empty 502 during a
   release, a 413) throws "The string did not match the expected pattern." Read text and parse
   it ourselves so every failure becomes a Chinese, status-specific message（第四批 F 线）. */
function statusMessage(status: number) {
 if (status === 413) return "内容太大，服务没有接收。语音请控制在 60 秒内。";
 if (status === 401 || status === 403) return "访问被拒绝，请刷新页面后重试。";
 if (status === 404) return "没有找到要读取的内容，请刷新页面后重试。";
 if (status === 429) return "操作太频繁了，请稍等一下再试。";
 if (status === 500) return "服务出了点问题，请稍后再试；一直不行可以在「问题反馈」里告诉我们。";
 if (status >= 500) return "服务正在更新或暂时繁忙，请稍后重试。";
 return "暂时无法完成，请稍后重试。";
}
export async function readJson(response: Response): Promise<any> {
 // A gateway timeout/outage may hide a write the server already finished: the outcome is
 // unknown, never a definite rejection (callers keep their "verify the last result" guards).
 const uncertain = () => {
  const error = new APIError(statusMessage(response.status), "gateway_unavailable", undefined, "unknown");
  // 502/503/504（含发布维护门）读不出时是 BB-SYS-5001；500 读不出是内部故障。
  if (response.status === 500) {error.publicCode = "BB-SYS-9000"; error.action = "contact";}
  return error;
 };
 const unreadable = () => {
  if (!response.ok && (response.status >= 500 || response.status === 408)) throw uncertain();
  if (response.ok) throw new APIError("服务返回的内容暂时无法读取，请稍后重试。", "response_unreadable", undefined, "unknown");
  return {error: {message: statusMessage(response.status)}};
 };
 if (typeof response.text !== "function") {try {return await response.json();} catch {return unreadable();}} // test doubles
 let text = "";
 try {text = await response.text();}
 catch {throw new APIError("回答中途断开了，请再试一次。", "response_interrupted", undefined, "unknown");}
 if (!text) return response.status === 204 ? {} : unreadable();
 try {return JSON.parse(text);}
 catch {return unreadable();}
}

export class APIError extends Error {
 serverAttemptId?: string;
 /** 统一错误码：后端给出时才有；没有时由 notice.ts 按本地码或 HTTP 状态推出。 */
 publicCode?: string;
 /** 本次请求的追踪号（12 位大写十六进制）：前端生成、后端采纳。 */
 traceId?: string;
 retryable?: boolean;
 action?: NoticeAction;
 /** 后端对工作区状态的答复（初始化中 / 已变化）。 */
 workspaceAnswer?: boolean;
 constructor(message: string, public code?: string, public status?: number, public outcome?: "rejected" | "unknown") { super(message); }
}
/** 把后端 error 对象里的新字段和追踪号挂到 APIError 上。 */
function withEnvelope(error: APIError, traceId: string, body?: any, response?: Response): APIError {
 const envelope = body?.error && typeof body.error === "object" ? body.error : {};
 const header = response?.headers?.get?.("X-Request-ID");
 error.traceId = validTraceId(envelope.trace_id) ? envelope.trace_id : validTraceId(header) ? header : traceId;
 if (validCode(envelope.public_code)) error.publicCode = envelope.public_code;
 if (typeof envelope.retryable === "boolean") error.retryable = envelope.retryable;
 if (["retry", "refresh", "reconnect", "wait", "contact", "none"].includes(envelope.action)) error.action = envelope.action;
 return error;
}
type WorkspaceChange = {epoch?: number; blocked: boolean};
let workspaceId: string | undefined;
export const workspaceIdentity = () => workspaceId;
let generation = 0, epoch: number | undefined, blocked = false, bootstrapped = false;
let sessionProof: {epoch: number; workspaceId: string; status: string} | undefined;
let publishedEpoch: number | undefined, publishedBlocked = false;
const pending = new Set<AbortController>();
const channel = typeof window.BroadcastChannel === "function" ? new window.BroadcastChannel("boban.workspace") : undefined;
export const workspaceEvent = "boban:workspace-change";
export const workspaceFeaturesEvent = "boban:workspace-features";
export const workspaceEpoch = () => epoch ?? 0;
export const workspaceVerified = () => bootstrapped;
export const workspaceReady = () => bootstrapped && !blocked && sessionProof?.status === "ready" && sessionProof.epoch === epoch && sessionProof.workspaceId === workspaceId;
export function pauseWorkspace(value: boolean) {
 ++generation; blocked = value;
 if (value) sessionProof = undefined;
 for (const request of pending) request.abort();
 pending.clear();
}
/** 只中止在途请求（它们回来时按「工作区已变化」处理），不动初始化状态和工作区核对结果。账号层换身份时用。 */
export function abortPending() {
 ++generation;
 for (const request of pending) request.abort();
 pending.clear();
}
export function changeWorkspace(change: WorkspaceChange, broadcast = true) {
 const nextEpoch = change.epoch ?? epoch;
 if (nextEpoch === epoch && change.blocked === blocked && publishedEpoch === nextEpoch && publishedBlocked === change.blocked) return;
 ++generation; epoch = change.epoch ?? epoch; blocked = change.blocked;
 if (blocked) sessionProof = undefined;
 if (change.epoch !== undefined && Number.isSafeInteger(change.epoch) && change.epoch >= 0) bootstrapped = true;
 for (const request of pending) request.abort();
 pending.clear();
 publishedEpoch = epoch; publishedBlocked = blocked;
 window.dispatchEvent(new CustomEvent(workspaceEvent, {detail: change}));
 if (broadcast) channel?.postMessage(change);
}
if (channel) channel.onmessage = event => {
 const value = event.data;
 if (value && typeof value.blocked === "boolean" && (value.epoch === undefined || Number.isSafeInteger(value.epoch))) changeWorkspace(value, false);
};
/* H-6：每份画像都一样的部分（标签库、栏目名）只读一次，本标签页内缓存；版本变了（发版）再读。 */
let profileStaticCache: Promise<ProfileStatic> | undefined;
export function profileStatic(version = ""): Promise<ProfileStatic> {
 const cached = profileStaticCache;
 const fresh = () => {
  const loading = api<ProfileStatic>("/profile-static").then(value => {
   if (!value || typeof value !== "object" || !value.tag_library || !value.slot_titles) throw new APIError("画像页的部分内容没读到，请刷新重试。", "profile_static_invalid");
   return value;
  });
  profileStaticCache = loading; loading.catch(() => {if (profileStaticCache === loading) profileStaticCache = undefined;});
  return loading;
 };
 if (!cached) return fresh();
 return cached.then(value => !version || value.version === version ? value : fresh(), () => fresh());
}

/** An abort signal that fires after ``ms`` (or when ``parent`` aborts); plain timers, so it also
 * follows a test's fake clock (第二阶段第 3 步: bounded requests to a session's worker). */
export function boundedSignal(ms: number, parent?: AbortSignal): AbortSignal {
 const controller = new AbortController();
 const timer = setTimeout(() => controller.abort(), ms);
 const stop = () => {clearTimeout(timer); controller.abort();};
 if (parent?.aborted) stop(); else parent?.addEventListener("abort", stop, {once: true});
 controller.signal.addEventListener("abort", () => clearTimeout(timer), {once: true});
 return controller.signal;
}

export async function api<T=any>(path:string,method="GET",body?:unknown,options?:{signal?:AbortSignal; raw?: {body: Blob; type: string}; legacyProfile?: boolean; headers?: Record<string,string>; /** 页面关闭时也要送达（pagehide 保存） */ keepalive?: boolean}):Promise<T>{
 const reset = path.startsWith("/workspace/reset"), ownGeneration = generation, authSeq = authStore.identitySeq();
 if (!reset && !["/session", "/health"].includes(path) && !bootstrapped) throw new APIError("页面还没准备好，请刷新后再试。", "workspace_bootstrap_required");
 if (!reset && blocked) throw new APIError("正在重新开始，请等完成后再操作。", "workspace_resetting");
 const traceId = newTraceId();
 const controller = new AbortController(); if (!reset) pending.add(controller);
 const cancelExternal = () => controller.abort();
 options?.signal?.addEventListener("abort", cancelExternal, {once: true});
 if (options?.signal?.aborted) controller.abort();
 const headers: Record<string,string> = {...options?.headers, "X-Request-ID": traceId};
 if (body !== undefined) headers["Content-Type"] = "application/json";
 if (options?.raw) headers["Content-Type"] = options.raw.type; // binary upload (voice input)
 if (!reset && epoch !== undefined) headers["X-Workspace-Epoch"] = String(epoch);
 if (isProfileRead(path, method, {}) && !options?.legacyProfile) headers["X-Profile-Payload"] = PROFILE_PAYLOAD; // H-6：只有本版前端要更省的画像格式
 try {
  const response=await fetch("/api/entertainment"+path,{method,signal:controller.signal,credentials:"same-origin",cache:method==="GET"?"no-store":undefined,headers,...(options?.keepalive?{keepalive:true}:{}),body:options?.raw?options.raw.body:body!==undefined?JSON.stringify(body):undefined});
  const data=await readJson(response);
  let switchedWorkspace = false;
  if (!reset && ownGeneration !== generation) throw new APIError("这里的资料刚被清空或换过，刚才那一步没有执行。请刷新页面后再来一次。", "workspace_epoch_expired");
  if (path === "/session" && response.ok) {
   // 记下 auth（off / 没有这个字段时什么都不做）；要去介绍、认领、提示页时不进工作区。
   const auth = authStore.recordSession(data.auth);
   if (auth && decideGate(auth) !== "workspace") {
    // 不进工作区：忘掉上一个工作区的版本和核对结果，之后进的（可能是另一个）工作区从头核对；
    // 还在路上的旧请求作废，免得晚到的答复把旧版本号写回来。
    epoch = undefined; bootstrapped = false; workspaceId = undefined; sessionProof = undefined;
    const gate = new APIError("请先登录。", "auth_gate", response.status, "rejected");
    gate.workspaceAnswer = true; // 原样交给调用方，不被下面的中止改写成「工作区已变化」
    abortPending();
    throw gate;
   }
   // 登录 / 认领 / 退出后换成了另一个工作区：它的版本号和上一个无关，不能当成「工作区已初始化」处理。
   if (auth && typeof data.workspace_id === "string" && data.workspace_id !== workspaceId) {epoch = undefined; switchedWorkspace = true;}
   if (!Number.isSafeInteger(data.workspace_epoch) || data.workspace_epoch < 0) throw new APIError("页面还没准备好，请刷新后再试。", "workspace_bootstrap_required");
   bootstrapped = true;
   workspaceId = typeof data.workspace_id === "string" ? data.workspace_id : undefined;
   sessionProof = workspaceId ? {epoch: data.workspace_epoch, workspaceId, status: data.workspace_status} : undefined;
  }
  const publishSession = () => {if (path === "/session" && response.ok) window.dispatchEvent(new CustomEvent(workspaceFeaturesEvent, {detail: {...data.features, workspace_id: workspaceId}}));};
  const header = response.headers?.get("X-Workspace-Epoch"), nextEpoch = header === null || header === undefined ? (path === "/session" ? data.workspace_epoch : undefined) : Number(header);
  if (!reset && nextEpoch !== undefined && Number.isSafeInteger(nextEpoch)) {
   if (epoch !== undefined && nextEpoch !== epoch) {
    const resetting = path === "/session" && Boolean(data.workspace_status && data.workspace_status !== "ready");
    changeWorkspace({epoch: nextEpoch, blocked: resetting});
    publishSession();
    throw new APIError("这里的资料刚被清空，正在重新打开。", "workspace_epoch_expired");
   }
   epoch = nextEpoch;
   // 换了工作区：新的版本号算已经「发布」过，别的标签页广播同一个版本号时不再把本页重挂、跳页。
   if (switchedWorkspace) {publishedEpoch = epoch; publishedBlocked = blocked;}
  }
  if (path === "/session" && data.workspace_status && data.workspace_status !== "ready") {
   changeWorkspace({epoch: data.workspace_epoch, blocked: true});
   publishSession();
   throw new APIError("正在重新开始，请等完成后再操作；进度点「查看进度」能看到。", "workspace_resetting");
  }
  if (!response.ok) {
   // 已知 auth_mode≠off 时，登录失效 / 账号停用 / 工作区不可用 / 需要工作区交给账号层处理；off 下不做任何事。
   if (path !== "/session") authStore.reportFailure(response.status, data.error?.code, authSeq);
   if (!reset && ["workspace_resetting", "workspace_epoch_expired", "workspace_epoch_required"].includes(data.error?.code)) changeWorkspace({epoch: data.workspace?.workspace_epoch, blocked: data.error.code === "workspace_resetting"});
   const error = withEnvelope(new APIError(publicText(data.error?.message, statusMessage(response.status)), data.error?.code, response.status, "rejected"), traceId, data, response);
   error.workspaceAnswer = ["workspace_resetting", "workspace_epoch_expired", "workspace_epoch_required"].includes(data.error?.code);
   error.serverAttemptId = response.headers?.get?.("X-Live-Start-Attempt") || undefined;
   throw error;
  }
  publishSession();
  const staticRef = profileStaticRef(path, method, data);
  if (!staticRef) return expandProfilePayload(path, method, data);
  const shared = await profileStatic(staticRef).catch(() => undefined);
  // 共用部分没读到：画像本身已经读到了，不当成失败，改要一次不省共用部分的旧格式。
  if (!shared) return api<T>(path, method, body, {...options, legacyProfile: true});
  return expandProfilePayload(path, method, data, shared);
 } catch (cause) {
  // 后端说工作区正在初始化/已变化时，changeWorkspace 会中止本次请求；这条后端答复本身要原样交给调用方（保留码）。
  if (cause instanceof APIError && cause.workspaceAnswer) throw cause;
  if (!reset && (ownGeneration !== generation || controller.signal.aborted)) throw withEnvelope(new APIError("这里的资料刚被清空或换过，刚才那一步没有执行。请刷新页面后再来一次。", "workspace_epoch_expired"), traceId);
  if (cause instanceof TypeError) throw withEnvelope(new APIError("暂时连不上服务，请稍后重试。", "network_unavailable", undefined, "unknown"), traceId);
  if (cause instanceof APIError) {if (!cause.traceId) withEnvelope(cause, traceId); throw cause;}
  throw withEnvelope(new APIError(chineseError(cause), "client_error", undefined, "unknown"), traceId);
 } finally {pending.delete(controller); options?.signal?.removeEventListener("abort", cancelExternal);}
}

/* Server-sent events over a POST (播伴AI助理). Same workspace checks and headers as api();
   a non-2xx answer is a normal JSON error. Calls onEvent for each `event:`/`data:` block. */
export async function streamApi(path: string, body: unknown, onEvent: (event: string, data: any) => void, options?: {signal?: AbortSignal}): Promise<void> {
 const ownGeneration = generation, authSeq = authStore.identitySeq();
 if (!bootstrapped) throw new APIError("页面还没准备好，请刷新后再试。", "workspace_bootstrap_required");
 if (blocked) throw new APIError("正在重新开始，请等完成后再操作。", "workspace_resetting");
 const traceId = newTraceId();
 const headers: Record<string, string> = {"Content-Type": "application/json", Accept: "text/event-stream", "X-Request-ID": traceId};
 if (epoch !== undefined) headers["X-Workspace-Epoch"] = String(epoch);
 let response: Response;
 try {
  response = await fetch("/api/entertainment" + path, {method: "POST", signal: options?.signal, credentials: "same-origin", headers, body: JSON.stringify(body)});
 } catch (cause) {
  if (options?.signal?.aborted) throw new APIError("已停止。", "aborted");
  if (cause instanceof TypeError) throw withEnvelope(new APIError("暂时连不上服务，请稍后重试。", "network_unavailable", undefined, "unknown"), traceId);
  throw withEnvelope(cause instanceof APIError ? cause : new APIError(chineseError(cause), "client_error", undefined, "unknown"), traceId);
 }
 if (ownGeneration !== generation) throw withEnvelope(new APIError("这里的资料刚被清空或换过，刚才那一步没有执行。请刷新页面后再来一次。", "workspace_epoch_expired"), traceId);
 if (!response.ok) {
  let data: any;
  try {data = await readJson(response);} catch (cause) {if (cause instanceof APIError) throw withEnvelope(cause, traceId, undefined, response); data = {};}
  authStore.reportFailure(response.status, data.error?.code, authSeq);
  if (["workspace_resetting", "workspace_epoch_expired", "workspace_epoch_required"].includes(data.error?.code)) changeWorkspace({epoch: data.workspace?.workspace_epoch, blocked: data.error.code === "workspace_resetting"});
  throw withEnvelope(new APIError(publicText(data.error?.message, statusMessage(response.status)), data.error?.code, response.status, "rejected"), traceId, data, response);
 }
 const reader = response.body?.getReader();
 if (!reader) throw new APIError("浏览器不支持流式回答。", "stream_unsupported");
 const decoder = new TextDecoder();
 let buffer = "";
 const flush = (block: string) => {
  let name = "message", data = "";
  for (const line of block.split("\n")) {
   if (line.startsWith("event:")) name = line.slice(6).trim();
   else if (line.startsWith("data:")) data += line.slice(5).trim();
  }
  if (!data) return;
  let parsed: any;
  try {parsed = JSON.parse(data);} catch {return;}
  // 会话被吊销时长连接先发 event: error（code=login_required）再断开。
  if (name === "error" && (parsed?.code ?? parsed?.error?.code) === "login_required") authStore.reportFailure(401, "login_required", authSeq);
  try {onEvent(name, parsed);} catch (cause) {if (cause instanceof SyntaxError) return; throw cause;}
 };
 try {
  for (;;) {
   const {value, done} = await reader.read();
   // 中止后不再处理后来的字（有的浏览器或缓冲里还会读到）。
   if (options?.signal?.aborted) {void reader.cancel().catch(() => undefined); throw new APIError("已停止。", "aborted");}
   if (done) break;
   // Normalise on the whole buffer: a CRLF pair can be split across two chunks.
   buffer = (buffer + decoder.decode(value, {stream: true})).replace(/\r\n/g, "\n");
   let index: number;
   while ((index = buffer.indexOf("\n\n")) >= 0 && !options?.signal?.aborted) {flush(buffer.slice(0, index)); buffer = buffer.slice(index + 2);}
  }
  if (buffer.trim()) flush(buffer);
 } catch (cause) {
  if (options?.signal?.aborted) throw new APIError("已停止。", "aborted");
  throw withEnvelope(new APIError("回答中途断开了，请再试一次。", "stream_interrupted", undefined, "unknown"), traceId, undefined, response);
 }
}

/* 统一错误码 · 前端展示模型。
   - 用户看到：「中文说明（BB-模块-编号 · 追踪号前 6 位）」，可一键复制完整信息。
   - 码表在后端；前端只有自己生成的本地码（BB-SYS-2001/5001/8001/8002/8003）和按 HTTP 状态推出的兜底码。
   - 颜色口径：红色只给「需要主播动手」的事；系统自己在处理的用琥珀色。 */
import {chineseError} from "./errors";
import {hasVendorText, publicDataWording} from "./publicWording";

export type NoticeAction = "retry" | "refresh" | "reconnect" | "wait" | "contact" | "none";
/** action = 需要你动手（红）；system = 系统在处理、你照常用（琥珀）。 */
export type NoticeTone = "action" | "system";

export type Notice = {
 readonly kind: "notice";
 message: string;
 code: string;
 /** 完整追踪号：12 位大写十六进制。 */
 traceId: string;
 action: NoticeAction;
 retryable: boolean;
 tone: NoticeTone;
 /** 系统会自己重试（轮询、通道重连）：显示「稍后会自动恢复」。 */
 autoRetry?: boolean;
 /** 出错时间（ISO）。 */
 at: string;
};

/** 后台任务对外状态里的 failure 对象。 */
export type FailureObject = {public_code?: string; trace_id?: string; message?: string; retryable?: boolean; action?: string; at?: string};

const ACTIONS: readonly NoticeAction[] = ["retry", "refresh", "reconnect", "wait", "contact", "none"];
const TRACE = /^[0-9A-F]{12}$/;
const CODE = /^BB-[A-Z]{2,5}-\d{4}$/;

export function newTraceId(): string {
 const bytes = new Uint8Array(6);
 try {crypto.getRandomValues(bytes);} catch {for (let i = 0; i < 6; i++) bytes[i] = Math.floor(Math.random() * 256);}
 return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("").toUpperCase();
}
export const validTraceId = (value: unknown): value is string => typeof value === "string" && TRACE.test(value);
export const validCode = (value: unknown): value is string => typeof value === "string" && CODE.test(value);
const validAction = (value: unknown): value is NoticeAction => ACTIONS.includes(value as NoticeAction);

/** 前端自己产生的程序码 → 本地公开码。 */
const LOCAL: Record<string, string> = {
 network_unavailable: "BB-SYS-8001",
 response_unreadable: "BB-SYS-8002",
 response_interrupted: "BB-SYS-8002",
 stream_interrupted: "BB-SYS-8002",
 gateway_unavailable: "BB-SYS-5001",
 workspace_resetting: "BB-SYS-2001",
 workspace_epoch_expired: "BB-SYS-2000",
 workspace_epoch_required: "BB-SYS-2000",
 workspace_bootstrap_required: "BB-SYS-2000",
 chunk_load_failed: "BB-SYS-8003",
 render_failed: "BB-SYS-8003",
};
const LOCAL_ACTION: Record<string, NoticeAction> = {"BB-SYS-5001": "wait", "BB-SYS-8001": "retry", "BB-SYS-8002": "retry", "BB-SYS-8003": "refresh", "BB-SYS-2001": "wait", "BB-SYS-2000": "refresh"};

/** 没有 public_code 时按 HTTP 状态推出类别，写成 BB-SYS-<类别>000。 */
export function categoryFromStatus(status?: number): number {
 if (!status) return 8;
 if (status === 409 || status === 410) return 2;
 if (status === 401 || status === 403) return 3;
 if (status === 429) return 4;
 if (status === 408) return 5;
 if (status === 500) return 9;
 if (status >= 500) return 5;
 if (status >= 400) return 1;
 return 8;
}
const DEFAULT_ACTION: Record<number, NoticeAction> = {1: "none", 2: "refresh", 3: "refresh", 4: "wait", 5: "retry", 6: "reconnect", 7: "none", 8: "retry", 9: "contact"};

/** D9：只看要不要主播动手。action 为 wait（等一下就好）——琥珀；其余（重试、重连、刷新、联系我们、改内容）——红。
    系统会自己重试的（陪跑通道断开重连、轮询），调用方传 tone: "system"。 */
export function toneFor(_code: string, action: NoticeAction): NoticeTone {
 return action === "wait" ? "system" : "action";
}
const defaultRetryable = (action: NoticeAction) => action === "retry" || action === "reconnect" || action === "wait";

/** 显示用的说明：不露服务商、不露英文原文；抖音自家数据写「数据源资料」。 */
export function publicMessage(text: unknown, fallback = "这次没有完成，请稍后重试。"): string {
 if (typeof text !== "string" || !text.trim()) return fallback;
 if (hasVendorText(text) || !/[㐀-鿿]/.test(text)) return fallback;
 return publicDataWording(text.trim());
}

type Options = {
 /** 原错误没有可用中文说明时用这句。 */
 fallback?: string;
 /** 固定用这句说明（码和追踪号仍取自原错误）——结果不确定、需要给具体指引时用。只传写死的中文；同样过不露服务商的过滤。 */
 message?: string;
 /** 系统会自己重试（轮询、陪跑通道重连）。只对 retry / reconnect / wait 生效：降为琥珀并写「稍后会自动恢复」；刷新、联系我们仍是红色。 */
 autoRetry?: boolean;
 /** 直接指定颜色（一般用 autoRetry，不要直接改颜色）。 */
 tone?: NoticeTone;
 action?: NoticeAction;
 at?: Date;
};

const AUTO_RETRY: readonly NoticeAction[] = ["retry", "reconnect", "wait"];

/** 最近几条错误（码、追踪号、时间、页面），「问题反馈」自动带上。只记码和号，不记说明原文。 */
export type RecentError = {code: string; trace_id: string; at: string; page: string};
const RECENT_LIMIT = 5;
let recent: RecentError[] = [];
let pageLabel = "";
function remember(code: string, traceId: string, at: string) {
 if (recent.some(item => item.trace_id === traceId && item.code === code)) return;
 recent = [...recent, {code, trace_id: traceId, at, page: pageLabel}].slice(-RECENT_LIMIT);
}
/** 新的在前。 */
export const recentErrors = (): RecentError[] => [...recent].reverse();
/** 换人登录、换工作区时清掉（下一位的反馈不带上一位的追踪号）。 */
export function clearRecentErrors() {recent = [];}
/** 测试用。 */
export const resetRecentErrorsForTest = clearRecentErrors;
function build(message: string, code: string, traceId: string, action: NoticeAction, retryable: boolean, options: Options): Notice {
 const finalAction = options.action ?? action;
 const autoRetry = !!options.autoRetry && AUTO_RETRY.includes(finalAction);
 const at = (options.at ?? new Date()).toISOString();
 remember(code, traceId, at);
 return {kind: "notice", message: options.message !== undefined ? publicMessage(options.message, message) : message, code, traceId, action: finalAction, retryable, autoRetry: autoRetry || undefined,
  tone: autoRetry ? "system" : options.tone ?? toneFor(code, finalAction), at};
}

/** 任意错误（APIError、后台 failure、浏览器异常）→ Notice。 */
export function toNotice(cause: unknown, options: Options = {}): Notice {
 if (isNotice(cause)) {
  if (!options.tone && !options.action && options.autoRetry === undefined && !options.message) return cause;
  const at = Number.isNaN(Date.parse(cause.at)) ? new Date() : new Date(cause.at);
  const keepLook = options.action === undefined && options.autoRetry === undefined;
  return build(cause.message, cause.code, cause.traceId, cause.action, cause.retryable,
   {...options, autoRetry: options.autoRetry ?? cause.autoRetry, tone: options.tone ?? (keepLook ? cause.tone : undefined), at: options.at ?? at});
 }
 const value = (cause && typeof cause === "object" ? cause : {}) as {message?: string; code?: string; status?: number; publicCode?: string; traceId?: string; retryable?: boolean; action?: string; name?: string};
 const fallback = options.fallback ?? "这次没有完成，请稍后重试。";
 const local = value.code ? LOCAL[value.code] : undefined;
 const code = validCode(value.publicCode) ? value.publicCode
  : local ?? (value.status ? `BB-SYS-${categoryFromStatus(value.status)}000` : cause instanceof TypeError ? "BB-SYS-8001" : value.name === "SyntaxError" ? "BB-SYS-8002" : "BB-SYS-8000");
 const category = Number(code.slice(-4, -3));
 const action = validAction(value.action) ? value.action : LOCAL_ACTION[code] ?? DEFAULT_ACTION[category] ?? "retry";
 const retryable = typeof value.retryable === "boolean" ? value.retryable : defaultRetryable(action);
 const raw = typeof cause === "string" ? cause : value.message;
 const message = raw && /[㐀-鿿]/.test(raw) ? publicMessage(raw, fallback) : publicMessage(chineseError(cause, fallback), fallback);
 return build(message, code, validTraceId(value.traceId) ? value.traceId : newTraceId(), action, retryable, options);
}

/** 后台任务 failure 对象 → Notice；没有 failure 时返回 null。 */
export function noticeFromFailure(failure: FailureObject | null | undefined, options: Options = {}): Notice | null {
 if (!failure || typeof failure !== "object") return null;
 const code = validCode(failure.public_code) ? failure.public_code : "BB-SYS-9000";
 const category = Number(code.slice(-4, -3));
 const action = validAction(failure.action) ? failure.action : DEFAULT_ACTION[category] ?? "retry";
 const at = failure.at && !Number.isNaN(Date.parse(failure.at)) ? new Date(failure.at) : options.at;
 return build(publicMessage(failure.message, options.fallback), code, validTraceId(failure.trace_id) ? failure.trace_id : newTraceId(), action,
  typeof failure.retryable === "boolean" ? failure.retryable : defaultRetryable(action), {...options, at});
}

export const isNotice = (value: unknown): value is Notice => !!value && typeof value === "object" && (value as Notice).kind === "notice";

/** 「说明（码 · 6 位号）」 */
export const noticeLine = (notice: Notice) => `${notice.message}（${notice.code} · ${notice.traceId.slice(0, 6)}）`;

function localTime(iso: string) {
 const d = new Date(iso), p = (n: number) => String(n).padStart(2, "0");
 return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

/** 框架在切页时登记当前页面名，复制错误信息时带上。 */
export function setNoticePage(label: string) {pageLabel = label;}
export const noticePage = () => pageLabel;

/** 复制内容：码 · 完整追踪号 · 本地时间 · 页面。 */
export function noticeClipboard(notice: Notice, page = pageLabel): string {
 return [notice.code, notice.traceId, localTime(notice.at), page || "播伴AI"].join(" · ") + `\n${notice.message}`;
}

/** 同一个轮询通道、同一个码连续失败时沿用第一次的追踪号，成功一次后清空。 */
export function stickyNotices() {
 const last = new Map<string, Notice>();
 return {
  fail(channel: string, cause: unknown, options?: Options): Notice {
   const next = toNotice(cause, options), prev = last.get(channel);
   const kept = prev && prev.code === next.code ? {...next, traceId: prev.traceId, at: prev.at} : next;
   last.set(channel, kept);
   return kept;
  },
  ok(channel: string) {last.delete(channel);},
 };
}

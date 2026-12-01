import {useEffect, useRef, useState} from "react";
import {APIError} from "./client";
import "./reconnect-feedback.css";

/**
 * 「立即重连」的结果反馈。点了以后明确告诉主播：正在重连 → 已恢复，
 * 或者仍未恢复（中文原因＋错误码，系统继续自动重试）。不出现任何服务商名称。
 */

/** How long a reconnect may take before the page says it did not recover. */
export const RECONNECT_RESULT_MS = 20_000;
/** How long 「已恢复」 stays before it folds away by itself. */
export const RECOVERED_SHOWN_MS = 8_000;

type Watched = {media_available?: boolean; epoch?: number; id?: string; status?: string; media_degraded?: {code?: string | null; reason?: string; retries?: number; since?: string} | null; last_media_failure_code?: string | null};

export type ReconnectState = {phase: "pending" | "recovered" | "failed"; sessionId: string; fromEpoch: number; startedAt: number; code?: string; reason?: string; /** the degraded state seen at the click: only a later one means 「仍未恢复」 */ fromDegraded?: string};

/** Identity of one degraded state: the backend bumps ``retries`` each time it degrades again. */
function degradedMark(session: Watched | null | undefined): string | undefined {
 const value = session?.media_degraded;
 return value ? `${value.since || ""}|${value.retries ?? ""}` : undefined;
}

/** Static input codes (backend live_capture.failure_code) → what the streamer reads. */
const REASONS: Record<string, string> = {
 host_not_allowed: "平台把直播流转到了一条没有放行的线路",
 non_public_address: "直播线路指向了不安全的地址，已拦截",
 invalid_address: "直播线路指向了不安全的地址，已拦截",
 redirect_limit: "直播线路跳转次数过多",
 tls_downgrade_rejected: "直播线路要求改用不加密的连接，已拦截",
 tls_failed: "直播线路的安全证书校验没通过",
 dns_failed: "直播线路的地址解析失败",
 dns_timeout: "直播线路的地址解析超时",
 media_transport_failed: "网络传输中断",
 media_connect_failed: "连不上直播线路",
 connection_reset: "网络连接被重置",
 timeout: "等待直播数据超时",
 media_timeout: "长时间没有收到直播数据",
 live_media_time_limit: "长时间没有收到直播数据",
 live_media_ended: "直播流中断",
 media_connection_ended: "直播流中断",
 live_media_input_failed: "直播声音和画面拉取失败",
 live_media_unavailable: "平台暂时没有给出直播流",
 live_resolve_timeout: "查询直播间状态超时",
};

export function reconnectReason(code?: string | null): string {
 if (!code) return "直播声音和画面暂时拉取不到";
 if (REASONS[code]) return REASONS[code];
 const http = /^media_http_(\d{3})$/.exec(code);
 if (http) {
  const status = Number(http[1]);
  if (status === 401 || status === 403) return "平台拒绝了拉流请求（地址可能已失效）";
  if (status === 404 || status === 410) return "平台找不到这路直播流（可能刚下播或换了线路）";
  if (status >= 500) return "平台的直播线路暂时出错";
  return "平台拒绝了拉流请求";
 }
 return "直播声音和画面暂时拉取不到";
}

/** Only short static codes are shown (never a URL or free text). */
function safeCode(code?: string | null): string | undefined {
 return typeof code === "string" && /^[a-z0-9_]{1,64}$/.test(code) ? code : undefined;
}

export function failureCode(session: Watched | null | undefined): string | undefined {
 return safeCode(session?.media_degraded?.code) || safeCode(session?.last_media_failure_code) || safeCode(session?.media_degraded?.reason);
}

/**
 * Watches the session after a reconnect: a newer epoch with the picture/sound back is
 * 「已恢复」; a newer epoch that degraded again, or no recovery within 20 s, is 「仍未恢复」.
 */
export function useReconnectFeedback(session: Watched | null | undefined) {
 const [state, setState] = useState<ReconnectState | null>(null);
 const [, tick] = useState(0);
 const latest = useRef(session);
 latest.current = session;

 useEffect(() => {
  if (!state) return;
  if (!session || session.id !== state.sessionId) { setState(null); return; }
  const epoch = session.epoch ?? 0;
  // A slow reconnect (status check + lookup can pass 20 s) still turns into 「已恢复」.
  if (state.phase === "failed" && epoch > state.fromEpoch && session.media_available) { setState({...state, phase: "recovered"}); return; }
  if (state.phase !== "pending") return;
  if (epoch > state.fromEpoch && session.media_available) setState({...state, phase: "recovered"});
  // The reconnect keeps the old 「收音中断」 state until it really recovers or degrades again.
  else if (epoch > state.fromEpoch && session.media_degraded && degradedMark(session) !== state.fromDegraded) setState({...state, phase: "failed", code: failureCode(session)});
 }, [session, state]);

 useEffect(() => {
  if (!state) return;
  if (state.phase === "pending") {
   const timer = window.setInterval(() => {
    tick(value => value + 1);
    if (Date.now() - state.startedAt >= RECONNECT_RESULT_MS) setState(current => current && current.phase === "pending" ? {...current, phase: "failed", code: failureCode(latest.current) || "timeout"} : current);
   }, 1000);
   return () => window.clearInterval(timer);
  }
  if (state.phase === "recovered") {
   const timer = window.setTimeout(() => setState(current => current === state ? null : current), RECOVERED_SHOWN_MS);
   return () => window.clearTimeout(timer);
  }
  return undefined;
 }, [state]);

 return {
  state,
  /** Wrap the reconnect request: shows 「正在重连」 at once and the result afterwards. */
  async run(sessionId: string | undefined, request: () => Promise<void>) {
   if (!sessionId) return request();
   setState({phase: "pending", sessionId, fromEpoch: latest.current?.epoch ?? 0, startedAt: Date.now(), fromDegraded: degradedMark(latest.current)});
   try { await request(); }
   catch (cause) {
    setState({phase: "failed", sessionId, fromEpoch: latest.current?.epoch ?? 0, startedAt: Date.now(), code: cause instanceof APIError ? safeCode(cause.code) : undefined, /* only the server's own Chinese wording, never a browser error */ reason: cause instanceof APIError && /[\u4e00-\u9fa5]/.test(cause.message) ? cause.message.replace(/[。.]$/, "") : undefined});
    throw cause;
   }
  },
  dismiss() { setState(null); },
 };
}

export function ReconnectFeedback({state, onDismiss}: {state: ReconnectState | null; onDismiss: () => void}) {
 if (!state) return null;
 const seconds = Math.max(0, Math.floor((Date.now() - state.startedAt) / 1000));
 if (state.phase === "pending") return <div className="live-reconnect-feedback" data-phase="pending" role="status" aria-live="polite"><span className="live-reconnect-dot" aria-hidden="true"/><p><b>正在重连…</b>已用 {seconds} 秒，接上后这里会告诉你。</p></div>;
 if (state.phase === "recovered") return <div className="live-reconnect-feedback" data-phase="recovered" role="status" aria-live="polite"><span className="live-reconnect-dot" aria-hidden="true"/><p><b>已恢复</b>声音和画面已重新接上。</p></div>;
 const reason = state.reason || reconnectReason(state.code);
 return <div className="live-reconnect-feedback" data-phase="failed" role="status" aria-live="polite"><span className="live-reconnect-dot" aria-hidden="true"/><p><b>仍未恢复</b>{reason}{state.code ? <span className="live-reconnect-code">（错误码 {state.code}）</span> : null}。播伴AI会继续自动重试，弹幕和礼物照常接收。</p><button type="button" className="bb-notice-btn" onClick={onDismiss}>知道了</button></div>;
}

import {useRef, useState} from "react";
import {liveDiagnosticReasonCodes, type DiagnosticEvent, type LiveDiagnosticAttempt, type LiveDiagnosticsView} from "./live-diagnostics-types";
import "./live-diagnostics.css";

export interface LiveDiagnosticsPanelProps {
  value: LiveDiagnosticsView | null;
  loading?: boolean;
  error?: string | boolean;
  onReload: () => void;
  onCopy?: (summary: string) => void | Promise<void>;
}

const statuses: Record<string, string> = {
  accepted: "已收到操作", pending: "等待连接", starting: "正在连接", connecting: "正在连接",
  running: "正在接收", receiving: "正在接收", connected: "已连接", reconnecting: "正在重连",
  stopping: "正在停止", stopped: "已停止", completed: "接收已结束", ended: "接收已结束",
  expired: "接收时限已到", interrupted: "接收已中断", failed: "连接失败", error: "处理失败",
  cancelled: "操作已取消", succeeded: "处理完成", success: "处理完成", ready: "已就绪",
};
const stages: Record<string, string> = {
  start: "开始操作", request: "操作请求", resolve: "直播间核对", room: "直播间核对",
  media: "画面接入", media_input: "画面输入", playback: "浏览器播放", player: "浏览器播放",
  dns: "网络地址解析", http: "画面请求", ffmpeg: "画面处理", session: "本次接收",
  lifecycle: "本次接收", events: "互动接入", asr: "语音转写", cleanup: "结束清理", client: "浏览器操作",
  media_open: "打开画面输入", input_next: "读取画面数据", ffmpeg_write: "送入画面处理",
  ffmpeg_drain: "等待画面处理", pcm: "读取音轨", hls: "准备播放片段",
};
const events: Record<string, string> = {
  clicked: "点击开始陪跑", start_click: "点击开始陪跑", start_clicked: "点击开始陪跑",
  start_request: "发送开始请求", server_received: "服务端收到操作", start_accepted: "服务端已接受操作",
  resolve_started: "开始核对直播间", resolved: "已核对直播间", resolve_completed: "已核对直播间",
  media_selected: "已取得画面地址", media_opened: "已打开画面输入", open_started: "开始打开画面输入",
  first_byte: "收到首批画面数据", media_input_failed: "画面输入未完成", dns_started: "开始解析网络地址",
  dns_complete: "网络地址解析完成", dns_resolved: "网络地址解析完成", http_response: "收到画面请求响应",
  ffmpeg_started: "开始处理画面", ffmpeg_exit: "画面处理进程退出", playlist_ready: "播放清单已就绪",
  source_attached: "播放器已装载播放地址", loadedmetadata: "播放器已读取媒体信息",
  loadeddata: "播放器已读取首批画面", canplay: "播放器报告可以播放", playing: "播放器开始播放",
  first_frame: "已确认显示画面首帧", waiting: "播放器等待画面数据", stalled: "画面数据暂未继续到达",
  error: "此步骤发生异常", playback_error: "浏览器播放失败", native_fallback: "切换播放方式",
  hls_fallback: "切换播放方式", reconnecting: "正在尝试重连", reconnect_started: "开始重连",
  reconnect_completed: "重连已完成", stopped: "本次接收已停止", session_stopped: "本次接收已停止",
  session_failed: "本次接收连接失败", failed: "此步骤未完成", finished: "此步骤已结束",
  terminal: "本次接收状态已更新", player_disposed: "播放器已释放", segment_loaded: "收到播放片段",
  manifest_loaded: "收到播放清单", client_telemetry_missing: "浏览器记录未提供",
  start_received: "已收到开始请求", room_checked: "已核对直播间", session_created: "已建立本次接收",
  first_input_byte: "收到首批画面数据", first_pcm: "收到首批音轨数据", connecting: "开始连接",
  connection: "连接状态已更新", connected: "通道已连接", stop_requested: "已收到停止接收操作", ended: "此通道已结束",
  retry: "尝试重新连接", cleanup: "已释放连接资源",
  degraded: "画面暂时拉取不到，互动照常接收", recovered: "画面已恢复",
};
const reasons: Record<string, string> = {
  live_media_input_failed: "画面数据接入未完成，具体原因仍需核对。",
  live_media_unavailable: "本次未取得可用的画面地址。",
  live_media_processing_failed: "画面处理未完成。",
  live_media_ended: "画面输入已停止，不能据此判断平台直播结束。",
  media_connection_ended: "本次画面连接已停止。",
  live_media_byte_limit: "本次画面接收达到数据量上限。",
  live_media_time_limit: "本次画面接收达到时限。",
  live_window_time_limit: "当前接收片段已完成，正在自动续接，本场陪跑继续。",
  live_window_byte_limit: "当前接收片段数据已满，正在自动续接，本场陪跑继续。",
  media_reconnect_resolution_failed: "重连时未能完成直播间核对。",
  media_reconnect_status_unknown: "续接时未能确认开播状态，已停止接收，请再检查一次直播间。",
  room_changed_or_offline: "再次核对时，房间或开播状态发生变化。",
  room_changed: "再次核对时，房间发生变化。",
  platform_end_observed: "本次连接收到平台结束信号。",
  platform_offline: "再次核对已确认主播下播，本场陪跑已结束。",
  protection_limit: "已达到两小时保护上限，陪跑已停止；这不代表主播已下播。",
  system_maintenance: "系统升级，陪跑已停止；这不代表主播已下播，升级完成后可重新开始。",
  unattended: "页面很久没有打开这一场，陪跑已自动结束；这不代表主播已下播，资料都保留，可以重新开始。",
  operator_stop: "后台结束了这一场陪跑；这不代表主播已下播，资料都保留，可以重新开始。",
  user_stop: "已收到停止接收操作。", account_switch: "切换账号后停止了本次接收。",
  manual_reconnect: "已收到重新连接操作。", deadline: "本次接收时限已到。",
  service_shutdown: "服务停止时结束了本次接收。", service_restart: "服务重启后，本次接收已中断。",
  live_media_authorization_expired: "画面接入授权已失效。",
  live_media_authorization_denied: "本次画面接入未获授权。",
  live_connection_failed: "互动连接未完成。", live_no_frames: "本次互动连接暂未收到数据。",
  live_connection_lost: "画面和互动都已断开且多次重连未成功，本场已停止。", live_events_restart: "互动连接中断，播伴AI正在自动重连。",
  live_events_rate_limited: "互动断线较频繁，已放慢重连节奏。", live_parallel_limit: "同时进行的陪跑场次已达上限。",
  live_resolve_timeout: "查询直播间状态超时，本次未开始。",
  live_event_limit: "本次记录达到数量上限。", live_event_size_limit: "收到的单条记录超过大小上限。",
  network_unavailable: "浏览器暂时连不上服务。", playback_failed: "浏览器未能继续播放画面。",
  first_frame_timeout: "尚未在等待时间内确认画面首帧。",
  hls_fatal: "播放器报告无法继续播放。", native_media_error: "浏览器报告播放异常。",
  unsupported: "此浏览器暂不支持当前播放方式。",
};
const branches: Record<string, string> = {media: "画面", events: "互动", asr: "转写", player: "播放器"};
const failedStatuses = new Set(["failed", "error", "interrupted"]);
const windowReasons = new Set(["live_window_time_limit", "live_window_byte_limit"]);
const activeStatuses = new Set(["accepted", "pending", "starting", "connecting", "running", "receiving", "connected", "reconnecting"]);
const own = (map: Record<string, string>, value?: string) => value && Object.hasOwn(map, value) ? map[value] : undefined;
const safeReason = new Set<string>(liveDiagnosticReasonCodes);
const reasonText = (value?: string | null) => value && /^media_http_[1-5][0-9]{2}$/.test(value)
  ? `画面请求未成功（HTTP ${value.slice(-3)}）。` : own(reasons, value || undefined) || (value && safeReason.has(value) ? "该步骤未完成，可展开诊断查看原因代码。" : undefined);
const initiators: Record<string,string> = {user:"用户操作",system:"系统保护",deadline:"接收时限",platform:"平台明确结束"};
const whole = (value: unknown, max = Number.MAX_SAFE_INTEGER): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= max;
const safeId = (value?: string | null) => typeof value === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(value) ? value : undefined;
const safeHost = (value?: string) => typeof value === "string" && value.length <= 253 && /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/i.test(value) ? value.toLowerCase() : undefined;
const endpointHost = (value?: string) => {
  if(safeHost(value))return safeHost(value);
  if(!value || !/^(?:[0-9]{1,3}\.){3}[0-9]{1,3}$/.test(value))return undefined;
  const n=value.split('.').map(Number);
  if(n.some((x,i)=>x>255||String(x)!==value.split('.')[i]) || n[0]===0 || n[0]===10 || n[0]===127 || n[0]>=224 || (n[0]===100&&n[1]>=64&&n[1]<=127) || (n[0]===169&&n[1]===254) || (n[0]===172&&n[1]>=16&&n[1]<=31) || (n[0]===192&&(n[1]===168||n[1]===0)) || (n[0]===198&&(n[1]===18||n[1]===19||n[1]===51)) || (n[0]===203&&n[1]===0&&n[2]===113))return undefined;
  return value;
};
function originSummary(item: Partial<DiagnosticEvent>): string[] {
  return [endpointHost(item.source_host)?`原请求主机 ${endpointHost(item.source_host)}`:undefined,
    endpointHost(item.target_host)?`重定向目标 ${endpointHost(item.target_host)}`:undefined,
    whole(item.redirect_hop,5)?`重定向层数 ${item.redirect_hop}`:undefined,
    ...(["source_port","target_port"] as const).map(key=>whole(item[key],65535)&&item[key]!>0?`${key==="source_port"?"原请求":"目标"}端口 ${item[key]}`:undefined),
    ...(["target_matches_selected_address","target_matches_connected_peer","target_in_dns_answers"] as const).map((key,index)=>typeof item[key]==="boolean"?`${["目标匹配选定地址","目标匹配实际对端","目标在本次解析结果中"][index]}：${item[key]?"是":"否"}`:undefined),
  ].filter((value): value is string=>value!==undefined);
}
const timestamp = (value?: string | null) => typeof value === "string" && /^\d{4}-\d{2}-\d{2}T/.test(value) && Number.isFinite(Date.parse(value)) ? Date.parse(value) : undefined;
const time = (value?: string | null) => {
  const parsed = timestamp(value);
  return parsed === undefined ? "时间未记录" : new Date(parsed).toLocaleString("zh-CN", {hour12: false});
};
const utc = (value?: string | null) => {
  const parsed = timestamp(value);
  return parsed === undefined ? "未记录" : new Date(parsed).toISOString();
};
const orderedAttempts = (value: LiveDiagnosticsView | null) => value?.schema_version === 1 && Array.isArray(value.attempts)
  ? [...value.attempts].sort((a, b) => (timestamp(b.server_received_at) ?? timestamp(b.created_at) ?? 0) - (timestamp(a.server_received_at) ?? timestamp(a.created_at) ?? 0)) : [];
const orderedEvents = (attempt: LiveDiagnosticAttempt) => Array.isArray(attempt.events) ? [...attempt.events].sort((a, b) => a.seq - b.seq) : [];

const attemptLabel = (attempt: LiveDiagnosticAttempt) => attempt.stop_reason === "protection_limit" && attempt.status === "expired" ? "两小时保护已结束" : own(statuses, attempt.status) || "状态待确认";

function outcome(attempt: LiveDiagnosticAttempt): string {
  if (attempt.stop_reason === "protection_limit" && !activeStatuses.has(attempt.status)) return "本场已达到两小时保护上限，陪跑已停止。";
  if (attempt.stop_reason === "platform_offline" && !activeStatuses.has(attempt.status)) return "已确认主播下播，本场陪跑已结束。";
  if (attempt.status === "reconnecting" && orderedEvents(attempt).some(item => windowReasons.has(item.reason_code || "") && (!whole(attempt.capture_epoch) || item.capture_epoch === attempt.capture_epoch))) return "正在自动续接直播现场，本场陪跑仍在进行。";
  const frames = orderedEvents(attempt).filter(item => item.origin === "client" && item.event === "first_frame");
  const currentFrame = frames.some(item => !whole(attempt.capture_epoch) || item.capture_epoch === attempt.capture_epoch);
  if (failedStatuses.has(attempt.status)) return frames.length ? "本次画面接收已中断。" : "本次连接未完成，尚无画面首帧的确认记录。";
  if (activeStatuses.has(attempt.status)) return currentFrame ? "已确认显示画面，本次接收仍在进行。" : "正在接入现场，尚未确认显示画面。";
  if (attempt.status === "expired") return "本次接收时限已到。";
  if (attempt.status === "stopped") return "本次接收已停止。";
  if (["completed", "ended"].includes(attempt.status)) return "本次接收已结束。";
  if (attempt.status === "cancelled") return "本次操作已取消。";
  return "状态待确认。";
}

function lastReason(attempt: LiveDiagnosticAttempt): string | undefined {
  return reasonText(attempt.first_error?.reason_code) || reasonText(attempt.stop_reason)
    || orderedEvents(attempt).reverse().map(item => reasonText(item.reason_code)).find(Boolean);
}

function eventSummary(item: DiagnosticEvent): string {
  const parts = [
    `${whole(item.seq) ? item.seq : "—"}. ${item.origin === "client" ? "浏览器" : "服务端"} · ${own(stages, item.stage) || "其他处理步骤"} · ${own(events, item.event) || "步骤状态已更新"}`,
    own(statuses, item.status), utc(item.server_at),
    reasonText(item.reason_code) ? `${reasonText(item.reason_code)}（${item.reason_code}）` : undefined,
    whole(item.capture_epoch) ? `连接轮次 ${item.capture_epoch}` : undefined,
    whole(item.elapsed_ms) ? `经过 ${item.elapsed_ms} 毫秒` : undefined,
    whole(item.http_status, 599) && item.http_status >= 100 ? `HTTP ${item.http_status}` : undefined,
    typeof item.exit_code === "number" && Number.isSafeInteger(item.exit_code) && Math.abs(item.exit_code) <= 255 ? `进程退出码 ${item.exit_code}` : undefined,
    whole(item.bytes_received) ? `收到 ${item.bytes_received} 字节` : undefined,
    whole(item.video_ready_state, 4) ? `播放器准备状态 ${item.video_ready_state}` : undefined,
    whole(item.video_network_state, 3) ? `播放器网络状态 ${item.video_network_state}` : undefined,
    whole(item.errno,4095) ? `系统错误码 ${item.errno}` : undefined,
    ...originSummary(item),
  ];
  return parts.filter(part => part !== undefined).join("；");
}

/** A fresh allowlist projection: never serialize arbitrary DTO properties. */
export function buildLiveDiagnosticsSummary(value: LiveDiagnosticsView | null): string {
  const attempts = orderedAttempts(value);
  if (!attempts.length) return "最近操作：暂无记录。";
  return ["最近陪跑操作（时间为 UTC）", ...attempts.map((attempt, index) => [
    `操作 ${index + 1}：${attemptLabel(attempt)}。${outcome(attempt)}`,
    `接收记录编号：${safeId(attempt.id) || "未提供"}；场次编号：${safeId(attempt.session_id) || "未提供"}`,
    ...(safeId(attempt.client_start_attempt_id) ? [`点击记录编号：${safeId(attempt.client_start_attempt_id)}`] : []),
    `服务端收到：${utc(attempt.server_received_at)}；浏览器点击：${attempt.client_time_missing ? "未记录" : utc(attempt.client_click_at)}`,
    ...(whole(attempt.capture_epoch) ? [`当前连接轮次：${attempt.capture_epoch}`] : []),
    ...(own(stages,attempt.current_stage) ? [`最后记录步骤：${own(stages,attempt.current_stage)}`] : []),
    ...(attempt.first_error ? [`首个服务端异常：${reasonText(attempt.first_error.reason_code) || "具体原因未确认"}；${reasonText(attempt.first_error.reason_code) ? attempt.first_error.reason_code : "unclassified"}；${own(stages,attempt.first_error.stage) || "步骤未确认"}；${utc(attempt.first_error.server_at)}${whole(attempt.first_error.errno,4095) ? `；系统错误码 ${attempt.first_error.errno}` : ""}`] : []),
    ...(attempt.first_error ? originSummary(attempt.first_error) : []),
    ...(attempt.stopped_at ? [`停止时间：${utc(attempt.stopped_at)}；发起方：${own(initiators,attempt.stop_initiator || undefined) || "未确认"}；${reasonText(attempt.stop_reason) || "原因未确认"}`] : []),
    ...(whole(attempt.omitted_count) && attempt.omitted_count > 0 ? [`另有 ${attempt.omitted_count} 条记录未展示。`] : []),
    ...orderedEvents(attempt).map(eventSummary),
  ].join("\n"))].join("\n\n");
}

function EventDetails({item}: {item: DiagnosticEvent}) {
  const host = safeHost(item.host);
  return <details className="live-diagnostics-technical"><summary>技术详情</summary><dl>
    {own(events, item.event) && <div><dt>步骤代码</dt><dd>{item.event}</dd></div>}
    {reasonText(item.reason_code) && <div><dt>原因代码</dt><dd>{item.reason_code}</dd></div>}
    {own(branches, item.branch) && <div><dt>接入通道</dt><dd>{own(branches, item.branch)}</dd></div>}
    {whole(item.capture_epoch) && <div><dt>连接轮次</dt><dd>{item.capture_epoch}</dd></div>}
    {whole(item.elapsed_ms) && <div><dt>操作后经过</dt><dd>{(item.elapsed_ms / 1000).toLocaleString("zh-CN", {maximumFractionDigits: 3})} 秒</dd></div>}
    {host && <div><dt>请求主机</dt><dd>{host}</dd></div>}
    {whole(item.http_status, 599) && item.http_status >= 100 && <div><dt>HTTP 状态</dt><dd>{item.http_status}</dd></div>}
    {typeof item.exit_code === "number" && Number.isSafeInteger(item.exit_code) && Math.abs(item.exit_code) <= 255 && <div><dt>进程退出码</dt><dd>{item.exit_code}</dd></div>}
    {whole(item.bytes_received) && <div><dt>收到数据</dt><dd>{item.bytes_received.toLocaleString("zh-CN")} 字节</dd></div>}
    {whole(item.video_ready_state, 4) && <div><dt>播放器准备状态</dt><dd>{item.video_ready_state}</dd></div>}
    {whole(item.video_network_state, 3) && <div><dt>播放器网络状态</dt><dd>{item.video_network_state}</dd></div>}
    {whole(item.errno,4095) && <div><dt>系统错误码</dt><dd>{item.errno}</dd></div>}
    {originSummary(item).map((line,index)=><div key={index}><dt>重定向核验</dt><dd>{line}</dd></div>)}
  </dl></details>;
}

export function LiveDiagnosticsPanel({value, loading = false, error, onReload, onCopy}: LiveDiagnosticsPanelProps) {
  const attempts = orderedAttempts(value), latest = attempts[0];
  const explanation = latest && (failedStatuses.has(latest.status) || ["stopped", "expired", "cancelled", "ended", "completed"].includes(latest.status)) ? lastReason(latest) : undefined;
  const identity = attempts.map(attempt => safeId(attempt.id) || safeId(attempt.client_start_attempt_id) || "unknown").join(":");
  const currentIdentity = useRef(identity); currentIdentity.current = identity;
  const [copying, setCopying] = useState<string | null>(null);
  const [copyNotice, setCopyNotice] = useState<{identity: string; failed: boolean} | null>(null);
  async function copy() {
    if (!onCopy || copying === identity) return;
    const target = identity;
    setCopying(target); setCopyNotice(null);
    try { await onCopy(buildLiveDiagnosticsSummary(value)); if (currentIdentity.current === target) setCopyNotice({identity: target, failed: false}); }
    catch { if (currentIdentity.current === target) setCopyNotice({identity: target, failed: true}); }
    finally { setCopying(previous => previous === target ? null : previous); }
  }
  return <section className="card live-diagnostics" aria-label="陪跑连接记录">
    <div className="live-diagnostics-heading"><h3>陪跑连接记录</h3>{loading && <span role="status">正在读取记录…</span>}</div>
    {error && <p className="live-diagnostics-read-error" role="alert">连接记录暂未更新，已有记录保留。</p>}
    {latest ? <div className={`live-diagnostics-outcome${failedStatuses.has(latest.status) ? " is-failed" : ""}`} role="status">
      <strong>{attemptLabel(latest)}</strong><p>{outcome(latest)}</p>
      {explanation && <p>{explanation}</p>}
      {latest.first_error && <p>首个服务端异常：{reasonText(latest.first_error.reason_code) || "具体原因未确认"}</p>}
    </div> : <p className="live-diagnostics-note">{loading ? "正在核对最近的陪跑操作。" : value && value.schema_version !== 1 ? "记录格式暂无法识别，请刷新。" : "还没有可查看的操作记录。"}</p>}
    <div className="live-diagnostics-actions"><button type="button" className="btn btn-outline btn-sm" disabled={loading} onClick={onReload}>刷新记录</button>
      {onCopy && <button type="button" className="btn btn-ghost btn-sm" disabled={!attempts.length || copying === identity} onClick={() => void copy()}>{copying === identity ? "正在复制…" : "复制安全摘要"}</button>}
    </div>
    {copyNotice?.identity === identity && <p className="live-diagnostics-note" role="status">{copyNotice.failed ? "摘要未能复制，请重试。" : "安全摘要已复制。"}</p>}
    {!!attempts.length && <details className="live-diagnostics-history"><summary>最近操作 <span>{attempts.length} 次</span></summary>
      <p className="live-diagnostics-note">以下时间按本机时区显示；浏览器点击与服务端收到分别记录。</p>
      <ol className="live-diagnostics-attempts">{attempts.map((attempt, index) => <li key={`${safeId(attempt.id) || "attempt"}:${index}`}>
        <div className="live-diagnostics-attempt-heading"><h4>操作 {index + 1}</h4><strong>{own(statuses, attempt.status) || "状态待确认"}</strong></div>
        <p className="live-diagnostics-note">服务端收到：{time(attempt.server_received_at)}</p>
        <p className="live-diagnostics-note">{attempt.client_time_missing || timestamp(attempt.client_click_at) === undefined ? "浏览器点击时间未记录。" : `浏览器点击：${time(attempt.client_click_at)}`}</p>
        {whole(attempt.capture_epoch) && <p className="live-diagnostics-note">当前连接轮次：{attempt.capture_epoch}</p>}
        {attempt.first_error && <p className="live-diagnostics-note">首个服务端异常：{reasonText(attempt.first_error.reason_code) || "具体原因未确认"}（{time(attempt.first_error.server_at)}）</p>}
        {attempt.stopped_at && <p className="live-diagnostics-note">停止时间：{time(attempt.stopped_at)}；发起方：{own(initiators,attempt.stop_initiator || undefined) || "未确认"}</p>}
        {whole(attempt.omitted_count) && attempt.omitted_count > 0 && <p className="live-diagnostics-omitted">另有 {attempt.omitted_count} 条记录因数量限制未展示，当前记录不是完整过程。</p>}
        {orderedEvents(attempt).length ? <ol className="live-diagnostics-events" aria-label={`操作 ${index + 1} 时间线`}>{orderedEvents(attempt).map((item, eventIndex) => <li key={`${whole(item.seq) ? item.seq : eventIndex}:${eventIndex}`}>
          <div className="live-diagnostics-event-heading"><span>{item.origin === "client" ? "浏览器" : "服务端"} · {own(stages, item.stage) || "其他处理步骤"}</span><time>{time(item.origin === "client" && timestamp(item.client_at) !== undefined ? item.client_at : item.server_at)}</time></div>
          <p>{own(events, item.event) || "步骤状态已更新"}{own(statuses, item.status) ? ` · ${own(statuses, item.status)}` : ""}</p>
          {reasonText(item.reason_code) && <p className="live-diagnostics-note">{reasonText(item.reason_code)}</p>}
          <EventDetails item={item}/>
        </li>)}</ol> : <p className="live-diagnostics-note">此操作尚无步骤记录。</p>}
      </li>)}</ol>
    </details>}
  </section>;
}

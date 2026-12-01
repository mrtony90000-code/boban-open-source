import {speechUnavailable} from "./display";
import {usePhone} from "./usePhone";
import {publicText} from "./publicWording";
import {maintenanceNotice} from "./maintenanceNotice";
import {isLiveActive} from "./live-status";
import {StatusView} from "./StatusView";
import {useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode} from "react";
import {boardRankOf, emptyFeed, feedKinds, onlineNumberText, profileFor, recentEnters, reduceFeed, visibleItems, type FeedItem, type FeedState} from "./live-feed";
import {ContributionBoard, ViewerAvatar, ViewerBadges, ViewerCard} from "./viewer-info";
import {giftUnit} from "./display-text";
import {AdviceStyleSetting} from "./AdviceStyleSetting";
import "./live-workspace-layout.css";
import "./live-r2.css";
import "./live-stage.css";
import {createPortal} from "react-dom";
import {Icon} from "./design";
import {LiveVideo, type LivePlaybackIntent} from "./LiveVideo";
import {api, APIError, boundedSignal, workspaceEpoch, workspaceIdentity} from "./client";
import {startDoorbell, type DoorbellInfo, type DoorbellKind} from "./liveDoorbell";
import {type PreparationState} from "./preparation";
import {AdvicePanel, ADVICE_DENSITY_LABELS, ADVICE_PROTECT_SECONDS, useAdviceDisplay, type AdviceDensity, type AdviceState} from "./AdvicePanel";
import {useReplyFlow} from "./ReplyFlow";
import {FlavorContext, useFlavorSlot, type Flavor, type FlavorAction, type ToneAction} from "./FlavorRewrite";
import type {FlowCard} from "./reply-flow";
import {pkStatus, type LivePk} from "./livePk";
import {hasSummary, LiveSummaryPanel, OpenQuestionsPanel, shownSpeechTag, SpeakerTag, speakerTagFor, SpeechTag, speechTagFor, type TranscriptSpeaker, type ViewerMessage, liveQuestions, type HeardLine} from "./LiveSummaryPanel";
import type {LiveDiagnosticsView, LiveDiagnosticAttempt} from "./live-diagnostics-types";
import {LiveDiagnosticQueue, type ClientDiagnostic} from "./live-diagnostic-queue";
import {GateHint} from "./GateHint";
import {basisTag, lightStates, noticeParts, SERVICE_DOWN_NOTICE, useChannelDetail, useChannelNotice} from "./live-channels";
import {LiveSignalLights} from "./LiveSignalLights";
import {ErrorNotice} from "./ErrorNotice";
import {stickyNotices, toNotice, type Notice} from "./notice";
import {LiveLimitPanel} from "./LiveLimitPanel";
import {giftCoverageLabel, SERVICE_DOWN_MS, sessionName, SPEECH_FRESH_MS, UNDO_AUTO_START_MS} from "./liveRoomR3";
import "./live-room-r3.css";
import {BottomSheetGestures} from "./sheetGestures";
import "./live-ux-1111.css";
import "./live-layout-1111.css";
import {useScreenAwake} from "./useScreenAwake";
import {useBigFollow} from "./useBigFollow";
import {useLiveNight} from "./useLiveNight";
import "./live-night.css";
import {ReconnectFeedback, useReconnectFeedback} from "./ReconnectFeedback";

type Connection = {status?: string; message?: string; reason?: string; gap?: boolean; last_received_at?: string};
type Room = {id?: string; room_id?: string; web_rid?: string; url?: string; title?: string; owner_nickname?: string; owner_id?: string; live?: boolean; status?: string};
type OnlineAverage = {value?: number | null; text?: string | null; stable?: boolean};
type Online = {value?: number | null; text?: string; raw?: string | number; approximate?: boolean; observed_at?: string; source?: string; stale?: boolean};
export type LiveSession = {
 id: string; account_id: string; status: string; profile_draft?: boolean; profile_pending?: boolean; profile_job_running?: boolean; profile_job_remaining_seconds?: number | null; profile_upgraded_at?: string | null; profile_upgraded_from?: string | null; profile_live_drafts?: number; stop_reason?: string; start_attempt_id?: string;
 /** L-3 / B-4 (线 3a): sound state from "was there a transcript in the last fresh_seconds". */
 audio_status?: {state?: "receiving" | "waiting" | "silent" | "off"; last_transcript_at?: string | null; fresh_seconds?: number; cause?: "pull" | "recognition" | "no_audio" | null} | null;
 /** 线 3a: the login used for this room; "expired" must be told plainly. */
 login?: {state?: "valid" | "expired" | "unchecked" | "none"; checked_at?: string | null; source?: "own" | "workspace" | "shared" | null; message?: string} | null;
 /** B-5 lite polling: these big fields are left out when unchanged (static_omitted). */
 profile_snapshot?: unknown; profile_draft_snapshot?: unknown; static_omitted?: boolean; epoch?: number; started_at?: string; stopped_at?: string; continuous?: boolean; duration_seconds?: number | null; deadline_at?: string | null;
 room?: Room; connections?: Record<string, Connection>; media_available?: boolean; /** sound only, no picture this capture */ picture_unavailable?: boolean; media_degraded?: {reason?: string; since?: string; retries?: number; next_retry_at?: string | null; message?: string; audio?: string} | null; media_url?: string; direct_play?: boolean; route_base?: string; view_token?: string; media_token?: string; /** 这一场有门铃可听 */ doorbell?: boolean; online?: Online; online_average?: OnlineAverage | null; pk?: LivePk | null;
 capabilities?: Record<string, {status?: string; message?: string; reason?: string; detail?: string}>; message?: string;
  /** C (batch 4): author_id → role for the whole session (a 迎宾号 is only recognised from its third greeting). */
  viewer_roles?: Record<string, string> | null;
 /** set when 「继续陪跑」 carried the plan clock on from the previous session. */ plan_started_at?: string; plan_snapshot?: {segments?: {role?: string; title: string; minutes: number}[]}; counts?: Record<string, number>;
};
export type LiveEvent = {id?: string; seq: number; kind: string; nickname?: string; text?: string; received_at?: string; source_at?: string; epoch?: number; author_id?: string; action?: number | string; metrics?: {likes_increment?: number | null} | null; gift_id?: number | string; gift_name?: string; repeat_count?: number | string; group_count?: number | string; repeat_end?: number | string; gift_count?: number | string; gift_diamonds?: number | null; gift_name_source?: string; fanclub_action?: string; fanclub_level?: number;
 /** verified viewer facts; stats events carry the top-3 board (see live-feed.ts / viewer-data.ts). */
 pay_grade?: number; badge_validation?: string; fanclub_name?: string; avatar_url?: string; display_id?: string; sec_uid?: string; gender?: string; follower_count?: number; top_viewers?: unknown};
export type Speech = {id?: string; piece_id: string; revision: number; text: string; is_final: boolean; start_ms?: number; end_ms?: number; received_at?: string; epoch?: number; kind?: string; reason?: string; speaker?: TranscriptSpeaker; pk_state?: string | null; pk_phase?: string | null};
type OperatorAction = {action_id: string} & ({kind: "priority"; event_seq: number} | {kind: "feedback"; advice_id: string; value: "used" | "unsuitable"; /** auto = 页面用转写判定「主播已念」。 */ origin?: "button" | "auto"} | {kind: "phase"; phase_index: number} | {kind: "density"; density: AdviceDensity} | FlavorAction | ToneAction);
type OperatorState = {actions?: unknown[]; total_count?: number; omitted_count?: number; phase?: {index: number; role?: string; title: string} | null; /** B12: when that segment was picked. */ phase_at?: string | null; feedback_by_advice?: Record<string, "used" | "unsuitable">; /** B17: 「auto」 = taken as read from the transcript. */ feedback_origin_by_advice?: Record<string, "button" | "auto">; priority_event_seq?: number | null; density?: AdviceDensity | null; /** 本场味道（null = 默认）。 */ flavor?: Flavor | null; flavor_source?: "tap" | "carried" | "reset" | null};
type Snapshot = {/** B-5 */ transcripts_delta?: boolean; static_rev?: string; static_omitted?: boolean; advice_rev?: string; advice_omitted?: boolean; /** L-6 (R3): the server's clock when it answered; the page timer counts on server time. */ server_now?: string; start_attempt?:{server_attempt_id:string;client_start_attempt_id?:string}; session: LiveSession | null; preparation?: PreparationState; events?: LiveEvent[]; transcripts?: Speech[]; cursor?: number; enabled?: boolean; asr_available?: boolean; asr_unavailable_reason?: string | null; advice?: AdviceState | null; /** 回复卡列表（按 reply_after 增量）。 */ reply_cards?: {version?: number; cards?: FlowCard[]; delta?: boolean}; operator_state?: OperatorState; operator_receipt?: {action_id?: string}};
type Resolution = {live?: boolean; status?: string; room?: Room; online?: Online | null; capabilities?: LiveSession["capabilities"]; message?: string};
type Account = {id: string; nickname: string; platform: string; mode?: string};
type Props = {account: Account; /** L-8 (R3): 「去看看」 another account's running session. */ onOpenAccount?: (accountId: string) => void; plan?: {segments?: {role?: string; title: string; minutes: number}[]}; readySessionId?: string; onSession?: (session: LiveSession | null) => void; onBusy?: (busy: boolean) => void; onOpenReview?: (sessionId: string) => void; onOpenPreparation?: () => void; headerActionsTarget?: HTMLElement | null; visible?: boolean; interactionBlocked?: boolean; isInteractionBlocked?: () => boolean; draftProfileAllowed?: boolean; pendingProfileAllowed?: boolean; onOpenProfile?: () => void; onOpenConnection?: () => void;
 /** G7: 「今晚」上点了「开始陪跑」——每个新编号开始一次（直播中能自动就自动），用掉后告诉外面清掉。 */
 startRequest?: number; onStartRequestHandled?: () => void;
 /** 系统帮找的体验账号（功能和自己的账号一样）；「?」小圆点；还没开播时「让系统帮我找一个正在开播的主播」。 */
 trial?: boolean; infoDot?: (tip: string) => ReactNode; onTryOthers?: () => void;
 /** 系统帮找的账号停止后，提示条里不挡路的小入口「添加我自己的账号」。 */
 onConnectOwn?: () => void;
 /** mobile-fit：手机上陪跑中隐藏了 App 底部导航，左上角「‹」回首页（陪跑不停）。 */
 onBackHome?: () => void};

const windowReasons = new Set(["live_window_time_limit", "live_window_byte_limit"]);
export {isLiveActive};
const stateLabels: Record<string, string> = {idle: "尚未开始", starting: "正在连接", connecting: "正在连接", running: "陪跑中", reconnecting: "正在重连", stopping: "正在停止", stopped: "已停止", completed: "已停止", ended: "已停止", expired: "已停止（到时）", interrupted: "已停止（中断）", failed: "连接失败", connected: "已连接", receiving: "已连接", available: "可用", unavailable: "暂不可用", not_connected: "待接入", not_integrated: "待接入", unsupported: "待接入", waiting: "等待数据", pending: "等待连接", disabled: "未开启", degraded: "连接受限"};
const label = (status?: string) => stateLabels[status || ""] || "状态待确认";
const clock = (value?: string) => value ? new Date(value).toLocaleTimeString("zh-CN", {hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit"}) : "时间未提供";
/** L-6 (R3): `now` is the server's clock (page clock + offset measured from server_now). */
const elapsed = (session: LiveSession | null, now: number) => {
 if (!session?.started_at) return "00:00";
 const seconds = Math.max(0, Math.floor(((session.stopped_at ? Date.parse(session.stopped_at) : now) - Date.parse(session.started_at)) / 1000));
 return `${Math.floor(seconds / 60).toString().padStart(2, "0")}:${(seconds % 60).toString().padStart(2, "0")}`;
};
/** B12: which segment of tonight's plan the clock is in (by the planned minutes). */
export function autoPhaseIndex(segments: {minutes: number}[] | undefined, startedAt: string | undefined, now: number): number | null {
 if (!segments?.length || !startedAt) return null;
 const started = Date.parse(startedAt);
 if (!Number.isFinite(started)) return null;
 let minutes = Math.max(0, (now - started) / 60_000);
 for (let index = 0; index < segments.length; index++) {
  const length = Number(segments[index].minutes);
  if (!Number.isFinite(length) || length <= 0) continue;
  if (minutes < length) return index;
  minutes -= length;
 }
 return segments.length - 1;
}
/** 「优先回应」 is an operator tool; the streamer's view hides it by default. */
const SHOW_OPERATOR_TOOLS = false;
const metricText = (metric?: {value?: number | null; text?: string | null} | null) => {
 if (typeof metric?.value === "number" && (!Number.isFinite(metric.value) || metric.value < 0)) return "—";
 if (typeof metric?.text === "string" && metric.text.trim() && metric.text.trim() !== "未提供") {
  const text = metric.text.trim(), numeric = Number(text);
  if (/^[+-]?(?:NaN|Infinity)$/i.test(text) || (!Number.isNaN(numeric) && (!Number.isFinite(numeric) || numeric < 0))) return "—";
  return metric.text;
 }
 return typeof metric?.value === "number" && Number.isFinite(metric.value) && metric.value >= 0 ? String(metric.value) : "—";
};
export const STOP_CONFIRM_MS = 3_000;
/** 到两小时前多久提示。 */
export const PROTECTION_WARN_MS = 5 * 60_000;
/** B5: the server no longer knows this session for this page (another workspace / worker holds it). */
const LOST_CODES = new Set(["live_not_found", "live_worker_not_holder"]);
/** K4: a second click counts once it is at least this far from the first (one physical double-click does not stop). */
export const STOP_SECOND_CLICK_MS = 150;
/** mobile-fit：建议卡字号（0–3）记在这台设备上。 */
export const ADVICE_SCALE_KEY = "boban.live.adviceScale";
/** 电脑上的建议字号（卡片右上角 A−/A+，也管「值得回的弹幕」列表）也记住，和手机分开记（两边字号档位不一样大）。 */
export const ADVICE_SCALE_DESKTOP_KEY = "boban.live.adviceScale.desktop";
const readScale = (key: string) => {try {const raw = localStorage.getItem(key), value = Number(raw); return raw !== null && raw.trim() !== "" && Number.isInteger(value) && value >= 0 && value <= 3 ? value : 1;} catch {return 1;}};
/** 互动栏、转写栏的 A+ 也记在这台设备上（原来每次进页回到小字）。值 "1" 或 "1.25"。 */
export const FEED_FONT_KEY = "boban.live.feedFont";
export const SPEECH_FONT_KEY = "boban.live.speechFont";
const readFont = (key: string) => {try {return localStorage.getItem(key) === "1.25" ? 1.25 : 1;} catch {return 1;}};
const useStoredFont = (key: string) => {
 const [value, setValue] = useState(() => readFont(key));
 const toggle = () => {const next = value === 1 ? 1.25 : 1; setValue(next); try {localStorage.setItem(key, String(next));} catch { /* 记不住只影响下次打开 */ }};
 return [value, toggle] as const;
};
/** mobile-fit：手机上陪跑画面小窗的打开/收起和左右位置。 */
export const LIVE_PIP_KEY = "boban.live.pip";
/** 小窗不能盖住的东西：建议主句、「为什么这样说」、用上了 / 不合适、最近 N 条（含回复流的置顶句）。 */
const PIP_AVOID = [".fb button", ".advice-text", ".advice-why", ".advice-recent-toggle", ".flow-pin-say"].map(item => `.live-workspace .advice-stage ${item}`).join(", ");
/** 屏幕高度低于这个值（手机横屏）时，小窗默认收起。 */
export const PIP_MIN_SCREEN_H = 480;
/** 横屏而且很矮才算（竖屏弹出键盘时 innerHeight 也会变小，不算）。 */
function isShortLandscape() {
 if (typeof window === "undefined") return false;
 const landscape = typeof window.matchMedia === "function" ? window.matchMedia("(orientation: landscape)").matches : window.innerWidth > window.innerHeight;
 return landscape && window.innerHeight < PIP_MIN_SCREEN_H;
}
function readPip(): {open: boolean; side: "left" | "right"} {
 try {const value = JSON.parse(localStorage.getItem(LIVE_PIP_KEY) || "null"); if (value && typeof value.open === "boolean" && (value.side === "left" || value.side === "right")) return value;} catch { /* 读不到就用默认 */ }
 return {open: true, side: "right"};
}
/** G1 phone: the drawer folds away for a new line only after this long without being touched. */
export const DRAWER_IDLE_MS = 8_000;
/** K4: 3364 → 3,364 (digits only; 1.2万 and — stay as they are). */
export const groupDigits = (text: string) => /^\d{4,}$/.test(text) ? Number(text).toLocaleString("en-US") : text;
export const LONG_PRESS_MS = 500;
function storedDensity(key: string): boolean {
 try { return !!localStorage.getItem(key); } catch { return false; }
}
function readDensity(key: string): AdviceDensity {
 try { const value = localStorage.getItem(key); return value === "more" || value === "less" ? value : "standard"; } catch { return "standard"; }
}
const roleLabels: Record<string, string> = {insider: "自己人", greeter: "迎宾", admin: "场控"};
const speechKey = (speech: Speech) => `${speech.epoch || 0}:${speech.piece_id || speech.id}`;

type ScrollAnchor = {points: {key: string; offset: number}[]; scrollTop: number};
function captureAnchor(node: HTMLDivElement | null): ScrollAnchor | null {
 if (!node) return null;
 const top = node.getBoundingClientRect().top;
 return {scrollTop: node.scrollTop, points: [...node.querySelectorAll<HTMLElement>("[data-scroll-key]")].filter(item => item.getBoundingClientRect().bottom >= top && item.getBoundingClientRect().top <= top + node.clientHeight).map(item => ({key: item.dataset.scrollKey!, offset: item.getBoundingClientRect().top - top}))};
}
function restoreAnchor(node: HTMLDivElement | null, anchor: ScrollAnchor | null): boolean {
 if (!node || !anchor) return false;
 const children = [...node.querySelectorAll<HTMLElement>("[data-scroll-key]")];
 for (const point of anchor.points) {
  const item = children.find(child => child.dataset.scrollKey === point.key);
  if (item) {node.scrollTop += item.getBoundingClientRect().top - node.getBoundingClientRect().top - point.offset; return false;}
 }
 node.scrollTop = anchor.points.length ? 0 : anchor.scrollTop;
 return anchor.points.length > 0;
}

/** 第二阶段第 3 步: a direct poll that takes longer than this is asked of the controller instead. */
export const DIRECT_POLL_MS = 4_000;
/** 门铃读完仍落后时再读一次的间隔；门铃读过之后这么久内的定时轮询跳过。 */
export const DOORBELL_RECHECK_MS = 300, DOORBELL_TICK_SKIP_MS = 700;
/* 问中控的那次轮询也要有上限。网络半断（请求发出去一直不回）时，
   原来这次请求会挂到浏览器自己判失败（可能几分钟），这期间轮询停住、主卡不换。超时后按普通「暂时连不上」处理，
   1.5 秒后的下一轮自动再问，不打扰主播。 */
export const CONTROLLER_POLL_MS = 8_000;
/** 开播前不勾「实时建议」时，白话说清楚关了以后什么停、什么照常、还消不消耗。 */
export const ADVICE_OFF_NOTE = "不开实时建议：这场只陪跑、收弹幕、转文字，不做实时 AI 分析，也不消耗这部分用量。";
/** 语音转文字也关了时不说「转文字」。 */
export const ADVICE_OFF_NOTE_NO_ASR = "不开实时建议：这场只陪跑、收弹幕，不做实时 AI 分析，也不消耗这部分用量。";
/** A page poll to the controller, cut off after CONTROLLER_POLL_MS. Our own time-out reads as 「暂时连不上」 (outcome
 * unknown), not as the 「资料刚被换过」 that api() gives any aborted request; a workspace answer passes through. */
export async function controllerPoll<T = Snapshot>(path: string): Promise<T> {
 const signal = boundedSignal(CONTROLLER_POLL_MS);
 try { return await api<T>(path, "GET", undefined, {signal}); }
 catch (cause) {
  if (signal.aborted && !(cause instanceof APIError && cause.workspaceAnswer)) throw new APIError("暂时连不上服务，正在自动重试。", "network_unavailable", undefined, "unknown");
  throw cause;
 }
}
/** 第二阶段第 3 步: the worker that runs this session, when the server offers a direct route. */
export function directRoute(session: Pick<LiveSession, "route_base" | "view_token"> | null | undefined): {base: string; token: string} | null {
 const match = /^\/api\/entertainment(\/live\/w\/w[1-8])$/.exec(session?.route_base || "");
 return match && session?.view_token ? {base: match[1], token: session.view_token} : null;
}
export function internalMediaURL(session: LiveSession | null, pinned?: {base: string; token: string}): string | undefined {
 if (!session?.media_url) return undefined;
 try {
  const url = new URL(session.media_url, window.location.origin);
  url.searchParams.set("workspace_epoch", String(workspaceEpoch()));
  if (url.origin !== window.location.origin || !url.pathname.startsWith(`/api/entertainment/live/${encodeURIComponent(session.id)}/media/`)) return undefined;
  if (!pinned) return url.pathname + url.search;
  url.searchParams.set("vt", pinned.token);
  return `/api/entertainment${pinned.base}${url.pathname.slice("/api/entertainment/live".length)}${url.search}`;
 } catch { return undefined; }
}

// The player lives in LiveVideo.tsx (window-renewal recovery); re-exported for existing imports.
export {LiveVideo, type LivePlaybackIntent} from "./LiveVideo";

type GiftRun = {key: string; count: number; viewers: number; diamonds: number; first?: string; last?: string};
/** G1: consecutive gifts whose sender the platform did not name read as one line (「收到礼物 6 次 · 3 位观众」),
    instead of the same 「观众（平台未给昵称）」 row again and again. Named gifts and everything else stay as they are. */
export function groupGiftRuns(items: FeedItem[], keepSeparate: (item: FeedItem) => boolean = () => false): ({run: GiftRun; item?: undefined} | {run?: undefined; item: FeedItem})[] {
 const out: ({run: GiftRun; item?: undefined} | {run?: undefined; item: FeedItem})[] = [];
 let run: (GiftRun & {authors: Set<string>}) | null = null, members = 0;
 const close = () => {if (!run) return; if (members === 1) out.push({item: lastMember!}); else {const {authors: _a, ...rest} = run; out.push({run: rest});} run = null; members = 0;};
 let lastMember: FeedItem | null = null;
 for (const item of items) {
  if (item.kind === "gift" && !item.nickname && !keepSeparate(item)) {
   // The merged line keeps the first gift's key, so it does not remount when the second gift arrives.
   if (!run) run = {key: item.key, count: 0, viewers: 0, diamonds: 0, first: item.received_at, authors: new Set()};
   run.count += 1; run.last = item.received_at; members++; lastMember = item;
   if (item.author || item.uid) run.authors.add(String(item.author || item.uid)); run.viewers = run.authors.size;
   if (typeof item.value === "number") run.diamonds += item.value;
   continue;
  }
  close(); out.push({item});
 }
 close();
 return out;
}

/** A final piece replaces its provisional revision; older polls cannot put it back. */
export function mergeSpeech(previous: Speech[], incoming: Speech[]): Speech[] {
 const merged = new Map(previous.map(item => [speechKey(item), item]));
 for (const item of incoming) {
  const old = merged.get(speechKey(item));
  if (!old || (!old.is_final && item.is_final) || (old.is_final === item.is_final && item.revision >= old.revision)) merged.set(speechKey(item), {...item, text: item.text ?? old?.text ?? ""});
 }
 return [...merged.values()].sort((a, b) => (a.epoch || 0) - (b.epoch || 0) || (a.start_ms || 0) - (b.start_ms || 0)).slice(-200);
}

/** G9：把元素里正在跑的一次性 CSS 动画跳到结尾（不支持 getAnimations 的环境什么都不做）。 */
export function finishEntranceAnimations(root: Element | null) {
 const animations = (root as (Element & {getAnimations?: (options?: {subtree?: boolean}) => Animation[]}) | null)?.getAnimations?.({subtree: true}) || [];
 for (const animation of animations) {
  try {
   if (animation.effect?.getComputedTiming().iterations !== Infinity) animation.finish();
  } catch { /* 结束不了的就让它自己播完 */ }
 }
}

export function LiveRoom({account, onOpenAccount, plan, readySessionId, onSession, onBusy, onOpenReview, onOpenPreparation, headerActionsTarget, visible = true, interactionBlocked = false, isInteractionBlocked, draftProfileAllowed = false, pendingProfileAllowed = false, onOpenProfile, onOpenConnection, startRequest, onStartRequestHandled, trial = false, infoDot, onTryOthers, onConnectOwn, onBackHome}: Props) {
 const [session, setSession] = useState<LiveSession | null>(null);
 const [resolution, setResolution] = useState<Resolution | null>(null);
 const [feedState, setFeedState] = useState<FeedState>(emptyFeed);
 const [showEnters, setShowEnters] = useState(false), [chatOnly, setChatOnly] = useState(false);
 const events = useMemo(() => visibleItems(feedState, {showEnters, chatOnly}), [feedState, showEnters, chatOnly]);
 // G9：从别的页回来时（外层 hidden 去掉），浏览器会把每张建议卡、每条弹幕的入场动画从透明重放一遍，
 // 手机忙时整页先发灰好几秒。回来的这一下把这些一次性动画直接跳到结尾；循环动画（呼吸灯、转圈）不动。
 const rootRef = useRef<HTMLDivElement>(null), shownBefore = useRef(visible);
 useLayoutEffect(() => {
  const back = visible && !shownBefore.current;
  shownBefore.current = visible;
  if (back) finishEntranceAnimations(rootRef.current);
 }, [visible]);
 const questionAnchorNames = useMemo(() => [account.nickname], [account.nickname]);
 const chatMessages = useMemo<ViewerMessage[]>(() => feedState.items.filter(item => item.kind === "chat").map(item => ({nickname: item.nickname, text: item.text, received_at: item.received_at, seq: item.event_seq ?? item.seq, masked: item.masked})), [feedState.items]);
 const knownRows = useRef(new Set<string>()), knownView = useRef("");
 const changeFeedView = (change: () => void) => {scrollAnchors.current.events = null; setEventsClipped(false); change();};
 const [speech, setSpeech] = useState<Speech[]>([]);
 const [localBusy, setBusy] = useState(false);
 const busy = localBusy || interactionBlocked;
 const blockedRef = useRef(interactionBlocked), guardRef = useRef(isInteractionBlocked);
 blockedRef.current = interactionBlocked; guardRef.current = isInteractionBlocked;
 const blocked = () => blockedRef.current || !!guardRef.current?.();
 const [loading, setLoading] = useState(true);
 const [enabled, setEnabled] = useState<boolean | null>(null);
 const [error, setError] = useState("");
 const [readError, setReadError] = useState<Notice | null>(null);
 const [errorCause, setErrorCause] = useState<unknown>(null);
 const readNotices = useRef(stickyNotices());
 const [preparation, setPreparation] = useState<PreparationState>();
 const [preparationIssue, setPreparationIssue] = useState(false);
 const [now, setNow] = useState(Date.now());
 const [asrEnabled, setAsrEnabled] = useState(true);
 const [asrAvailable, setAsrAvailable] = useState<boolean | null>(null);
 const [, setAsrUnavailableReason] = useState("");
 const [adviceEnabled, setAdviceEnabled] = useState(true);
  // C2: 建议 多 / 标准 / 少, remembered per account in this browser (default 标准).
  const densityKey = `boban.live.adviceDensity.${account.id}`;
  const [density, setDensityState] = useState<AdviceDensity>(() => readDensity(densityKey));
  useEffect(() => setDensityState(readDensity(densityKey)), [densityKey]);
  const [densityNotice, setDensityNotice] = useState("");
  // ③ (R3): who is watching — the streamer (default) or a tester / operator; remembered per account.
  const staticRev = useRef<string | null>(null), adviceRev = useRef<string | null>(null);
  // L-6 (R3): server clock minus this page's clock, from the latest snapshot's server_now (0 until known).
  const clockOffset = useRef(0);
  const serverNow = () => Date.now() + clockOffset.current;
  // L-3 / B-4 (R3): when this page last saw a new transcript line arrive (not the first load of old lines).
  const lastSpeechAt = useRef(0), lastHeardHerAt = useRef(0), speechBaseline = useRef(true);
  // L-3 (R3): since when the page's own reads have been failing.
  const readErrorSince = useRef<number | null>(null), readErrorReach = useRef(false);
  // L-5 (R3): the player reports frames / stalls; a black picture never shows a green 画面 light.
  const [playerStalled, setPlayerStalled] = useState(false), [videoRemount, setVideoRemount] = useState(0);
  // L-7 (R3): a start that came from a one-tap entry (首页 / 向导) can be undone with 「先不开始」.
  const autoStart = useRef<{at: number; session?: string} | null>(null), cancelStart = useRef(false);
  const [cancelledSession, setCancelledSession] = useState<string | null>(null), [cancelPending, setCancelPending] = useState(false);
  // L-1 (R3): extra notices fold behind 「还有 N 条」 so the slot keeps one height.
  const [slotOpen, setSlotOpen] = useState(false);
  // B3: the first click on 停止陪跑 only arms it; a second click within 3 seconds stops.
  // B5: a control call answered 「没有这个场次」 — this page no longer controls the session it shows.
 const [lostSession, setLostSession] = useState<{id: string; code: string} | null>(null);
 const [stopArmed, setStopArmed] = useState(false); const stopArmedAt = useRef(0); const [stopRequested, setStopRequested] = useState<string | null>(null);
  useEffect(() => { if (!stopArmed) return; const timer = window.setTimeout(() => setStopArmed(false), STOP_CONFIRM_MS); return () => window.clearTimeout(timer); }, [stopArmed]);
  // T4: viewers the streamer marked 自己人 (author ids), mirrored locally so the mark shows at once.
  const [insiders, setInsiders] = useState<Record<string, boolean>>({});
  const [markMenu, setMarkMenu] = useState<{key: string; author: string; nickname?: string} | null>(null);
  /** the viewer whose profile card is open (a feed row or a board entry). */
  const [viewerCard, setViewerCard] = useState<{author?: string; nickname?: string | null; masked?: boolean; info?: FeedItem["info"]} | null>(null);
  const [markNotice, setMarkNotice] = useState("");
  const pressTimer = useRef<number | null>(null), pressStart = useRef<{x: number; y: number} | null>(null), pressFired = useRef(false), pressReleasedAt = useRef(0);
 useEffect(() => {if (!localBusy) setStopRequested(null);}, [localBusy]);
 // H2: on phones a folded picture is not mounted, so it does not keep streaming.
 const narrow = usePhone();
 // B3 / G7: 「大字跟随」 — off by default on a computer, on for a phone held sideways.
 const [bigFollow, setBigFollow] = useBigFollow();
 // 夜间模式 follows the system on this page while it is in view; 「总是浅色」 is kept on this device.
 const [appearance, setAppearance] = useLiveNight(visible);
 // G2: on tablet widths (761–1099) the top bar has no room for the lights; they get a slim row in the page.
 const [tablet, setTablet] = useState(() => typeof window.matchMedia === "function" && window.matchMedia("(min-width: 761px) and (max-width: 1099px)").matches);
 useEffect(() => {if (typeof window.matchMedia !== "function") return; const query = window.matchMedia("(min-width: 761px) and (max-width: 1099px)"); const change = () => setTablet(query.matches); query.addEventListener?.("change", change); return () => query.removeEventListener?.("change", change);}, []);
 // G1: the right column's tabs — 互动 / 问题 / 总结 / 转写.
 const [sideTab, setSideTab] = useState<"events" | "questions" | "summary" | "transcript">("events");
 // G1 phone: the tabs are a drawer at the bottom; it opens on a tab tap and closes on a second tap of the same tab.
 const [sheetOpen, setSheetOpen] = useState(false);
 // mobile-fit：手机上字号、放大阅读、陪跑设置、停止陪跑都收进顶部「⋯」；字号在这台设备上记住。
 const [moreOpen, setMoreOpen] = useState(false), [readRequest, setReadRequest] = useState(0);
 const scaleKey = narrow ? ADVICE_SCALE_KEY : ADVICE_SCALE_DESKTOP_KEY;
 const [scaleByKey, setScaleByKey] = useState<Record<string, number>>(() => ({[ADVICE_SCALE_KEY]: readScale(ADVICE_SCALE_KEY), [ADVICE_SCALE_DESKTOP_KEY]: readScale(ADVICE_SCALE_DESKTOP_KEY)}));
 const adviceScale = scaleByKey[scaleKey] ?? 1;
 useEffect(() => {
  if (!moreOpen) return;
  const key = (event: KeyboardEvent) => {if (event.key === "Escape") {setMoreOpen(false); moreTrigger.current?.focus();}};
  document.addEventListener("keydown", key);
  return () => document.removeEventListener("keydown", key);
 }, [moreOpen]);
 const changeAdviceScale = (value: number) => {const next = Math.max(0, Math.min(3, value)); setScaleByKey(previous => ({...previous, [scaleKey]: next})); try {localStorage.setItem(scaleKey, String(next));} catch { /* 记不住只影响下次打开 */ }};
 // G1 phone: the assistant entry lives in the drawer's tab strip instead of floating over the stage.
 // While the assistant is open its launcher is unmounted; the open panel still counts, so 「助理」 stays put.
 const hasAssistant = narrow && typeof document !== "undefined" && !!document.querySelector(".ast-launcher, #ast-panel");
 const assistantButton = useRef<HTMLButtonElement | null>(null);
 const [advice, setAdvice] = useState<AdviceState | null>(null);
 // B15: what she said, for 「已回」 by itself; song lines are not her answering anyone.
 const heardLines = useMemo<HeardLine[]>(() => speech.filter(item => item.text?.trim()).map(item => ({text: item.text, received_at: item.received_at, speaker: item.speaker, lyric: speechTagFor(advice, item.id) === "唱歌歌词"})), [speech, advice]);
 // 后端的回复卡列表；null = 后端没有这个功能（舞台照旧单卡）。
 const [replyCards, setReplyCards] = useState<FlowCard[] | null>(null);
 const replyVersion = useRef(0);
 // 门铃（liveDoorbell.ts）。readNow = 立即拉一次轮询接口；adviceVersion = 页面已有的建议版本。
 const readNow = useRef<(() => void) | null>(null), adviceVersion = useRef(0);
 const [following, setFollowing] = useState(true);
 const [unseen, setUnseen] = useState(0);
 const [fontSize, toggleFontSize] = useStoredFont(FEED_FONT_KEY);
 const [speechFollowing, setSpeechFollowing] = useState(true);
 const [speechUnseen, setSpeechUnseen] = useState(0);
 const [speechFontSize, toggleSpeechFontSize] = useStoredFont(SPEECH_FONT_KEY);
 const seenSpeech = useRef(new Map<string, string>());
 const speechReadingAnchor = useRef<ScrollAnchor | null>(null);
 const scrollAnchors = useRef<{events: ScrollAnchor | null; speech: ScrollAnchor | null}>({events: null, speech: null});
 const readerState = useRef({events: true, speech: true});
 const [eventsClipped, setEventsClipped] = useState(false), [speechClipped, setSpeechClipped] = useState(false);
 const restoredScroll = useRef<{events: number | null; speech: number | null}>({events: null, speech: null});
 const speechReadingTrigger = useRef<HTMLElement | null>(null);
 const [settingsOpen, setSettingsOpen] = useState(false);
 const settingsTrigger = useRef<HTMLButtonElement | null>(null);
 const moreTrigger = useRef<HTMLButtonElement | null>(null);
 // 手机上没有顶部「设置」按钮，关掉设置后焦点回到「⋯」。
 const closeSettings = () => {setSettingsOpen(false); (settingsTrigger.current || moreTrigger.current)?.focus();};
 const closeMore = () => {setMoreOpen(false); moreTrigger.current?.focus();};
 const moreSheet = useRef<HTMLElement | null>(null);
 const [phaseOpen, setPhaseOpen] = useState(false);
 const [expandedSpeech, setExpandedSpeech] = useState<Speech[] | null>(null);
 // H2: on phones the picture starts folded to one line (展开画面); desktop always shows it.
 const [videoOpen, setVideoOpen] = useState(false);
 // mobile-fit：手机上陪跑中，直播画面默认打开，做成竖版悬浮小窗，吸附在左下或右下角（不盖建议卡）；
 // 可以收起成边上的「直播画面」小标签。打开/收起和左右位置记在这台设备上。
 const [pip, setPip] = useState<{open: boolean; side: "left" | "right"}>(readPip);
 const changePip = (next: {open: boolean; side: "left" | "right"}) => {setPip(next); try {localStorage.setItem(LIVE_PIP_KEY, JSON.stringify(next));} catch { /* 记不住只影响下次打开 */ }};
 const pipDrag = useRef<{id: number; x: number; moved: boolean} | null>(null);
 const [pipShift, setPipShift] = useState(0);
 const pipRef = useRef<HTMLElement | null>(null);
 // 小窗自动避让：盖到建议卡的字或「用上了 / 不合适」时先换到另一边，两边都会盖到就暂时藏起来；不改主播记住的位置。
 const [pipDodge, setPipDodge] = useState<"none" | "swap" | "hide">("none");
 // 横屏（屏幕很矮）时小窗自动收起成小标签；主播点开后本次横屏里保持打开。
 const [shortScreen, setShortScreen] = useState(isShortLandscape);
 const [shortOpened, setShortOpened] = useState(false);
 const [mediaError, setMediaError] = useState(false), [firstFrame, setFirstFrame] = useState(false);
 const [localAttempt,setLocalAttempt] = useState<LiveDiagnosticAttempt|null>(null);
 // The session owns this intent so a new capture epoch or temporary media gap cannot resume a user pause.
 const playbackIntent = useRef<LivePlaybackIntent>({paused: false});
 const diagnosticQueue = useRef<LiveDiagnosticQueue|null>(null), diagnosticBound = useRef<string|null>(null);
 const pendingStart = useRef<{clientId:string;queue:LiveDiagnosticQueue;accountId:string;epoch:number;workspaceId:string|undefined;generation:number}|null>(null);
 const diagnosticEpoch = workspaceEpoch(), diagnosticWorkspace = workspaceIdentity();
 const [operatorState, setOperatorState] = useState<OperatorState | null>(null);
 const [operatorNotice, setOperatorNotice] = useState("");
 const [operatorNoticeKind, setOperatorNoticeKind] = useState<OperatorAction["kind"]>();
 const pendingOperators = useRef(new Map<string, OperatorAction>());
 const generation = useRef(0), mutationVersion = useRef(0), accountRef = useRef(account.id), sessionRef = useRef<LiveSession | null>(null), cursor = useRef(0), mutating = useRef(false);
 // 第二阶段第 3 步: polls skipped on the worker's direct route after it failed (the next ones go
 // through the controller, which also hands out the current route); the picture keeps the first
 // media token of a route so its address does not change under the player.
 const directSkip = useRef(0), mediaRoutes = useRef<{sid: string; base: string; token: string} | null>(null);
 const feed = useRef<HTMLDivElement>(null), transcript = useRef<HTMLDivElement>(null), lastEventSeq = useRef(0);
 const onSessionRef = useRef(onSession), onBusyRef = useRef(onBusy);
 onSessionRef.current = onSession; onBusyRef.current = onBusy; accountRef.current = account.id;
 const active = isLiveActive(session);
 // G12 / MOB-22：在「⋯」里停止成功后，菜单自己收起，露出「本次陪跑已停止 · 查看本场复盘」。
 const wasActive = useRef(active);
 useEffect(() => {
  if (wasActive.current && !active) setMoreOpen(false);
  wasActive.current = active;
 }, [active]);
 // 画像还没生成好：开关关时拦在这里并说清还差什么；开关开时先按已有资料开播（见 E 交付）。起画像生成即自动保存。
 // AI 建议不可用时（应急总开关关闭），页面不再说「会出建议」「画像好了会自动换用」，
 // 如实说本场先记录直播；开始前和进行中都看快照里 advice.available（没读到时按可用算）。
 // 本场进行中且建议状态是 disabled（AI 关时开的场一开始就是），中途 AI 恢复本场也不会出建议，不换回「会出建议」的说法。
 const aiOff = advice?.available === false || (active && advice?.status === "disabled");
 // 画像任务已经停了（失败/暂停），不再说「还在生成」。
 const profileStopped = !!preparation?.profile_job_status && preparation.profile_job_status !== "running";
 const profileMissing = preparation?.reason === "profile_not_confirmed", draftStart = draftProfileAllowed && preparation?.profile_draft_usable === true, startBlocked = profileMissing && !draftStart && !pendingProfileAllowed;
 // D8：画像还在生成也能先开播；画像好了，本场自动换用，提示一分钟后自动收起。
 // timed from when this page first saw the switch, not the server clock (a client clock
 // ahead or behind the server must not hide or prolong it).
 const seenUpgrade = useRef<{sid?: string; at: string; seen: number} | null>(null);
 if (session?.profile_upgraded_at && (seenUpgrade.current?.sid !== session.id || seenUpgrade.current.at !== session.profile_upgraded_at)) seenUpgrade.current = {sid: session.id, at: session.profile_upgraded_at, seen: Date.now()};
 const [, setUpgradeTick] = useState(0);
 useEffect(() => {if (!seenUpgrade.current) return; const left = 60_000 - (Date.now() - seenUpgrade.current.seen); if (left <= 0) return; const timer = window.setTimeout(() => setUpgradeTick(value => value + 1), left + 50); return () => window.clearTimeout(timer);}, [session?.profile_upgraded_at]);
 // A switch long before this page opened (beyond any plausible clock skew) is not news.
 const switchAge = session?.profile_upgraded_at ? Math.abs(Date.now() - Date.parse(session.profile_upgraded_at)) : Infinity;
 const profileJustUpgraded = active && !session?.profile_pending && !session?.profile_draft && !!seenUpgrade.current && seenUpgrade.current.sid === session?.id && Date.now() - seenUpgrade.current.seen < 60_000 && switchAge < 600_000;
 readerState.current = {events: following, speech: speechFollowing && !expandedSpeech};
 // K10: an answer is reported after its 5-second undo window, straight to the operator log (not through the
 // busy lock, so a concurrent action cannot swallow it); a failure there stays quiet (nothing for the streamer to do).
 const adviceDisplay = useAdviceDisplay({state: advice, accountId: account.id, sessionId: session?.id, active, onReport: (value, adviceId) => {
  recordOperator({kind: "feedback", advice_id: adviceId, value}, {quiet: true}).catch(() => {});
 }});
 // 主卡「更撩／更逗」（只对回复卡）；改写中这张卡不因「停够了」被换走。
 const flavorSlot = useFlavorSlot({sessionId: session?.id, cards: replyCards, offsetMs: clockOffset.current, send: action => recordOperator(action, {quiet: true}), serverTone: operatorState?.flavor ?? null, sendTone: action => recordOperator(action, {quiet: true, fresh: true})});
 // 「当前重点回复＋弹幕回复滚动流」；判定「已念」时写「用上了」，带 origin=auto。
 const replyFlow = useReplyFlow({rewriting: flavorSlot.pending?.id ?? null, advice, replyCards, transcripts: speech, accountId: account.id, sessionId: session?.id, active, offsetMs: clockOffset.current, feedback: operatorState?.feedback_by_advice, feedbackOrigin: operatorState?.feedback_origin_by_advice, answered: adviceDisplay.answered, inSight: visible !== false && !adviceDisplay.reading, onAutoRead: adviceId => void recordOperator({kind: "feedback", advice_id: adviceId, value: "used", origin: "auto"}, {quiet: true}).catch(() => {})});

 async function loadDiagnostics() {
  const key=accountRef.current, own=generation.current;
  try {const value=await api<LiveDiagnosticsView>(`/accounts/${encodeURIComponent(key)}/live/diagnostics`);
   if(value?.schema_version!==1 || !Array.isArray(value.attempts))throw new Error("diagnostic_response_invalid");
   if(key===accountRef.current&&own===generation.current){
    const pending=pendingStart.current;
    const matched=pending&&value.attempts.find(item=>item.client_start_attempt_id===pending.clientId);
    if(matched)bindDiagnosticAttempt(matched.id,pending.clientId);
   }
  } catch { /* The recording queue stays active when a diagnostic read is unavailable. */ }
 }
 function makeDiagnosticQueue(key: string, ownEpoch: number) {
  const ownWorkspace=workspaceIdentity();
  return new LiveDiagnosticQueue((attempt,body,signal)=>{
   if(key!==accountRef.current||ownEpoch!==workspaceEpoch()||ownWorkspace!==workspaceIdentity())return Promise.reject(new APIError("这里的资料刚被清空或换过，刚才那一步没有执行。请刷新页面后再来一次。", "workspace_epoch_expired",409,"rejected"));
   return api(`/accounts/${encodeURIComponent(key)}/live/diagnostics/${encodeURIComponent(attempt)}`,"POST",body,{signal});
  });
 }
 function bindDiagnosticAttempt(attempt: string, clientId?:string) {
  const pending=pendingStart.current;
  if(pending){
   if(clientId!==pending.clientId || pending.accountId!==accountRef.current || pending.epoch!==workspaceEpoch() || pending.workspaceId!==workspaceIdentity() || pending.generation!==generation.current)return;
   diagnosticQueue.current=pending.queue;pendingStart.current=null;
  }
  if(diagnosticBound.current && diagnosticBound.current!==attempt){diagnosticQueue.current?.dispose();diagnosticQueue.current=null;}
  if(!diagnosticQueue.current)diagnosticQueue.current=makeDiagnosticQueue(accountRef.current,workspaceEpoch());
  diagnosticQueue.current.bind(attempt);diagnosticBound.current=attempt;
 }
 function playerEvent(event: ClientDiagnostic) {
  if(event.event==="first_frame" || event.event==="playing"){setFirstFrame(true);setPlayerStalled(false);}
  // Only "waiting" (playback actually stopped for data); Safari fires "stalled" while it keeps playing.
  else if(event.event==="waiting")setPlayerStalled(true);
  diagnosticQueue.current?.record({...event,capture_epoch:sessionRef.current?.epoch});
 }
 useEffect(()=>()=>{diagnosticQueue.current?.dispose();diagnosticQueue.current=null;diagnosticBound.current=null;pendingStart.current=null;},[account.id,diagnosticEpoch,diagnosticWorkspace]);

 function applySnapshot(result: Snapshot, clientId?:string) {
  if (result.session?.account_id && result.session.account_id !== accountRef.current) return;
  // B-5: unchanged big fields were left out — keep the ones this page already has.
  if (result.session?.id !== sessionRef.current?.id) {staticRev.current = null; adviceRev.current = null;}
  if (result.static_rev) staticRev.current = result.static_rev;
  // advice_omitted: the advice did not change; result.advice is absent and the page keeps what it has.
  if (result.advice_rev) adviceRev.current = result.advice_rev;
  if (result.session && (result.static_omitted || result.session.static_omitted) && sessionRef.current?.id === result.session.id) {const old = sessionRef.current, next = result.session; result = {...result, session: {...next, profile_snapshot: next.profile_snapshot ?? old.profile_snapshot, plan_snapshot: next.plan_snapshot ?? old.plan_snapshot, profile_draft_snapshot: next.profile_draft_snapshot ?? old.profile_draft_snapshot}};}
  if (result.server_now) {const at = Date.parse(result.server_now); if (Number.isFinite(at)) clockOffset.current = at - Date.now();}
  if (result.preparation?.account_id === accountRef.current) setPreparation(result.preparation);
  if (typeof result.enabled === "boolean") setEnabled(result.enabled);
  if (typeof result.asr_available === "boolean") { setAsrAvailable(result.asr_available); if (!result.asr_available) setAsrEnabled(false); }
  setAsrUnavailableReason(result.asr_unavailable_reason || "");
  const previous=sessionRef.current;
  const changedSession = result.session?.id !== previous?.id;
  const changedCapture=changedSession || result.session?.epoch !== previous?.epoch;
  if (!changedSession) {
   if (!readerState.current.events) scrollAnchors.current.events = captureAnchor(feed.current);
   if (!readerState.current.speech) scrollAnchors.current.speech = captureAnchor(transcript.current);
  } else {scrollAnchors.current = {events: null, speech: null}; setEventsClipped(false); setSpeechClipped(false);}
  if(changedCapture){setMediaError(false);setFirstFrame(false);setPlayerStalled(false);}
  if (changedSession) { lastSpeechAt.current = 0; lastHeardHerAt.current = 0; speechBaseline.current = true; playbackIntent.current={paused:false}; cursor.current = 0; lastEventSeq.current = 0; setFeedState(emptyFeed()); setSpeech([]); setUnseen(0); setFollowing(true); setSpeechFollowing(true); setSpeechUnseen(0); seenSpeech.current.clear(); setExpandedSpeech(null); setMediaError(false); setOperatorState(null); setOperatorNotice(""); pendingOperators.current.clear(); }
  if (changedSession) adviceVersion.current = 0;
  if (result.advice) adviceVersion.current = Math.max(adviceVersion.current, Number(result.advice.version) || 0);
  if (changedSession) setAdvice(result.advice || null);
  else if (result.advice) setAdvice(previous => (result.advice!.version ?? 0) >= (previous?.version ?? 0) ? result.advice! : previous);
  if (changedSession) {replyVersion.current = 0; setReplyCards(null);}
  const replyBlock = result.reply_cards;
  if (replyBlock && typeof replyBlock === "object" && Array.isArray(replyBlock.cards)) {
   const delta = !!replyBlock.delta && !changedSession;
   setReplyCards(previous => {
    const merged = new Map((delta && previous ? previous : []).map(card => [card.id, card] as const));
    for (const card of replyBlock.cards || []) if (card && typeof card.id === "string") merged.set(card.id, card);
    // Newest first, as the server sends them; keep the newest 60.
    return [...merged.values()].sort((a, b) => (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0)).slice(0, 60);
   });
   replyVersion.current = Number(replyBlock.version) || 0;
  }
  if (result.operator_state) setOperatorState(result.operator_state);
  sessionRef.current = result.session;
  if(result.start_attempt?.server_attempt_id)bindDiagnosticAttempt(result.start_attempt.server_attempt_id,result.start_attempt.client_start_attempt_id===clientId?clientId:undefined);
  else if(result.session?.start_attempt_id)bindDiagnosticAttempt(result.session.start_attempt_id);
  if(result.session?.start_attempt_id && (changedCapture || (result.session?.status!==previous?.status&&!isLiveActive(result.session))))void loadDiagnostics();
  setSession(result.session); onSessionRef.current?.(result.session);
  if (result.events?.length) {
   // stats events are not rows, but the ones carrying the 本场贡献榜 go to the feed state too.
   const incoming = result.events.filter(event => feedKinds.has(event.kind) || Array.isArray(event.top_viewers));
   const inPlace = !changedSession && !readerState.current.events;
   setFeedState(previous => reduceFeed(changedSession ? emptyFeed() : previous, incoming, {inPlace}));
  }
  if (result.transcripts?.length) setSpeech(previous => mergeSpeech(changedSession ? [] : previous, result.transcripts || []));
  // B-5: in a lite reply the server may hold the cursor back below the events it sent (a long transcript
  // delta was cut short); trust its cursor then, or the unsent pieces would be skipped for good. Events sent
  // again are de-duplicated by reduceFeed, transcripts by mergeSpeech.
  cursor.current = result.transcripts_delta ? Math.max(cursor.current, result.cursor ?? 0) : Math.max(cursor.current, result.cursor || 0, ...(result.events || []).map(event => event.seq));
 }

 useEffect(() => {
  const current = ++generation.current;
  let cancelled = false, inFlight = false;
  sessionRef.current = null; directSkip.current = 0; playbackIntent.current={paused:false}; cursor.current = 0; mutating.current = false; staticRev.current = null; adviceRev.current = null; readErrorSince.current = null; lastSpeechAt.current = 0; lastHeardHerAt.current = 0; speechBaseline.current = true; autoStart.current = null; cancelStart.current = false; setCancelledSession(null); setSlotOpen(false);
  setBusy(false);
  setLocalAttempt(null); setSettingsOpen(false); setPhaseOpen(false); seenSpeech.current.clear(); setSpeechFollowing(true); setSpeechUnseen(0); setEventsClipped(false); setSpeechClipped(false); scrollAnchors.current = {events: null, speech: null};
  setSession(null); setResolution(null); setFeedState(emptyFeed()); setSpeech([]); setAdvice(null); setReplyCards(null); replyVersion.current = 0; setError(""); setErrorCause(null); setReadError(null); setPreparation(undefined); setPreparationIssue(false); setMediaError(false); setExpandedSpeech(null); setLoading(true); setEnabled(null); setAsrAvailable(null); setAsrUnavailableReason(""); setUnseen(0); setFollowing(true); setOperatorState(null); setOperatorNotice(""); pendingOperators.current.clear();
  onSessionRef.current?.(null);
  let again = false, kickedAt = 0;
  async function read(kick = false, tick = false) {
   if (cancelled || mutating.current) return;
   // The timer's poll right after a doorbell read brings nothing new: skip that one.
   if (tick && Date.now() - kickedAt < DOORBELL_TICK_SKIP_MS) return;
   if (kick) kickedAt = Date.now();
   // A doorbell ring during a poll: read once more right after it (the ring may be newer).
   if (inFlight) {if (kick) again = true; return;}
   inFlight = true;
   const version = mutationVersion.current;
   try {
    const currentSession = sessionRef.current;
    const route = currentSession && directSkip.current <= 0 ? directRoute(currentSession) : null;
    if (directSkip.current > 0) directSkip.current--;
    const pollGeneration = generation.current;
    const query = currentSession ? `${encodeURIComponent(currentSession.id)}?after=${cursor.current}&lite=1${staticRev.current ? `&known=${encodeURIComponent(staticRev.current)}` : ""}${adviceRev.current ? `&advice_known=${encodeURIComponent(adviceRev.current)}` : ""}&reply_after=${replyVersion.current}` : "";
    let result: Snapshot;
    if (route) {
     // Bounded: a worker whose loop is stuck must not hold the page's polls.
     try { result = await api<Snapshot>(`${route.base}/${query}`, "GET", undefined, {headers: {"X-Live-View-Token": route.token}, signal: boundedSignal(DIRECT_POLL_MS)}); }
     catch (e) {
      if (e instanceof APIError && e.workspaceAnswer) throw e;
      if (cancelled || pollGeneration !== generation.current) throw e;
      // The worker moved, ended the session or is unreachable: ask the controller (same tick).
      directSkip.current = 3;
      result = await controllerPoll(`/live/${query}`);
     }
    } else {
     result = await controllerPoll(currentSession ? `/live/${query}` : `/accounts/${encodeURIComponent(account.id)}/live`); /* no session: a small reply anyway; lite is used once a session runs */
    }
    if (!cancelled && current === generation.current && version === mutationVersion.current) { applySnapshot(result); readNotices.current.ok(`live:${account.id}`); readErrorSince.current = null; setReadError(null); }
   } catch (e) {
    if (!cancelled && current === generation.current && version === mutationVersion.current) {readErrorSince.current ??= Date.now(); readErrorReach.current = !(e instanceof APIError) || !e.status || e.status >= 500 || e.outcome === "unknown"; setReadError(readNotices.current.fail(`live:${account.id}`, e, {autoRetry: true, action: "wait"}));} /* D9: the page re-reads every 1.5 s and nothing is needed from the streamer, whatever the status */
   } finally {
    inFlight = false;
    if (!cancelled && current === generation.current) setLoading(false);
    if (again && !cancelled) {again = false; void read();}
   }
  }
  readNow.current = () => void read(true);
  void read();
  const timer = window.setInterval(() => void read(false, true), 1500);
  return () => { cancelled = true; readNow.current = null; window.clearInterval(timer); ++generation.current; onBusyRef.current?.(false); };
 }, [account.id, diagnosticEpoch, diagnosticWorkspace]);
 useEffect(() => {setPreparationIssue(false); setError(""); setErrorCause(null);}, [readySessionId]);
 // 本场进行中就听门铃，有新卡立即拉一次；1.5 秒轮询照常（门铃断了就等于原来的样子）。
 const doorbellSession = active && session?.doorbell === true ? session.id : undefined; // 服务器说这里有门铃才连
 useEffect(() => {
  if (!doorbellSession) return;
  return startDoorbell({
   target: () => {
    const current = sessionRef.current;
    if (!current || current.id !== doorbellSession || !isLiveActive(current)) return null;
    const headers: Record<string, string> = {"X-Workspace-Epoch": String(workspaceEpoch())};
    const route = directSkip.current <= 0 ? directRoute(current) : null;
    const sid = encodeURIComponent(current.id);
    return route ? {url: `/api/entertainment${route.base}/${sid}/doorbell`, headers: {...headers, "X-Live-View-Token": route.token}} : {url: `/api/entertainment/live/${sid}/doorbell`, headers};
   },
   onRing: (info: DoorbellInfo, _kind: DoorbellKind) => {
    // Only when the page is behind: a ready after reconnecting may carry nothing new, and a
    // ring may already have been fetched by the 1.5 s poll.
    const behind = () => (info.rv ?? 0) > replyVersion.current || (info.v ?? 0) > adviceVersion.current;
    if (!behind()) return;
    readNow.current?.();
    // The server rings from inside its write: if that read came too early, once more shortly.
    window.setTimeout(() => {if (behind()) readNow.current?.();}, DOORBELL_RECHECK_MS);
   },
  });
 }, [doorbellSession]);

 useLayoutEffect(() => {
  if (!following && scrollAnchors.current.events) {
   if (restoreAnchor(feed.current, scrollAnchors.current.events)) setEventsClipped(true);
   restoredScroll.current.events = feed.current?.scrollTop ?? null;
  }
 }, [events]);
 useLayoutEffect(() => {
  if ((!speechFollowing || expandedSpeech) && scrollAnchors.current.speech) {
   if (restoreAnchor(transcript.current, scrollAnchors.current.speech)) setSpeechClipped(true);
   restoredScroll.current.speech = transcript.current?.scrollTop ?? null;
  }
 }, [speech]);
 useEffect(() => { if (!active) return; const timer = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(timer); }, [active]);
 useEffect(() => {
  // Unread counts rows that newly appeared, not merged likes/gifts being updated;
  // a filter change only re-syncs the known rows.
  const view = `${showEnters}:${chatOnly}`, filterChanged = knownView.current !== view;
  const added = filterChanged ? 0 : events.filter(item => !knownRows.current.has(item.key)).length;
  knownView.current = view; knownRows.current = new Set(events.map(item => item.key));
  lastEventSeq.current = Math.max(lastEventSeq.current, ...events.map(event => event.seq));
  if (following && feed.current) { feed.current.scrollTop = feed.current.scrollHeight; setUnseen(0); }
  else if (added) setUnseen(count => count + added);
 }, [events, following]);
 useEffect(() => {
  let added = 0, heardHer = 0;
  // The first pass after a session (re)loads is the baseline: lines already there are not "new".
  const baseline = speechBaseline.current; speechBaseline.current = false;
  const next = new Map<string, string>();
  for (const item of speech) {
   const key = speechKey(item), version = `${item.revision}:${item.is_final}:${item.text}`;
   if (item.text.trim() && seenSpeech.current.get(key) !== version) {added++; if (item.speaker !== "opponent") heardHer++;}
   next.set(key, version);
  }
  seenSpeech.current = next;
  if (added && !baseline) lastSpeechAt.current = Date.now();
  // B9: 「在听 · N 秒前听到你说话」 counts her voice, not the linked anchor's.
  if (heardHer && !baseline) lastHeardHerAt.current = Date.now();
  if (speechFollowing && !expandedSpeech && transcript.current) {transcript.current.scrollTop = transcript.current.scrollHeight; setSpeechUnseen(0);}
  else if (added) setSpeechUnseen(count => count + added);
 }, [speech, speechFollowing]);
 useEffect(() => {
  if (!operatorNotice) return;
  const timer = window.setTimeout(() => setOperatorNotice(""), 5000);
  return () => window.clearTimeout(timer);
 }, [operatorNotice]);
 useEffect(() => {
  if (!visible) {setSettingsOpen(false); return;}
  if (!settingsOpen) return;
  const close = (event: KeyboardEvent) => {if (event.key === "Escape") closeSettings();};
  document.addEventListener("keydown", close);
  return () => document.removeEventListener("keydown", close);
 }, [settingsOpen, visible]);
 function closeSpeechReading() {
  setExpandedSpeech(null);
  if (restoreAnchor(transcript.current, speechReadingAnchor.current)) setSpeechClipped(true);
  restoredScroll.current.speech = transcript.current?.scrollTop ?? null;
  speechReadingTrigger.current?.focus();
 }
 function openSpeechReading() {
  speechReadingAnchor.current = captureAnchor(transcript.current);
  speechReadingTrigger.current = document.activeElement as HTMLElement | null;
  setExpandedSpeech(speech.filter(item => item.text.trim()).map(item => ({...item})));
 }
 useEffect(() => {
  if (!expandedSpeech) return;
  const listener = (event: KeyboardEvent) => { if (event.key === "Escape") closeSpeechReading(); };
  document.addEventListener("keydown", listener);
  return () => document.removeEventListener("keydown", listener);
 }, [expandedSpeech]);

 async function mutate(action: () => Promise<void>) {
  if (mutating.current || blocked()) return;
  const startedGeneration = generation.current;
  mutating.current = true; ++mutationVersion.current; setBusy(true); onBusyRef.current?.(true); setError(""); setErrorCause(null); setPreparationIssue(false);
  try { await action(); }
  catch (e) { if (startedGeneration === generation.current && e instanceof APIError && LOST_CODES.has(e.code || "") && sessionRef.current && isLiveActive(sessionRef.current)) {setLostSession({id: sessionRef.current.id, code: e.code || ""}); setStopArmed(false); return;}
   if (startedGeneration === generation.current) {setErrorCause(e); setError(e instanceof Error ? e.message : "操作未完成，请重试。"); if (e instanceof APIError && e.code?.startsWith("live_preparation_")) setPreparationIssue(true);} }
  finally { if (startedGeneration === generation.current) {mutating.current = false; setBusy(false); onBusyRef.current?.(false);} }
 }
 async function resolveRoom(): Promise<Resolution> {
  const result = await api<Resolution>(`/accounts/${encodeURIComponent(account.id)}/live/resolve`, "POST", {});
  if (accountRef.current === account.id) setResolution(result);
  return result;
 }
 /** `continueFrom` = the session 「继续陪跑」 continues (the server carries its plan clock on). */
 async function start(auto = false, continueFrom?: string) {
  if (blocked()) return;
  const key = account.id, current = generation.current;
  // L-7: only a one-tap start (首页 / 向导) offers 「先不开始」; a click on 开始陪跑 does not.
  autoStart.current = auto ? {at: Date.now()} : null; cancelStart.current = false; setCancelPending(false); setCancelledSession(null); setSlotOpen(false);
  const clickedAt=new Date().toISOString(), clientId=crypto.randomUUID(), ownEpoch=workspaceEpoch();
  diagnosticQueue.current?.dispose();
  diagnosticBound.current=null;
  diagnosticQueue.current=makeDiagnosticQueue(key,ownEpoch);
  pendingStart.current={clientId,queue:diagnosticQueue.current,accountId:key,epoch:ownEpoch,workspaceId:workspaceIdentity(),generation:current};
  diagnosticQueue.current.record({stage:"start",event:"ui_click"});
  setLocalAttempt({id:clientId,client_start_attempt_id:clientId,created_at:clickedAt,server_received_at:"",client_click_at:clickedAt,client_time_missing:false,status:"starting",omitted_count:0,events:[]});
  try {
  const result = await api<Snapshot>(`/accounts/${encodeURIComponent(key)}/live`);
  if (blocked() || key !== accountRef.current || current !== generation.current) return;
  if (isLiveActive(result.session)) {diagnosticQueue.current?.dispose();diagnosticQueue.current=null;pendingStart.current=null;setLocalAttempt(null);applySnapshot(result);return;}
  // Preparation is optional: a confirmed legacy preparation is passed on; otherwise the server
  // starts with the confirmed persona (and a confirmed prelive-ops plan when there is one).
  const legacyReady = result.preparation?.account_id === key && result.preparation.status === "ready";
   const snapshot = await api<Snapshot>(`/accounts/${encodeURIComponent(key)}/live/start`, "POST", {continuous: true, asr_enabled: asrEnabled && asrAvailable !== false, advice_enabled: adviceEnabled && advice?.available !== false, ...(legacyReady ? {ready_session_id: result.preparation!.ready_session_id} : {}), ...(continueFrom ? {continue_from: continueFrom} : {}),client_start_attempt_id:clientId,client_click_at:clickedAt});
   if (key === accountRef.current && current === generation.current && snapshot.session && autoStart.current) {
    autoStart.current = {...autoStart.current, session: snapshot.session.id};
    // L-7: 「先不开始」 was tapped while the start was still on its way — stop it as soon as it exists.
    if (cancelStart.current && isLiveActive(snapshot.session)) {applySnapshot(snapshot, clientId); await undoAutoStart(snapshot.session.id); return;}
   }
   if (key === accountRef.current && current === generation.current) {applySnapshot(snapshot,clientId);if (snapshot.session && isLiveActive(snapshot.session) && storedDensity(densityKey)) void sendDensity(density, snapshot.session.id);setNow(Date.now());setLocalAttempt(old=>old?{...old,status:snapshot.session?.status||"starting",session_id:snapshot.session?.id,capture_epoch:snapshot.session?.epoch}:old);if(snapshot.start_attempt)void loadDiagnostics();}
  } catch (cause) {
   if(key===accountRef.current&&current===generation.current){
    cancelStart.current = false; setCancelPending(false); /* nothing started, nothing to undo */
    if(cause instanceof APIError && cause.serverAttemptId){bindDiagnosticAttempt(cause.serverAttemptId,clientId);void loadDiagnostics();}
    setLocalAttempt(old=>old?{...old,status:"failed"}:old);
   }
   throw cause;
  }
 }
 /** L-7: 「先不开始」 — stop the session a one-tap entry just started; the page goes back to before the start. */
 async function undoAutoStart(sessionId: string) {
  cancelStart.current = false; autoStart.current = null; setCancelPending(false);
  setCancelledSession(sessionId);
  await control("stop", sessionId);
 }
 async function control(action: "stop" | "reconnect", intendedSessionId: string | undefined) {
  const target = sessionRef.current;
  if (!intendedSessionId || target?.id !== intendedSessionId || target.account_id !== account.id || !isLiveActive(target)) return;
  const id = intendedSessionId, current = generation.current;
  const result = await api<Snapshot>(`/live/${encodeURIComponent(id)}/${action}`, "POST", {});
  if (current === generation.current && sessionRef.current?.id === id) { applySnapshot(result); setMediaError(false); }
 }
 async function controlAdvice(action: "pause" | "resume") {
  if (!sessionRef.current) return;
  const id = sessionRef.current.id, current = generation.current;
  const result = await api<Snapshot>(`/live/${encodeURIComponent(id)}/advice/${action}`, "POST", {});
  if (current === generation.current && sessionRef.current?.id === id) applySnapshot(result);
 }


 async function clearRollcall(throughSeq: number) {
  if (!sessionRef.current) return;
  const id = sessionRef.current.id, current = generation.current;
  const result = await api<Snapshot>(`/live/${encodeURIComponent(id)}/rollcall/clear`, "POST", {through_seq: throughSeq});
  if (current === generation.current && sessionRef.current?.id === id) applySnapshot(result);
 }

  // A (batch 4): the density goes through the operator-actions endpoint (kind "density"), applies to this
  // session at once; the browser remembers it per account and sends it again right after the next start.
  async function sendDensity(next: AdviceDensity, id: string) {
   const current = generation.current;
   const payload = {kind: "density" as const, density: next, action_id: typeof crypto.randomUUID === "function" ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`};
   try {
    const result = await api<Snapshot>(`/live/${encodeURIComponent(id)}/operator-actions`, "POST", payload);
    if (current === generation.current && sessionRef.current?.id === id) {applySnapshot(result); return true;}
   } catch {
    if (current === generation.current) setDensityNotice("这一档本场还没生效，下一场开始时会按它出建议。");
   }
   return false;
  }
  async function changeDensity(next: AdviceDensity) {
   setDensityState(next); setDensityNotice("");
   try { localStorage.setItem(densityKey, next); } catch { /* the choice still applies to this page */ }
   const target = sessionRef.current;
   if (!target || !isLiveActive(target)) return;
   if (await sendDensity(next, target.id)) setDensityNotice(`本场已改为「建议${ADVICE_DENSITY_LABELS[next]}」`);
  }
  async function markInsider(author: string, nickname: string | undefined, insider: boolean) {
   const key = accountRef.current;
   setMarkMenu(null);
   const previous = insiders[author];
   setInsiders(old => ({...old, [author]: insider}));
   try {
    await api(`/accounts/${encodeURIComponent(key)}/insiders`, "POST", {author_id: author, ...(nickname ? {nickname} : {}), insider});
    if (key === accountRef.current) setMarkNotice(insider ? `已把「${nickname || "这位观众"}」标为自己人，以后各场都记得` : `已取消「${nickname || "这位观众"}」的标记，以后按普通观众对待`);
   } catch {
    if (key === accountRef.current) {setInsiders(old => {const next = {...old}; if (previous === undefined) delete next[author]; else next[author] = previous; return next;}); setMarkNotice("标记没保存成功，请稍后再试。");}
   }
  }
  // Saved marks come back on the events as viewer_role="insider" (C); this map only overrides them until then.
  useEffect(() => {setInsiders({}); setMarkMenu(null); setMarkNotice("");}, [account.id]);
  useEffect(() => {if (!markNotice) return; const timer = window.setTimeout(() => setMarkNotice(""), 4000); return () => window.clearTimeout(timer);}, [markNotice]);
 async function recordOperator(action: Omit<Extract<OperatorAction, {kind: "priority"}>, "action_id"> | Omit<Extract<OperatorAction, {kind: "feedback"}>, "action_id"> | Omit<Extract<OperatorAction, {kind: "phase"}>, "action_id"> | FlavorAction | ToneAction, options: {quiet?: boolean; fresh?: boolean} = {}) {
  // K10: a held 用上了 may land just after the session ended (the server keeps a short grace for feedback).
  if (!sessionRef.current || (!isLiveActive(sessionRef.current) && !(options.quiet && action.kind === "feedback"))) return;
  const id = sessionRef.current.id, current = generation.current;
  // 「改回默认」 always has the same content; every tap is its own action (fresh), so an
  // earlier failed one is never replayed as a duplicate.
  const key = `${id}:${JSON.stringify(action)}${options.fresh ? `:${Date.now()}:${Math.random()}` : ""}`;
  let payload = pendingOperators.current.get(key);
  if (!payload) {payload = {...action, action_id: typeof crypto.randomUUID === "function" ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`} as OperatorAction; pendingOperators.current.set(key, payload);}
  const result = await api<Snapshot>(`/live/${encodeURIComponent(id)}/operator-actions`, "POST", payload);
  if (current !== generation.current || sessionRef.current?.id !== id) return;
  pendingOperators.current.delete(key);
  // A quiet feedback report does not repaint the page: its snapshot may be older than a stop that raced it.
  if (options.quiet) return;
  applySnapshot(result);
  setOperatorNoticeKind(action.kind);
  if (action.kind !== "feedback") setOperatorNotice(action.kind === "priority" ? "已标记优先回应" : "当前节奏已更新");
 }

 const room = session?.room || resolution?.room;
 // B4: the opening readings disagree wildly (849 → 164 → 784 → 39), so 「当前在线」 shows
 // 「—」 while connecting and until the server says two readings agreed (online_average.stable).
 const onlineSettling = !session ? localBusy && localAttempt?.status === "starting" : session.online_average?.stable === false;
 const online = session ? session.online : undefined;
 // "—" for a stale/unreadable or still-settling number; with no number yet while running say so.
 const onlineText = onlineSettling || online?.stale ? "—" : online ? onlineNumberText(online) : active ? "获取中" : "—";
 const enterRecent = recentEnters(feedState, now), maskedFeed = feedState.items.some(item => item.masked) || feedState.enters.some(item => item.masked);
 const averageText = metricText(session?.online_average);
 const pk = active ? pkStatus(session?.pk, now) : null;
 // G1: PK sits on top of the stage card (it used to hide in the rhythm card at the bottom right).
 // with direct play on, the player mounts as soon as the session runs (direct-first).
 const directFirst = !!active && session?.direct_play === true && (session?.epoch || 0) >= 1;
 // The picture keeps the route it started on: a reply without route fields (a worker hands the
 // view token back without a media token; a controller read may miss the table) changes nothing,
 // only a new route (another worker) or another session does — so the player never reloads for it.
 const mediaRoute = directRoute(session);
 if (session && mediaRoute && session.media_token && (mediaRoutes.current?.sid !== session.id || mediaRoutes.current.base !== mediaRoute.base)) mediaRoutes.current = {sid: session.id, base: mediaRoute.base, token: session.media_token};
 const pinnedRoute = session && mediaRoutes.current?.sid === session.id && (!mediaRoute || mediaRoute.base === mediaRoutes.current.base) ? mediaRoutes.current : undefined;
 const mediaURL = internalMediaURL(session, pinnedRoute) ?? (directFirst && session ? internalMediaURL({...session, media_url: `/api/entertainment/live/${encodeURIComponent(session.id)}/media/index.m3u8?epoch=${session.epoch || 0}`}, pinnedRoute) : undefined);
 const mediaReady = active && (session?.media_available || directFirst) && mediaURL;
 const connection = (kind: string) => session?.connections?.[kind];
 const roomLink = room?.url && /^https:\/\/(?:[^/]+\.)?(?:douyin\.com|kuaishou\.com)\//i.test(room.url) ? room.url : undefined;
 const asrState = connection("asr");
 const latestSpeech = speech.filter(item => item.text.trim());
 const displayedPlan = session?.plan_snapshot || plan;
 // B12: the plan's clock (server time) says where we are; a hand-picked segment restarts that clock
 // from the moment it was picked.
 const phaseClock = session?.stopped_at ? Date.parse(session.stopped_at) : now + clockOffset.current;
 const pickedPhase = operatorState?.phase && displayedPlan?.segments?.[operatorState.phase.index] ? operatorState.phase.index : null;
 const phaseIndex = pickedPhase !== null
  ? pickedPhase + (operatorState?.phase_at ? autoPhaseIndex(displayedPlan!.segments!.slice(pickedPhase), operatorState.phase_at, phaseClock) ?? 0 : 0)
  : autoPhaseIndex(displayedPlan?.segments, session?.plan_started_at || session?.started_at, phaseClock);
 const phaseTitle = phaseIndex !== null ? displayedPlan?.segments?.[phaseIndex]?.title : undefined;
 const pkLine = pk ? <><b role="status">{pk.title}</b>{pk.detail && <span>{pk.detail}</span>}{(phaseTitle || operatorState?.phase?.title) && <span className="stage-pk-plan">流程：{phaseTitle || operatorState?.phase?.title}</span>}</> : null;
 const unknownCount = ["unknown", "unsupported", "unparsed"].reduce((sum, kind) => sum + (session?.counts?.[kind] || 0), 0);

 const starting=localBusy&&localAttempt?.status==="starting";
 // While a start request is pending, count from the click (it used to sit at a fixed 00:00).
 useEffect(() => { if (!starting) return; const timer = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(timer); }, [starting]);
 const startWaitSeconds = starting && localAttempt?.client_click_at ? Math.max(0, Math.floor((now - Date.parse(localAttempt.client_click_at)) / 1000)) : 0;
 const mediaDegraded = connection("media")?.status === "degraded";
 // F2/K3: one state source for 弹幕 / 收音 / 画面; one amber notice after 15 s down (D9).
 // L-3 / B-4: a transcript line in the last 20 s (seen arriving here, or stamped by the server) means the sound is in.
 const serverClock = now + clockOffset.current;
 const asrLast = Date.parse(session?.audio_status?.last_transcript_at || asrState?.last_received_at || "");
 const audioFresh = active && (session?.audio_status?.state === "receiving" || now - lastSpeechAt.current < SPEECH_FRESH_MS || (Number.isFinite(asrLast) && serverClock - asrLast < SPEECH_FRESH_MS));
 // 线 3a 后续：这场直播的拉流里本来就没有声音——如实说「没声音」，不是「未开启」，也不给「立即重连」（重连也没用）。
 // 收音这一路按「关闭」算，所以同时出的拉流故障只按画面故障提示，不会冒出矛盾的收音提示。
 const noAudio = active && session?.audio_status?.cause === "no_audio";
 const lostHere = !!session && active && lostSession?.id === session.id;
 // G3: keep the screen on while a session runs here; released when it stops.
 const awake = useScreenAwake(!!active && !lostHere && visible);
 const touchDevice = narrow || (typeof window.matchMedia === "function" && window.matchMedia("(pointer: coarse)").matches);
 const [awakeHintDismissed, setAwakeHintDismissed] = useState<string | null>(null);
 const [protectionWarnDismissed, setProtectionWarnDismissed] = useState<string | null>(null);
 // B9: when the streamer was last heard (here, or stamped by the server), for 「在听 · N 秒前」.
 // The server's last-transcript stamp only seeds it (after a reload); after that what this page heard from her counts.
 const lastHeardAt = lastHeardHerAt.current || (Number.isFinite(asrLast) ? asrLast - clockOffset.current : 0);
 const hearingOn = active && !lostHere && !noAudio && asrAvailable !== false && asrState?.status !== "disabled" && asrState?.status !== "not_connected";
 const noAudioText = publicText(asrState?.message, "这场直播的拉流里没有声音，收不到主播说话；画面和互动照常。");
 const {states: channels, audioCause} = useChannelDetail(session, {active, asrOn: asrAvailable !== false && (asrState?.status !== "disabled") && !noAudio, audioFresh});
 // Only the pull has a server-side "since"; the events outage is timed from when this page first sees it.
 // 「立即重连」 says what happened (正在重连 / 已恢复 / 仍未恢复＋原因和错误码).
 const reconnectFeedback = useReconnectFeedback(session);
 const reconnectNow = () => void mutate(() => reconnectFeedback.run(session?.id, () => control("reconnect", session?.id)));
 const channelNotice = useChannelNotice(channels, serverClock, {audio: session?.media_degraded?.since, video: session?.media_degraded?.since}, audioCause, session?.connections?.events?.status === "not_connected");
 const [noticeDismissed, setNoticeDismissed] = useState("");
 // 「这场直播没有声音」收起后，本场不再弹（按场次记）。
 const noAudioKey = (sid?: string) => `boban.live.noAudioDismissed.${sid}`;
 const [noAudioDismissed, setNoAudioDismissedState] = useState<string | null>(null);
 const setNoAudioDismissed = (sid: string | null) => {setNoAudioDismissedState(sid); if (sid) try { sessionStorage.setItem(noAudioKey(sid), "1"); } catch { /* this page still remembers */ }};
 const noAudioHidden = (sid?: string) => !!sid && (noAudioDismissed === sid || (() => { try { return sessionStorage.getItem(noAudioKey(sid)) === "1"; } catch { return false; } })());
 // L-3: the page's own reads failing for a few seconds (offline) — every light amber, one notice.
 const serviceDown = active && !!readError && readErrorReach.current && readErrorSince.current !== null && Date.now() - readErrorSince.current >= SERVICE_DOWN_MS;
 const baseLights = lightStates(channels, channelNotice);
 // L-5: while this page shows the player, 画面 is green only once frames actually show (a black picture is not 正常).
 const pipMode = narrow && active;
 const pipOpen = pip.open && (!shortScreen || shortOpened);
 const pipSide: "left" | "right" = pipDodge === "swap" ? (pip.side === "left" ? "right" : "left") : pip.side;
 useEffect(() => {
  if (!pipMode) return;
  const resize = () => {const short = isShortLandscape(); setShortScreen(short); if (!short) setShortOpened(false);};
  resize();
  window.addEventListener("resize", resize);
  return () => window.removeEventListener("resize", resize);
 }, [pipMode]);
 useEffect(() => {
  if (!pipMode || !pipOpen) {setPipDodge("none"); return;}
  let frame = 0;
  const check = () => {
   frame = 0;
   const box = pipRef.current?.getBoundingClientRect();
   if (!box || !box.width) return;
   const buttons = [...document.querySelectorAll<HTMLElement>(PIP_AVOID)].map(item => {
    // 滚动框里滚出去看不见的按钮不算，只取看得见的那一段。
    const rect = item.getBoundingClientRect(), clip = item.closest<HTMLElement>(".advice-body")?.getBoundingClientRect();
    return clip ? {left: rect.left, right: rect.right, top: Math.max(rect.top, clip.top), bottom: Math.min(rect.bottom, clip.bottom), width: rect.width, height: Math.min(rect.bottom, clip.bottom) - Math.max(rect.top, clip.top)} : rect;
   }).filter(item => item.width > 0 && item.height > 0);
   const hits = (left: number, right: number) => buttons.some(item => left < item.right && right > item.left && box.top < item.bottom && box.bottom > item.top);
   // 量的是当前位置；换边后的位置按左右对称算。
   const home = pipDodge === "swap" ? {left: window.innerWidth - box.right, right: window.innerWidth - box.left} : {left: box.left, right: box.right};
   const away = {left: window.innerWidth - home.right, right: window.innerWidth - home.left};
   const next = !hits(home.left, home.right) ? "none" : !hits(away.left, away.right) ? "swap" : "hide";
   setPipDodge(current => current === next ? current : next);
  };
  const schedule = () => {if (!frame) frame = window.requestAnimationFrame(check);};
  schedule();
  window.addEventListener("scroll", schedule, {capture: true, passive: true});
  window.addEventListener("resize", schedule);
  const timer = window.setInterval(schedule, 1000); // 新建议、字号变化也会改按钮位置
  return () => {window.removeEventListener("scroll", schedule, {capture: true}); window.removeEventListener("resize", schedule); window.clearInterval(timer); if (frame) window.cancelAnimationFrame(frame);};
 }, [pipMode, pipOpen, pip.side, pipDodge]);
 const playerMounted = !!mediaReady && !mediaError && visible && (!narrow || (pipMode ? pipOpen : videoOpen));
 // 拖动小窗：只左右换边，松手吸附；拖动距离很短当作没拖。
 const pipHandlers = pipMode ? {
  onPointerDown: (event: ReactPointerEvent<HTMLElement>) => {if ((event.target as Element).closest("button")) return; pipDrag.current = {id: event.pointerId, x: event.clientX, moved: false}; event.currentTarget.setPointerCapture?.(event.pointerId);},
  onPointerMove: (event: ReactPointerEvent<HTMLElement>) => {const drag = pipDrag.current; if (!drag || drag.id !== event.pointerId) return; const dx = event.clientX - drag.x; if (Math.abs(dx) > 6) drag.moved = true; setPipShift(dx);},
  onPointerUp: (event: ReactPointerEvent<HTMLElement>) => {const drag = pipDrag.current; pipDrag.current = null; setPipShift(0); if (!drag || !drag.moved) return; const box = event.currentTarget.getBoundingClientRect(); const side = box.left + box.width / 2 < window.innerWidth / 2 ? "left" : "right"; setPipDodge("none"); if (side !== pip.side) changePip({...pip, side});},
  onPointerCancel: () => {pipDrag.current = null; setPipShift(0);},
 } : {};
 useEffect(() => {if (!playerMounted) {setFirstFrame(false); setPlayerStalled(false);}}, [playerMounted]);
 const lights = {...baseLights, video: baseLights.video === "ok" && playerMounted && (!firstFrame || playerStalled) ? "waiting" as const : mediaError && active ? "down" as const : baseLights.video};
 const errorNotice = useMemo(() => error ? toNotice(errorCause ?? new Error(error)) : null, [error, errorCause]);
 // F9: open questions belong to the live session; after a stop they are only in the review.
 const showQuestions = hasSummary(advice) && active;
 // B14 / B15: the tab counts distinct questions the list keeps — no viewer-to-viewer @, none answered aloud.
 const questionCount = showQuestions ? new Set(liveQuestions(advice?.scene, {anchorNames: questionAnchorNames, messages: chatMessages, heard: heardLines}).map(item => item.question.trim())).size : 0;
 const sideTabs: ["events" | "questions" | "summary" | "transcript", string, number][] = [["events", "互动", 0], ...(showQuestions ? [["questions", "问题", questionCount]] as ["questions", string, number][] : []), ...(hasSummary(advice) ? [["summary", "总结", 0]] as ["summary", string, number][] : []), ["transcript", "转写", 0]];
 // A tab that no longer exists (questions after a stop, summary without a scene) falls back to 互动.
 const shownSideTab = sideTabs.some(([key]) => key === sideTab) ? sideTab : "events";
 // A tab that disappeared does not come back on its own later.
 useEffect(() => {if (shownSideTab !== sideTab) setSideTab(shownSideTab);}, [shownSideTab, sideTab]);
 // A panel that just became visible (tab switch, drawer opened) jumps to the newest line when it follows.
 useLayoutEffect(() => {
  if (narrow && !sheetOpen) return;
  if (shownSideTab === "events" && following && feed.current) {feed.current.scrollTop = feed.current.scrollHeight; setUnseen(0);}
  if (shownSideTab === "transcript" && speechFollowing && transcript.current) {transcript.current.scrollTop = transcript.current.scrollHeight; setSpeechUnseen(0);}
 }, [shownSideTab, sheetOpen, narrow]);
 // 直播中能自动就自动: a new line on the stage folds the phone drawer away so it can be read.
 const stageCardId = adviceDisplay.current?.id;
 // …but not while the streamer is using it (touched in the last 8 s, or a viewer menu is open). Only a person's
 // input counts (pointer, click, key, wheel, touch-move) — the page's own scroll-to-newest does not.
 const drawerTouched = useRef(0);
 useEffect(() => {if (stageCardId && !markMenu && Date.now() - drawerTouched.current > DRAWER_IDLE_MS) setSheetOpen(false);}, [stageCardId]);
 useEffect(() => {if (!channelNotice) setNoticeDismissed("");}, [channelNotice?.key]);
 const failed=!starting&&(session?.status==="failed" || session?.status==="interrupted");
 const continuous=session?.continuous===true;
 const continuing=session?.status==="reconnecting"&&Object.values(session?.connections||{}).some(item=>item.status==="reconnecting"&&windowReasons.has(item.reason||""));
 const maintenance=maintenanceNotice(session,now);
 const terminalTitle=maintenance?maintenance.title:failed?"本次陪跑未能继续":session?.stop_reason==="protection_limit"?"这一场已陪满 2 小时":session?.stop_reason==="deadline"?"本次限时陪跑已到时":session?.stop_reason==="platform_offline"?"已确认主播下播":session?.stop_reason==="platform_end_observed"?"已检测到直播源结束":session?.stop_reason==="unattended"?"这一场已自动结束":session?.stop_reason==="operator_stop"?"这一场已由管理员结束":"本次陪跑已停止";
 const terminalMessage=maintenance?maintenance.message:failed?"未能持续取得直播画面，陪跑已停止。这不代表主播已下播；请检查直播间后重试。":session?.stop_reason==="protection_limit"?"每一场最长陪 2 小时，这一场的建议和数据已经存好，可以在复盘里看。还在播的话，点「继续陪跑」接着陪。":session?.stop_reason==="user_stop"?"你已停止本次陪跑，已保存的记录仍可查看。":session?.stop_reason==="platform_offline"?"再次核对已确认当前直播结束，本场陪跑已停止，已保存的记录仍可查看。":session?.stop_reason==="room_changed_or_offline"||session?.stop_reason==="room_changed"?"发现房间或开播状态变了，已停止本次陪跑。请点「检查直播间」再看一次，再开始。":session?.stop_reason==="unattended"?"有 15 分钟没有打开陪跑页，这一场先停了，记录都存好了。还在播的话，点「再开一场」接着陪。":session?.stop_reason==="operator_stop"?"这一场被管理员停下了，记录都存好了。还在播的话，可以再开一场。":"查看实际保存的互动、转写与陪跑记录。";
 const undone = !!session && !active && cancelledSession === session.id;
 const receiveText = lostHere ? "已断开" : undone && !localBusy ? "尚未开始" : loading ? "正在打开" : starting ? (startWaitSeconds >= 20 ? "正在查询直播间（平台响应较慢）" : "正在连接") : continuing ? "正在续接" : session?.status === "running" && continuous ? "陪跑中" : session?.stop_reason === "protection_limit" ? "已陪满 2 小时" : label(session?.status || "idle");
 // 到点前 5 分钟先说一声；计时变琥珀色。到点后先停，出「继续陪跑」续一场（不自动续）。
 const protectionLeftMs = active && continuous && session?.deadline_at && !lostHere ? Date.parse(session.deadline_at) - (now + clockOffset.current) : NaN;
 const protectionSoon = Number.isFinite(protectionLeftMs) && protectionLeftMs > 0 && protectionLeftMs <= PROTECTION_WARN_MS;
 const timedOut = !!session && !active && !starting && cancelledSession !== session.id && session.stop_reason === "protection_limit";
 const receiveStatus = <span className={`lpill ${active && !lostHere ? "receiving" : ""}${lostHere ? " lost" : ""}${protectionSoon ? " warn" : ""}`} role="status"><i/><span className="lpill-text">{receiveText}</span> <b>{starting ? `${Math.floor(startWaitSeconds / 60).toString().padStart(2, "0")}:${(startWaitSeconds % 60).toString().padStart(2, "0")}` : undone ? "00:00" : elapsed(session, now + clockOffset.current)}</b></span>;
 const stopping = session?.status === "stopping";
 const reloadButton = <button type="button" className="btn btn-outline live-lost-reload" onClick={() => window.location.reload()}>刷新页面</button>;
 const stopButton = lostHere ? reloadButton : active ? <button key={`stop:${account.id}:${session?.id}`} className={`btn live-stop-btn${stopArmed ? " armed" : ""}`} disabled={busy || stopping} onClick={event => {if (!stopArmed) {stopArmedAt.current = Date.now(); setStopArmed(true); return;} if (event.detail >= 2 && Date.now() - stopArmedAt.current < STOP_SECOND_CLICK_MS) return; /* only the bounce of one physical double-click is ignored; a deliberate quick double-click (≥150 ms) stops */ setStopArmed(false); setStopRequested(session?.id || null); const target = session?.id; void mutate(async () => {await adviceDisplay.flush(); /* K10: a just-tapped 用上了 is reported first, then the stop */ await control("stop", target);});}}>{stopping || (localBusy && !!stopRequested && stopRequested === session?.id) ? "正在停止…" : stopArmed ? <><i className="stop-ring" aria-hidden="true"/>再点一次停止（3秒）</> : "停止陪跑"}</button> : null;
 // mobile-fit：手机上放大阅读里不放「停止陪跑」（直播中容易误点），停止在顶部「⋯」里。
 const readingControls = <div className="live-reading-controls">{receiveStatus}{!narrow && stopButton}</div>;
 // L-1: the lights are always in the top bar (idle before a start), so starting does not reflow it and move the stage.
 const signalLights = session && !undone ? <LiveSignalLights lights={lights} ended={!active} lost={lostHere} serviceDown={serviceDown} noAudio={noAudio}/> : <LiveSignalLights lights={lights} idle/>;
 // L-4: a stopped session shows one way on (查看本场复盘), no pre-start cards. A session undone with
 // 「先不开始」 (L-7) is not "ended": the page looks as it did before the start.
 const ended = !!session && !active && !starting && !undone;
 // with nothing running, the stage's middle holds the one thing to press.
 // The one start entry: in the middle of the stage before a start and while it connects (「正在连接…」);
 // not while the page is still finding out whether a session already runs (no flash of 「开播了吗？」).
 const stageStart = starting || (!loading && (!session || undone));
  // 「继续陪跑」 keeps its own words while it connects (not 「开播了吗？」).
 const continuingStage = timedOut || (starting && !!session && !active && session.stop_reason === "protection_limit" && cancelledSession !== session.id);
 const stageAction = continuingStage ? <><h3>还在播吗？</h3><p>{aiOff ? "点一下接着陪。AI 建议暂时关闭，本场先记录直播。" : "点一下接着陪，方案的节奏接着往下走。"}</p><button type="button" className="btn btn-primary live-stage-big live-continue" disabled={busy || loading || starting || enabled === false || startBlocked} onClick={() => {const from = session?.id; void mutate(() => start(false, from));}}>{localBusy ? "正在连接…" : "继续陪跑"}</button></>
  : stageStart ? <>{trial ? <><h3>准备好了吗？</h3><p>{aiOff ? "点一下开始陪跑。AI 建议暂时关闭，本场先记录直播。" : "点一下，开始看这个直播间的建议。"}</p></> : <><h3>开播了吗？</h3><p>{aiOff ? "开播后点这里开始陪跑。AI 建议暂时关闭，本场先记录直播。" : "开播后点这里，建议会一条一条出现。你照常播就行，不用盯着它。"}</p></>}<button type="button" className="btn btn-primary live-stage-big" disabled={busy || loading || starting || enabled === false || startBlocked} title={startBlocked ? "还差：确认主播画像" : undefined} onClick={() => void mutate(() => start())}>{localBusy ? "正在连接…" : "开始陪跑"}</button></>
  : null;
 const preStart = !active && !ended;
 // L-7: 「先不开始」 stays for a short while after a one-tap start (and while it is still connecting).
 const auto = autoStart.current;
 // A cancel tapped while connecting is applied as soon as the session is up (even if it came back still starting).
 useEffect(() => {if (cancelPending && active && session && autoStart.current && !localBusy) void mutate(() => undoAutoStart(session.id));}, [cancelPending, active, session?.id, localBusy]);
 const undoOffered = !!auto && (starting || cancelPending || (active && auto.session === session?.id && Date.now() - auto.at < UNDO_AUTO_START_MS));
 const undoButton = undoOffered ? <button type="button" className="live-undo-start" disabled={stopping || (cancelPending && !starting && !active)} onClick={() => {if (active && session && !localBusy) void mutate(() => undoAutoStart(session.id)); else {cancelStart.current = true; setCancelPending(true);}}}>{cancelPending ? "正在取消…" : "先不开始"}</button> : null;
 // ③: who is watching. Chosen once and remembered; read-only while a session runs.
 // G7: one tap on 「今晚」 starts here once the page has read the current state. An already
 // running show is just shown; a blocked or disabled start leaves the normal button and notes.
 const handledStart = useRef(0);
 useEffect(() => {
  if (!startRequest || handledStart.current === startRequest || loading || !visible || busy) return;
  handledStart.current = startRequest;
  onStartRequestHandled?.();
  if (active || enabled === false || startBlocked || interactionBlocked) return;
  void mutate(() => start(true));
 }, [startRequest, loading, visible, busy, active, enabled, startBlocked, interactionBlocked]);
 const settingsButton = <button className="btn btn-ghost live-settings-trigger" ref={settingsTrigger} aria-expanded={settingsOpen} aria-controls="live-workspace-settings" onClick={() => setSettingsOpen(value => !value)}>设置</button>;
 const startButton = <button key={`start:${account.id}`} className="btn btn-primary" disabled={busy || loading || enabled === false || startBlocked} title={startBlocked ? "还差：确认主播画像" : undefined} onClick={() => {const from = timedOut ? session?.id : undefined; void mutate(() => start(false, from));}}>{localBusy ? "正在连接…" : timedOut ? "继续陪跑" : ended ? "再开一场" : "开始陪跑"}</button>;
 // B10: right after a stop, the spot the stop button was in says 「查看本场复盘」 (a hurried
 // second tap must not start a new session); 「再开一场」 sits left of 设置 as a plain button.
 const reviewTopButton = ended && onOpenReview && session ? <button key={`review:${session.id}`} className="btn btn-primary live-review-top" onClick={() => onOpenReview(session.id)}>查看本场复盘</button> : null;
 const againButton = reviewTopButton && !timedOut ? <button key={`again:${account.id}`} className="btn btn-ghost live-start-again" disabled={busy || loading || enabled === false || startBlocked} onClick={() => void mutate(() => start())}>{localBusy ? "正在连接…" : "再开一场"}</button> : null;
 // mobile-fit：手机上顶部只留「‹ 回首页」、信号灯、计时和「⋯」；陪跑没开始时「开始陪跑」照旧在顶部。
 const moreButton = <button type="button" ref={moreTrigger} className="btn btn-ghost live-more-trigger" aria-label={`更多：字号、${replyFlow.enabled ? "大字跟随" : "放大阅读"}、陪跑设置、停止陪跑`} aria-haspopup="dialog" aria-expanded={moreOpen} onClick={() => setMoreOpen(true)}><span aria-hidden="true">⋯</span></button>;
 const backButton = onBackHome ? <button type="button" className="btn btn-ghost live-back-home" aria-label="回首页（陪跑不停）" onClick={onBackHome}><Icon name="right"/></button> : null;
 const controls = narrow
  ? <div className="live-pills live-workspace-controls live-controls-phone">{backButton}{signalLights}{receiveStatus}{undoButton}{!stopButton && !stageAction && !(loading && !session) && startButton}{moreButton}</div>
  : <div className="live-pills live-workspace-controls">{!tablet && signalLights}{receiveStatus}{undoButton}{againButton}{settingsButton}{stopButton || reviewTopButton || (!stageAction && !(loading && !session) && startButton)}</div>;
 const closeViewerCard = useRef(() => setViewerCard(null)).current;
 const viewerCardSession = session?.id;
 useEffect(() => {setViewerCard(null);}, [viewerCardSession]);
 const clearPress = () => {pressStart.current = null; if (pressTimer.current !== null) {window.clearTimeout(pressTimer.current); pressTimer.current = null;}};
 const viewerRole = (item: {author?: string; role?: string | null}) => {
  const manual = item.author ? insiders[item.author] : undefined;
  if (manual === true) return "insider";
  // C: 「不是自己人」 (insider:false) also overrides the automatic 迎宾 / 场控.
  if (manual === false) return undefined;
  const raw = item.role || (item.author ? session?.viewer_roles?.[item.author] : undefined);
  return raw && roleLabels[raw] ? raw : undefined;
 };
 const giftCoverage = session?.capabilities?.gift;
 // The engine echoes the density it is using for this session; until then show the stored choice.
 const shownDensity: AdviceDensity = active && (operatorState?.density || advice?.density) ? (operatorState?.density || advice!.density)! : density;
 const giftPartial = active && (giftCoverage?.status === "partial" || giftCoverage?.status === "unavailable");
 // 主播授权收全礼物: "full" once the own-login feed delivered complete gift frames. Offer
 // "去连接本人账号" only when connecting can still help (not connected, or disconnected).
 const giftFull = active && giftCoverage?.status === "full";
 const giftConnectHelps = giftCoverage?.reason !== "kuaishou_web_gifts" && (!giftCoverage?.reason?.startsWith("owner_authorized") || giftCoverage?.detail === "owner_disconnected");
 const onFeedScroll = () => {
  const node = feed.current;
  if (!node) return;
  if (restoredScroll.current.events === node.scrollTop) {restoredScroll.current.events = null; return;}
  restoredScroll.current.events = null;
  const bottom = node.scrollHeight - node.clientHeight - node.scrollTop <= 24;
  setFollowing(bottom); if (bottom) {setUnseen(0); setEventsClipped(false);}
 };
 const onSpeechScroll = () => {
  const node = transcript.current;
  if (!node) return;
  if (restoredScroll.current.speech === node.scrollTop) {restoredScroll.current.speech = null; return;}
  restoredScroll.current.speech = null;
  const bottom = node.scrollHeight - node.clientHeight - node.scrollTop <= 24;
  setSpeechFollowing(bottom); if (bottom) {setSpeechUnseen(0); setSpeechClipped(false);}
 };
 const limitHit = errorCause instanceof APIError && errorCause.code === "live_parallel_limit";
 const slotList: {key: string; node: ReactNode; urgent?: boolean}[] = [];
 // B5: said first, in plain words, with the one thing that helps (refresh); the raw 404 is not shown.
 if (lostHere) slotList.push({key: "lost", node: <div className="alert live-lost" role="alert">{lostSession?.code === "live_worker_not_holder" ? <span><b>这一场换到别处接着跑了。</b>刷新一下页面就能接着看、接着操作。</span> : <span><b>这一场已经不归这个页面管了。</b>可能在别的浏览器或别的标签页里重新打开过。刷新一下就能看到现在的状态；如果还在陪跑，到那边去停止。</span>}{reloadButton}</div>});
 // 线 3a: the login this room uses has expired — said plainly, first in the slot while the session runs (never a silent fall-back).
 // 共用的登录（source=shared）失效：用后端的说法（需要管理员重新授权），不引导主播去账号接入。
 if (active && session?.login?.state === "expired") slotList.push({key: "login", node: <div className="alert live-login-expired" role="alert"><span><b>{onOpenConnection ? "抖音登录已失效，请到账号接入重新连接抖音。" : "抖音登录已失效，需要重新连接抖音账号。"}</b>现在收不到单条礼物和送礼人昵称。</span>{onOpenConnection && <button className="btn btn-primary btn-sm" onClick={onOpenConnection}>去重新连接</button>}</div>});
 // the five-minute warning goes right after the login notices, ahead of the channel ones.
 if (protectionSoon && protectionWarnDismissed !== session?.id) slotList.push({key: "protection-soon", node: <div className="live-channel-notice live-protection-soon" data-channels="protection"><StatusView tone="channel" compact title={`还有 ${Math.max(1, Math.ceil(protectionLeftMs / 60_000))} 分钟就陪满 2 小时了`} body="到点后这一场会先停下，屏幕上会出现「继续陪跑」，点一下就能接着陪。"><span className="live-channel-notice-actions"><button type="button" className="bb-notice-btn" aria-label="收起这条提示" onClick={() => setProtectionWarnDismissed(session?.id ?? null)}>知道了</button></span></StatusView></div>});
 if (active && !lostHere && touchDevice && awake === "unsupported" && session && awakeHintDismissed !== session.id) slotList.push({key: "awake", node: <div className="live-channel-notice" data-channels="awake"><StatusView tone="channel" compact title="屏幕可能会自己熄灭" body="这个浏览器不能让屏幕一直亮着，请把手机的自动锁屏时间调长。"><span className="live-channel-notice-actions"><button type="button" className="bb-notice-btn" aria-label="收起这条提示" onClick={() => setAwakeHintDismissed(session.id)}>知道了</button></span></StatusView></div>});
 if (noAudio && !noAudioHidden(session?.id)) slotList.push({key: "no-audio", node: <div className="live-channel-notice" data-channels="no-audio"><StatusView tone="channel" compact title="这场直播没有声音" body={noAudioText}><span className="live-channel-notice-actions"><button type="button" className="bb-notice-btn" aria-label="收起这条提示" onClick={() => setNoAudioDismissed(session?.id ?? null)}>知道了</button></span></StatusView></div>});
 // K1 / L-4: the end-of-session banner is always first, with the one 「查看本场复盘」 on the page.
 // 复盘按钮照 main 的规则（窄屏或顶栏没有时）放在提示条里；系统帮找的账号再加一个小入口「添加我自己的账号」。
 if (ended) slotList.push({key: "ended", node: <section className="card live-review-entry live-review-banner"><div><h3>{terminalTitle}</h3><p>{terminalMessage}</p></div>{(onOpenReview && (narrow || !reviewTopButton) || (trial && onConnectOwn)) && <div className="live-review-banner-actions">{onOpenReview && (narrow || !reviewTopButton) && <button className="btn btn-primary" onClick={() => onOpenReview(session!.id)}>查看本场复盘 →</button>}{/* 系统帮找的账号停止后留一个不挡路的小入口。 */}{trial && onConnectOwn && <button type="button" className="link live-connect-own" onClick={onConnectOwn}>添加我自己的账号</button>}</div>}</section>});
 // L-8: over the limit — the running sessions are listed right here, each with 停止这场 / 去看看.
 if (errorNotice && !preparationIssue) slotList.push({key: limitHit ? "limit" : "error", urgent: true, node: <ErrorNotice notice={errorNotice} feature="实时陪跑" onDismiss={() => {setError(""); setErrorCause(null);}}>{limitHit && <LiveLimitPanel key={errorNotice.traceId} accountId={account.id} serverNow={serverNow} busy={busy} onOpenAccount={onOpenAccount} onStart={() => void mutate(() => start())}/>}</ErrorNotice>});
 // F3 / L-3: the page keeps reading by itself. While a session runs, a short blip stays quiet and a longer
 // outage reads like the channel notices (amber, nothing to do); before a session the notice is as before.
 if (serviceDown) slotList.push({key: "service", node: <div className="live-channel-notice" data-channels="service"><StatusView tone="channel" compact title={SERVICE_DOWN_NOTICE.title} body={SERVICE_DOWN_NOTICE.body}/></div>});
 else if (readError && (!active || !readErrorReach.current)) slotList.push({key: "read", node: <ErrorNotice notice={readError} feature="实时陪跑" autoRecover/>});
 if (active && reconnectFeedback.state) slotList.push({key: "reconnect", node: <ReconnectFeedback state={reconnectFeedback.state} onDismiss={reconnectFeedback.dismiss}/>});
 // L-3: one sentence for the sound in every browser, always with 立即重连.
 if (active && channelNotice && noticeDismissed !== channelNotice.key && !serviceDown) slotList.push({key: "channel", node: <div className="live-channel-notice" data-channels={channelNotice.key}><StatusView tone="channel" compact title={noticeParts(channelNotice.text).title} body={noticeParts(channelNotice.text).body}><span className="live-channel-notice-actions">{(channelNotice.down.includes("audio") || channelNotice.down.includes("video")) && <button type="button" className="bb-notice-btn" disabled={busy || session?.status === "stopping"} onClick={reconnectNow}>立即重连</button>}<button type="button" className="bb-notice-btn" aria-label="收起这条提示" onClick={() => setNoticeDismissed(channelNotice.key)}>知道了</button></span></StatusView></div>});
 if (enabled === false) slotList.push({key: "disabled", node: <div className="alert" role="status">当前暂不能开始陪跑，陪跑尚未开始。</div>});
 if (preStart && preparationIssue) slotList.push({key: "prep-changed", node: <section className="card preparation-required" role="status"><div><h3>今晚方案有变化</h3><p>{error || publicText(preparation?.message, "今晚方案有变化，请到播前准备页查看。")}</p></div>{onOpenPreparation && <button className="btn btn-primary" disabled={busy} onClick={onOpenPreparation}>去播前准备 <Icon name="arrow"/></button>}</section>});
 if (preStart && profileMissing) slotList.push({key: "profile-missing", node: startBlocked ? <section className="card preparation-required" role="status"><div><h3>开始陪跑还差一步</h3><GateHint title="还差" gates={[{key: "profile", text: "主播画像还没生成好（陪跑要按你的画像出建议）", action: onOpenProfile ? "去看画像进度" : undefined}]} onAction={() => onOpenProfile?.()}/></div></section> : <section className="card preparation-required" role="status"><div><h3>{profileStopped ? "画像这次没整理出来，可以先开始陪跑" : "主播画像还在生成，可以先开始陪跑"}</h3><p>{aiOff ? "AI 建议暂时关闭，本场先记录直播。" : draftStart ? "先按已经读到的资料出建议，可能没那么像你；画像好了本场会自动换用。" : profileStopped ? "先按主页信息和直播现场出建议；画像整理好后本场会自动换用。" : "先按主页信息和直播现场出建议；画像好了本场会自动换用，不用停下来。"}</p></div>{onOpenProfile && <button className="btn btn-outline" disabled={busy} onClick={onOpenProfile}>去看主播画像 <Icon name="arrow"/></button>}</section>});
 if (preStart && !continuingStage && !trial && onTryOthers) slotList.push({key: "try-others", node: <section className="card preparation-optional tg-try-card" role="status"><div><h3>自己还没开播？</h3><p>可以让系统帮你找一个正在开播的主播，先看看陪跑效果，不影响对方。</p></div><button className="btn btn-outline" disabled={busy} onClick={onTryOthers}>让系统帮我找一个正在开播的主播</button></section>});
 if (active && session?.profile_pending) slotList.push({key: "profile-pending", node: <div className="live-profile-pending"><StatusView tone="channel" compact title={aiOff ? "AI 建议暂时关闭，本场先记录直播。" : session.profile_job_running === false ? "画像这次还没整理出来，先按主页信息和直播现场出建议；画像整理好会自动换用。" : `画像还在生成，先按主页信息和直播现场出建议；${typeof session.profile_job_remaining_seconds === "number" ? `完整画像约 ${Math.max(1, Math.ceil(session.profile_job_remaining_seconds / 60))} 分钟后自动换上。` : "画像好了会自动换用。"}`} actionLabel={onOpenProfile ? "看画像进度" : undefined} onAction={onOpenProfile}/></div>});
 if (profileJustUpgraded) slotList.push({key: "profile-upgraded", node: <div className="alert success live-profile-upgraded" role="status"><span>{aiOff ? "画像好了，本场已换用。" : "画像好了，接下来的建议会更贴你。"}</span></div>});
 if (active && session?.profile_draft) slotList.push({key: "profile-draft", node: <div className="alert" role="status"><span>{aiOff ? "本场用的是还没生成完的画像。AI 建议暂时关闭，本场先记录直播。" : "本场用的是还没生成完的画像，建议可能没那么像你；画像好了会自动换用。"}</span>{onOpenProfile && <button className="btn btn-ghost btn-sm" onClick={onOpenProfile}>去看主播画像</button>}</div>});
 if (active && !session?.profile_draft && !!session?.profile_live_drafts) slotList.push({key: "profile-live", node: <div className="alert" role="status"><span>本场还用了上次直播整理的 {session.profile_live_drafts} 条从直播里补充的画像。</span>{onOpenProfile && <button className="btn btn-ghost btn-sm" onClick={onOpenProfile}>去看看</button>}</div>});
 // AI 关时开始陪跑不带今晚方案（后端留给 AI 恢复后的下一场），所以不说「已同步」，如实说先留着。
 if (preStart && aiOff && !preparationIssue && preparation?.session_plan?.status === "confirmed") slotList.push({key: "prep-kept", node: <section className="card preparation-synced" role="status"><div><h3>今晚方案先留着</h3><p>AI 建议暂时关闭，本场先记录直播。AI 建议今晚恢复的话，下一场接着用这份方案。</p></div></section>});
 if (preStart && !aiOff && !preparationIssue && preparation?.session_plan?.status === "confirmed") slotList.push({key: "prep-synced", node: <section className="card preparation-synced" role="status"><div><h3>今晚方案已同步到实时陪跑</h3><p>{preparation.session_plan.summary || "开始陪跑后，建议会按方案的节奏、重点用户和禁聊话题来出。"}</p></div></section>});
 if (preStart && onOpenPreparation && !preparationIssue && !profileMissing && preparation && preparation.status !== "ready" && preparation.session_plan?.status !== "confirmed") slotList.push({key: "prep-optional", node: <section className="card preparation-optional" role="status"><div><h3>播前准备（可选）</h3><p>不做也能直接开始陪跑，陪跑只用你的画像和直播经验出建议。花几分钟和助理聊聊，建议会更贴这场的安排。</p></div>{onOpenPreparation && <button className="btn btn-outline" disabled={busy} onClick={onOpenPreparation}>去做播前准备 <Icon name="arrow"/></button>}</section>});
 // An error that needs an answer goes first and opens the slot (over the page), even after a stop.
 // B11: an error goes first but stays in the row (its own place, one line); only the 名额已满
 // panel, which lists sessions to stop, still opens by itself.
 const slotItems = [...slotList.filter(item => item.urgent), ...slotList.filter(item => !item.urgent)], slotUrgent = slotList.some(item => item.urgent && item.key === "limit");
 return <div ref={rootRef} className={`page page-live live-workspace${pipMode && pipOpen && pipDodge !== "hide" ? ` has-pip has-pip-${pipSide}` : ""}${bigFollow && active && replyFlow.enabled ? " is-big" : ""}${stageStart ? " is-idle" : ""}${pipMode && replyFlow.enabled ? ` has-pip-lane has-pip-lane-${pipOpen && pipDodge !== "hide" ? pipSide : pip.side}` : ""}`}>
  {visible && headerActionsTarget ? createPortal(controls, headerActionsTarget) : visible ? <div className="live-inline-controls">{controls}</div> : null}
  {/* G2: on tablet widths (761–1099, see `tablet`) the top bar has no room; the lights sit in a slim row here instead.
      L-1: the row is always there on tablets (empty before a session), so a start does not move the stage. */}
  {visible && tablet && <div className="live-lights-row">{signalLights}</div>}
  {/* L-1 (R3): every notice lives in one fixed-height slot above the stage. The first one shows; the
      rest fold behind 「还有 N 条」 and open over the page, never pushing the stage down. Errors that need
      an answer open by themselves (still over the page). */}
  <div className={`live-slot${slotOpen || slotUrgent ? " open" : ""}${slotItems.length > 1 && !slotUrgent ? " has-more" : ""}`} data-count={slotItems.length || undefined}>
   <div className="live-status-stack">{slotItems.map(item => <div key={item.key} className="live-slot-item" data-slot={item.key}>{item.node}</div>)}</div>
   {slotItems.length > 1 && !slotUrgent && <button type="button" className="live-slot-more" aria-expanded={slotOpen} onClick={() => setSlotOpen(value => !value)}>{slotOpen ? "收起" : `还有 ${slotItems.length - 1} 条`}</button>}
  </div>
  <div className={`live-workspace-grid live-stage-grid${showQuestions ? " has-questions" : ""}`} data-tab={shownSideTab} data-sheet={narrow && sheetOpen ? "open" : undefined}>
   {/* G1: one dark stage (the line to say), the 点名 strip and 「接下来」 below it; everything else on the right. */}
   <div className="live-stage-col">
   <FlavorContext.Provider value={replyFlow.enabled && active ? flavorSlot : null}><AdvicePanel infoDot={infoDot} pk={pkLine} state={advice} display={adviceDisplay} flow={replyFlow} active={active} basisTag={basisTag(channelNotice?.down || [], active && session?.connections?.events?.status === "not_connected")} busy={busy} visible={visible} sessionControls={readingControls} ended={ended} onOpenReview={undefined /* L-4: the one 「查看本场复盘」 is in the banner above */} onControl={action => void mutate(() => controlAdvice(action))} onRollcallDone={throughSeq => void mutate(() => clearRollcall(throughSeq))} scale={adviceScale} onScaleChange={changeAdviceScale} readRequest={readRequest} hearing={hearingOn ? {lastHeardAt: lastHeardAt || null, now} : undefined} bigFollow={bigFollow} onBigFollow={setBigFollow} stageAction={stageAction}/></FlavorContext.Provider>
   </div>
   <aside className="live-side" aria-label="画面与互动" onPointerDownCapture={() => {drawerTouched.current = Date.now();}} onClickCapture={() => {drawerTouched.current = Date.now();}} onWheelCapture={() => {drawerTouched.current = Date.now();}} onTouchMoveCapture={() => {drawerTouched.current = Date.now();}} onKeyDownCapture={() => {drawerTouched.current = Date.now();}}>
   <div className="live-aux" aria-label="画面与本场状态">
    {pipMode && !pipOpen && <button type="button" className={`live-pip-tab live-pip-${pip.side}`} onClick={() => {if (shortScreen) setShortOpened(true); changePip({...pip, open: true});}}>直播画面</button>}
    {/* MOB-24: the picture stepped aside so it does not cover 用上了/不合适; an edge label says so (it comes back by itself). */}
    {pipMode && pipOpen && pipDodge === "hide" && <span className={`live-pip-tab live-pip-hint live-pip-${pip.side}`} role="status">画面让开了</span>}
    <section ref={pipRef} className={`card video-card${videoOpen ? " video-open" : ""}${pipMode ? ` live-pip live-pip-${pipSide}${pipOpen ? "" : " live-pip-closed"}${pipDodge === "hide" ? " live-pip-dodge" : ""}${pipShift ? " live-pip-dragging" : ""}` : ""}`} style={pipMode && pipShift ? {transform: `translateX(${pipShift}px)`} : undefined} {...pipHandlers} data-status={active ? "live" : "ready"} data-frame={mediaError ? "failed" : firstFrame ? "shown" : mediaReady ? "ready" : "none"} aria-label="真实直播画面"><div className="video-stage">
     {playerMounted ? <LiveVideo key={directFirst ? `${session!.id}:direct-first:${videoRemount}` : `${session!.id}:${session!.epoch || 0}:${videoRemount}`} directFirst={directFirst} src={mediaURL!} playbackIntent={playbackIntent.current} onFailure={() => setMediaError(true)} onEvent={playerEvent} onStale={() => {setFirstFrame(false); setPlayerStalled(false); setVideoRemount(value => value + 1);}}/> : <div className="v-overlay"><div className="v-center"><Icon name="play"/><strong>{mediaError ? "画面暂时无法播放" : failed ? "画面接入失败" : mediaDegraded && active ? "画面恢复后自动显示" : continuing ? "正在续接直播画面" : active && session?.picture_unavailable ? "这场画面暂时看不到，声音和建议照常" : active ? "等待直播画面" : ended ? "本场已结束" : "开始后显示真实直播画面"}</strong></div></div>}
    </div>{pipMode ? <button type="button" className="live-pip-close" aria-label="收起直播画面" onClick={() => {setShortOpened(false); changePip({...pip, open: false});}}><Icon name="x"/></button> : <button className="chip-btn live-video-toggle" aria-expanded={videoOpen} onClick={() => setVideoOpen(value => !value)}>{videoOpen ? "收起画面" : "展开画面"}</button>}{mediaError && <div className="live-channel-error"><p>画面暂时播放不了，互动与转写不受影响。</p>{active && <button className="chip-btn" disabled={busy || session?.status === "stopping"} onClick={reconnectNow}>重新连接画面</button>}</div>}</section>
    <div className="metric-row"><section className="card metric" aria-label="当前在线"><div><small>当前在线{infoDot?.("stats")}</small><strong>{groupDigits(onlineText)}</strong></div></section><section className="card metric" aria-label="本场均值"><div><small>本场均值</small><strong>{groupDigits(averageText)}</strong></div></section><details className="live-info metric-info"><summary aria-label="人气统计说明">说明</summary><p>刚连上时人数会乱跳，稳定了才显示。本场均值从开始陪跑算起，不是整场直播的。没收到的时段不算进去。</p></details></div>
    {/* B12: no plan (always so before the first plan) → no rhythm card. With a plan it follows the clock;
        a segment picked by hand wins, and 「不对，改一下」 is the small way to pick one. */}
    {!!displayedPlan?.segments?.length && <section className="card phase-card"><div className="phase-summary"><div><small>当前节奏</small><strong>{phaseTitle || "—"}</strong></div>{active && <button className="chip-btn phase-fix" aria-expanded={phaseOpen} onClick={() => setPhaseOpen(value => !value)}>{phaseOpen ? "收起" : "不对，改一下"}</button>}</div>{phaseOpen && active && <div className="phase-choices">{displayedPlan.segments.map((segment, index) => <button key={index} className={`ph ${phaseIndex === index ? "on" : ""}`} disabled={busy || !active} aria-pressed={phaseIndex === index} aria-label={`标记当前节奏：${segment.title}`} onClick={() => {setPhaseOpen(false); void mutate(() => recordOperator({kind: "phase", phase_index: index}));}}><b>{segment.title}</b><small>{segment.minutes} 分钟</small></button>)}<small>按播前方案的时长自动往下走；选一个就从这里接着走。</small></div>}{operatorNoticeKind === "phase" && operatorNotice && <p className="local-notice" role="status">{operatorNotice}</p>}</section>}
   </div>
   <div className="live-side-tabbar"><div className="live-side-tabs" role="tablist" aria-label="互动、问题、总结、转写">{narrow && <button id="live-tab-advice" type="button" role="tab" className={`live-tab-advice${sheetOpen ? "" : " on"}`} aria-selected={!sheetOpen} onClick={() => setSheetOpen(false)}>建议</button>}{sideTabs.map(([key, name, count]) => <button key={key} id={`live-tab-${key}`} type="button" role="tab" aria-selected={narrow ? sheetOpen && shownSideTab === key : shownSideTab === key} aria-controls={`live-panel-${key === "summary" || key === "transcript" ? "speech" : key}`} className={(narrow ? sheetOpen && shownSideTab === key : shownSideTab === key) ? "on" : undefined} aria-expanded={narrow ? sheetOpen && shownSideTab === key : undefined} onClick={() => {if (narrow) setSheetOpen(open => !(open && shownSideTab === key)); setSideTab(key);}}>{name}{!!count && <b>{count}</b>}</button>)}</div>{narrow && hasAssistant && <button type="button" className="live-side-assistant" ref={assistantButton} onClick={() => {setSheetOpen(false); document.querySelector<HTMLButtonElement>(".ast-launcher")?.click();}}>助理</button>}</div>
   {/* All panels stay mounted (their scroll positions and follow states survive); CSS shows the chosen one. */}
   <div className={`live-side-panel${shownSideTab === "events" ? " on" : ""}`} data-panel="events" id="live-panel-events" role="tabpanel" aria-labelledby="live-tab-events">
   <section className="card live-text-card live-events-card" aria-label="实时互动">
    <div className="live-text-head"><h3>实时互动{infoDot?.("feed")}</h3>{giftPartial && <details className={`live-gift-partial${giftCoverageLabel(giftCoverage) === "已登录·等待礼物" ? " is-waiting" : ""}`}><summary>{giftCoverageLabel(giftCoverage)}</summary><div className="live-gift-partial-pop"><p>{publicText(giftCoverage?.message, "有些礼物和送礼人这里看不到；下方显示的都是实际收到的。")}</p>{onOpenConnection && giftConnectHelps && <button className="btn btn-outline btn-sm" onClick={onOpenConnection}>去连接本人账号 <Icon name="arrow"/></button>}</div></details>}{giftFull && <span className="live-gift-full" title={publicText(giftCoverage?.message, "") || undefined}>完整礼物</span>}<details className="live-info"><summary aria-label="互动说明">说明</summary><p>长按（电脑上右键）一位观众，可以标为「自己人」，他的消息就不再出建议。进场只显示人次，点赞和礼物连击各合并成一条。这里只列收到的消息，没收到的不代表没有。{maskedFeed && "这场昵称被平台打了码，同一个打码昵称可能是不同的人。"}{unknownCount > 0 && `另有 ${unknownCount} 条消息暂时认不出是什么，没有列出。`}</p></details></div>
    {connection("events")?.message && connection("events")?.status === "unavailable" && <p className="live-channel-error" role="status">{publicText(connection("events")?.message, "实时互动暂时没有接上。")}</p>}
    <div className="feed-summary" role="group" aria-label="互动筛选">{session?.connections?.events?.status !== "not_connected" && <><span className="feed-enter-count">{active ? `最近 1 分钟 +${enterRecent} 人次进场` : `本页已收到 ${feedState.enterTotal} 人次进场`}</span><button className="chip-btn" disabled={chatOnly} onClick={() => changeFeedView(() => setShowEnters(value => !value))}>{showEnters ? "收起进场" : "查看进场"}</button></>}<span className="feed-filter"><button className="chip-btn" aria-pressed={!chatOnly} onClick={() => changeFeedView(() => setChatOnly(false))}>全部</button><button className="chip-btn" aria-pressed={chatOnly} onClick={() => changeFeedView(() => setChatOnly(true))}>只看弹幕</button></span></div>
    {!!feedState.board?.length && <ContributionBoard rows={feedState.board} onOpen={row => setViewerCard({author: row.author, nickname: row.nickname, info: row})}/>}
    {viewerCard && (cardRole => <ViewerCard key={`${viewerCard.author || ""}:${viewerCard.nickname || ""}`} profile={profileFor(feedState, viewerCard)} platform={account.platform} onClose={closeViewerCard} staff={cardRole && viewerCard.author ? {label: roleLabels[cardRole], onOrdinary: () => {setViewerCard(null); void markInsider(viewerCard.author!, viewerCard.nickname || undefined, false);}} : undefined}/>)(viewerRole({author: viewerCard.author}))}
    <div className={`feed ${fontSize > 1 ? "feed-larger" : ""}`} ref={feed} onScroll={onFeedScroll} tabIndex={0} role="log" aria-label="直播互动消息" aria-live="off">{!events.length ? <div className="feed-empty"><strong>{account.platform === "kuaishou" && (!connection("events") || ["not_connected", "failed"].includes(connection("events")?.status || "")) ? "快手实时互动暂未接入" : chatOnly ? "暂未收到弹幕" : feedState.enterTotal ? "暂未收到弹幕等互动，进场已收起" : "等待本次连接收到互动"}</strong><p>未收到不等于直播间没有消息。</p></div> : groupGiftRuns(events, item => !!viewerRole(item)).map(entry => entry.run ? <article className="ev ev-gift ev-giftrun" key={entry.run.key} data-scroll-key={entry.run.key}><span className="ev-giftrun-icon" aria-hidden="true">礼</span><div className="ev-main"><strong className="ev-who">收到礼物 {entry.run.count} 次{entry.run.viewers > 1 ? ` · ${entry.run.viewers} 位观众` : ""}{entry.run.diamonds ? ` · 约 ${entry.run.diamonds} ${giftUnit(account.platform)}` : ""}</strong><p className="ev-text"><small className="ev-note">平台没给送礼人昵称，数量未核验</small></p><div className="ev-meta"><time dateTime={entry.run.last}>{clock(entry.run.first)}{entry.run.count > 1 ? `–${clock(entry.run.last)}` : ""}</time></div></div></article> : (item => {const role = viewerRole(item); const markable = !!item.author && item.kind !== "enter"; return <article className={`ev ev-${item.kind}${role ? ` ev-role-${role}` : ""}`} key={item.key} data-scroll-key={item.key} onContextMenu={markable ? event => {event.preventDefault(); setMarkMenu({key: item.key, author: item.author!, nickname: item.nickname || undefined});} : undefined} onPointerDown={markable ? event => {
      // Long-press is for touch/pen only (mouse uses right-click), never from a button inside the row
      // except the name (a tap opens the profile card, a long press still marks 自己人).
      if (event.pointerType === "mouse" || (event.target as HTMLElement).closest("button:not(.vi-name)")) return;
      clearPress(); pressFired.current = false; pressStart.current = {x: event.clientX, y: event.clientY};
      pressTimer.current = window.setTimeout(() => {pressFired.current = true; setMarkMenu({key: item.key, author: item.author!, nickname: item.nickname || undefined});}, LONG_PRESS_MS);
     } : undefined} onPointerMove={event => {const start = pressStart.current; if (start && Math.hypot(event.clientX - start.x, event.clientY - start.y) > 10) clearPress();}} onPointerUp={() => {if (pressFired.current) {pressFired.current = false; pressReleasedAt.current = Date.now();} clearPress();}} onPointerLeave={clearPress} onPointerCancel={clearPress} onClickCapture={event => {
      // The click that ends a long-press must not also press 优先回应; later taps (in the menu) go through.
      if (Date.now() - pressReleasedAt.current < 400 && !(event.target as HTMLElement).closest(".ev-mark-menu")) {pressReleasedAt.current = 0; event.stopPropagation(); event.preventDefault();}
     }}><ViewerAvatar name={item.nickname} url={item.masked ? undefined : item.info?.avatar} size={30}/><div className="ev-main"><strong className="ev-who">{item.nickname ? <button type="button" className="vi-name" aria-label={`${item.nickname} 的资料`} onClick={() => setViewerCard({author: item.author, nickname: item.nickname, masked: item.masked, info: item.info})}>{item.nickname}</button> : item.kind === "gift" ? "观众（平台未给昵称）" : "昵称未返回"}{role && <span className={`ev-role ev-role-tag-${role}`}>{roleLabels[role]}</span>}<ViewerBadges info={{...item.info, rank: boardRankOf(feedState, item.author)}} compact={item.kind === "enter" || item.kind === "like"}/></strong><p className="ev-text">{item.text}{item.kind === "gift" && item.priceBasis === "free_unofficial" && <small className="ev-note" title="免费礼物，不计收入">免费礼物</small>}{item.kind === "gift" && typeof item.value === "number" && item.priceBasis !== "free_unofficial" && <small className="ev-note ev-gift-value" title={item.priceBasis === "reference_unofficial" ? "参考价，不是平台标价" : `${account.platform === "kuaishou" ? "快手快币" : "抖音钻石"}，按平台礼物单价×数量估算`}>{item.value}{giftUnit(account.platform)}{item.priceBasis === "reference_unofficial" ? "·参考价" : ""}</small>}{item.kind === "gift" && item.unlisted && <small className="ev-note" title="平台礼物表里没有这个编号，显示平台原编号">未收录礼物</small>}{item.kind === "gift" && <small className="ev-note">数量未核验</small>}{(item.kind === "like" || item.kind === "gift") && item.masked && <small className="ev-note" title="平台对昵称打码，同一打码昵称可能是多位观众">可能多人</small>}</p><div className="ev-meta"><time dateTime={item.received_at}>{clock(item.received_at)}</time>{SHOW_OPERATOR_TOOLS && item.event_seq !== undefined && <button className="ev-pri" disabled={busy || !active} aria-pressed={operatorState?.priority_event_seq === item.event_seq} title="把这条真实互动标记为优先，AI 分析决定如何回应" onClick={() => void mutate(() => recordOperator({kind: "priority", event_seq: item.event_seq!}))}>{operatorState?.priority_event_seq === item.event_seq ? "已标记优先" : "优先回应"}</button>}</div>{markMenu?.key === item.key && <div className="ev-mark-menu" role="group" aria-label={`标记 ${item.nickname || "这位观众"}`}>{role ? <button className="chip-btn" onClick={() => void markInsider(markMenu.author, markMenu.nickname, false)}>{role === "insider" ? "取消自己人" : `不是${roleLabels[role]}，取消标记`}</button> : <button className="chip-btn" onClick={() => void markInsider(markMenu.author, markMenu.nickname, true)}>标为自己人</button>}<button className="chip-btn" onClick={() => setMarkMenu(null)}>取消</button><small>自己人的消息只作背景，不触发建议、不算没接住的问题</small></div>}</div></article>;})(entry.item))}</div>
    {markNotice && <p className="local-notice" role="status">{markNotice}</p>}
    {operatorNoticeKind === "priority" && operatorNotice && <p className="local-notice" role="status">{operatorNotice}</p>}
    {eventsClipped && <p className="live-history-notice" role="status">更早互动已移出当前列表</p>}
    <div className="live-text-tools"><button className="chip-btn follow-control" onClick={() => {setEventsClipped(false);setFollowing(value => !value); if (!following) setUnseen(0);}} aria-pressed={!following}>{following ? "暂停互动滚动" : `回到最新互动${unseen ? ` · ${unseen}条` : ""}`}</button><button className="chip-btn" onClick={toggleFontSize} aria-label={fontSize === 1 ? "放大互动字号" : "恢复互动字号"}>{fontSize === 1 ? "A+" : "A−"}</button><small>{events.length} 条</small></div>
   </section>
   </div>
   {showQuestions && <div className={`live-side-panel${shownSideTab === "questions" ? " on" : ""}`} data-panel="questions" id="live-panel-questions" role="tabpanel" aria-labelledby="live-tab-questions"><OpenQuestionsPanel advice={advice} sessionId={session?.id} messages={chatMessages} anchorNames={questionAnchorNames} heard={heardLines}/></div>}
   <div className={`live-side-panel${shownSideTab === "summary" || shownSideTab === "transcript" ? " on" : ""}`} data-panel="speech" id="live-panel-speech" role="tabpanel" aria-labelledby="live-tab-transcript">
   <LiveSummaryPanel view={shownSideTab === "summary" || shownSideTab === "transcript" ? shownSideTab : undefined} hideTabs onView={view => setSideTab(view)} advice={advice} messages={chatMessages} transcriptHead={<><details className="live-info"><summary aria-label="转写说明">说明</summary><p>这里是听到的声音转成的文字，歌词和连麦的声音也会进来。{latestSpeech.some(item => item.speaker === "host" || item.speaker === "opponent") ? "「我们主播 / 对面」是程序判断的，可能有误。" : ""}刚出来的文字可能会自动更正。</p></details></>} onTranscriptShown={() => {const node = transcript.current; if (speechFollowing && node) {node.scrollTop = node.scrollHeight; setSpeechUnseen(0);}}}>
    {asrAvailable === false && <p className="live-channel-error" role="status">{speechUnavailable}</p>}
    <div className={`feed speech-feed ${speechFontSize > 1 ? "feed-larger" : ""}`} ref={transcript} onScroll={onSpeechScroll} tabIndex={0} role="log" aria-label="直播语音转写" aria-live="off">{!latestSpeech.length ? <div className="feed-empty"><strong>{noAudio ? "这场直播没有声音" : asrState?.status === "failed" || asrAvailable === false ? "转写暂不可用" : "等待直播中的讲话"}</strong><p>{noAudio ? noAudioText : "只展示本场实际收到的音轨转写。"}</p></div> : latestSpeech.map(item => {const tag = shownSpeechTag(speechTagFor(advice, item.id), item.speaker, item.pk_phase), speaker = speakerTagFor(item.speaker, tag, item.pk_phase); return <article className={`ev ev-speech ${item.is_final ? "speech-final" : "speech-provisional"}${tag === "唱歌歌词" ? " speech-lyric" : ""}${speaker ? ` speech-by-${speaker}` : ""}`} key={speechKey(item)} data-scroll-key={speechKey(item)}><time>{item.start_ms != null ? `${Math.floor(item.start_ms / 60000).toString().padStart(2, "0")}:${Math.floor(item.start_ms / 1000 % 60).toString().padStart(2, "0")}` : clock(item.received_at)}</time><SpeakerTag kind={speaker}/>{speaker !== "sing" && <SpeechTag label={tag}/>}<p>{item.text}</p></article>;})}</div>
    {speechClipped && <p className="live-history-notice" role="status">更早转写已移出当前列表</p>}
    <div className="live-text-tools"><button className="chip-btn follow-control" onClick={() => {setSpeechClipped(false);setSpeechFollowing(value => !value); if (!speechFollowing) setSpeechUnseen(0);}} aria-pressed={!speechFollowing}>{speechFollowing ? "暂停转写滚动" : `回到最新转写${speechUnseen ? ` · ${speechUnseen}条` : ""}`}</button><button className="chip-btn" onClick={toggleSpeechFontSize} aria-label={speechFontSize === 1 ? "放大转写字号" : "恢复转写字号"}>{speechFontSize === 1 ? "A+" : "A−"}</button><button className="chip-btn" onClick={openSpeechReading} disabled={!latestSpeech.length} aria-label="放大阅读转写">放大</button></div>
   </LiveSummaryPanel>
   </div>
   </aside>
  </div>
  {visible && narrow && moreOpen && <div className="live-more-backdrop" onClick={event => {if (event.target === event.currentTarget) closeMore();}}><section ref={moreSheet} className="live-more-sheet" role="dialog" aria-modal="true" aria-label="陪跑菜单">
   <BottomSheetGestures sheet={moreSheet} onClose={closeMore}/>
   <div className="live-more-grab" aria-hidden="true" data-sheet-handle/>
   <div className="live-more-head" data-sheet-handle><h2>陪跑</h2><button type="button" className="icon-btn" autoFocus aria-label="关闭菜单" onClick={closeMore}><Icon name="x"/></button></div>
   <div className="live-more-row"><span><b>建议字号</b><small>记在这台手机上</small></span><span className="live-more-scale"><button type="button" className="btn btn-outline" disabled={adviceScale === 0} aria-label="缩小建议字号" onClick={() => changeAdviceScale(adviceScale - 1)}>A−</button><button type="button" className="btn btn-outline" disabled={adviceScale === 3} aria-label="放大建议字号" onClick={() => changeAdviceScale(adviceScale + 1)}>A+</button></span></div>
   {replyFlow.enabled ? <button type="button" className="live-more-row" onClick={() => {closeMore(); setSheetOpen(false); setBigFollow(!bigFollow);}}><span><b>{bigFollow ? "退出大字跟随" : "大字跟随"}</b><small>只看建议，大字，新建议自动换上</small></span><Icon name="expand"/></button> : <button type="button" className="live-more-row" disabled={!active} onClick={() => {closeMore(); setSheetOpen(false); setReadRequest(value => value + 1);}}><span><b>放大阅读</b><small>只看建议，大字</small></span><Icon name="expand"/></button>}
   <button type="button" className="live-more-row" onClick={() => {closeMore(); setSettingsOpen(true);}}><span><b>陪跑设置</b><small>建议多少、换建议方式、节目桥段</small></span><Icon name="sliders"/></button>
   {stopButton && <div className="live-more-stop">{stopButton}<small>停止后不再出建议，本场复盘自动生成。</small></div>}
  </section></div>}
  {visible && settingsOpen && <section className="live-settings-panel card" id="live-workspace-settings" role="region" aria-label="陪跑设置"><div className="live-settings-head"><h2>陪跑设置</h2><button className="icon-btn" autoFocus aria-label="关闭陪跑设置" onClick={closeSettings}><Icon name="x"/></button></div><div className="live-room-identity"><strong>{account.nickname}{sessionName(session?.started_at) ? ` · ${sessionName(session?.started_at)}` : ""}</strong>{room ? <details className="live-room-details"><summary>详情</summary><small>直播间：{room.owner_nickname || account.nickname} · 房间号 {room.room_id || room.id || room.web_rid || "平台未提供"}</small></details> : <small>开始前会核对当前账号和直播间归属。</small>}{roomLink && <a href={roomLink} target="_blank" rel="noreferrer">打开真实直播间 ↗</a>}<p>{active && room?.status === "live" ? "平台核验：直播中" : room?.status === "live" ? "上次核验在播 · 当前待核对" : "平台状态待核对"}</p></div><div className="live-settings-options"><label className="live-check"><input type="checkbox" disabled={active || busy || asrAvailable === false} checked={asrEnabled && asrAvailable !== false} onChange={event => setAsrEnabled(event.target.checked)}/>语音转文字</label><label className="live-check"><input type="checkbox" disabled={active || busy || advice?.available === false} checked={adviceEnabled && advice?.available !== false} onChange={event => setAdviceEnabled(event.target.checked)}/>实时建议</label>{!active && !(adviceEnabled && advice?.available !== false) && advice?.available !== false && <small className="live-advice-off-note">{asrEnabled && asrAvailable !== false ? ADVICE_OFF_NOTE : ADVICE_OFF_NOTE_NO_ASR}</small>}<div className="live-density" role="radiogroup" aria-label="建议数量"><span>建议</span>{(["more", "standard", "less"] as AdviceDensity[]).map(value => <button key={value} type="button" role="radio" aria-checked={shownDensity === value} className={`chip-btn${shownDensity === value ? " on" : ""}`} disabled={busy} onClick={() => void changeDensity(value)}>{ADVICE_DENSITY_LABELS[value]}</button>)}<small>{shownDensity === "more" ? "冷场时更勤快地给话题和带播" : shownDensity === "less" ? "只在提问、PK 和明显冷场时出卡" : "按直播间冷热自动调节（推荐）"}</small>{densityNotice && <small role="status">{densityNotice}</small>}</div><div className="live-density live-switch-mode" role="radiogroup" aria-label="换建议的方式"><span>换建议</span>{([["auto", "自动换"], ["manual", "点了才换"]] as const).map(([value, text]) => <button key={value} type="button" role="radio" aria-checked={adviceDisplay.switchMode === value} className={`chip-btn${adviceDisplay.switchMode === value ? " on" : ""}`} onClick={() => adviceDisplay.setSwitchMode(value)}>{text}</button>)}<small>{adviceDisplay.switchMode === "manual" ? `每条至少停 ${ADVICE_PROTECT_SECONDS} 秒；下一条就绪后点一下再换。` : `每条至少停 ${ADVICE_PROTECT_SECONDS} 秒，之后自动换下一条（推荐）。`}</small></div>{/* ⑨：「节目桥段」常驻开关，默认开、按账号记住；状态在 useAdviceDisplay，和舞台卡上的桥段按钮同一份。 */}<div className="live-bridge-setting"><label className="live-check"><input type="checkbox" checked={adviceDisplay.bridgeOn} onChange={event => adviceDisplay.setBridgeOn(event.target.checked)}/>节目桥段</label><small>收到大礼物、大哥连着几场送礼时，在建议下面多给几句可以照着念的话。陪跑中也能随时开关，这个账号会记住。</small></div><AdviceStyleSetting accountId={account.id}/><div className="live-density live-appearance" role="radiogroup" aria-label="外观"><span>外观</span>{([["auto", "跟随系统"], ["light", "总是浅色"]] as const).map(([value, text]) => <button key={value} type="button" role="radio" aria-checked={appearance === value} className={`chip-btn${appearance === value ? " on" : ""}`} onClick={() => setAppearance(value)}>{text}</button>)}<small>手机或电脑切到深色时，陪跑页跟着变暗，晚上不刺眼；只改陪跑页。</small></div>{active && <small>语音转文字、实时建议在陪跑中保持本场设置，停止后可修改。</small>}{!active ? <button className="btn btn-outline" disabled={busy || loading || enabled === false} onClick={() => void mutate(async () => {await resolveRoom();})}>检查直播间</button> : <button key={`reconnect:${account.id}:${session?.id}`} className="btn btn-outline" disabled={busy || session?.status === "stopping"} onClick={reconnectNow}><Icon name="refresh"/>重新连接</button>}</div>{resolution && !session && <p role="status">{resolution.live || resolution.room?.status === "live" ? "已确认该账号当前在播，可开始陪跑。" : resolution.message || "该账号当前未确认在播。"}</p>}<p className="live-settings-note">{active ? `切到别的页面一会儿，陪跑不会停。${continuous ? `每一场最长陪 2 小时${session?.deadline_at ? `，这一场到 ${clock(session.deadline_at)}` : ""}。画面偶尔会断一下，会自己接上。` : session?.deadline_at ? `这一场到 ${clock(session.deadline_at)} 自动停。` : ""}` : (aiOff ? "开播后点「开始陪跑」。AI 建议暂时关闭，本场先记录直播。" : "开播后点「开始陪跑」，建议会一条一条出现。") + "每一场最长陪 2 小时，你下播了也会自己停。"}</p></section>}
  {visible && expandedSpeech && <div className="backdrop reading-backdrop" onClick={closeSpeechReading}><section className="modal reading-modal" role="dialog" aria-modal="true" aria-label="转写放大阅读" onClick={event => event.stopPropagation()} onKeyDown={event => {if (event.key !== "Tab") return; const controls = event.currentTarget.querySelectorAll<HTMLElement>("button:not(:disabled), [tabindex='0']"); const first = controls[0], last = controls[controls.length - 1]; if (event.shiftKey && document.activeElement === first) {event.preventDefault(); last?.focus();} else if (!event.shiftKey && document.activeElement === last) {event.preventDefault(); first?.focus();}}}><div className="reading-head"><div><h2>转写放大阅读</h2><p>阅读时文字保持不变，关闭后回到原阅读位置。</p></div><div className="reading-meta">{readingControls}<button className="icon-btn" autoFocus onClick={closeSpeechReading} aria-label="关闭 ×"><Icon name="x"/></button></div></div><div className="reading-content" tabIndex={0}>{expandedSpeech.map(item => <p key={speechKey(item)}>{item.text}</p>)}</div></section></div>}
 </div>;
}

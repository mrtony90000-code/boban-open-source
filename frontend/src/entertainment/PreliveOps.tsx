import {useEffect, useRef, useState} from "react";
import {publicText} from "./publicWording";
import {createPortal} from "react-dom";
import {api, APIError, workspaceEpoch} from "./client";
import {Icon} from "./design";
import type {CardRow, OpsMessage, OpsMissingItem, OpsSession, OpsView, SessionPlan} from "./prelive-ops-types";
import {TonightCard} from "./TonightCard";
import {useVoiceInput} from "./useVoiceInput";
import {MicGuide} from "./MicGuide";
import {usePhone} from "./usePhone";
import {ErrorNotice} from "./ErrorNotice";
import {toNotice, type Notice} from "./notice";
import "./prelive-agent.css";
import "./prelive-ops.css";
import {CELL_NAMES, doneCellKeys, jumpToCell, lengthText, PrepPlanCells, SLOT_CELL} from "./PrepPlanCells";

/* Desktop layout from the hi-fi prototype: chat on the left (sticky), on the right first the
   forming plan (five categories filling in as the streamer talks, each item editable), then the
   plan cards (rhythm, scripts, reminders, mindset) once it is generated. */

const MINDSET: Record<string, string> = {soothe: "舒缓减压", steady: "稳稳地播", push: "冲一波数据"};
const ROLE: Record<string, string> = {welcome: "开场", chat: "互动", topic: "话题", performance: "才艺", pk: "PK", guest: "嘉宾", giveaway: "福袋", closing: "收尾"};
// 节奏表不再轮换粉红/淡蓝/淡紫底色。统一白底细描边（r-plain），只有按主播说的时间钉住的段
// （PK、嘉宾、福袋这类到点要做的）用琥珀色提醒（r-attn）。
const RHYTHM_ICONS = ["heart", "music", "chat", "gift"];
const SCRIPTS: [keyof SessionPlan["scripts"], string][] = [["opening", "开场"], ["hooks", "互动钩子"], ["guide_follow_gift", "引导关注和打赏"], ["pk_vote", "PK 拉票"], ["closing", "收尾预告"]];
const NODE_KIND: Record<string, string> = {pk: "PK", guest: "嘉宾", giveaway: "福袋", other: "活动"};
const STEPS = ["梳理你今天的状态和时间", "排本场节奏", "挑贴合今晚的话术", "标出重点用户和雷区"];

const lines = (value: string) => value.split("\n").map(item => item.trim()).filter(Boolean);
function clock(start: number | null | undefined, minutes: number) {
 if (start == null) return `第${minutes}分钟`;
 const value = (start + minutes) % (24 * 60);
 return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, "0")}`;
}
function strip(plan: SessionPlan): SessionPlan {
 const {duration_minutes: _unused, ...rest} = plan;
 return rest as SessionPlan;
}

/** F16: same words as the backend's carry_line (prelive_ops.py). */
export function carryLine(focuses: string[], more = false) {
 const all = focuses.map(f => f.trim().replace(/。$/, "")).filter(Boolean), items = all.slice(0, 3);
 if (!items.length) return "";
 const quoted = `${items.map(item => `「${item.slice(0, 40)}」`).join("、")}${all.length > 3 ? "等" : ""}`;
 // added mid-chat, they are news ("刚又…带入了"), not the whole list.
 return more ? `刚又从上一场复盘带入了 ${all.length} 条：${quoted}，我会放进今晚方案。` : `上一场复盘里有 ${all.length} 条想今晚试试：${quoted}，我会放进今晚方案。`;
}

/** 用过、在别处改过、主播点了「不用这份」：这一份不再跟着陪跑，打字或今晚卡就重新开一份。 */
const spent = (session: OpsSession | null | undefined) => session?.status === "confirmed" && ["used", "stale", "withdrawn", "expired"].includes(session.plan_status || "");
/** 方案出完已经同步到陪跑，还没用于哪一场（照样能改，改完重新同步）。 */
const isSynced = (session: OpsSession | null | undefined) => session?.status === "confirmed" && session.plan_status === "confirmed";
/** 北京日期（YYYY-MM-DD），和服务器判断「今天」用同一个时区。 */
export function beijingDay(at: string | number | Date | null | undefined) {
 const date = at === null || at === undefined || at === "" ? null : new Date(at);
 return date && !Number.isNaN(date.getTime()) ? date.toLocaleDateString("en-CA", {timeZone: "Asia/Shanghai"}) : null;
}
/** 今天（北京日期）点了「不用这份」：今晚卡不自动重开（否则开播时又会按新卡自动出方案），等主播点「重新来一份」。 */
export const withdrawnToday = (session: OpsSession | null | undefined, now: Date = new Date()) => {
 if (session?.status !== "confirmed" || session.plan_status !== "withdrawn") return false;
 const day = beijingDay(session.withdrawn_at);
 return !!day && day === beijingDay(now);
};
/** 一块编辑里改过的那部分，放到最新的方案上（别处同时改了别的块也不覆盖）。 */
/** 工作区或登录身份换了（这次保存属于原来的工作区）。 */
const SWITCH_CODES = new Set(["workspace_epoch_expired", "workspace_resetting", "workspace_bootstrap_required", "auth_gate"]);
function switched(cause: unknown, epoch: number) {
 return workspaceEpoch() !== epoch || (cause instanceof APIError && SWITCH_CODES.has(cause.code || ""));
}
/** 一块里主播能改的部分（判断这块改没改、合并时只换这部分）。 */
function blockOf(plan: SessionPlan, block: string): unknown {
 if (block === "reminders") return {key_users: plan.reminders.key_users, taboos: plan.reminders.taboos};
 return (plan as any)[block];
}
export const blockChanged = (draft: SessionPlan, base: SessionPlan, block: string) => !!block && JSON.stringify(blockOf(draft, block)) !== JSON.stringify(blockOf(base, block));
function mergeBlock(latest: SessionPlan, draft: SessionPlan, block: string): SessionPlan {
 if (block === "rhythm") return {...latest, rhythm: draft.rhythm};
 if (block === "scripts") return {...latest, scripts: draft.scripts};
 if (block === "mindset") return {...latest, mindset: draft.mindset};
 if (block === "reminders") return {...latest, reminders: {...latest.reminders, key_users: draft.reminders.key_users, taboos: draft.reminders.taboos}};
 return draft;
}
/** 对话区顶部那一行：按方案此刻的状态说。 */
export function progTitle(session: OpsSession, remaining: number) {
 if (session.status === "plan_ready") return "今晚方案已出好，还没同步到陪跑";
 if (session.status === "confirmed") {
  if (session.plan_status === "confirmed") return "已同步到陪跑";
  if (session.plan_status === "withdrawn") return "这份已撤回，今晚先不用方案";
  if (session.plan_status === "used") return "这份已用于上一场直播";
  if (session.plan_status === "stale") return "这份方案在别处改过，不再跟着陪跑";
  if (session.plan_status === "expired") return "这份是之前的方案，今晚不再跟着陪跑";
  return "今晚方案已出好";
 }
 return remaining > 0 ? "还差这些，点一项我就问它" : "信息齐了，可以出方案";
}
function hhmm(at?: string | null) {
 const date = at ? new Date(at) : null;
 return date && !Number.isNaN(date.getTime()) ? `${date.getHours()}:${String(date.getMinutes()).padStart(2, "0")}` : "";
}
/** 同步时间：今天只写几点；不是今天（北京日期）带上日期。 */
export function syncedWhen(at?: string | null, now: Date = new Date()) {
 const time = hhmm(at), day = beijingDay(at);
 if (!time || !day || day === beijingDay(now)) return time;
 const [, month, date] = day.split("-");
 return `${Number(month)}月${Number(date)}日 ${time}`;
}

/** 手机上五段进度一屏放下，用短名。 */
const SEG_SHORT: Record<string, string> = {state: "状态", time: "时长", focus: "重点", people: "观众", rhythm: "节奏"};
const OTHER = "其他";
const FRESH_LINE = "开播前咱们花几分钟把今晚对一对，你说我记，聊完我给你出一份今晚方案。直接在下面打字就能开始，比如「今晚8点播3个小时」；也可以点「开始聊」让我先问～";
/** 画像这次没整理出来时不再挡着播前准备，直接跟助理聊。 */
export const PROFILE_UNAVAILABLE_LINE = "画像暂时没出来，可以直接跟助理说说你自己：擅长什么、平时怎么播。画像整理好后会自动用上。";
const EARLY_NOTE = "信息不全也能先出，缺的我会标出来";
/** 正在陪跑时，改动对这一场生不生效按实际分两种。 */
export const liveNote = (hasPlan: boolean, takesNew = !hasPlan) => hasPlan ? "正在陪跑：这场按开播时的方案，改动下一场生效"
 // 没带方案、今天开播的场次才会用上新方案；跨午夜（昨天开播）的不会
 : takesNew ? "正在陪跑：这场没带方案，同步后约 20 秒用上" : "正在陪跑：这场不再换方案，改动下一场生效";

/* G6: the plan (今晚方案) takes the left, the chat is the fixed right-hand column of the page
   (below the plan on narrow screens); the floating assistant stays hidden on this page. */
export function PreliveOpsPage({accountId, onSkip, onConfirmed, onGoProfile, carryKey, headerTarget, onLeaveSaveFailed}: {accountId: string; onSkip: () => void; onConfirmed?: () => void; onGoProfile?: () => void; carryKey?: string;
 /** G6: the top bar gets 「边聊边存 · 刚刚已保存」 and 「去陪跑页」. */
 headerTarget?: HTMLElement | null;
 /** 离开本页时替主播存没点「完成」的那一块，没存上：由 App 在别的页上提示（本页已经不在了）。 */
 onLeaveSaveFailed?: (message: string) => void}) {
 const where = "右边";
 const base = `/accounts/${encodeURIComponent(accountId)}/prelive-ops`;
 const [session, setSession] = useState<OpsSession | null>(null), [loading, setLoading] = useState(true);
 const [busy, setBusy] = useState(""), [error, setError] = useState<Notice | null>(null), [text, setText] = useState(""), [via, setVia] = useState<"text" | "voice">("text");
 const [profileUnavailable, setProfileUnavailable] = useState(false);
 const [restart, setRestart] = useState(false), [skipAsk, setSkipAsk] = useState(false), [profileReady, setProfileReady] = useState(true), [liveRunning, setLiveRunning] = useState(false), [liveHasPlan, setLiveHasPlan] = useState(false), [liveTakesNew, setLiveTakesNew] = useState(false);
 // 今晚卡 is the default; settings prelive_ops_mode=chat brings the old chat back.
 const [mode, setMode] = useState<"card" | "chat">("chat"), [cardRows, setCardRows] = useState<CardRow[]>([]), [cardNotes, setCardNotes] = useState<Record<string, string>>({});
 const cardStarted = useRef("");
 // K9: what the streamer just sent shows at once (options fold away) until the server answers.
 const [sent, setSent] = useState<{text: string; via: string} | null>(null);
 // G6 边聊边存：每次服务端收下（版本变了）就记一下时间，顶栏显示「刚刚已保存」。
 const [savedAt, setSavedAt] = useState<number | null>(null), [, setTick] = useState(0), savedVersion = useRef<string | null>(null);
 const skipCard = useRef<HTMLElement | null>(null);
 const phone = usePhone();
 // 手机上「跳过」按钮在页面底部，确认卡在方案上面：打开时滚过去。
 useEffect(() => {if (skipAsk) skipCard.current?.scrollIntoView?.({behavior: "smooth", block: "center"});}, [skipAsk]);
 const composing = useRef(false), autoGenerated = useRef(""), thread = useRef<HTMLDivElement | null>(null), inflight = useRef(false), input = useRef<HTMLTextAreaElement | null>(null);

 useEffect(() => {
  let alive = true;
  setLoading(true);
  api<OpsView>(base).then(view => {if (alive) {setSession(view.session); setProfileReady(view.profile_confirmed !== false); setProfileUnavailable(view.profile_unavailable === true); setLiveRunning(view.live_running === true); setLiveHasPlan(view.live_has_plan === true); setLiveTakesNew(view.live_takes_new_plan === true); setMode(view.mode === "card" && view.card_rows?.length ? "card" : "chat"); setCardRows(view.card_rows || []); setCardNotes(view.card_default_notes || {});}}).catch(cause => {if (alive) setError(toNotice(cause));}).finally(() => {if (alive) setLoading(false);});
  return () => {alive = false;};
 }, [base]);
 // F15: while the gate says the portrait is being written, check every 3 s (every 15 s after
 // 5 minutes, paused while the tab is hidden, never two requests at once) so the chat unlocks
 // on its own as soon as the first version takes effect.
 const gateShown = !loading && !profileReady && (!session || restart);
 useEffect(() => {
  if (!gateShown) return;
  let alive = true, inflightPoll = false, timer = 0;
  const started = Date.now();
  const tick = () => {
   timer = window.setTimeout(tick, Date.now() - started > 300_000 ? 15000 : 3000);
   if (inflightPoll || document.hidden) return;
   inflightPoll = true;
   api<OpsView>(base).then(view => {if (alive && view.profile_confirmed === true) {setProfileReady(true); setProfileUnavailable(view.profile_unavailable === true); setLiveRunning(view.live_running === true); setLiveHasPlan(view.live_has_plan === true); setLiveTakesNew(view.live_takes_new_plan === true); if (view.session) setSession(current => current ?? view.session);}}).catch(() => undefined).finally(() => {inflightPoll = false;});
  };
  timer = window.setTimeout(tick, 3000);
  return () => {alive = false; window.clearTimeout(timer);};
 }, [base, gateShown]);
 // 带入条目在本页被删/改后，重读一次，让助理气泡里说的和页面顶部一致。
 const carrySeen = useRef(carryKey);
 useEffect(() => {
  if (carrySeen.current === carryKey) return;
  carrySeen.current = carryKey;
  if (!session || inflight.current) return;
  let alive = true;
  api<OpsView>(base).then(view => {if (alive && view.session?.id === session.id && !inflight.current) setSession(current => current && current.id === view.session!.id ? {...current, carryover_new: view.session!.carryover_new} : current);}).catch(() => undefined);
  return () => {alive = false;};
 }, [carryKey]);
 useEffect(() => {thread.current?.scrollTo?.({top: thread.current.scrollHeight});}, [session?.messages.length, busy]);
 // G10：打字框随内容长高，最多 3 行（CSS max-height 封顶，超出在框里滚）。
 useEffect(() => {
  const box = input.current;
  if (!box) return;
  box.style.height = "auto";
  if (box.scrollHeight) box.style.height = `${box.scrollHeight + 2}px`;
 }, [text]);
 useEffect(() => {
  const key = session ? `${session.id}:${session.version}` : null;
  if (key && savedVersion.current && key !== savedVersion.current) setSavedAt(Date.now());
  savedVersion.current = key;
 }, [session?.id, session?.version]);
 useEffect(() => {
  if (!savedAt) return;
  const timer = window.setInterval(() => setTick(n => n + 1), 30_000);
  return () => window.clearInterval(timer);
 }, [savedAt]);

 /** `target`: the session the call is about (a just-created one may not be in state yet). */
 // 离开时自动保存要等在路上的请求回来、再用最新版本号存。
 const latest = useRef<OpsSession | null>(session);
 latest.current = session ?? latest.current;
 const pendingCall = useRef<Promise<boolean> | null>(null);
 function act(label: string, call: () => Promise<OpsSession>, target: OpsSession | null = session) {
  if (inflight.current) return Promise.resolve(false);
  const whole = actOnce(label, call, target);
  pendingCall.current = whole;
  void whole.finally(() => {if (pendingCall.current === whole) pendingCall.current = null;});
  return whole;
 }
 async function actOnce(label: string, call: () => Promise<OpsSession>, target: OpsSession | null) {
  inflight.current = true; setBusy(label); setError(null);
  try {
   const next = await call();
   latest.current = next;
   setSession(next);
   return true;
  }
  catch (cause) {
   if (cause instanceof APIError && cause.code === "ops_profile_not_confirmed") {setProfileReady(false); return false;}
   // The plan-failed card already says it and offers the retry: no second copy in the composer.
   if (cause instanceof APIError && cause.code === "ops_plan_failed") {
    // Only when the re-read session carries the failure (its card says it) stay quiet;
    // otherwise (not recorded, re-read failed) say it here.
    const again = target ? await api<OpsSession>(`${base}/${target.id}`).catch(() => null) : null;
    if (again) {latest.current = again; setSession(again);}
    if (!again?.plan_error) setError(toNotice(cause));
    return false;
   }
   setError(toNotice(cause, {fallback: "操作没完成，请重试。"}));
   // The server may have moved on (reserved a call, stored the message): re-read its version.
   if (target) await api<OpsSession>(`${base}/${target.id}`).then(next => {latest.current = next; setSession(next);}).catch(() => undefined);
   return false;
  }
  finally {inflight.current = false; setBusy("");}
 }
 const begin = () => act("start", () => api<OpsSession>(base, "POST", {})).then(ok => {if (ok) setRestart(false);});
 const sendTo = (target: OpsSession, value: string, how: "option" | "text" | "voice") => {
  const mineBefore = target.messages.filter(m => m.role === "user").length;
  return act("send", () => api<OpsSession>(`${base}/${target.id}/messages`, "POST", {text: value, via: how, expected_version: target.version}), target)
   // Not sent → the words come back to the box, unless the server did keep them (a timeout
   // after the write). act() re-read the session: kept means one of my messages added since
   // this send has these words — the same words sent earlier do not count,
   // nor does another tab's message.
   .then(ok => {if (!ok) setSession(current => {const added = (current?.messages || []).filter(m => m.role === "user").slice(mineBefore); if (!added.some(m => m.text === value)) setText(text => text || value); return current;});});
 };
 const send = (value: string, how: "option" | "text" | "voice") => {
  const words = value.trim();
  if (!words || inflight.current) return;
  setText(""); setVia("text"); setSent({text: words, via: how});
  // P-3：还没开聊时先打字，直接开聊：先开一场，再把这句话发过去（不用先点「开始聊」）。
  if (!session || restart || spent(session)) {
   void (async () => {
    const box: {created?: OpsSession} = {};
    const ok = await act("start", async () => (box.created = await api<OpsSession>(base, "POST", {})), null);
    if (!ok || !box.created) {setText(text => text || words); setSent(null); return;}
    setRestart(false);
    await sendTo(box.created, words, how);
    setSent(null);
   })();
   return;
  }
  void sendTo(session, words, how).finally(() => setSent(null));
 };
 // 出完方案服务器直接同步到陪跑（不用再点确认），这里通知外层刷新本场准备。
 const generate = () => session && act("generate", () => api<OpsSession>(`${base}/${session.id}/generate`, "POST", {expected_version: session.version})).then(ok => {if (ok) onConfirmed?.(); return ok;});
 // Tapping one open item ("PK 几点") makes the AI ask exactly that one (program question, no model call).
 const ask = (slot: string) => session && act("ask", () => api<OpsSession>(`${base}/${session.id}/ask`, "POST", {expected_version: session.version, slot}));
 const editSlot = (slot: string, value: string) => session && act("slot", () => api<OpsSession>(`${base}/${session.id}/slots`, "PUT", {expected_version: session.version, slot, value}));
 const savePlan = (plan: SessionPlan) => session && act("save", () => api<OpsSession>(`${base}/${session.id}/plan`, "PUT", {expected_version: session.version, plan: strip(plan)}));
 /** 离开本页（或这块编辑被卸下）时替主播存下开着没点「完成」的那一块：
     先等在路上的请求回来，再把这一块放到最新的方案上、用最新版本号存。存不上（版本冲突、断网）
     时交给 App 提示，因为本页这时多半已经不在了。 */
 const flushPlan = async (draft: SessionPlan, block: string) => {
  const put = (current: OpsSession) => api<OpsSession>(`${base}/${current.id}/plan`, "PUT", {expected_version: current.version, plan: strip(mergeBlock(current.plan!, draft, block))});
  const epoch = workspaceEpoch();
  let reason = "播前方案里刚才没点「完成」的那一块没保存上，回到「播前准备」再改一次就好。";
  try {
   while (pendingCall.current) await pendingCall.current;
   let current = latest.current;
   if (!current?.plan) return;
   let next: OpsSession;
   try {next = await put(current);}
   catch (first) {
    if (switched(first, epoch)) return;
    // 版本冲突（别处刚改过）或一时没连上：重读一次，把这一块放到最新的方案上再存一次。
    current = await api<OpsSession>(`${base}/${current.id}`);
    // 已用过 / 已撤回 / 在别处改过：这份已经不能改了，照实说
    if (!current?.plan || spent(current)) {reason = "这份方案已经用过或撤回了，不能再改；刚才没点「完成」的那一块没有保存。"; throw first;}
    next = await put(current);
   }
   latest.current = next;
   setSession(next);
  } catch (cause) {
   // 工作区 / 登录身份已经换了：这一块属于原来的工作区，不弹提示
   if (switched(cause, epoch)) return;
   onLeaveSaveFailed?.(reason);
  }
 };
 /** 关页 / 刷新（pagehide）：有改动的那一块用 keepalive 发一次，最新版本号。 */
 const keepPlan = (draft: SessionPlan, block: string) => {
  const current = latest.current;
  if (!current?.plan || spent(current)) return;
  void api<OpsSession>(`${base}/${current.id}/plan`, "PUT", {expected_version: current.version, plan: strip(mergeBlock(current.plan, draft, block))}, {keepalive: true}).catch(() => undefined);
 };
 // 今晚卡: taps not yet saved go up first, in the same step as the call they belong to.
 const withPending = (target: OpsSession, pending: Record<string, string | null>) => Object.keys(pending).length
  ? api<OpsSession>(`${base}/${target.id}/card`, "PUT", {expected_version: target.version, slots: pending})
  : Promise.resolve(target);
 const cardSave = (pending: Record<string, string | null>) => session ? act("card", () => withPending(session, pending)) : Promise.resolve(false);
 const cardHear = (pending: Record<string, string | null>, words: string, how: "text" | "voice") => session
  ? act("hear", async () => {const current = await withPending(session, pending); return api<OpsSession>(`${base}/${current.id}/hear`, "POST", {expected_version: current.version, text: words, via: how});}).then(ok => {if (ok) {setText(""); setVia("text");} return ok;})
  : Promise.resolve(false);
 const cardGenerate = (pending: Record<string, string | null>) => session
  ? act("generate", async () => {const current = await withPending(session, pending); return api<OpsSession>(`${base}/${current.id}/generate`, "POST", {expected_version: current.version});}).then(ok => {if (ok) onConfirmed?.(); return ok;})
  : Promise.resolve(false);
 async function confirm() {
  if (!session) return false;
  const done = await act("confirm", () => api<OpsSession>(`${base}/${session.id}/confirm`, "POST", {expected_version: session.version}));
  if (done) onConfirmed?.();
  return done;
 }
 /** 「不用这份」：撤回同步，今晚回到没有方案（陪跑按画像和通用经验出建议）。 */
 async function withdraw() {
  if (!session) return;
  const done = await act("withdraw", () => api<OpsSession>(`${base}/${session.id}/withdraw`, "POST", {expected_version: session.version}));
  if (done) onConfirmed?.();
 }
 /** 「撤销」：刚点了「不用这份」，这份方案没被用过时恢复同步。 */
 async function restore() {
  if (!session) return;
  const done = await act("restore", () => api<OpsSession>(`${base}/${session.id}/restore`, "POST", {expected_version: session.version}));
  if (done) onConfirmed?.();
 }
 /** 顶栏「去陪跑页」：方案出好了还没同步上，先同步再走；同步没成功就留在本页，错误写在输入框上方。 */
 async function goLive() {
  if (session?.status === "plan_ready" && !restart) {
   if (!(await confirm())) return;
  }
  onSkip();
 }
 // 方案里正开着没点「完成」的那一块（「不用这份」要等它先存好）。
 const [planEditing, setPlanEditing] = useState("");

 // 今晚卡: opening the page makes tonight's card at once (prefilled, no AI call).
 useEffect(() => {
  const wantCard = mode === "card" && !loading && profileReady && !busy && (!session || restart || (spent(session) && !withdrawnToday(session)));
  const key = `${session?.id || "none"}:${restart}`;
  if (!wantCard || cardStarted.current === key) return;
  cardStarted.current = key;
  void act("start", () => api<OpsSession>(`${base}/card`, "POST", {}), null).then(ok => {if (ok) setRestart(false);});
 });
 // When the chat is complete, produce the plan without another click.
 useEffect(() => {
  // After a failed attempt the streamer decides (「重新出方案」): no automatic loop on reload.
  if (session?.status === "chatting" && session.mode !== "card" && session.finish_ready && session.can_generate && !session.plan_error && !busy && autoGenerated.current !== session.id) {
   autoGenerated.current = session.id; void generate();
  }
 });

 const voice = useVoiceInput(session?.limits.max_voice_seconds ?? 60, audio => {
  if (!session) return;
  setBusy("voice"); setError(null);
  api<{text: string; voice_used?: number}>(`${base}/${session.id}/voice`, "POST", undefined, {raw: {body: audio, type: audio.type || "audio/webm"}})
   .then(result => {setText(current => (current ? current + " " : "") + result.text); setVia("voice"); setSession(current => current && {...current, voice_used: result.voice_used ?? current.voice_used + 1});})
   .catch(cause => setError(toNotice(cause, {fallback: "没听清，请再说一次或直接打字。"})))
   .finally(() => setBusy(""));
 });

 if (loading) return <section className="card" role="status">正在读取播前准备…</section>;

 const chatting = session?.status === "chatting", planReady = session?.status === "plan_ready";
 // 方案已用过或在别处改过：格子是空的，打字就重新开一场。
 const stale = spent(session), synced = isSynced(session);
 const fresh = !session || restart;
 const last = session?.messages[session.messages.length - 1];
 const voiceLeft = session ? session.limits.max_voice - session.voice_used : 0;
 // P-3：输入框一直可用（画像没好时除外）；没开聊时打字发送就直接开聊。
 const blocked = fresh && !profileReady;
 // 已同步、还没用于哪一场时照样能跟助理说着改（改完重新同步）。
 const composerOff = blocked || (!fresh && !stale && !!session && ((session.status === "confirmed" && !synced) || ((planReady || synced) && session.can_revise === false)));
 const micOff = composerOff || fresh || stale || voice.state === "unavailable" || voiceLeft <= 0 || (!!busy && busy !== "voice");
 const micWhy = fresh || stale ? "先打一句字或点「开始聊」，开聊后可以按住说话" : voice.state === "unavailable" ? (voice.reason || "当前浏览器不支持录音，可以直接打字") : voiceLeft <= 0 && session ? "本次语音次数已用完，请打字" : undefined;
 const other = (picked: string[]) => {setText(picked.length ? picked.join("、") + "、" : ""); setVia("text"); input.current?.focus();};
 const remaining = session?.progress.remaining ?? CELL_NAMES.length;
 // P-2：主播刚回答、助理还没回的那一项，格子和进度条都先打勾。
 const answering = sent && (busy === "send" || busy === "start") && !fresh && chatting ? session?.asking_slot || null : null;
 const doneKeys = fresh || stale ? [] : doneCellKeys(session, answering);
 const missingItems = session?.progress.missing_items ?? [];

 const chat = <section className="card ops-chat" aria-label="和播伴AI助理聊天">
   <div className="ops-chat-head">
    <div className="ops-who"><span className="bot"><Icon name="robot"/></span><div><b>播伴AI助理</b><small>开播前在线</small></div></div>
    {session && !fresh && <div className="ops-prog" role="status"><strong>{progTitle(session, remaining)}</strong><span>{planReady || synced ? "想改哪里，直接在这里说" : stale ? "直接打字就能重新聊一份" : remaining > 0 ? EARLY_NOTE : "随时可以出方案"}</span></div>}
    {session && !fresh && chatting && missingItems.length > 0 && <Missing items={missingItems} busy={!!busy} onAsk={slot => void ask(slot)}/>}
    {/* 五段进度看着像导航，就让它真能点：跳到「今晚方案」里对应那一项（手机上先展开方案，滚动避开顶栏）。 */}
    <nav className="ops-segs" aria-label={`今晚方案进度：已聊好 ${doneKeys.length} / ${CELL_NAMES.length}`}>{CELL_NAMES.map(c => {
     const on = doneKeys.includes(c.key), now = !fresh && chatting && SLOT_CELL[session?.asking_slot || ""] === c.key;
     return <button type="button" key={c.key} data-cell={c.key} aria-label={`跳到「${c.title}」${on ? "（已聊好）" : ""}`} className={`ops-seg${on ? " on" : ""}${now ? " now" : ""}`} onClick={() => jumpToCell(c.key)}><i aria-hidden="true"/>{phone ? SEG_SHORT[c.key] || c.title : c.title}</button>;
    })}</nav>
   </div>
   <div className="ops-thread" ref={thread} role="log" aria-live="polite" aria-label="和助理的对话">
    {blocked && <ProfileGate onGoProfile={onGoProfile} onSkip={() => setSkipAsk(true)}/>}
    {fresh && !blocked && <>
     {profileUnavailable && <p className="ops-profile-missing" role="note">{PROFILE_UNAVAILABLE_LINE}</p>}
     <div className="ops-row ai"><span className="bot"><Icon name="robot"/></span><div className="pa-message pa-assistant">{FRESH_LINE}</div></div>
     {busy === "start" && sent && <div className="ops-row me ops-sent"><div className="pa-message pa-user">{sent.text}</div></div>}
     {!(busy === "start" && sent) && <div className="pa-quick-actions ops-quick ops-start"><button type="button" className="go" disabled={busy === "start"} onClick={() => void begin()}>{busy === "start" ? "正在连线助理…" : <>开始聊 <Icon name="arrow"/></>}</button></div>}
    </>}
    {!fresh && session?.messages.map((message, index) => {
     const mine = message.role === "user", prev = session.messages[index - 1];
     return <div key={message.id} className={`ops-row ${mine ? "me" : "ai"}`}>{!mine && <span className={`bot${prev?.role === "assistant" ? " ghost" : ""}`}><Icon name="robot"/></span>}<div className={`pa-message ${mine ? "pa-user" : "pa-assistant"}`}>{mine && message.via === "voice" && <span className="src">语音转文字</span>}{message.text}</div></div>;
    })}
    {!fresh && busy === "send" && sent && <div className="ops-row me ops-sent"><div className="pa-message pa-user">{sent.via === "voice" && <span className="src">语音转文字</span>}{sent.text}</div></div>}
    {!fresh && chatting && !!session?.carryover_new?.length && <div className="ops-row ai ops-carry"><span className="bot ghost"><Icon name="robot"/></span><div className="pa-message pa-assistant">{carryLine(session.carryover_new, session.messages.length > 0)}</div></div>}
    {(busy === "send" || busy === "start") && <div className="ops-row ai" role="status" aria-label="助理正在回复"><span className="bot"><Icon name="robot"/></span><div className="pa-message pa-assistant ops-typing"><i/><i/><i/></div></div>}
    {!fresh && chatting && busy !== "send" && last?.role === "assistant" && !!last.options?.length && <QuickAnswers key={last.id} message={last} busy={!!busy} onSend={value => send(value, "option")} onOther={other}/>}
    {/* The failed-plan card on the right offers the one 「重新出方案」. */}
   </div>
   <div className="ops-compose">
    {error && <ErrorNotice notice={error} standalone onDismiss={() => setError(null)}/>}
    {via === "voice" && text && <div className="ops-hint">识别好了，可以改一下再发送。</div>}
    {(planReady || synced) && session?.can_revise === false && <div className="ops-hint">AI 修改次数用完了，可以直接在方案卡片上改。</div>}
    {voice.state !== "unavailable" && session && !composerOff && voiceLeft <= 0 && <div className="ops-hint">本次语音次数已用完，请直接打字。</div>}
    {voice.state === "unavailable" && !fresh && (voice.problem ? <MicGuide problem={voice.problem} onRetry={voice.retry}/> : <div className="ops-hint">{voice.reason || "当前浏览器不支持录音，可以直接打字回答。"}</div>)}
    {voice.hint && voice.state === "idle" && !fresh && <div className="ops-hint" role="status">{voice.hint}</div>}
    {/* F5（UX-27）：话筒置灰的原因不只放在悬停提示里。 */}
    {(fresh || stale) && !composerOff && micWhy && <div id="ops-mic-why" className="ops-hint disabled-why">{micWhy}</div>}
    {(voice.state === "recording" || busy === "voice") && <div className="ops-hint" role="status">{voice.state === "recording" ? "正在听，松开话筒结束" : "识别中…"}</div>}
    <form className="ops-crow" autoComplete="off" onSubmit={event => {event.preventDefault(); send(text, via);}}>
     <button type="button" className={`btn btn-outline ops-mic${voice.state === "recording" ? " down" : ""}`} disabled={micOff} title={micWhy} aria-describedby={(fresh || stale) && !composerOff && micWhy ? "ops-mic-why" : undefined}
      onPointerDown={event => {event.preventDefault(); if (!micOff) void voice.start();}} onPointerUp={voice.stop} onPointerLeave={voice.stop} onPointerCancel={voice.stop}
      onKeyDown={event => {if (event.key === " " && !event.repeat && !micOff) {event.preventDefault(); void voice.start();}}} onKeyUp={event => {if (event.key === " ") voice.stop();}}
      aria-label={voice.state === "recording" ? "松开结束" : busy === "voice" ? "识别中…" : "按住说话"}><Icon name="mic"/></button>
     {/* 「按住说话」缩成话筒图标（按住时宽度不变，免得手指滑出按钮就停录），
         打字框占满剩下的宽度，内容多了自己长高，最多 3 行。回车发送，Shift+回车换行。 */}
     <textarea ref={input} rows={1} className={`input ops-text${via === "voice" && text ? " fresh" : ""}`} aria-label="回复助理" placeholder={blocked ? "主播画像生成后就能开始聊" : fresh || stale ? "直接打字就能开聊，比如：今晚8点播3个小时" : planReady || synced ? "想改哪里，直接说" : "也可以直接打字补充"} value={text} disabled={composerOff || (!!busy && busy !== "voice")}
      onChange={event => {setText(event.target.value); if (!event.target.value) setVia("text");}}
      onCompositionStart={() => {composing.current = true;}} onCompositionEnd={() => {composing.current = false;}}
      onKeyDown={event => {
       if (event.key !== "Enter" || event.shiftKey) return;
       event.preventDefault();
       if (!composing.current && !(event.nativeEvent as KeyboardEvent).isComposing) event.currentTarget.form?.requestSubmit();
      }}/>
     <button className="btn btn-primary" type="submit" disabled={composerOff || !!busy || !text.trim()}>发送</button>
    </form>
    {!composerOff && !fresh && voice.state !== "unavailable" && <span className="ops-kbd">按住话筒说话，松开转成文字；识别结果先填进输入框，不会自动发送</span>}
   </div>
  </section>;

 // 方案已用于上一场或在别处改过：格子回到空白，和下面「重新聊一份」一致。
 const savedClock = savedAt ? new Date(savedAt) : null;
 const saved = !session || fresh ? null : savedClock && Date.now() - savedAt! < 60_000 ? "刚刚已保存" : savedClock ? `${savedClock.getHours()}:${String(savedClock.getMinutes()).padStart(2, "0")} 已保存` : "已保存";
 const head = <span className="prep-head-actions">{phone && <BackToTop/>}{saved && <span key={savedAt || 0} className={`prep-saved${savedAt ? " flash" : ""}`} role="status"><i aria-hidden="true"/>边聊边存<span className="prep-saved-time"> · {saved}</span></span>}
  {/* 方案出完服务器已自动同步，顶栏只留一个「去陪跑页」（原「确认方案并开播」去掉；
      同步没成功时由方案顶部那行「确认今晚方案」补上）。 */}
  <button type="button" className="btn btn-primary" disabled={busy === "confirm"} onClick={() => void goLive()}>{busy === "confirm" ? "正在同步…" : <>去陪跑页 <Icon name="arrow"/></>}</button></span>;
 if (mode === "card" && chatting && session?.mode === "card" && !restart) {
  const cardMicOff = voice.state === "unavailable" || voiceLeft <= 0 || (!!busy && busy !== "voice");
  return <div className="page ops-prep g6 tc-page">
   {headerTarget && createPortal(head, headerTarget)}
   {liveRunning && <p className="note-box ops-live-note" role="status" style={{gridColumn: "1 / -1"}}><Icon name="info"/>{liveNote(liveHasPlan, liveTakesNew)}</p>}
   {error && <div style={{gridColumn: "1 / -1"}}><ErrorNotice notice={error} standalone onDismiss={() => setError(null)}/></div>}
   {busy !== "generate" && session.plan_error && <div style={{gridColumn: "1 / -1"}}><PlanFailed session={session} busy={!!busy} onRetry={() => void cardGenerate({})}/></div>}
   <TonightCard session={session} rows={cardRows} defaultNotes={cardNotes} busy={busy} onSave={cardSave} onHear={cardHear} onGenerate={cardGenerate}
    voice={voice} text={text} via={via} setText={value => {setText(value); if (!value) setVia("text");}} micOff={cardMicOff}
    micWhy={voice.state === "unavailable" ? (voice.reason || "当前浏览器不支持录音，可以直接打字") : voiceLeft <= 0 ? "本次语音次数已用完，请打字" : undefined}/>
  </div>;
 }
 if (mode === "card" && profileReady && (fresh || (stale && !withdrawnToday(session))) && !error) return <section className="card" role="status">正在打开播前准备…</section>;
 const syncBar = !fresh && session && (synced || planReady) ? <SyncBar session={session} synced={synced} busy={busy} editing={!!planEditing} onLive={onSkip} onSync={() => void confirm()} onWithdraw={() => void withdraw()}/> : null;
 return <div className="page ops-prep g6">
  {headerTarget && createPortal(head, headerTarget)}
  {/* 手机上对话卡排在最前，状态行放到页面最上面（对话卡之前），一进来就看得到。 */}
  {phone && syncBar}
  <div className="ops-right">
   {!phone && syncBar}
   {liveRunning && <p className="note-box ops-live-note" role="status"><Icon name="info"/>{liveNote(liveHasPlan, liveTakesNew)}</p>}
   {skipAsk && <section ref={skipCard} className="card ops-skip-card" role="dialog" aria-label="跳过播前准备"><h3 className="card-title">跳过播前准备，直接去陪跑页？</h3><p className="card-sub">不做也能开播。实时陪跑会按画像和通用经验出建议，但不知道今晚的 PK 时间、要接待谁、哪些话题别碰，提醒会更泛一些。</p><div className="ops-actions"><button className="btn btn-outline" type="button" onClick={() => setSkipAsk(false)}>回去聊完</button><button className="btn btn-primary" type="button" onClick={onSkip}>去陪跑页 <Icon name="arrow"/></button></div></section>}
   <PrepPlanCells answering={answering} waitingPortrait={blocked} session={fresh || stale ? null : session || null} plan={!fresh && !stale && session?.plan ? session.plan : null} busy={!!busy} editable={!fresh && chatting} where={where} generating={busy === "generate"} onEdit={(slot, value) => void editSlot(slot, value)} onGenerate={!fresh && chatting && busy !== "generate" ? () => void generate() : undefined}/>
   {!fresh && session && chatting && busy !== "generate" && session.plan_error && <PlanFailed session={session} busy={!!busy} onRetry={() => void generate()}/>}
   {!fresh && busy === "generate" && <section className="card"><h2 className="hero">正在为你整理今晚方案…</h2><p className="lead">根据{where}聊的内容，大约十几秒。</p><ol className="ops-steps">{STEPS.map((step, index) => <li key={step} className={index === 0 ? "doing" : ""}><b>✓</b>{step}</li>)}</ol></section>}
   {!fresh && planReady && !!session?.plan_missing?.length && <p className="note-box ops-plan-missing" role="status"><Icon name="info"/>这些还没聊到，方案里先标了待定：{session.plan_missing.map(item => item.label).join("、")}。想补的直接跟助理说。</p>}
   {!fresh && session?.plan && (planReady || session.status === "confirmed") && <PlanView where={where} session={session} plan={session.plan} editable={planReady || synced} busy={!!busy} onSave={plan => void savePlan(plan)} onLeave={(draft, block) => void flushPlan(draft, block)} onPageHide={keepPlan} onEditing={setPlanEditing}/>}
   {!fresh && session?.status === "confirmed" && !synced && <Synced status={session.plan_status} busy={busy} error={error?.message || ""} onLive={onSkip} onRestart={() => setRestart(true)} onUndo={withdrawnToday(session) ? () => void restore() : undefined}/>}
  </div>
  {chat}
 </div>;
}

/** 手机上本页超过 3 屏、往下翻过一屏后，顶栏里出一个「回到顶部」。
    放在顶栏（不浮在内容上），不会盖住节奏表的展开箭头、「改一下」这些可点的地方。 */
export function BackToTop() {
 const [shown, setShown] = useState(false);
 useEffect(() => {
  const check = () => {
   const view = window.innerHeight || 0, total = document.documentElement.scrollHeight || 0;
   setShown(view > 0 && total > view * 3 && window.scrollY > view);
  };
  check();
  window.addEventListener("scroll", check, {passive: true});
  window.addEventListener("resize", check);
  return () => {window.removeEventListener("scroll", check); window.removeEventListener("resize", check);};
 }, []);
 if (!shown) return null;
 return <button type="button" className="ops-totop" aria-label="回到顶部" onClick={() => window.scrollTo({top: 0, behavior: "smooth"})}><Icon name="arrow"/></button>;
}

function QuickAnswers({message, busy, onSend, onOther}: {message: OpsMessage; busy: boolean; onSend: (value: string) => void; onOther: (picked: string[]) => void}) {
 const [picked, setPicked] = useState<string[]>([]);
 const options = message.options || [], exclusive = message.exclusive || [];
 if (!message.multi) return <div className="pa-quick-actions ops-quick" aria-label="快捷回答">{options.map(option => <button key={option} type="button" disabled={busy} onClick={() => option === OTHER ? onOther([]) : onSend(option)}>{option}</button>)}</div>;
 function toggle(option: string) {
  if (option === OTHER) {onOther(picked.filter(x => !exclusive.includes(x))); return;}
  setPicked(current => current.includes(option) ? current.filter(x => x !== option)
   : exclusive.includes(option) ? [option] : [...current.filter(x => !exclusive.includes(x)), option]);
 }
 return <div className="pa-quick-actions ops-quick ops-multi" role="group" aria-label="快捷回答（可多选）">
  {options.map(option => <button key={option} type="button" disabled={busy} aria-pressed={option === OTHER ? undefined : picked.includes(option)} className={picked.includes(option) ? "on" : undefined} onClick={() => toggle(option)}>{picked.includes(option) && <Icon name="check"/>}{option}{option === OTHER && "…"}</button>)}
  <button type="button" className="go" disabled={busy || !picked.length} onClick={() => onSend(picked.join("、"))}>{picked.length ? `选好了（${picked.length}）` : "可多选"}</button>
 </div>;
}

function ProfileGate({onGoProfile, onSkip}: {onGoProfile?: () => void; onSkip: () => void}) {
 return <div className="ops-gate" role="alert" aria-label="还差一步：主播画像还在生成">
  <b><Icon name="info"/>还差一步：主播画像还在生成</b>
  <p>助理要先知道你是谁、擅长什么、常和观众聊什么，才能帮你排今晚的方案。画像生成后会自动保存，在「主播画像」页能看到进度，通常几分钟。</p>
  <div className="ops-actions">{onGoProfile && <button type="button" className="btn btn-primary" onClick={onGoProfile}>去看主播画像 <Icon name="arrow"/></button>}<button type="button" className="btn btn-ghost" onClick={onSkip}>先不准备，去陪跑页</button></div>
 </div>;
}


/* 「还差」 names each open item; tapping one makes the AI ask exactly that. */
function Missing({items, busy, onAsk}: {items: OpsMissingItem[]; busy: boolean; onAsk: (slot: string) => void}) {
 return <div className="ops-missing" role="group" aria-label="还差">
  <span>还差：</span>{items.map(item => <button key={item.slot} type="button" disabled={busy} title={`点一下，让 AI 问「${item.label}」`} onClick={() => onAsk(item.slot)}>{item.label}</button>)}
 </div>;
}

function PlanFailed({session, busy, onRetry}: {session: OpsSession; busy: boolean; onRetry: () => void}) {
 return <section className="card ops-plan-failed" role="alert" aria-label="方案没生成出来">
  <h3 className="card-title">{session.can_generate ? "刚才没出来，再出一次方案" : "这场出不了方案了"}</h3>
  <p className="card-sub">{session.can_generate ? "你说的都还在，不用重新聊。点下面再出一次。" : publicText(session.generate_blocked || session.plan_error?.message, "可以稍后再试一次。")}</p>
  {session.can_generate && <button type="button" className="btn btn-primary" disabled={busy} onClick={onRetry}>重新出方案 <Icon name="arrow"/></button>}
 </section>;
}


function Changed({on}: {on: boolean}) {return on ? <i className="ops-chg">已改</i> : null;}

function PlanView({where, session, plan, editable, busy, onSave, onLeave = draft => onSave(draft), onPageHide, onEditing}: {where: string; session: OpsSession; plan: SessionPlan; editable: boolean; busy: boolean; onSave: (plan: SessionPlan) => void;
 /** 卸下时存没点「完成」的那一块（第二个参数是哪一块） */ onLeave?: (draft: SessionPlan, block: string) => void;
 /** 关页 / 刷新时（pagehide）存没点「完成」的那一块 */ onPageHide?: (draft: SessionPlan, block: string) => void;
 /** 正开着哪一块（空 = 没在改） */ onEditing?: (block: string) => void}) {
 const [editing, setEditing] = useState(""), [draft, setDraft] = useState<SessionPlan>(plan), [tab, setTab] = useState(0);
 // 开始改时这一块的原样；只有这一块真改了才提交（助理同时改了同一块也不被原样覆盖）
 const [baseline, setBaseline] = useState<SessionPlan>(plan);
 useEffect(() => {onEditing?.(editing); return () => onEditing?.("");}, [editing]);
 // 手机上节奏表单列、每段先只露「时间 + 段名 + 目标」，点开看具体做法；心态适配上下排。改的时候照旧用编辑表单。
 const phone = usePhone(), [openSegs, setOpenSegs] = useState<number[]>([]);
 const toggleSeg = (index: number) => setOpenSegs(open => open.includes(index) ? open.filter(i => i !== index) : [...open, index]);
 useEffect(() => {if (!editing) setDraft(plan);}, [plan, editing]);
 // 改了一块还没点「完成」就从侧栏去了别的页、切了账号（本页随之卸下），自动替主播保存这一块；
 // 关标签页/刷新时浏览器先问一句。用 ref 拿最新的草稿，卸下时只存真的改过的。
 const unsaved = blockChanged(draft, baseline, editing);
 const pending = useRef({editing, draft, unsaved, onLeave, onPageHide});
 pending.current = {editing, draft, unsaved, onLeave, onPageHide};
 useEffect(() => () => {
  const last = pending.current;
  if (last.unsaved) last.onLeave(last.draft, last.editing);
 }, []);
 // 关页 / 刷新：beforeunload 先问一句；真的走了（pagehide）就用 keepalive 发一次
 useEffect(() => {
  const hide = () => {const last = pending.current; if (last.unsaved) last.onPageHide?.(last.draft, last.editing);};
  window.addEventListener("pagehide", hide);
  return () => window.removeEventListener("pagehide", hide);
 }, []);
 useEffect(() => {
  if (!unsaved) return;
  const protect = (event: BeforeUnloadEvent) => {event.preventDefault(); event.returnValue = "";};
  window.addEventListener("beforeunload", protect);
  return () => window.removeEventListener("beforeunload", protect);
 }, [unsaved]);
 const meta = session.plan_meta || {}, start = session.start_clock_minutes;
 const changed = (...blocks: string[]) => blocks.some(block => meta[block] && meta[block].origin !== "ai");
 const shown = editing ? draft : plan;
 const update = (patch: Partial<SessionPlan>) => setDraft(current => ({...current, ...patch}));
 function head(id: string, title: string, sub: string, blocks: string[]) {
  return <div className="ops-card-head"><div><h3 className="card-title">{title}<Changed on={changed(...blocks)}/></h3><p className="card-sub">{sub}</p></div>
   {editable && <button type="button" className={`btn btn-sm ops-edit ${editing === id ? "btn-primary" : "btn-ghost"}`} disabled={busy || (!!editing && editing !== id)} onClick={() => {
    // 只交这一块，放到最新的方案上（编辑期间助理改了别的块也不覆盖，检查 F3）。
    if (editing === id) {setEditing(""); if (blockChanged(draft, baseline, id)) onSave(mergeBlock(plan, draft, id));} else {setDraft(plan); setBaseline(plan); setEditing(id);}
   }}><Icon name={editing === id ? "check" : "edit"}/>{editing === id ? "完成" : "改一下"}</button>}</div>;
 }
 const facts = [session.slots.start_time && `${session.slots.start_time}开播`, plan.duration_minutes && `播 ${lengthText(plan.duration_minutes)}`, plan.goal && `目标：${plan.goal}`, MINDSET[plan.mindset.mode]].filter(Boolean) as string[];
 const scriptKinds = SCRIPTS.filter(([key]) => plan.scripts[key].length || editing === "scripts");
 const activeTab = Math.min(tab, Math.max(0, scriptKinds.length - 1));
 return <>
  <section className="card head-card compact"><div className="head-info"><h2>今晚{plan.goal ? ` · ${plan.goal}` : ""}</h2><p>{plan.summary}</p><div className="chips ops-head-chips">{facts.map(f => <span key={f} className="chip chip-soft">{f}</span>)}</div></div><div className="quote-card"><Icon name="spark"/><p>{MINDSET[plan.mindset.mode]}：{plan.mindset.advice[0] || "按节奏来"}</p></div></section>
  {session.plan_change?.summary && <p className="note-box ops-change" role="status"><Icon name="info"/>{session.plan_change.summary}</p>}

  <section className="card" aria-label="节奏表">{head("rhythm", "节奏表", "PK、嘉宾、福袋按你说的时间钉住；其它段可以改", ["rhythm"])}
   {editing === "rhythm" && <p className="ops-edit-note">改段名、目标和要做的事；只改这一块，其它不动。</p>}
   {phone && editing !== "rhythm" ? <ol className="ops-rsegs">{shown.rhythm.map((item, index) => {
    const open = openSegs.includes(index), id = `ops-rseg-${index}`;
    return <li key={index} className={`ops-rseg${item.pinned ? " pinned" : ""}${open ? " open" : ""}`}>
     <button type="button" className="ops-rseg-head" aria-expanded={open} aria-controls={item.actions.length ? id : undefined} onClick={() => toggleSeg(index)}>
      <span className="ops-rseg-time">{clock(start, item.start_min)}–{clock(start, item.end_min)}{item.pinned && <em>按你说的时间</em>}</span>
      <b className="ops-rseg-title">{item.title}</b>
      {item.goal && <span className="ops-rseg-goal">目标：{item.goal}</span>}
      <Icon name="chevron" className="ops-rseg-chev"/>
     </button>
     {open && <div className="ops-rseg-body" id={id}>{item.actions.length ? <ul>{item.actions.map(action => <li key={action}>{action}</li>)}</ul> : <p>这一段没有列具体做法，按目标来就行。</p>}</div>}
    </li>;
   })}</ol>
   : <ol className="rhythm ops-rhythm">{shown.rhythm.map((item, index) => <li key={index} className={item.pinned ? "r-attn" : "r-plain"}>
    <div className="r-head"><span className="r-ic"><Icon name={RHYTHM_ICONS[index % 4]}/></span><div>
     {editing === "rhythm" ? <input className="input" aria-label={`第${index + 1}段名称`} value={item.title} onChange={event => update({rhythm: draft.rhythm.map((r, i) => i === index ? {...r, title: event.target.value} : r)})}/> : <b>{item.title}</b>}
     <small>{clock(start, item.start_min)}–{clock(start, item.end_min)} · {ROLE[item.role] || item.role}{item.pinned && <span className="ops-pin"> · 按你说的时间</span>}</small></div></div>
    {editing === "rhythm" ? <>
     <textarea className="input" aria-label={`第${index + 1}段目标`} rows={2} value={item.goal} onChange={event => update({rhythm: draft.rhythm.map((r, i) => i === index ? {...r, goal: event.target.value} : r)})}/>
     <textarea className="input" aria-label={`第${index + 1}段要做的事，每行一条`} rows={3} value={item.actions.join("\n")} onChange={event => update({rhythm: draft.rhythm.map((r, i) => i === index ? {...r, actions: lines(event.target.value)} : r)})}/>
    </> : <>{item.goal && <p><b>目标：</b>{item.goal}</p>}{item.actions.length > 0 && <ul className="ops-actions-list">{item.actions.map(action => <li key={action}>{action}</li>)}</ul>}</>}
   </li>)}</ol>}
   {editable && <p className="ops-say note-box"><Icon name="info"/>也可以在{where}直接跟助理说，比如「PK 改到 10 点」，只改相关的部分，你手改过的不会被覆盖。</p>}
  </section>

  <section className="card" aria-label="话术包">{head("scripts", "话术包", "每句都能直接念，贴合今晚的安排", SCRIPTS.map(([key]) => `scripts.${key}`))}
   <div className="pills ops-tabs" role="tablist">{scriptKinds.map(([key, label], index) => <button key={key} type="button" role="tab" className={`pill-btn${index === activeTab ? " on" : ""}`} aria-selected={index === activeTab} onClick={() => setTab(index)}>{label}<Changed on={changed(`scripts.${key}`)}/></button>)}</div>
   {scriptKinds[activeTab] && (editing === "scripts"
    ? <textarea className="input" aria-label={`${scriptKinds[activeTab][1]}话术，每行一句`} rows={5} value={draft.scripts[scriptKinds[activeTab][0]].join("\n")} onChange={event => update({scripts: {...draft.scripts, [scriptKinds[activeTab][0]]: lines(event.target.value)}})}/>
    : <div className="ops-lines">{shown.scripts[scriptKinds[activeTab][0]].map(line => <article key={line} className="topic"><q>{line}</q><button type="button" className="icon-btn" title="复制" aria-label={`复制：${line}`} onClick={() => void navigator.clipboard?.writeText(line)}><Icon name="copy"/></button></article>)}</div>)}
   {scriptKinds[activeTab]?.[0] === "guide_follow_gift" && <p className="note-box"><Icon name="info"/>照着念就行，可以大方地请大家支持；站外交易、私下转账这类平台不允许的说法已经帮你避开，最后一句提醒未成年人不要送礼。</p>}
  </section>

  <section className="card" aria-label="重点提醒">{head("reminders", "重点提醒", "重点用户 · 别碰的话题 · 活动节点", ["reminders.key_users", "reminders.taboos", "reminders.nodes"])}
   {editing === "reminders" ? <>
    <label className="ops-field">重点用户（每行：昵称｜进场时的接待话术）<textarea className="input" rows={3} value={draft.reminders.key_users.map(u => `${u.nickname}｜${u.how}`).join("\n")} onChange={event => update({reminders: {...draft.reminders, key_users: lines(event.target.value).map(row => {const [nickname, ...how] = row.split(/[|｜]/); return {nickname: nickname.trim(), how: how.join("｜").trim()};}).filter(u => u.nickname)}})}/></label>
    <label className="ops-field">别碰的话题（每行一个）<textarea className="input" rows={2} value={draft.reminders.taboos.join("\n")} onChange={event => update({reminders: {...draft.reminders, taboos: lines(event.target.value)}})}/></label>
   </> : <>
    <div className="ops-group"><h4>重点用户<Changed on={changed("reminders.key_users")}/></h4>{plan.reminders.key_users.length ? <ul className="checks">{plan.reminders.key_users.map(u => <li key={u.nickname} className="todo"><span className="fi fi-rose"><Icon name="heart"/></span><div><b>{u.nickname}</b><small>{u.how}</small></div></li>)}</ul> : <p className="hint">今晚没有特别要接待的人。</p>}</div>
    <div className="ops-group"><h4>别碰的话题<Changed on={changed("reminders.taboos")}/></h4>{plan.reminders.taboos.length ? <ul className="checks">{plan.reminders.taboos.map(t => <li key={t} className="todo"><span className="fi fi-rose"><Icon name="lock"/></span><div><small>{t}</small></div></li>)}</ul> : <p className="hint">没有要避开的话题。</p>}</div>
    <div className="ops-group"><h4>活动节点<Changed on={changed("reminders.nodes")}/></h4>{plan.reminders.nodes.length ? <ul className="checks">{plan.reminders.nodes.map(n => <li key={`${n.at_min}-${n.text}`} className="todo"><span className="fi fi-blue"><Icon name="clock"/></span><div><b>{n.clock || clock(start, n.at_min)} · {NODE_KIND[n.kind]}</b><small>{n.text}（提前 2 分钟提醒）</small></div></li>)}</ul> : <p className="hint">今晚没有定时的活动。</p>}</div>
   </>}
  </section>

  <section className="card" aria-label="心态建议">{head("mindset", "心态适配", "按你今天的状态", ["mindset"])}
   {phone && editing !== "mindset" ? <div className="ops-mind">
    <div className="ops-mind-mode"><span className="bot sm"><Icon name="robot"/></span><b>{MINDSET[plan.mindset.mode]}</b><span className="pill">今晚</span></div>
    {plan.mindset.advice.length > 0 && <ol className="ops-mind-list">{plan.mindset.advice.map(m => <li key={m}>{m}</li>)}</ol>}
    {plan.mindset.relief_lines.length > 0 && <><h4 className="ops-mind-sub">累了可以这样说</h4><ul className="ops-mind-lines">{plan.mindset.relief_lines.map(line => <li key={line}>「{line}」</li>)}</ul></>}
   </div>
   : <div className="sample"><div className="sample-head"><span className="bot sm"><Icon name="robot"/></span><b>{MINDSET[plan.mindset.mode]}</b><span className="pill">今晚</span></div><div className="sample-body">
    {editing === "mindset" ? <textarea className="input" aria-label="心态建议，每行一条" rows={4} value={draft.mindset.advice.join("\n")} onChange={event => update({mindset: {...draft.mindset, advice: lines(event.target.value)}})}/>
     : <>{plan.mindset.advice.map((m, i) => <p key={m}>{i + 1}. {m}</p>)}{plan.mindset.relief_lines.length > 0 && <p className="hint">累了可以这样说：{plan.mindset.relief_lines.join(" / ")}</p>}</>}
   </div></div>}
  </section>
 </>;
}

/** 方案顶部一行状态。出完已自动同步：「今晚方案已同步到陪跑 · 时间　[去陪跑页] [不用这份]」；
    同步没成功（或设置里关了自动同步）时给一个「确认今晚方案」补上（D12：全页只有这一个确认，叫法统一）。 */
function SyncBar({session, synced, busy, editing, onLive, onSync, onWithdraw}: {session: OpsSession; synced: boolean; busy: string; editing: boolean; onLive: () => void; onSync: () => void; onWithdraw: () => void}) {
 if (!synced) return <section className="ops-syncbar pending" role="status" aria-label="今晚方案状态">
  <div className="ops-syncbar-text"><b>今晚方案还没同步到陪跑</b><small>确认后，开始陪跑时会自动带上这份方案；不会自动开始陪跑。</small></div>
  <div className="ops-syncbar-actions"><button type="button" className="btn btn-primary btn-sm" disabled={!!busy} onClick={onSync}>{busy === "confirm" ? "正在同步…" : "确认今晚方案"}</button></div>
 </section>;
 const time = syncedWhen(session.synced_at || session.confirmed_at);
 return <section className="ops-syncbar" role="status" aria-label="今晚方案状态">
  <div className="ops-syncbar-text"><b><Icon name="check"/>今晚方案已同步到陪跑{time && ` · ${time}`}</b><small>不会自动开始陪跑，开播后你再点开始。改了方案会自动重新同步。</small></div>
  {/* 有一块正在改、还没点「完成」：先存好再撤回，免得撤回后那一块再也存不进去。 */}
  <div className="ops-syncbar-actions"><button type="button" className="btn btn-primary btn-sm" onClick={onLive}>去陪跑页 <Icon name="arrow"/></button><button type="button" className="btn btn-ghost btn-sm" disabled={!!busy || editing} title={editing ? "先点正在改的那一块的「完成」" : undefined} onClick={onWithdraw}>{busy === "withdraw" ? "正在撤回…" : "不用这份"}</button></div>
  {editing && <small className="ops-syncbar-why">正在改的那一块点「完成」后，才能选「不用这份」。</small>}
 </section>;
}

function Synced({status, busy = "", error = "", onLive, onRestart, onUndo}: {status?: string | null; busy?: string; error?: string; onLive: () => void; onRestart: () => void; onUndo?: () => void}) {
 if (status === "withdrawn") return <section className="card ops-synced" role="status"><h3 className="card-title">今晚先不用方案</h3><p className="card-sub">这份已经撤回，陪跑会按画像和通用经验出建议。{onUndo ? "点错了可以撤销；" : ""}想要新的可以重新来一份。</p>{error && <p className="ops-hint error" role="alert">{error}</p>}<div className="ops-actions">{onUndo && <button className="btn btn-primary" type="button" disabled={!!busy} onClick={onUndo}>{busy === "restore" ? "正在恢复…" : "撤销"}</button>}<button className="btn btn-outline" type="button" onClick={onRestart}>重新来一份</button><button className="btn btn-outline" type="button" onClick={onLive}>去陪跑页</button></div></section>;
 if (status === "expired") return <section className="card ops-synced" role="status"><h3 className="card-title">这份是之前的方案</h3><p className="card-sub">今晚方案只管当天，这份不再跟着陪跑。可以重新来一份，或直接去陪跑页。</p><div className="ops-actions"><button className="btn btn-primary" type="button" onClick={onRestart}>重新来一份</button><button className="btn btn-outline" type="button" onClick={onLive}>去陪跑页</button></div></section>;
 if (status === "used") return <section className="card ops-synced" role="status"><h3 className="card-title">这份方案已用于上一场直播</h3><p className="card-sub">一份方案只用于一场。下次开播前再和助理聊一份吧。</p><div className="ops-actions"><button className="btn btn-primary" type="button" onClick={onRestart}>重新聊一份</button><button className="btn btn-outline" type="button" onClick={onLive}>去陪跑页</button></div></section>;
 if (status === "stale") return <section className="card ops-synced" role="status"><h3 className="card-title">今晚方案在别处改过</h3><p className="card-sub">这份方案不会带进下一场直播。可以重新聊一份，或直接去陪跑页。</p><div className="ops-actions"><button className="btn btn-primary" type="button" onClick={onRestart}>重新聊一份</button><button className="btn btn-outline" type="button" onClick={onLive}>去陪跑页</button></div></section>;
 return null;
}

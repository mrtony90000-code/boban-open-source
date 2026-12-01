import {useEffect, useLayoutEffect, useMemo, useRef, useState} from "react";
import {api, APIError, changeWorkspace, profileStatic, pauseWorkspace, workspaceEpoch, workspaceEvent, workspaceFeaturesEvent, workspaceIdentity, workspaceReady} from "./client";
import {ResetEntry, WorkspaceReset} from "./WorkspaceReset";
import type {LiveSession} from "./LiveRoom";
import type {GuidePatch} from "./ProfileGuide";
import {isLiveActive} from "./live-status";
import {ClaudeAccountPage} from "./ClaudeAccountPage";
import {TonightPage} from "./TonightPage";
import {type EvidencePageLoader} from "./data-view-types";
import {Avatar, Icon, PlatformLogo} from "./design";
import {useOnboarding} from "./useOnboarding";
import {dropNoopRewrites, editChanges, profileConfirmed, personaOf, personaEdit, type PersonaEdit} from "./profile-draft";
import {AssistantDock, ClaudeProfilePage, DataProgressPanel, DouyinConnectionPanel, EvidenceBrowser, LiveRoom, OnboardingWizard, PreliveOpsPage, ReviewPage, preloadPage} from "./pages";
import {Lazy, PageSkeleton} from "./lazy";
import {StatusView} from "./StatusView";
import {UpdateBanner} from "./UpdateBanner";
import {LeaveDialog, type LeaveChoice} from "./LeaveDialog";
import {ErrorNotice} from "./ErrorNotice";
import {clearRecentErrors, setNoticePage, stickyNotices, toNotice, type Notice} from "./notice";
import {ReviewFocusCard} from "./ReviewFocusCard";
import type {ConnectionTransport, ConnectionWorkspace} from "./connectionTypes";
import {reportBootFailure} from "./client-errors";
import {helpOpened, pageView, startAnalytics, type PageKey} from "./analytics";
import {authStore} from "./auth/authState";
import {useAuthLayer} from "./auth/AuthLayer";
import {AccountEntry} from "./auth/AuthViews";
import {HelpMenu, InfoDot, SwitchPickBar, SystemPickNote, TrialPicker, WelcomeCard, isTrial, readOnboardingProgress, saveOnboardingProgress, type OnboardingProgress, type TrialAccount} from "./TrialGuide";
import {MobileMe} from "./MobileMe";
import {ProfileHistory} from "./ProfileHistory";
import {BackToTop} from "./BackToTop";
import {askConfirm} from "./ConfirmDialog";
import {clearFeedbackDraft, FeedbackDialog} from "./FeedbackDialog";
import {feedbackEvent, openFeedback, setFeedbackAvailable} from "./feedback";
import {openPrivacy, PrivacyDialog, privacyEvent} from "./PrivacyDialog";
import {ChangelogDialog} from "./ChangelogDialog";
import {changelogEvent, openChangelog, useChangelogNew} from "./changelog";
import {ModalSection} from "./DialogShell";
import "./frame.css";
import "./touch-targets.css";

const openAssistant = (tab: "prep" | "chat", draft?: string, slot?: string) => void import("./AssistantDock").then(module => module.openAssistant(tab, draft, slot)).catch(() => { /* The dock's own chunk boundary reports failures. */ });

const pages = [
 {key: "account", title: "账号接入", subtitle: "选平台、查账号、核对账号信息", icon: "link"},
 {key: "profile", title: "主播画像", subtitle: "懂你的风格，才接得住你的话", icon: "user"},
 {key: "prep", title: "播前准备", subtitle: "可选：把今晚的节奏提前准备好", icon: "calendar", optional: true},
 {key: "live", title: "实时陪跑", subtitle: "一次一条建议，不打扰你表演", icon: "play"},
 {key: "review", title: "播后复盘", subtitle: "复盘这一场，准备好下一场", icon: "chart"},
 // G7（D7）：老用户默认落在首页（原名「今晚」改「首页」，地址仍是 #/tonight）。放在最后，前面各页的序号不变；侧栏里排第一（见 navOrder）。
 {key: "tonight", title: "首页", subtitle: "开播了吗、画像怎样、上一场怎么样，一眼看完；接入新账号也在这里", icon: "moon"},
];
const TONIGHT = pages.length - 1;
const routeIndex = () => pages.findIndex(item => location.hash === `#/${item.key}`);
/* 没写页面的地址（从官网点进来、书签、回到根地址）落在首页；工作区还没有账号时首页自己转到账号接入。 */
const initialPage = () => {const index = routeIndex(); return index >= 0 ? index : TONIGHT;};
const unknownRoute = () => !!location.hash && !["#", "#/"].includes(location.hash) && routeIndex() < 0;
/* 每个标签页各自记住当前账号（第四批 F 线 B2）：刷新不变，也不被别的标签页改掉。
   服务端的 current 只决定新标签页默认打开哪个账号。 */
const tabAccountKey = "boban.tab.account";
/* W-6：新开标签页、重开浏览器时也记得上次在这台设备上选的账号（按工作区分开记），
   不再跳回最近接入的那个。顺序：本标签页 → 本设备上次选的 → 服务端默认。 */
const lastAccountKey = () => `boban.last.account:${workspaceIdentity() || ""}`;
function readTabAccount() {try {return sessionStorage.getItem(tabAccountKey) || "";} catch {return "";}}
function readLastAccount() {try {return localStorage.getItem(lastAccountKey()) || "";} catch {return "";}}
function rememberTabAccount(key: string) {
 try {if (key) sessionStorage.setItem(tabAccountKey, key); else sessionStorage.removeItem(tabAccountKey);} catch { /* Falls back to the server default account. */ }
 try {if (key) localStorage.setItem(lastAccountKey(), key);} catch { /* Per-device convenience only. */ }
}
/* 「正在处理」只锁发起操作的那一块（第四批 F 线 B2）。 */
type Scope = "boot" | "query" | "account" | "analysis" | "profile" | "plan" | "detail";
const editingScopes = new Set<Scope>(["boot", "account", "profile", "plan", "detail"]);
const scopeText: Partial<Record<Scope, string>> = {
 account: "正在切换账号，约 1–3 秒。你可以先去别的页面看看。",
 profile: "正在保存画像，其他页面可以照常使用。",
 plan: "正在保存今晚方案，其他页面可以照常使用。",
 detail: "正在读取…",
};
const waitingKey = "boban.analysis.waiting";
function readWaiting(): Record<string, string> {
 try {const value = JSON.parse(sessionStorage.getItem(waitingKey) || "{}"); return Object.fromEntries(Object.entries(value).filter(([, job]) => typeof job === "string")) as Record<string, string>;} catch {return {};}
}

/** 首屏读完（工作区和落地页的数据都到了）：main.tsx 等它再预取别的页面（H-6）。 */
export const FIRST_SCREEN_EVENT = "boban:first-screen";

export function EntertainmentApp() {
 const [version, setVersion] = useState(0), [blocked, setBlocked] = useState(false);
 const [feedbackOpen, setFeedbackOpen] = useState(false), [privacyOpen, setPrivacyOpen] = useState(false), [changelogOpen, setChangelogOpen] = useState(false);
 const [confirming, setConfirming] = useState(false), [resetEnabled, setResetEnabled] = useState(true), [connectionEnabled, setConnectionEnabled] = useState(false), [draftLiveEnabled, setDraftLiveEnabled] = useState(false), [prepAvailable, setPrepAvailable] = useState(true), [pendingLiveEnabled, setPendingLiveEnabled] = useState(false), [assistantEnabled, setAssistantEnabled] = useState(false), [trialEnabled, setTrialEnabled] = useState(false);
 const confirmingRef = useRef(false);
 // auth_mode=off 时 screen/banner/layer 都是空、bootKey 恒为 0，下面的输出与以前一致。
 const auth = useAuthLayer(undefined, blocked || confirming);
 // 换人登录或换了工作区：上一位的最近错误和没发出的反馈草稿不带给下一位。
 const contextKey = `${auth.bootKey}:${version}`, lastContext = useRef(contextKey);
 useEffect(() => {
  if (lastContext.current === contextKey) return;
  lastContext.current = contextKey;
  clearRecentErrors(); clearFeedbackDraft(); setFeedbackOpen(false);
 }, [contextKey]);
 function resetState(state: "idle" | "confirming" | "resetting" | "blocked") {
  if (["resetting", "blocked"].includes(state)) {
   confirmingRef.current = false; setConfirming(false);
   if (!blocked) changeWorkspace({blocked: true});
  } else if (confirmingRef.current) {
   // Only a definite rejection/cancel emits confirming/idle after onStarted.
   // A network-unknown confirmation remains paused and is retried idempotently.
   confirmingRef.current = false; setConfirming(false);
   if (state === "idle") changeWorkspace({blocked: false});
   else pauseWorkspace(false);
  }
 }
 useEffect(() => {
  const changed = (event: Event) => {
   const value = (event as CustomEvent).detail;
   setBlocked(value.blocked); setVersion(current => current + 1);
   try {sessionStorage.removeItem(waitingKey);} catch { /* No broad storage clearing. */ }
   if (!value.blocked) history.replaceState(null, "", "#/account");
  };
  const features = (event: Event) => {setResetEnabled((event as CustomEvent).detail.workspace_reset_enabled !== false); setPrepAvailable((event as CustomEvent).detail.prelive_ops_enabled !== false); setConnectionEnabled((event as CustomEvent).detail.douyin_connection_verify_enabled === true); setDraftLiveEnabled((event as CustomEvent).detail.live_draft_profile_enabled === true); setPendingLiveEnabled((event as CustomEvent).detail.live_pending_profile_enabled === true); setAssistantEnabled((event as CustomEvent).detail.ai_assistant_enabled === true); setTrialEnabled((event as CustomEvent).detail.onboarding_trial_enabled === true);};
  window.addEventListener(workspaceEvent, changed);
  window.addEventListener(workspaceFeaturesEvent, features);
  // 问题反馈入口跟着功能开关走；全站 openFeedback 打开同一个弹窗。
  const feedbackFlag = (event: Event) => setFeedbackAvailable((event as CustomEvent).detail?.feedback_enabled === true);
  const feedbackOpen = () => setFeedbackOpen(true);
  window.addEventListener(workspaceFeaturesEvent, feedbackFlag);
  window.addEventListener(feedbackEvent, feedbackOpen);
  // 「数据与隐私」，全站 openPrivacy 打开。
  const privacyOpen = () => setPrivacyOpen(true);
  window.addEventListener(privacyEvent, privacyOpen);
  // 「更新日志」，全站 openChangelog 打开。
  const changelogOpen = () => setChangelogOpen(true);
  window.addEventListener(changelogEvent, changelogOpen);
  return () => {window.removeEventListener(changelogEvent, changelogOpen); window.removeEventListener(workspaceEvent, changed); window.removeEventListener(workspaceFeaturesEvent, features); window.removeEventListener(workspaceFeaturesEvent, feedbackFlag); window.removeEventListener(feedbackEvent, feedbackOpen); window.removeEventListener(privacyEvent, privacyOpen);};
 }, []);
 return <>
  <UpdateBanner/>
  {feedbackOpen && <FeedbackDialog onClose={() => setFeedbackOpen(false)}/>}
  {privacyOpen && <PrivacyDialog onClose={() => setPrivacyOpen(false)}/>}
  {changelogOpen && <ChangelogDialog onClose={() => setChangelogOpen(false)}/>}
  {auth.banner}
  {auth.screen ?? <>
  {blocked ? <div className="ent-app-design"><section className="card"><h1>正在重新开始</h1><p>完成前先别操作，进度在下面。</p></section></div> : <div inert={confirming}><EntertainmentWorkspace key={auth.bootKey ? `${version}:${auth.bootKey}` : version} prepAvailable={prepAvailable} draftLiveEnabled={draftLiveEnabled} pendingLiveEnabled={pendingLiveEnabled} assistantEnabled={assistantEnabled} trialEnabled={trialEnabled} connectionEnabled={connectionEnabled} suppressed={confirming} authAccount={auth.account}/></div>}
  <div className="workspace-reset-control"><WorkspaceReset enabled={resetEnabled} entry={false} onStarted={() => {confirmingRef.current = true; setConfirming(true); pauseWorkspace(true);}} onComplete={epoch => {confirmingRef.current = false; setConfirming(false); changeWorkspace({epoch, blocked: false});}} onStateChange={resetState}/></div>
  </>}
  {auth.layer}
 </>;
}


function EntertainmentWorkspace({prepAvailable = true, draftLiveEnabled = false, pendingLiveEnabled = false, assistantEnabled = false, trialEnabled = false, connectionEnabled, suppressed, authAccount}: {/** 播前准备（今晚卡）此刻可用；AI 分析总开关关闭时为 false。 */ prepAvailable?: boolean; draftLiveEnabled?: boolean; pendingLiveEnabled?: boolean; assistantEnabled?: boolean; trialEnabled?: boolean; connectionEnabled: boolean; suppressed: boolean; authAccount?: {phoneMasked: string; onOpen: () => void}}) {
 const suppressedRef = useRef(suppressed); suppressedRef.current = suppressed;
 const currentConnectionWorkspace = useMemo(() => (): ConnectionWorkspace => ({identity: workspaceIdentity(), epoch: workspaceEpoch(), ready: workspaceReady() && !suppressedRef.current}), []);
 const connectionTransport = useMemo<ConnectionTransport>(() => {
  const base = (key: string) => `/accounts/${encodeURIComponent(key)}/connections/douyin`;
  return {
   read: (key, attempt) => api(base(key) + (attempt ? `/attempts/${encodeURIComponent(attempt)}` : "")),
   create: (key, body) => api(base(key) + "/attempts", "POST", body),
   cancel: (key, attempt, body) => api(base(key) + `/attempts/${encodeURIComponent(attempt)}/cancel`, "POST", body),
   disconnect: (key, body) => api(base(key) + "/disconnect", "POST", body),
   check: (key, body) => api(base(key) + "/check", "POST", body),
   extension: (extensionId, message) => new Promise((resolve, reject) => {
    type Runtime = {lastError?: unknown; sendMessage: (id: string, message: unknown, callback: (response: unknown) => void) => void};
    const runtime = (globalThis as unknown as {chrome?: {runtime?: Runtime}}).chrome?.runtime;
    if (!runtime?.sendMessage) {reject(new Error("connection_extension_unavailable")); return;}
    const timeout = setTimeout(() => reject(new Error("connection_extension_unavailable")), 8000);
    try {runtime.sendMessage(extensionId, message, response => {
     clearTimeout(timeout);
     if (runtime.lastError || !response || typeof response !== "object") {reject(new Error("connection_extension_unavailable")); return;}
     resolve(response as Awaited<ReturnType<ConnectionTransport["extension"]>>);
    });} catch {clearTimeout(timeout); reject(new Error("connection_extension_unavailable"));}
   }),
  };
 }, []);
 const activeId = useRef("");
 const mainElement = useRef<HTMLElement | null>(null);
 const loadGeneration = useRef(0), localEdits = useRef(0), mutationGeneration = useRef(0), queryGeneration = useRef(0);
 const pendingRef = useRef(new Set<Scope>()), liveBusyRef = useRef(false);
 const dirtyRef = useRef(false), profileDirtyRef = useRef(false);
 const [page, setPage] = useState(initialPage), [workspace, setWorkspace] = useState<any>({accounts: []}), [id, setId] = useState("");
 // 手机上播前准备、账号接入两页不在底部标签里，顶部给一行「‹ 页名」，箭头回到来的那一页。
 const pageNow = useRef(page), pageBefore = useRef(TONIGHT);
 useEffect(() => {if (pageNow.current !== page) {pageBefore.current = pageNow.current; pageNow.current = page;}}, [page]);
 const [profile, setProfile] = useState<any>(), [plan, setPlan] = useState<any>(), [edit, setEdit] = useState<any>();
 // 第 4 项（D6）：账号接入只走向导，这里只存向导查到的候选；接入成功后清空。
 const [candidates, setCandidates] = useState<any[]>([]), [lookupNotice, setLookupNotice] = useState("");
 const [waiting, setWaiting] = useState(readWaiting), [progressUnavailable, setProgressUnavailable] = useState(false);
 const waitingRef = useRef(waiting);
 const [pending, setPending] = useState<ReadonlySet<Scope>>(() => new Set()), [hint, setHint] = useState(""), [notice, setNotice] = useState(""), [routeNotice, setRouteNotice] = useState(() => unknownRoute() ? "这个页面不存在，已回到首页。" : "");
 // M2：失败存 Notice，带错误码和追踪号；参数不收字符串。前端当场判断的拦截提示走 setHint，不带码。
 const [errorNotice, setErrorNotice] = useState<Notice | null>(null);
 const setError = (value: Notice | Error | null) => {setHint(""); setErrorNotice(value ? toNotice(value) : null);};
 const error = errorNotice?.message || hint;
 const profilePoll = useRef(stickyNotices());
 const pollTrace = useRef("");
 const has = (scope: Scope) => pending.has(scope);
 const accountBusy = has("account") || has("boot");
 // Editing lock for the current account's forms only; a query or a background analysis never counts.
 const busy = [...pending].some(scope => editingScopes.has(scope));
 const busyRef = useMemo(() => ({get current() {return [...pendingRef.current].some(scope => editingScopes.has(scope));}}), []);
 const [leave, setLeave] = useState<{items: string[]; action: string; canSave: boolean; save?: () => Promise<boolean>; proceed: () => void; cancel?: () => void; saving?: boolean}>();
 const [profileDirty, setProfileDirtyState] = useState(false), [reviewDirty, setReviewDirtyState] = useState(false);
 // 画像页「3 件事」里打了字还没点「记下」：单独记一份（保存后重新读画像不会清掉它），只拦离开。
 const profileInputRef = useRef(false), [profileInput, setProfileInputState] = useState(false);
 function setProfileInput(value: boolean) {profileInputRef.current = value; setProfileInputState(value);}
 const profileUnsaved = () => profileDirtyRef.current || profileInputRef.current;
 const dirty = profileDirty || profileInput;
 const reviewDirtyRef = useRef(false);
 function setReviewDirty(value: boolean) {reviewDirtyRef.current = value; setReviewDirtyState(value);}
 function setProfileDirty(value: boolean) {profileDirtyRef.current = value; dirtyRef.current = value; setProfileDirtyState(value);}
 function clearDirty() {setProfileDirty(false);}
 dirtyRef.current = dirty;
 const [modal, setModal] = useState<any>();
 const [draftConflict, setDraftConflict] = useState(false);
 // G7：首页的大按钮「开始陪跑」——带着这个账号去陪跑页，陪跑页读到后直接开始，用掉一次就清掉。
 // 编号只增不减：陪跑页一直挂着、记得处理过的编号，清空后重新从 1 数会被当成「处理过了」。
 const [liveStart, setLiveStart] = useState<{accountId: string; token: number} | null>(null), liveStartCount = useRef(0);
 const [liveSeen, setLiveSeen] = useState(initialPage() === 3), [liveBusy, setLiveBusy] = useState(false), [reviewSessionId, setReviewSessionId] = useState<string>();
 const [headerTarget, setHeaderTarget] = useState<HTMLDivElement | null>(null);
 const [activeLive, setActiveLive] = useState<LiveSession | null>(null);
 // 陪跑中收到登录失效时账号层不卸载工作区（off 下这只是记一个值，不通知、不渲染）。
 const liveNow = isLiveActive(activeLive);
 // 新用户引导：欢迎卡、找个正在播的主播、「?」小圆点。自己的账号正在陪跑时一律不自动弹。
 const [progress, setProgress] = useState<OnboardingProgress | null>(null);
 const [welcomeAgain, setWelcomeAgain] = useState(false), [welcomeOpen, setWelcomeOpen] = useState(false), [pickerOpen, setPickerOpen] = useState(false);
 // D16：从欢迎卡点开的选主播弹窗，关掉时和「跳过」走同一条路。
 const pickerFromWelcome = useRef(false);
 const reopenWelcome = () => {setWelcomeAgain(true); setWelcomeOpen(true);};
 // 手机版（≤760px）底部「我的」：账号、帮助、账号设置收在一个底部弹层里（mobile-fit）。
 const [meOpen, setMeOpen] = useState(false);
 const welcomePending = useRef(false);
 useEffect(() => {authStore.setLiveActive(liveNow);}, [liveNow]);
 useEffect(() => () => authStore.setLiveActive(false), []);
 const [savedSamples, setSavedSamples] = useState<{works: any[]; comments: any[]}>({works: [], comments: []});
 const pageRef = useRef(page); pageRef.current = page;
 const planRef = useRef(plan); planRef.current = plan;
 useEffect(() => {
  const protect = (event: BeforeUnloadEvent) => {if (dirtyRef.current) {event.preventDefault(); event.returnValue = "";}};
  window.addEventListener("beforeunload", protect);
  return () => window.removeEventListener("beforeunload", protect);
 }, []);
 const onboarding = useOnboarding(id, acceptProfile);
 const onboardingRef = useRef(onboarding.open); onboardingRef.current = onboarding.open;
 const onboardingFlowRef=useRef(onboarding.flow);onboardingFlowRef.current=onboarding.flow;
 /* 接入成功后（或向导关掉后）清空查到的候选，账号接入页不再留可点的「确认是我，开始分析」。 */
 function clearCandidates() {++queryGeneration.current; setCandidates([]); setLookupNotice("");}
 function showOnboarding(mode:'new'|'resume'|'calibrate'){++queryGeneration.current;setCandidates([]);setLookupNotice('');onboarding.show(mode);}
 const workspaceLoaded = useRef(false);
 // H-3：读到工作区的同一次提交里决定开不开向导（layout effect 在绘制前生效），新用户不会先看到账号页再弹向导。
 // 新用户引导：第一次来、还没有自己的账号时先出欢迎卡（代替自动弹接入向导）；系统帮找的账号不自动弹画像向导
 // （向导问的是主播本人，体验的人答不上；画像照常自动分析）。
 useLayoutEffect(() => {
  if (!workspaceLoaded.current) return;
  if (welcomePending.current && !workspace.accounts.some((item: any) => !isTrial(item))) {welcomePending.current = false; setWelcomeAgain(false); setWelcomeOpen(true); return;}
  if (isTrial(workspace.accounts.find((item: any) => item.id === id)) || welcomeOpen || pickerOpen) return;
  onboarding.auto(workspace.accounts, profile);
 }, [workspace.accounts, profile]);
 const account = workspace.accounts.find((item: any) => item.id === id);
 const trialAccount = isTrial(account);
 /** 自己的账号（不是系统帮找的）正在陪跑：引导一律不自动弹，小圆点也不闪。 */
 const ownLive = liveNow && !trialAccount;
 const changelogNew = useChangelogNew();
 function markProgress(patch: Partial<OnboardingProgress>) {
  setProgress(current => current && {...current, ...patch, tips_seen: [...new Set([...(current.tips_seen || []), ...(patch.tips_seen || [])])]});
  void saveOnboardingProgress(patch).then(setProgress).catch(() => { /* 只是「看过了」的记号，存不上下次再提示一次也无妨。 */ });
 }
 const infoDot = trialEnabled && progress ? (tip: string) => <InfoDot tip={tip} seen={progress.tips_seen.includes(tip)} calm={ownLive} onSeen={key => markProgress({tips_seen: [key]})}/> : undefined;
 function openPicker(fromWelcome = false) {pickerFromWelcome.current = fromWelcome; setWelcomeOpen(false); setPickerOpen(true);}
 /** 关掉欢迎卡（或从欢迎卡点开的选主播弹窗）：还没有账号就打开接入向导。 */
 function leaveWelcome() {markProgress({welcome_seen: true}); setWelcomeOpen(false); if (!workspace.accounts?.length) showOnboarding("new");}
 /** 系统帮找的账号加好后（后端已换掉上一个、开始做画像）：读回工作区、切到它、去陪跑页直接开始（它此刻在播）。 */
 const trialStarted = (value: TrialAccount, from: "pool" | "link") => void run(async () => {
  setPickerOpen(false); pickerFromWelcome.current = false;
  await refresh(value.id);
  // 热播名单里的此刻在播，直接开始；粘贴链接的不一定在播，先回首页看开播状态。
  if (from === "pool") {setLiveStart({accountId: value.id, token: ++liveStartCount.current}); setLiveSeen(true); setError(null); setPage(3); history.replaceState(null, "", "#/live");}
  else {setError(null); setPage(TONIGHT); history.replaceState(null, "", "#/tonight");}
 }, "account");
 /** 第 5 项：账号接入页「移除」。归档（后端切好下一个当前账号）；系统帮找的账号也一样。失败时抛给弹窗。 */
 async function removeAccount(item: any) {
  // 拦下的原因写在弹窗里（removeProblem 按错误码给人话），不另弹成功样式的提示。
  if (pendingRef.current.has("account")) throw new APIError("上一次操作还没完成。", "account_busy");
  const key = item.id, wasCurrent = key === id, name = item.nickname || "这个账号";
  if (wasCurrent && unsavedItems().length) throw new APIError("先保存或放弃本页修改。", "unsaved_changes");
  pendingRef.current.add("account"); setPending(new Set(pendingRef.current));
  try {
   let next: string | null | undefined;
   next = (await api<{current: string | null}>(`/accounts/${encodeURIComponent(key)}/remove`, "POST", {})).current;
   // 到这里账号已经移除；下面只是刷新页面，失败了也不能说「没能移除」。
   rememberAnalysis(key);
   if (wasCurrent) {setReviewSessionId(undefined); setLiveStart(null); setReviewDirty(false); clearDirty(); setModal(null);}
   let refreshed = true;
   try {
    if (wasCurrent) await refresh(next || undefined);
    else setWorkspace(await api("/workspace"));
   } catch {
    refreshed = false;
    setWorkspace((value: any) => ({...value, accounts: (value?.accounts || []).filter((account: any) => account.id !== key)}));
    if (wasCurrent) {activeId.current = next || ""; setId(activeId.current); setProfile(undefined); setPlan(undefined);}
   }
   const done = `已移除「${name}」。以后重新接入会从头开始分析。`;
   if (refreshed) setNotice(done);
   else setHint(`${done}账号列表没刷新成功，请刷新页面。`);
  } finally {pendingRef.current.delete("account"); setPending(new Set(pendingRef.current));}
 }

 function rememberAnalysis(key: string, job?: string) {
  const next = {...waitingRef.current}; if (job) next[key] = job; else delete next[key];
  waitingRef.current = next; setWaiting(next);
  try {sessionStorage.setItem(waitingKey, JSON.stringify(next));} catch { /* Backend status remains authoritative if storage is unavailable. */ }
 }
 async function beginAnalysis(key: string) {
  const identity=workspaceIdentity(), epoch=workspaceEpoch();
  const job = await api(`/accounts/${key}/analyze`, "POST", {});
  if (!job?.id || job.account_id !== key) throw new Error("分析任务未能核对，请刷新状态后重试。");
  if(identity!==workspaceIdentity()||epoch!==workspaceEpoch()) return;
  rememberAnalysis(key, job.id);
  if(activeId.current!==key) return;
  setProgressUnavailable(false);
  setProfile((previous: any) => ({...previous, job, analysis_state: {account_id: key, job_id: job.id, status: job.status, phase: job.phase, ready: false}}));
  await load(key);
 }
 function acceptProfile(next: any) {
  setProfile((previous: any) => {
   if ((previous?.job?.revision || 0) > (next?.job?.revision || 0)) return previous;
   if ((personaOf(previous)?.revision || 0) > (personaOf(next)?.revision || 0)) return previous;
   return next;
  });
 }
 async function load(key: string, {discardEdits = false, discardProfile = false}: {discardEdits?: boolean; discardProfile?: boolean} = {}) {
  if (!key) return;
  const generation = ++loadGeneration.current, edits = localEdits.current, mutation = mutationGeneration.current;
  const p = await api(`/accounts/${key}/profile`);
  const superseded = () => activeId.current !== key || generation !== loadGeneration.current;
  const stale = () => superseded() || mutation !== mutationGeneration.current;
  if (stale()) return;
  const showProfile = () => {
   acceptProfile(p);
   if (edits !== localEdits.current) return false;
   if (discardEdits || discardProfile || !profileDirtyRef.current) {
    setEdit(personaEdit(p));
    setDraftConflict(false); setProfileDirty(false);
   }
   return true;
  };
  // First load of this account (no plan shown yet): show the portrait now instead of after
  // one more round trip for the plan（F17）. Reloads keep profile and plan together.
  const early = planRef.current === undefined && showProfile();
  const fetchPlan = !onboardingRef.current && profileConfirmed(p);
  const d = fetchPlan ? await api(`/accounts/${key}/plan`) : undefined;
  if (early) {
   // The portrait was usable meanwhile: reading history or editing it must not drop the
   // plan. Only a newer load, another account, or a plan that appeared since wins.
   if (superseded() || planRef.current !== undefined) return;
  } else {
   if (stale() || !showProfile()) return;
   if (edits !== localEdits.current) return;
  }
  setPlan(d);
 }
 async function refresh(key?: string, allowed:()=>boolean=()=>true) {
  const value = await api("/workspace"); if(!allowed())return;
  // H-3：新工作区没有账号时，先把向导代码下好再一起显示：骨架 → 账号接入＋向导，只换一次页面。
  const empty = !value.accounts?.length;
  if (empty && !workspaceLoaded.current) {await import("./OnboardingWizard").catch(() => { /* 向导自己的分包边界会报错 */ }); if(!allowed())return;}
  workspaceLoaded.current=true; setWorkspace(value); ++loadGeneration.current;
  if (empty && pageRef.current === TONIGHT) {setPage(0); history.replaceState(null, "", "#/account");}
  // W-6：本标签页选的 → 这台设备上次选的 → 服务端默认；都要还在工作区里。
  const known = (account: string) => !!account && value.accounts?.some((item: any) => item.id === account);
  const own = readTabAccount(), last = readLastAccount(), mine = key ? "" : known(own) ? own : known(last) ? last : "";
  activeId.current = key || mine || value.active_account_id || ""; setId(activeId.current); setProfile(undefined); setPlan(undefined); setDraftConflict(false);
 }
 async function run(fn: () => Promise<void>, scope: Scope = "detail"): Promise<boolean> {
  const current = pendingRef.current;
  if (current.has(scope)) return false;
  // A switch in progress fences edits of the account being left; reading, querying and analysis continue.
  if (editingScopes.has(scope) && scope !== "account" && (current.has("account") || current.has("boot"))) {setNotice("正在切换账号，稍等 1–3 秒再操作。"); return false;}
  current.add(scope); ++mutationGeneration.current; setPending(new Set(current)); setError(null); setNotice("");
  try {await fn(); return true;} catch (cause) {setError(toNotice(cause)); return false;}
  finally {current.delete(scope); setPending(new Set(current));}
 }
 // H-6：画像页共用的标签库/栏目名趁开机空闲先读好（本标签页缓存），打开画像时不再多等一次。
 useEffect(() => {void run(async () => {const session = await api("/session");
  // 新用户引导：先读「看过欢迎卡没有」，再读工作区，免得接入向导先弹出来再被欢迎卡盖住。
  if (session?.features?.onboarding_trial_enabled === true) {const value = await readOnboardingProgress().catch(() => null); if (value) {setProgress(value); welcomePending.current = !value.welcome_seen;}}
  await refresh(); window.dispatchEvent(new Event(FIRST_SCREEN_EVENT)); reportBootFailure(); void profileStatic().catch(() => { /* 打开画像时会再读，读不到那里报错 */ });}, "boot");}, []);
 useEffect(() => {if (id) rememberTabAccount(id); void load(id).catch(cause => setError(cause));}, [id]);
 useEffect(() => {
  if (!routeNotice) return;
  if (unknownRoute()) history.replaceState(null, "", "#/tonight");
  const timer = window.setTimeout(() => setRouteNotice(""), 4000);
  return () => window.clearTimeout(timer);
 }, [routeNotice]);
 // G7：工作区还没有账号时没有首页可看，转到账号接入（不留历史记录，后退不会又回到这里）。refresh 里已同步切过，这里兜底。
 const noAccounts = workspaceLoaded.current && !workspace.accounts?.length;
 useEffect(() => {
  if (page !== TONIGHT || !noAccounts) return;
  setPage(0); history.replaceState(null, "", "#/account");
 }, [page, noAccounts]);
 const home = noAccounts ? 0 : TONIGHT;
 /* 有账号时首页排第一；「账号接入」退到最后（还要从这里管抖音连接、看已接入的账号），没有账号时它就是首页。 */
 const navOrder = noAccounts ? [0, 1, 2, 3, 4] : [TONIGHT, 1, 2, 3, 4, 0];
 useEffect(() => {setProgressUnavailable(false);}, [id, profile?.job?.id]);
 useEffect(() => {
  const persona = personaOf(profile);
  if (!persona || persona.account_id !== id || profileDirty || busy || draftConflict) return;
  setEdit(personaEdit(profile));
 }, [id, profile?.persona?.revision, profileDirty, busy, draftConflict]);
 useEffect(() => {
  if (busy || progressUnavailable || profile?.job?.status !== "running") return;
  const mutation = mutationGeneration.current; let cancelled = false, inFlight = false, failures = 0;
  const timer = window.setInterval(() => {
   if (cancelled || inFlight) return; inFlight = true;
   api(`/accounts/${id}/profile`).then(value => {if (!cancelled && activeId.current === id && mutation === mutationGeneration.current) {failures = 0; profilePoll.current.ok(`profile:${id}`); setErrorNotice(current => current && current.traceId === pollTrace.current ? null : current); acceptProfile(value);}})
    // 轮询连续失败沿用同一个追踪号，系统在自动重试，用琥珀色。
    .catch(cause => {if (!cancelled && activeId.current === id && mutation === mutationGeneration.current) {// 第 3 次失败后自动检查暂停，不再说「会自动恢复」（改为普通报错，主播可手动重新读取）。
     const stop = ++failures >= 3, polled = profilePoll.current.fail(`profile:${id}`, cause, {autoRetry: !stop}); const previous = pollTrace.current; pollTrace.current = polled.traceId;
     // 只在空着或原本就是轮询提示时写入，不盖掉别的报错。
     setErrorNotice(current => !current || current.traceId === previous || current.traceId === polled.traceId ? polled : current); if (stop) setProgressUnavailable(true);}}).finally(() => {inFlight = false;});
  }, 2000);
  return () => {cancelled = true; clearInterval(timer);};
 }, [id, profile?.job?.status, busy, progressUnavailable]);
 // 画像任务不再运行（别处读回了画像）时，轮询停了，它挂着的「会自动恢复」提示也一起撤掉。
 useEffect(() => {
  if (profile?.job?.status === "running") return;
  setErrorNotice(current => current?.autoRetry && current.traceId === pollTrace.current ? null : current);
 }, [profile?.job?.status]);
 useEffect(() => {
  let cancelled = false; setSavedSamples({works: [], comments: []});
  if (page !== 1 || !id) return;
  api(`/accounts/${id}/evidence?kind=work&sort=likes_desc`)
   .then(works => {if (!cancelled && activeId.current === id) setSavedSamples({works: works.items || [], comments: []});})
   .catch(() => { /* The evidence dialog remains available with explicit error handling. */ });
  return () => {cancelled = true;};
 }, [id, page, profile?.job?.revision]);
 useEffect(() => {
  const state = profile?.analysis_state;
  if (!onboarding.settled || onboarding.open || page !== 0 || busy || !id || activeId.current !== id || !waiting[id] || state?.account_id !== id || state?.job_id !== waiting[id] || profile?.job?.id !== waiting[id] || !state?.ready) return;
  rememberAnalysis(id); setError(null); setPage(1); history.replaceState(null, "", "#/profile");
 }, [page, busy, id, profile?.analysis_state, profile?.job?.id, waiting, onboarding.open, onboarding.settled]);
 // 页面名登记给「复制错误信息」。K5 切页清报错在每个切页点显式做（navigate 和各处 setPage 前），不放在 effect 里，免得吞掉同一批渲染里的新报错。
 useEffect(() => {document.body.dataset.route = pages[page].key; setNoticePage(pages[page].title);}, [page]);
 // 运营统计 P1：页面打开记一次来源，之后每次切页记一次（这里统一收口：导航、直接 setPage、replaceState、后退键都会改 page）。
 useEffect(() => {startAnalytics();}, []);
 useEffect(() => {pageView(pages[page].key as PageKey);}, [page]);
 // 手机版：陪跑进行中，陪跑页隐藏 App 底部导航，只留陪跑自己的标签栏（样式见 mobile.css）。
 useEffect(() => {if (liveNow) document.body.dataset.liveActive = "true"; else delete document.body.dataset.liveActive; return () => {delete document.body.dataset.liveActive;};}, [liveNow]);
 useEffect(() => {setMeOpen(false);}, [page]);
 // H-1：切页时收起所有弹层——「更多」等 <details> 下拉、证据弹窗。助理面板在 AssistantDock 里按 page 收起。
 const firstPage = useRef(true);
 useEffect(() => {
  if (firstPage.current) {firstPage.current = false; return;}
  // 只收「浮在页面上」的下拉/小提示，不动页面里的折叠正文。陪跑页切走时只是隐藏，它的小提示也要收。
  document.querySelectorAll<HTMLDetailsElement>("details[open].workspace-more, details[open].live-info, details[open][data-popover]").forEach(item => {item.open = false;});
  setModal(null);
 }, [page]);
 useEffect(() => {
  if (!notice) return;
  const timer = window.setTimeout(() => setNotice(""), 2800);
  return () => window.clearTimeout(timer);
 }, [notice]);
 useEffect(() => {
  // Only a committed page/account change resets the document. Feed scroll is independent.
  if (mainElement.current) mainElement.current.scrollTop = 0;
  document.documentElement.scrollTop = 0;
  document.body.scrollTop = 0;
 }, [page, id]);

 /* 导航永远可用（第四批 F 线 B1）：后台任务、陪跑启动/停止都不拦切页，切回来接着看。
    只有当前页上看得见的未保存修改才拦，并用页面内弹窗说明是哪一项。 */
 function unsavedItems() {
  // F15: the prelive-ops page saves as you chat; it has no draft to protect here.
  return [profileUnsaved() && "主播画像里的修改", reviewDirtyRef.current && "复盘页里填写的内容"].filter(Boolean) as string[];
 }
 function confirmLeave(action: string, proceed: () => void, cancel?: () => void) {
  const items = unsavedItems();
  if (!items.length) {proceed(); return;}
  const profileOnly = profileUnsaved() && !reviewDirtyRef.current;
  // 「3 件事」里没记下的字保存不了（要先点「记下」）：这时只给「留在这里 / 放弃并离开」。
  const save = profileOnly && !profileInputRef.current ? () => profileSave() : undefined;
  setLeave({items, action, canSave: !!save, save, proceed, cancel});
 }
 async function chooseLeave(choice: LeaveChoice) {
  const current = leave; if (!current || current.saving) return;
  if (choice === "stay") {setLeave(undefined); current.cancel?.(); return;}
  if (choice === "save" && current.save) {
   setLeave({...current, saving: true});
   const saved = await current.save();
   if (!saved || profileDirtyRef.current) {
    // Keep the choice on screen: the save failed (the error bar says why) or another save is still running.
    setLeave({...current, saving: false}); if (saved) setNotice("还有修改没保存上，可以再点一次「保存并离开」。"); return;
   }
  } else {setReviewDirty(false); clearDirty(); setProfileInput(false);}
  setLeave(undefined); current.proceed();
 }
 async function navigate(next: number, writeHistory = true) {
  if (next < 0) {next = TONIGHT; setRouteNotice("这个页面不存在，已回到首页。"); history.replaceState(null, "", "#/tonight"); writeHistory = false;}
  if (next === page) return;
  preloadPage(pages[next].key);
  const back = () => {if (!writeHistory) history.replaceState(null, "", `#/${pages[page].key}`);};
  if (unsavedItems().length) {confirmLeave("切换页面", () => void navigate(next, writeHistory), back); return;}
  if (next !== 0 && id) rememberAnalysis(id);
  // A3: going to another page closes the wizard, so its dialog never covers that page.
  if (onboardingRef.current) {onboardingRef.current = false; onboarding.close();}
  setNotice(""); setError(null); setPage(next); if (writeHistory) history.pushState(null, "", `#/${pages[next].key}`); setReviewDirty(false); clearDirty(); setModal(null);
  if (next === 3) setLiveSeen(true);
  if (id) void load(id, {discardEdits: true}).catch(cause => setError(cause));
 }
 useEffect(() => {
  const onHistory = () => navigate(unknownRoute() ? -1 : initialPage(), false);
  window.addEventListener("popstate", onHistory);
  return () => window.removeEventListener("popstate", onHistory);
 }, [page, dirty, reviewDirty, liveBusy, id]);
 async function selectAccount(key: string, unsavedChecked = false) {
  if (!key || key === id) return;
  if (pendingRef.current.has("account")) {setNotice("上一次切换还没完成，稍等 1–3 秒再选。"); return;}
  if (["profile", "plan", "detail"].some(scope => pendingRef.current.has(scope as Scope)) || reviewBusyRef.current) {setNotice("当前账号还有一项操作没完成（保存、生成或带入），完成后再切换账号。"); return;}
  if (liveBusyRef.current) {setNotice("陪跑正在启动或停止，完成后再切换账号。"); return;}
  if (!unsavedChecked && unsavedItems().length) {confirmLeave("切换账号", () => void selectAccount(key, true)); return;}
  await run(async () => {
   if (id) {
    const previous = await api<{session: LiveSession | null}>(`/accounts/${id}/live`);
    if (isLiveActive(previous.session)) {
     if (!(await askConfirm({title: "切换账号会停止当前的陪跑", body: "这一场的建议和记录都会保留，停止后可以在复盘里看。", confirmLabel: "切换并停止陪跑", cancelLabel: "留在这一场", danger: true}))) return;
     await api(`/live/${previous.session!.id}/stop`, "POST", {});
    }
   }
   rememberAnalysis(id);
   // ux-tech 建议：账号已经不在了（别的设备移除过），顺手刷新账号列表，下拉里不再留着它。
   await api(`/accounts/${key}/select`, "POST", {}).catch(async (cause: unknown) => {
    if (cause instanceof APIError && cause.code === "account_not_found") await api("/workspace").then(setWorkspace, () => undefined);
    throw cause;
   });
   setReviewSessionId(undefined); setLiveStart(null); setReviewDirty(false); clearDirty(); ++loadGeneration.current;
   activeId.current = key; setModal(null); setId(key); setProfile(undefined); setPlan(undefined); setDraftConflict(false);
  }, "account");
 }
 function evidenceLoader(key: string, refs?: string[], snapshotId?: string): EvidencePageLoader {
  return async (query, signal) => {
   const params = new URLSearchParams();
   if (snapshotId) params.set("snapshot_id", snapshotId);
   if (refs) params.set("ids", refs.join(","));
   if (query.kinds.length) params.set("kinds", query.kinds.join(","));
   params.set("sort", snapshotId ? "source_order" : query.sort);
   if (query.cursor) params.set("cursor", query.cursor);
   return api(`/accounts/${key}/evidence?${params}`, "GET", undefined, {signal});
  };
 }
 async function showEvidence(refs?: string[], kind?: string, snapshotId?: string) {
  setModal({title: refs ? "真实引用依据" : "作品与评论依据", evidenceView: {accountId: id, refs, kind, snapshotId}});
 }
 function evidenceMedia(item: any, key: string) {
  if (item.frozen_snapshot) return null;
  return <>{item.kind === "work" && item.duration_seconds && <video controls preload="none" src={`/api/entertainment/accounts/${key}/evidence/${item.id}/media?workspace_epoch=${workspaceEpoch()}`}/>}
   {item.frames_available > 0 && <div className="evidence-frames">{Array.from({length: Math.min(item.frames_available, 4)}, (_, index) => <img key={index} alt={`作品画面片段 ${index + 1}`} src={`/api/entertainment/accounts/${key}/evidence/${item.id}/frames/${index}?workspace_epoch=${workspaceEpoch()}`}/>)}</div>}</>;
 }
 async function frozenEvidence(refs: string[], snapshotId?: string) {
  if (!snapshotId) {setModal({title: "早先的依据看不到了", legacyEvidence: true}); return;}
  await showEvidence(refs, undefined, snapshotId);
 }
 function handleLiveBusy(value: boolean) {liveBusyRef.current = value; setLiveBusy(value);}
 // 复盘生成中不再锁导航或账号切换（复盘页按账号挂载，切走即停）。
 // 复盘生成/带入中不锁导航；但切换账号要等它完成，结果不会落到别的账号。
 const reviewBusyRef = useRef(false);
 const handleReviewBusy = (value: boolean) => {reviewBusyRef.current = value;};
 const [wizardMounted, setWizardMounted] = useState(false);
 useEffect(() => {if (onboarding.open) setWizardMounted(true);}, [onboarding.open]);
 const saveFocuses = (next: {id: string; text: string}[]) => run(async () => {
  const current = planRef.current, key = id;
  if (!current || activeId.current !== key) return;
  const {revision, has_talent, talents, other_talent, tonight, boundaries, tone, topic_ids, segments} = current;
  const value = await api(`/accounts/${key}/plan`, "PUT", {expected_revision: revision, tonight_intent: "unchanged", has_talent, talents, other_talent, tonight, boundaries, tone, topic_ids, segments, review_focuses: next.map(item => ({id: item.id, text: item.text}))});
  if (activeId.current !== key) return;
  setPlan(value); setNotice(next.length < (current.review_focuses?.length || 0) ? "已删除这条复盘重点。" : "已保存修改。");
 }, "plan");
 const authorization = () => setModal({title: "当前数据接入范围", authorization: true});
 // an edit is saved and in effect at once; there is no separate confirmation.
 async function saveProfileEdit(key: string, value: PersonaEdit, {quiet = false, keepDraftOnConflict = true}: {quiet?: boolean; keepDraftOnConflict?: boolean} = {}) {
  const {revision, goal, boundaries, accepted_controversy_ids, tag_overrides, account_type} = value;
  // 内容和原文一样的「改写」不发出去（不把没变的条目标成主播写的）。
  const operations = dropNoopRewrites(personaOf(profile)?.account_id === key ? personaOf(profile) : undefined, value.operations || []);
  let saved: any;
  try {
   saved = await api(`/accounts/${key}/persona`, "PUT", {expected_revision: revision, operations: operations || [], ...(goal ? {goal} : {}), boundaries, ...(accepted_controversy_ids?.length ? {accepted_controversy_ids} : {}), ...(tag_overrides && Object.keys(tag_overrides).length ? {tag_overrides} : {}), ...(account_type ? {account_type} : {})});
  } catch (cause) {
   if (keepDraftOnConflict && activeId.current === key && cause instanceof APIError && ["profile_draft_changed", "revision_conflict"].includes(cause.code || "")) setDraftConflict(true);
   throw cause;
  }
  if (activeId.current !== key) return;
  await load(key, {discardProfile: true});
  const changes: string[] = Array.isArray(saved?.changes) ? saved.changes : [];
  // D1：画像页自己的保存条会说「已保存 · 改了什么」，不再另出一条提示。
  if (activeId.current === key && !quiet) setNotice(changes.length ? `已保存：${changes.slice(0, 2).join("；")}${changes.length > 2 ? ` 等 ${changes.length} 处` : ""}` : "修改已保存。");
 }
 const profileSave = () => run(() => saveProfileEdit(id, edit, {quiet: true}), "profile");
 // D1「放弃修改」：丢掉这次没保存的修改，回到已保存的画像。
 const discardProfileEdit = () => {setEdit(personaEdit(profile)); setProfileDirty(false); setDraftConflict(false); setNotice("已放弃修改，画像还是原来的样子。");};
 // -4「已更新 · 撤销」：撤销成功就算成功（之后重新读取失败不改结论）；版本冲突和其它失败分开说。
 async function undoProfile(revision: number): Promise<true | "conflict" | false> {
  const key = id;
  try {await api(`/accounts/${key}/persona/undo`, "POST", {revision});}
  catch (cause) {return cause instanceof APIError && cause.code === "revision_conflict" ? "conflict" : false;}
  if (activeId.current === key) void load(key).catch(() => { /* The regular profile poll reads it again. */ });
  return true;
 }
 // D10：名片上直接写一句话人设（只在没有未保存修改时可用），保存即生效。
 async function saveTone(text: string): Promise<boolean> {
  const key = id, current = personaOf(profile);
  if (!current || current.account_id !== key) return false;
  let saved = false;
  await run(async () => {
   try {await saveProfileEdit(key, {...personaEdit(profile), revision: current.revision || 0, operations: [{op: "add", module: 1, slot: "tone", value: text}]}, {quiet: true, keepDraftOnConflict: false}); saved = true;}
   catch (cause) {
    // 名片上这一句不是草稿：画像刚被改过就直接重新读，让主播在新画像上再写一次。
    if (!(cause instanceof APIError && ["profile_draft_changed", "revision_conflict"].includes(cause.code || ""))) throw cause;
    if (activeId.current === key) {await load(key, {discardProfile: true}); setNotice("画像刚刚又改过，已刷新；这句话没保存上，可以再写一次。");}
   }
  }, "profile");
  return saved;
 }
 // 人设档案「改」一栏：整栏换成主播写的（记为你说的，重新分析不覆盖），保存即生效。
 async function saveDossier(column: string, values: string[]): Promise<boolean> {
  const key = id, current = personaOf(profile);
  if (!current || current.account_id !== key) return false;
  let saved = false;
  await run(async () => {
   try {
    await api(`/accounts/${key}/persona`, "PUT", {expected_revision: current.revision || 0, operations: [], dossier_edits: [{column, values}]} /* 不带 boundaries：后端为 null 时不动禁区 */);
    saved = true;
    if (activeId.current === key) await load(key, {discardProfile: true});
   } catch (cause) {
    if (!(cause instanceof APIError && ["profile_draft_changed", "revision_conflict"].includes(cause.code || ""))) throw cause;
    if (activeId.current === key) {await load(key, {discardProfile: true}); setNotice("画像刚刚又改过，已刷新；这一栏没保存上，可以再改一次。");}
   }
  }, "profile");
  return saved;
 }
 // 引导提问的回答一次写进画像，走和「自己改」同一个保存（条目标「你的补充」，标签进 host_style）。
 async function saveGuide(patch: GuidePatch): Promise<boolean> {
  const key = id, current = personaOf(profile);
  if (!current || current.account_id !== key) return false;
  const base = personaEdit(profile);
  const tag_overrides = patch.tags ? {...(base.tag_overrides || {}), host_style: patch.tags} : base.tag_overrides;
  let saved = false;
  await run(async () => {
   try {await saveProfileEdit(key, {...base, revision: current.revision || 0, operations: patch.operations, tag_overrides}, {quiet: true, keepDraftOnConflict: false}); saved = true;}
   catch (cause) {
    if (!(cause instanceof APIError && ["profile_draft_changed", "revision_conflict"].includes(cause.code || ""))) throw cause;
    if (activeId.current === key) {await load(key, {discardProfile: true}); setNotice("画像刚刚又改过，已刷新；回答还在，再点一次「保存到画像」。");}
   }
  }, "profile");
  return saved;
 }
 // D13「恢复到这一版」：那一版的内容存成最新一版（以前的版本都还在）。
 const restoreProfile = (revision: number, label: string) => void run(async () => {
  const key = id, current = personaOf(profile)?.revision || 0;
  try {await api(`/accounts/${key}/persona/restore`, "POST", {revision, expected_revision: current});}
  catch (cause) {
   if (cause instanceof APIError && cause.code === "revision_conflict") {setModal(null); if (activeId.current === key) await load(key); setNotice(cause.message || "画像刚刚又改过，请重新打开「以前的画像」再选一次。"); return;}
   throw cause;
  }
  if (activeId.current !== key) return;
  setModal(null);
  await load(key, {discardProfile: true});
  if (activeId.current === key) setNotice(`已恢复到${label}。`);
 }, "profile");
 const reloadProfileDraft = () => run(async () => {
  const key = id, value = await api(`/accounts/${key}/profile`);
  if (activeId.current !== key || personaOf(value)?.account_id !== key) return;
  acceptProfile(value);
  setEdit((previous: any) => ({...previous, revision: personaOf(value)?.revision || 0}));
  setProfileDirty(true); setDraftConflict(false);
  setNotice("最新资料已读取；已保留你的修改，请核对来源后再次保存。");
 }, "profile");

 const reviewAccountId = account?.id;
 // H-3：读到工作区之前不知道落在哪页，页名和菜单先空着（只有骨架），读到后一次到位。
 // 开机读失败（断网、5xx）也要露出菜单，不让人只能刷新。
 const booted = workspaceLoaded.current || !has("boot");
 // UX-28：标签页标题跟着页面走；自己在陪跑时写「陪跑中」，切到别的标签页也能看到。
 const tabTitle = !booted ? "播伴AI" : ownLive ? "陪跑中 · 播伴AI" : `${pages[page].title} · 播伴AI`;
 useEffect(() => {document.title = tabTitle;}, [tabTitle]);
 useEffect(() => () => {document.title = "播伴AI";}, []);
 return <div className="ent-app-design shell">
  <a className="skip-link" href="#main" onClick={event => {event.preventDefault(); mainElement.current?.focus();}}>跳到正文</a>
  <aside className="sidebar" aria-label="主导航"><a className="brand" href={`#/${pages[home].key}`} onClick={event => {event.preventDefault(); navigate(home);}}><span className="brand-mark" aria-hidden="true"><img src="/icon.svg" width="32" height="32" alt=""/></span><span className="brand-name">播伴AI</span></a>
   <nav className={`nav${booted ? "" : " nav-booting"}${noAccounts ? " nav-no-accounts" : ""}`} aria-busy={!booted}>{navOrder.map(index => [pages[index], index] as const).map(([item, index]) => <a key={item.key} className={`nav-item nav-${item.key} ${page === index ? "active" : ""}`} aria-current={page === index ? "page" : undefined} href={`#/${item.key}`} onClick={event => {event.preventDefault(); navigate(index);}}><Icon name={item.icon}/><span className="nav-label">{item.title}</span>{item.optional && <span className="nav-optional">可选</span>}</a>)}<button type="button" className={`nav-item nav-me${meOpen ? " active" : ""}`} aria-haspopup="dialog" aria-expanded={meOpen} aria-label={changelogNew && !ownLive ? "我的（有新的更新）" : undefined} onClick={() => setMeOpen(true)}><Icon name="smile"/><span className="nav-label">我的</span>{changelogNew && !ownLive && <span className="bb-new-dot bb-new-dot-tab" aria-hidden="true"/>}</button></nav>
   <div className="sidebar-foot"><div className="workspace-card"><strong>{authAccount ? "资料存在你的账号下" : "资料存在这台设备上"}</strong><span>画像、每场陪跑和复盘都在。</span></div>{authAccount && <AccountEntry phoneMasked={authAccount.phoneMasked} onOpen={authAccount.onOpen}/>}</div>
  </aside>
  <div className="main-wrap"><header className="topbar"><div className="top-title"><h1>{booted ? pages[page].title : ""}</h1><span>{booted ? pages[page].subtitle : ""}</span>{booted && trialAccount && <SystemPickNote/>}</div><div className="top-right">{authAccount && <AccountEntry compact phoneMasked={authAccount.phoneMasked} onOpen={authAccount.onOpen}/>}<HelpMenu trialEnabled={trialEnabled} liveNow={ownLive} onWelcome={() => {helpOpened("welcome"); reopenWelcome();}} onTry={() => {helpOpened("try"); openPicker();}} onFeedback={openFeedback} onPrivacy={openPrivacy} onChangelog={openChangelog} changelogNew={changelogNew}/><div className="acct-switch"><div className={`acct-chip${account ? "" : " acct-chip-empty"}`}><Avatar account={account} size={34}/><span className="acct-name" aria-hidden="true">{has("account") ? "正在切换账号…" : account?.nickname || "选择已接入账号"}</span><select className="account-native-select" aria-label="当前主播" aria-describedby="acct-switch-why" disabled={accountBusy || liveBusy} title={accountBusy ? "正在切换账号，约 1–3 秒" : liveBusy ? "陪跑正在启动或停止，完成后可切换账号" : undefined} value={id} onChange={event => void selectAccount(event.target.value)}><option value="">选择已接入账号</option>{workspace.accounts.map((item: any) => <option key={item.id} value={item.id}>{item.nickname} · {item.platform === "douyin" ? "抖音" : "快手"}{isTrial(item) ? " · 系统帮你找的" : ""}</option>)}</select>{account && <PlatformLogo platform={account.platform} size={18}/>}<Icon name="chevron" className="chev"/></div>{(has("account") || liveBusy) && <small id="acct-switch-why" className={`acct-switch-why${has("account") ? " sr-only" : ""}`}>{has("account") ? "正在切换账号…" : "陪跑启动/停止中，稍后可切换"}</small>}</div><div className="top-cta" ref={setHeaderTarget}>{page === 1 && account && profileConfirmed(profile) && !profileDirty && !profileInput /* D1：有没保存的修改时先收起 */ && <button className="btn btn-primary" onClick={() => navigate(2)}>去准备下一场 <Icon name="arrow"/></button>}</div></div></header>
   <main className="main" id="main" tabIndex={-1} ref={mainElement}>
    {/* 决定 5：「换一个」只在画像页、陪跑页顶部和账号接入页；其它页面只有顶部小字。 */}
    {(page === 1 || page === 3) && account && trialAccount && trialEnabled && <SwitchPickBar onSwitch={() => openPicker()}/>}
    {routeNotice && <div className="app-alert route-notice" role="status">{routeNotice}<button className="link" onClick={() => setRouteNotice("")}>关闭</button></div>}
    {errorNotice ? <div className="app-alert-slot"><ErrorNotice notice={errorNotice} onDismiss={() => setError(null)}/></div>
     : hint && <div className="app-alert error" role="alert">{hint}<button className="link" onClick={() => setHint("")}>关闭</button></div>}{notice && <div className="toast-host"><div className="toast toast-ok in" role="status"><Icon name="check"/><span>{notice}</span></div></div>}
    {(page === 0 || page === 2) && !noAccounts && <div className="m-page-title"><button type="button" className="m-page-back" aria-label="返回" onClick={() => void navigate([0, 2].includes(pageBefore.current) ? TONIGHT : pageBefore.current)}><Icon name="right"/></button><h2>{pages[page].title}</h2></div>}
    {page===1&&!account&&<div className="onboarding-entry"><button type="button" className="btn btn-outline" disabled={accountBusy||dirty} aria-describedby={dirty||accountBusy?"add-account-why":undefined} title={dirty?"先保存或放弃本页修改":accountBusy?"正在切换账号，稍等 1–3 秒":undefined} onClick={()=>showOnboarding('new')}>添加账号</button>{(dirty||accountBusy)&&<small id="add-account-why" className="disabled-why">{dirty?"先保存或放弃本页修改":"正在切换账号，稍等 1–3 秒"}</small>}</div>}
    {[...pending].filter(scope => scopeText[scope]).slice(0, 1).map(scope => <div key={scope} className="app-progress" role="status">{scopeText[scope]}</div>)}
    <div className="page-host">
     {has("boot") && !workspaceLoaded.current && <PageSkeleton label="正在打开播伴AI…"/>}
     <fieldset className="interaction-fields" disabled={has("query") || accountBusy} hidden={page !== 0}>
     {page === 0 && <ClaudeAccountPage accounts={workspace.accounts || []} currentId={id} busy={has("query") || accountBusy || liveBusy}
      onSelect={key => void selectAccount(key)} onAdd={() => showOnboarding("new")} onTry={trialEnabled ? () => openPicker() : undefined} onRemove={removeAccount} onAuthorization={authorization}
      connectionPanel={<Lazy label="抖音连接" fallback={null}><DouyinConnectionPanel variant="row" account={account?.platform === "douyin" ? {id: account.id, revision: account.revision, platform: "douyin", nickname: account.nickname, handle: account.handle || null, url: account.url || null} : null} enabled={connectionEnabled} transport={connectionTransport} workspace={currentConnectionWorkspace()} currentWorkspace={currentConnectionWorkspace}/></Lazy>}
      profile={profile} progressUnavailable={progressUnavailable} onReloadProgress={() => void run(async () => {await load(id); setProgressUnavailable(false);}, "analysis")} analysisWaiting={!!waiting[id]} onRetryAnalysis={() => void run(() => beginAnalysis(id), "analysis")} onShowProfile={() => navigate(1)}/>}
     {/* 清空全部资料放在「账号接入」页最底部（桌面没有「我的」）。 */}
     {page === 0 && <ResetEntry className="account-reset"/>}
     </fieldset>
     {page > 0 && page !== TONIGHT && !account && !has("boot") && <section className="card empty-state"><h2>先接入你的主播账号</h2><p>账号、画像和每场计划会分别保存。</p><button className="btn btn-primary" onClick={() => navigate(0)}>去接入账号</button></section>}
     {page === TONIGHT && account && <TonightPage key={account.id} account={account} profile={profile} visible={page === TONIGHT}
      onStartLive={() => {setLiveStart({accountId: account.id, token: ++liveStartCount.current}); void navigate(3);}}
      onOpenLive={() => void navigate(3)} onPrep={() => void navigate(2)} onProfile={() => void navigate(1)}
      onReview={sid => {setReviewSessionId(sid); void navigate(4);}}
      onAddAccount={() => showOnboarding("new")} onTryOthers={trialEnabled ? () => openPicker() : undefined}/>}
     {page === TONIGHT && !account && workspaceLoaded.current && !noAccounts && !has("account") && <StatusView tone="empty" title="先选一个账号" body="顶部「当前主播」里选一个已接入的账号，首页就会显示它的情况。"/>}
     {page === TONIGHT && !account && (has("account") || (has("boot") && workspaceLoaded.current)) && <PageSkeleton label="正在读取首页"/>}
     {page === 1 && account && !profile && <PageSkeleton label="正在读取主播画像"/>}
     <fieldset className="interaction-fields" disabled={has("profile") || has("detail") || has("analysis") || accountBusy} hidden={page !== 1}>
     {page === 1 && account && profile && <Lazy label="主播画像"><ClaudeProfilePage key={id} account={account} profile={profile} edit={edit} busy={has("profile") || has("detail") || has("analysis") || accountBusy} dirty={profileDirty} draftConflict={draftConflict} onReloadDraft={reloadProfileDraft} error={error} works={savedSamples.works} comments={savedSamples.comments} dataPanel={<DataProgressPanel progress={profile.data_progress || null} busy={has("profile") || has("detail") || has("analysis") || accountBusy} onReloadStatus={() => void load(id).catch(cause => setError(cause))}/>} evidenceBrowser={<EvidenceBrowser scopeKey={`${id}:${workspaceEpoch()}:current-discussion`} dataVersion={profile.collection?.revision} loadPage={evidenceLoader(id)} disabled={has("profile") || has("detail") || has("analysis") || accountBusy} title="观众评论与反馈" onOpenEvidence={item => void showEvidence([item.id], item.kind)}/>} onEdit={values => {if (busyRef.current) return; ++localEdits.current; const next = {...edit, ...values}; setEdit(next); /* D1：改回原样就不算有修改 */ setProfileDirty(editChanges(personaOf(profile), next).length > 0);}} onSave={profileSave} onHistory={() => void run(async () => {const key = id; const value = await api(`/accounts/${key}/profile/history`); if (activeId.current !== key) return; setModal({title: "以前的画像", history: value.items});})} onAnalyze={() => void run(async () => {await api(`/accounts/${id}/analyze`, "POST", {}); await load(id);}, "analysis")} onRefresh={() => void run(async () => {await api(`/accounts/${id}/refresh`, "POST", {}); await load(id);}, "analysis")} onEvidence={(refs, kind, snapshot) => void run(async () => {if (refs && !kind) await frozenEvidence(refs, snapshot); else await showEvidence(refs, kind);})} onAuthorization={authorization} onConnect={account.platform === "douyin" ? () => navigate(0) : undefined /* 快手不能连接本人账号 */} onPrepare={() => navigate(2)} onAskAssistant={assistantEnabled ? (draft, slot) => openAssistant("chat", draft, slot) : undefined} onSaveTone={saveTone} onSaveDossier={saveDossier} onSaveGuide={saveGuide} onUndo={undoProfile} onDiscard={discardProfileEdit} onPendingEdit={pending => setProfileDirty(pending || editChanges(personaOf(profile), edit).length > 0)} onUnsavedInput={setProfileInput}/></Lazy>}
     </fieldset>
     <fieldset className="interaction-fields" disabled={has("plan") || has("detail") || accountBusy} hidden={page !== 2}>
     {page === 2 && account && plan?.review_focuses?.length > 0 && <ReviewFocusCard focuses={plan.review_focuses} busy={has("plan") || accountBusy} onSave={saveFocuses}/>}
     {page === 2 && account && <Lazy label="播前准备"><PreliveOpsPage key={id} accountId={id} carryKey={(plan?.review_focuses || []).map((f: any) => f.text).join("\n")} headerTarget={headerTarget} onSkip={() => void navigate(3)} onGoProfile={() => void navigate(1)} onConfirmed={() => {void load(id).catch(cause => setError(cause));}} onLeaveSaveFailed={message => setHint(message)}/></Lazy>}
     </fieldset>
     {liveSeen && account && <div hidden={page !== 3}><Lazy label="实时陪跑"><LiveRoom key={account.id} account={account} onOpenAccount={key => void selectAccount(key) /* L-8 (R3): 去看看 */} plan={plan} draftProfileAllowed={draftLiveEnabled} pendingProfileAllowed={pendingLiveEnabled || trialAccount} trial={trialAccount} onConnectOwn={trialAccount ? () => showOnboarding("new") : undefined} infoDot={infoDot} onTryOthers={trialEnabled && !trialAccount ? () => openPicker() : undefined} startRequest={liveStart && liveStart.accountId === account.id ? liveStart.token : undefined} onStartRequestHandled={() => setLiveStart(null)} onOpenProfile={() => navigate(1)} onOpenConnection={connectionEnabled && account.platform === "douyin" ? () => navigate(0) : undefined} interactionBlocked={accountBusy} isInteractionBlocked={() => pendingRef.current.has("account") || pendingRef.current.has("boot")} onBusy={handleLiveBusy} onSession={setActiveLive} visible={page === 3} headerActionsTarget={headerTarget} onOpenReview={sid => {setReviewSessionId(sid); navigate(4);}} onOpenPreparation={prepAvailable ? () => navigate(2) : undefined} onBackHome={() => void navigate(TONIGHT)}/></Lazy></div>}
     {page === 4 && account && <Lazy label="播后复盘"><ReviewPage key={account.id} account={account} preferredSessionId={reviewSessionId} visible headerActionsTarget={headerTarget} onOpenLive={() => navigate(3)} onBusy={handleReviewBusy} onDirty={setReviewDirty} onPlanApplied={(next, info) => {
      if (activeId.current !== reviewAccountId) return; // switched away while applying: never show A's plan under B
      setPlan(next); setReviewDirty(false);
      if (pageRef.current === 4) {setError(null); setPage(2); history.pushState(null, "", "#/prep"); setNotice(info?.message || "复盘重点已带入下一场，在播前准备页顶部可以查看和修改。");} // R-5：线 5 给的「已带入 N 条…」
      else setNotice("复盘重点已带入下一场，可在播前准备页顶部查看和修改。");
     }} onProfileApplied={() => {void load(id);}}/></Lazy>}
    </div>
   </main>
  </div>
  {assistantEnabled && <Lazy label="播伴AI助理" fallback={null}><AssistantDock key={workspaceEpoch()} accountId={id || undefined} accountLabel={account?.nickname} page={pages[page].key} prepAvailable={false} suppressed={suppressed || !!modal || !!leave || (page === 2 && !!account) /* G6: on the prep page the assistant is the fixed right column */} onSwitchAccount={key => void selectAccount(key)} headerHost={headerTarget}
   onNavigate={key => {const index = pages.findIndex(item => item.key === key); if (index >= 0) void navigate(index);}}
   refreshKey={`${profile?.revision ?? ""}:${plan ? 1 : 0}:${activeLive?.status ?? ""}`} onPersonaChanged={() => {if (id && !dirty) void load(id);}}/></Lazy>}
  {modal && <div className="backdrop" onClick={() => {if (!busyRef.current) setModal(null);}}><ModalSection className="modal evidence-modal" label={modal.title} initialFocus=".card-head button" onClose={() => {if (!busyRef.current) setModal(null);}}><div className="card-head"><h2 className="card-title">{modal.title}</h2><button autoFocus className="btn btn-ghost btn-sm" disabled={busy} onClick={() => setModal(null)}>关闭 ×</button></div>
   {modal.legacyEvidence && <p>早先整理画像时没有留下当时用到的资料，所以没法原样展示。原来的内容都还在；重新分析后，新内容会带上依据。</p>}
   {modal.authorization && <><p>抖音、数据源资料、作品及可见评论可先分析，无需登录平台或提供登录凭据。</p><p>抖音公开受众分布按实际可得来源展示；授权粉丝明细、精确场次和礼物收益仍未接入。确认账号仅表示你选择了分析对象，不代表平台身份认证。</p><p>快手粉丝名单和完整互动通道未接；评论样本不能代表全粉丝。请勿在聊天中发送密钥或登录凭据。</p><p><button type="button" className="bb-privacy-link" onClick={() => {setModal(null); openPrivacy();}}>资料存在哪、怎么删：看「数据与隐私」</button></p></>}
   {modal.evidenceView?.accountId === id && <Lazy label="依据"><EvidenceBrowser
    scopeKey={`${id}:${workspaceEpoch()}:${modal.evidenceView.snapshotId || "current"}:${(modal.evidenceView.refs || []).join(",")}:${modal.evidenceView.kind || "all"}`}
    mode={modal.evidenceView.snapshotId ? "snapshot" : "current"}
    dataVersion={profile?.collection?.revision}
    initialKinds={modal.evidenceView.kind ? [modal.evidenceView.kind] : ["work", "comment", "reply"]}
    loadPage={evidenceLoader(id, modal.evidenceView.refs, modal.evidenceView.snapshotId)}
    disabled={busy} variant="dialog" renderMedia={item => evidenceMedia(item, id)}/></Lazy>}
   {/* D13：每版只写「这一版改了什么」，可以恢复到某一版；固定边界和免责说明不列。 */}
   {modal.history && <ProfileHistory items={modal.history} busy={busy} dirty={profileDirty} canRestore running={["running", "queued", "pending"].includes(profile?.job?.status)} onRestore={restoreProfile}/>}
  </ModalSection></div>}
  {leave && <LeaveDialog items={leave.items} action={leave.action} canSave={leave.canSave} saving={leave.saving} onChoose={choice => void chooseLeave(choice)}/>}
  {(wizardMounted || onboarding.open) && <Lazy label="账号向导" fallback={null}><OnboardingWizard open={onboarding.open&&!suppressed} flowKey={`${workspaceIdentity()}:${workspaceEpoch()}:${onboarding.flow}`} mode={onboarding.mode} account={account||null} profile={profile||null} calibration={onboarding.calibration} recoveredConfirmation={onboarding.recoveredConfirmation} candidates={candidates} busy={busy||has("query")||onboarding.busy} error={onboarding.error||error} lookupNotice={lookupNotice}
   onQuery={async (requestedPlatform,requestedQuery)=>{const generation=++queryGeneration.current;setCandidates([]);setLookupNotice('');const result=await api('/resolve','POST',{platform:requestedPlatform,query:requestedQuery});if(generation!==queryGeneration.current)return;setCandidates(result.candidates.filter((item:any)=>item.platform===requestedPlatform));setLookupNotice(result.notice||'');}}
   onConfirm={async(candidateId,requestedPlatform)=>{const flow=onboardingFlowRef.current,identity=workspaceIdentity(),epoch=workspaceEpoch(),start=activeId.current;let applied=false;const allowed=()=>onboardingRef.current&&flow===onboardingFlowRef.current&&identity===workspaceIdentity()&&epoch===workspaceEpoch()&&(applied||activeId.current===start);const value=await api('/confirm','POST',{candidate_id:candidateId,platform:requestedPlatform,confirmed:true});if(!allowed())return value.id;await refresh(value.id,allowed);applied=activeId.current===value.id;/* 账号已接上：分析没启动成功只报错，向导照常进「认识你」（那里有「重新分析」），不退回第 1 步 */if(allowed()&&applied)await beginAnalysis(value.id).catch(cause=>setError(toNotice(cause)));/* W-1：把接入后的账号编号交回向导核对 */return value.id;}}
   onContinueAnalysis={()=>beginAnalysis(id)} onReload={onboarding.read} onBeginCalibration={onboarding.begin} onMessage={onboarding.message} onConfirmProfile={value=>value?saveProfileEdit(id,value):Promise.resolve()} onClose={()=>{onboardingRef.current=false;onboarding.close();clearCandidates();}}
   pendingLiveAllowed={pendingLiveEnabled} hasOwnAccount={(workspace.accounts || []).some((item: any) => !isTrial(item))} onCandidatesConsumed={() => {setCandidates([]); setLookupNotice("");}}
   onTryOthers={trialEnabled ? () => {onboardingRef.current = false; onboarding.close(); openPicker();} : undefined}
   onNavigate={target=>{onboardingRef.current=false;onboarding.close();clearCandidates();if(target==='live'&&id)setLiveStart({accountId:id,token:++liveStartCount.current}); /* L-7 (R3): 「正在直播？先开始陪跑」 starts at once */navigate(target==='live'?3:target==='prep'?2:1);if(id)void load(id).catch(cause=>setError(cause));}}/></Lazy>}
 {welcomeOpen && !ownLive && !suppressed && <WelcomeCard again={welcomeAgain}
   onTry={() => {markProgress({welcome_seen: true}); openPicker(true);}}
   onOwn={() => {markProgress({welcome_seen: true}); setWelcomeOpen(false); showOnboarding("new");}}
   onSkip={leaveWelcome}/>}
  {meOpen && !suppressed && <MobileMe accounts={workspace.accounts || []} currentId={id} switchDisabled={accountBusy || liveBusy} onSelect={key => void selectAccount(key)} onAddAccount={() => showOnboarding("new")} onOpenConnection={() => void navigate(0)} onOpenPrep={account ? () => void navigate(2) : undefined}
   trialEnabled={trialEnabled} liveNow={ownLive} onWelcome={() => {helpOpened("welcome"); reopenWelcome();}} onTry={() => {helpOpened("try"); openPicker();}} onFeedback={openFeedback} onPrivacy={openPrivacy} onChangelog={openChangelog} changelogNew={changelogNew}
   phoneMasked={authAccount?.phoneMasked} onAccountSettings={authAccount?.onOpen} onClose={() => setMeOpen(false)}/>}
  {pickerOpen && !suppressed && <TrialPicker onClose={() => {setPickerOpen(false); if (pickerFromWelcome.current) {pickerFromWelcome.current = false; leaveWelcome();}}} onStarted={trialStarted}
   confirmSwitch={async target => {
    // 审阅 #5：读最新的工作区（系统帮找的账号可能在别的标签页里陪跑）；选回同一位主播不会停播，不问。
    const fresh = await api<any>("/workspace").catch(() => workspace);
    const live = (fresh?.accounts || []).find((item: any) => isTrial(item) && item.overview?.live && item.id !== target);
    if (!live) return true;
    return askConfirm({title: `换一个主播？「${live.nickname || "当前主播"}」正在陪跑`, body: "会先结束那一场陪跑，本场记录和复盘都会保留（在「播后复盘」里标「已换掉」）；然后换成新选的主播。", confirmLabel: "结束并换一个", cancelLabel: "先不换"});
   }}/>}
  {booted && !suppressed && <BackToTop route={pages[page].key}/>}
 </div>;
}

/* 账号层的调度：根据 auth store 决定整页显示什么（工作区 / 介绍页 / 认领 / 提示页），
   以及叠在工作区上的横幅、小提示、登录浮层、认领卡、账号设置。

   auth_mode=off（store 里没有 auth）时：screen / banner / layer / account 全是空，bootKey 恒为 0，
   也不发任何请求——EntertainmentApp 的输出和以前一模一样。

   陪跑中（store.liveActive）收到登录失效等答复：不卸载工作区、不跳页、不弹遮罩，只显示一个小提示；
   点它才打开登录浮层。陪跑结束后再自动核对一次。 */
import {useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode} from "react";
import {abortPending, api, APIError, workspaceIdentity} from "../client";
import {createHttpAuthTransport, createHttpDeletionTransport, type AuthTransport, type DeletionTransport, type SmsVerifyResult} from "./authClient";
import {DeletionPending} from "./AccountDeletion";
import {authStore, contactUs, decideGate, setSupportContact, type AuthSnapshot} from "./authState";
import {ClaimFlow, hasWorkspaceText, type ClaimOutcome} from "./ClaimFlow";
import {LoginPanel} from "./LoginPanel";
import {AccountSettings, AuthBanner, AuthDialog, AuthHintBar, AuthNotice, AuthPage, IntroPage} from "./AuthViews";

let httpTransport: AuthTransport | undefined;
export const defaultAuthTransport = () => httpTransport ??= createHttpAuthTransport();
let httpDeletion: DeletionTransport | undefined;
export const defaultDeletionTransport = () => httpDeletion ??= createHttpDeletionTransport();

/** 自动核对之间至少隔这么久；再收到登录失效就只显示提示，等人点，避免 401 循环。 */
export const RECHECK_INTERVAL_MS = 30_000;

/* 登录、认领、新建、退出成功后通知同一浏览器的其它标签页重新核对 /session（它们的 cookie 已经变了，
   但页面还显示旧工作区；工作区 epoch 相同的时候，旧的 epoch 广播发现不了）。只在 auth_mode≠off 时发、时收。 */
const AUTH_CHANNEL = "boban.auth";
const authChannel = typeof window !== "undefined" && typeof window.BroadcastChannel === "function" ? new window.BroadcastChannel(AUTH_CHANNEL) : undefined;
const authChangeListeners = new Set<() => void>();
if (authChannel) authChannel.onmessage = event => {
 if (event.data?.type !== "auth_changed" || !authStore.active()) return;
 for (const listener of [...authChangeListeners]) listener();
};
const announceAuthChange = () => {authStore.identityChanged(); try {authChannel?.postMessage({type: "auth_changed"});} catch { /* 广播只是提速，失败时其它标签页会在下一次请求收到 401/409 后自己核对。 */ }};

export type AuthLayer = {
 /** 非空时整页显示它，不渲染工作区。 */
 screen: ReactNode | null;
 /** 工作区上方的横幅。 */
 banner: ReactNode | null;
 /** 浮在工作区上的东西（小提示、浮层）。 */
 layer: ReactNode | null;
 /** 已登录时侧栏的账号入口。 */
 account?: {phoneMasked: string; onOpen: () => void};
 /** 变了就重新挂载工作区（重新 GET /session）。 */
 bootKey: number;
};

export function useAuthSnapshot(): AuthSnapshot {
 return useSyncExternalStore(authStore.subscribe, authStore.get, authStore.get);
}

/** suspended：工作区正在一键初始化或确认初始化（App 的 blocked / confirming）。期间不显示横幅、不开登录浮层，
    登录相关的变化（例如别的标签页登录了）等初始化结束再核对。 */
export function useAuthLayer(transport: AuthTransport = defaultAuthTransport(), suspended = false, deletionTransport: DeletionTransport = defaultDeletionTransport()): AuthLayer {
 const snap = useAuthSnapshot();
 const suspendedRef = useRef(suspended); suspendedRef.current = suspended;
 const prevSuspended = useRef(suspended);
 const auth = snap.auth;
 // 渲染时同步一份联系方式给登录前那几页的「请联系我们」用。
 setSupportContact(auth?.support);
 const snapRef = useRef(snap); snapRef.current = snap;
 const [bootKey, setBootKey] = useState(0);
 const [rebootSerial, setRebootSerial] = useState<number | null>(null);
 const [loginOpen, setLoginOpen] = useState(false);
 const [claim, setClaim] = useState<{mode: "after_login" | "hint"; phone: string} | null>(null);
 const [settingsOpen, setSettingsOpen] = useState(false);
 const [bannerClosed, setBannerClosed] = useState(false);
 const [throttled, setThrottled] = useState(false);
 const [checkFailed, setCheckFailed] = useState(false);
 const [notice, setNotice] = useState("");
 const [stalled, setStalled] = useState(false);
 /** 登录成功时的 serial：直到下一次读到 /session 之前，store 里的身份还是登录前的，用它判断「本页已登录」。 */
 const [loginSerial, setLoginSerial] = useState<number | null>(null);
 /** 上一次认领 / 进入工作区完成的时间：30 秒内又回到认领页，说明服务端状态不一致，停下等人点，不自动再来一轮。 */
 const enteredAt = useRef(0);
 const lastRecheck = useRef(0), pendingRecheck = useRef(false), prevLive = useRef(snap.liveActive);
 const hintSerial = useRef(-1), hintDismissed = useRef(false), workspaceMounted = useRef(true);

 // ---- 整页去向 ----
 const rebooting = rebootSerial !== null && rebootSerial === snap.serial && !snap.problem;
 let view: "workspace" | "intro" | "claim" | "unavailable" | "disabled" | "deletion" = "workspace";
 if (auth && !rebooting) {
  view = decideGate(auth);
  // 注销中：业务接口都会答「工作区不可用」，那是注销页本身的原因，不改去向。
  if (snap.problem && !snap.liveActive && view !== "deletion") {
   if (snap.problem === "disabled") view = "disabled";
   else if (snap.problem === "unavailable") view = "unavailable";
   else if (snap.problem === "workspace_required") view = "claim";
  }
  // 刚登录要认领：不在陪跑时整页显示（旧工作区卸载，不再带着新会话去轮询）；陪跑中才叠在陪跑页上。
  if (claim?.mode === "after_login" && (view !== "workspace" || !snap.liveActive)) view = "claim";
 }
 workspaceMounted.current = view === "workspace";

 /** 重新 GET /session，按结果进相应界面。工作区没挂着就直接重新挂（它开机自己读 /session）。 */
 const recheck = useCallback(async () => {
  pendingRecheck.current = false; lastRecheck.current = Date.now();
  setThrottled(false); setCheckFailed(false); setStalled(false);
  authStore.clearProblem();
  if (!workspaceMounted.current) {setRebootSerial(authStore.get().serial); setBootKey(value => value + 1); return;}
  const before = workspaceIdentity();
  try {await api("/session");}
  catch (cause) {
   // 已按新的 /session 换了界面、或工作区自己在换版本：不用再管。
   if (cause instanceof APIError && cause.code === "auth_gate") {abortPending(); return;}
   if (cause instanceof APIError && ["workspace_epoch_expired", "workspace_resetting"].includes(cause.code || "")) return;
   setCheckFailed(true);
   return;
  }
  // 换了工作区（退出后落到别的工作区、认领后换了归属）：整块重新读，不把上一个工作区的内容留在页面上。
  // 只有真换了工作区才中止旧请求；没换就让在途的保存、读取照常完成。
  if (workspaceIdentity() !== before) {abortPending(); setBootKey(value => value + 1);}
 }, []);

 /** 登录、认领、退出之后：陪跑中先不动，结束后再核对。 */
 const afterAuthChange = useCallback(() => {
  if (snapRef.current.liveActive || suspendedRef.current) {pendingRecheck.current = true; return;}
  void recheck();
 }, [recheck]);
 /** 别的标签页换了身份：本页刚登录、待认领的状态作废，按新的 /session 走。 */
 const remoteAuthChange = useCallback(() => {
  authStore.identityChanged(); setLoginSerial(null);
  setLoginOpen(false);
  if (!snapRef.current.liveActive) setClaim(current => current?.mode === "after_login" ? null : current);
  afterAuthChange();
 }, [afterAuthChange]);
 const authChanged = useCallback(() => {announceAuthChange(); setLoginSerial(null); afterAuthChange();}, [afterAuthChange]);

 // 其它标签页登录 / 认领 / 退出了：本页也重新核对（陪跑中照样等结束）。
 useEffect(() => {
  authChangeListeners.add(remoteAuthChange);
  return () => {authChangeListeners.delete(remoteAuthChange);};
 }, [remoteAuthChange]);

 // 一键初始化结束：补上期间攒下的核对。
 useEffect(() => {
  const ended = prevSuspended.current && !suspended;
  prevSuspended.current = suspended;
  if (ended && auth && pendingRecheck.current && !snapRef.current.liveActive) void recheck();
 }, [suspended, auth, recheck]);
 useEffect(() => {if (suspended) setLoginOpen(false);}, [suspended]);

 // 登录失效（不在陪跑）→ 自动核对一次；短时间内又失效 → 只显示提示。陪跑刚结束 → 补一次核对。
 useEffect(() => {
  const endedLive = prevLive.current && !snap.liveActive;
  prevLive.current = snap.liveActive;
  if (!auth || snap.liveActive) return;
  if (snap.problem === "login" || (endedLive && pendingRecheck.current)) {
   if (!endedLive && Date.now() - lastRecheck.current < RECHECK_INTERVAL_MS) {setThrottled(true); return;}
   void recheck();
  }
 }, [auth, snap.problem, snap.liveActive, recheck]);

 // 已登录、有工作区、服务端提示这台设备上可能有可认领的旧工作区：查一次，可认领才弹卡。
 useEffect(() => {
  if (!auth || auth.state !== "user" || auth.workspace !== "ready" || !auth.claim_hint || hintDismissed.current) return;
  if (hintSerial.current === snap.serial) return;
  hintSerial.current = snap.serial;
  setClaim(current => current ?? {mode: "hint", phone: auth.user?.phone_masked || ""});
 }, [auth, snap.serial]);

 // 换了身份（别的标签页退出、换号登录）：叠着的 hint 认领卡里的手机号已经不对了，收起。
 const userId = auth?.state === "user" ? auth.user?.user_id ?? "" : "";
 const prevUserId = useRef(userId);
 useEffect(() => {
  const previous = prevUserId.current;
  prevUserId.current = userId;
  // 只管「已登录的人换了 / 退出了」；从未登录到登录不算（那时还没有 hint 卡）。
  if (!previous || previous === userId) return;
  // 新的人：上一个人关掉认领卡的记录不算数。
  hintDismissed.current = false; hintSerial.current = -1;
  setClaim(current => current?.mode === "hint" ? null : current);
 }, [userId]);

 // 离开工作区（提示页、认领、介绍页）时收起账号设置，回来时不自己再弹。
 const inWorkspace = view === "workspace";
 useEffect(() => {if (!inWorkspace) setSettingsOpen(false);}, [inWorkspace]);

 // 回到 off（服务端改了设置）时收起一切。
 useEffect(() => {
  if (auth) return;
  setLoginOpen(false); setClaim(null); setSettingsOpen(false); setThrottled(false); setCheckFailed(false); setRebootSerial(null); setNotice("");
 }, [auth]);

 if (!auth) return {screen: null, banner: null, layer: null, bootKey: 0};

 function loginSucceeded(result: SmsVerifyResult) {
  setLoginOpen(false); setBannerClosed(true); setThrottled(false);
  authStore.clearProblem();
  announceAuthChange(); setStalled(false); enteredAt.current = 0;
  setLoginSerial(snapRef.current.serial);
  // 去向只看 workspace（none → 认领 / 新建）。已有工作区时即使 next=claim_check，
  // 也是先进工作区、再由 /session 的 claim_hint 决定要不要查认领。
  if (result.workspace === "none") {
   // 身份必然变了：旧工作区还在路上的请求作废（整页认领会把它卸载）。
   if (!snapRef.current.liveActive) abortPending();
   setClaim({mode: "after_login", phone: result.user?.phone_masked || ""});
   return;
  }
  afterAuthChange();
 }
 function claimDone(mode: "after_login" | "hint", outcome: ClaimOutcome) {
  setClaim(null);
  // 账号停用 / 工作区被停用：提示页，不再核对（核对回来还是「没有工作区」，会和认领页来回循环）。
  if (outcome === "disabled" || outcome === "unavailable") {authStore.reportFailure(403, outcome === "disabled" ? "account_disabled" : "workspace_unavailable"); return;}
  // 认领页里刚核对过又说登录失效：不立刻再核对，等人点（防止服务端状态不一致时来回循环）。
  if (outcome === "recheck" && Date.now() - lastRecheck.current < RECHECK_INTERVAL_MS) {
   // 只有整页认领才显示「没能核对」；叠在工作区上的卡片关掉就行，下次 401 会照常处理。
   if (mode === "after_login" && !snapRef.current.liveActive) setStalled(true);
   return;
  }
  if (outcome === "has_workspace") {hintDismissed.current = true; setNotice(hasWorkspaceText()); return;}
  if (mode === "hint" && outcome !== "claimed" && outcome !== "recheck") {if (outcome === "dismissed") hintDismissed.current = true; return;}
  if (outcome === "claimed" || outcome === "created") {enteredAt.current = Date.now(); authStore.clearProblem(); authChanged();}
  else afterAuthChange();
 }

 const phone = claim?.phone || auth.user?.phone_masked || "";
 const login = <AuthDialog label="登录" onClose={() => setLoginOpen(false)}>
  <LoginPanel transport={transport} consent={auth.consent} claimHint={auth.claim_hint} onSuccess={loginSucceeded} onClose={() => setLoginOpen(false)}/>
 </AuthDialog>;

 let screen: ReactNode | null = null;
 if (view === "intro") screen = <IntroPage onLogin={() => setLoginOpen(true)} loginAvailable={auth.login_available}/>;
 // 提示页不重试，但已登录的人可以退出换个号码。
 else if (view === "deletion" && auth.deletion) screen = <AuthPage action={<SwitchAccount transport={transport} label="退出登录" onSignedOut={() => {authStore.clearProblem(); authChanged();}}/>}>
  <DeletionPending key={`deletion:${snap.serial}`} deletion={auth.deletion} transport={deletionTransport} onCancelled={() => {authStore.clearProblem(); authChanged();}}/>
 </AuthPage>;
 else if (view === "unavailable" || view === "disabled") screen = <AuthNotice kind={view} action={auth.state === "user" || loginSerial === snap.serial ? <SwitchAccount transport={transport} onSignedOut={() => {authStore.clearProblem(); authChanged();}}/> : undefined}/>;
 else if (view === "claim" && (stalled || (enteredAt.current > 0 && Date.now() - enteredAt.current < RECHECK_INTERVAL_MS))) screen = <AuthPage action={<SwitchAccount transport={transport} onSignedOut={() => {setClaim(null); enteredAt.current = 0; authChanged();}}/>}><section className="auth-card" role="alert">
  <h2 className="auth-title">没能核对登录状态</h2>
  <p className="auth-body">请稍后再试。</p>
  <div className="auth-actions"><button type="button" className="btn btn-primary" onClick={() => {enteredAt.current = 0; void recheck();}}>刷新</button></div>
 </section></AuthPage>;
 else if (view === "claim") screen = <AuthPage action={<SwitchAccount transport={transport} onSignedOut={() => {setClaim(null); authChanged();}}/>}><ClaimFlow key={`claim:${snap.serial}`} transport={transport} phoneMasked={phone} mode="after_login" onDone={outcome => claimDone("after_login", outcome)}/></AuthPage>;

 const banner = view === "workspace" && auth.mode === "optional" && auth.state === "device" && auth.banner === "save_workspace" && !bannerClosed && !snap.liveActive && !suspended
  ? <AuthBanner onLogin={() => setLoginOpen(true)} onDismiss={() => setBannerClosed(true)}/> : null;

 let hint: ReactNode = null;
 if (view === "workspace") {
  const problem = snap.problem;
  if (problem && snap.liveActive) {
   // 服务端那场陪跑没停，但这个页面已经拿不到新建议，不能说「不受影响」。
   const text = problem === "login" ? "登录已失效，新建议暂停显示；陪跑本身没有停"
    : problem === "workspace_required" ? "登录状态需要更新，新建议暂停显示；陪跑本身没有停"
    : problem === "disabled" ? `账号已停用，陪跑结束后${contactUs()}`
    : `你的资料暂时不能使用，陪跑结束后${contactUs()}`;
   hint = problem === "login" ? <AuthHintBar message={text} actionLabel="重新登录" onAction={() => setLoginOpen(true)}/>
    : problem === "workspace_required" ? <AuthHintBar message={text} actionLabel="去处理" onAction={() => setClaim({mode: "after_login", phone})}/>
    : <AuthHintBar message={text}/>;
  } else if (problem === "login" && throttled) hint = <AuthHintBar message="登录已失效" actionLabel="重新登录" onAction={() => setLoginOpen(true)}/>;
  else if (checkFailed && !snap.liveActive) hint = <AuthHintBar message="暂时没能核对登录状态" actionLabel="重试" onAction={() => void recheck()}/>;
  else if (notice && !snap.liveActive) hint = <AuthHintBar message={notice} actionLabel="知道了" onAction={() => setNotice("")}/>;
 }

 const layer = <>
  {hint}
  {view === "workspace" && claim && <ClaimOverlay key={claim.mode === "hint" ? "hint" : `${claim.mode}:${snap.serial}`} transport={transport} phone={phone} mode={claim.mode} suppressed={claim.mode === "hint" && snap.liveActive} deferCreate={snap.liveActive} onDone={outcome => claimDone(claim.mode, outcome)}/>}
  {settingsOpen && view === "workspace" && <AccountSettings transport={transport} liveActive={snap.liveActive} onClose={() => setSettingsOpen(false)} onSignedOut={() => {setSettingsOpen(false); authChanged();}}
   deletion={auth.state === "user" ? deletionTransport : undefined} onDeletionRequested={() => {setSettingsOpen(false); authStore.clearProblem(); authChanged();}}/>}
  {loginOpen && !suspended && (view === "workspace" || view === "intro") && login}
 </>;

 const account = view === "workspace" && auth.state === "user" && auth.user ? {phoneMasked: auth.user.phone_masked, onOpen: () => setSettingsOpen(true)} : undefined;
 return {screen, banner, layer, account, bootKey};
}

/** 叠在工作区上的认领卡：hint 模式在 claim-check 说可认领之前保持隐藏（连遮罩也没有）。
    始终是同一棵树，显示出来时 ClaimFlow 不会重新挂载、不会再查一次。 */
/** 整页认领时的退路：用错手机号登录的人可以退出，换个号码重新登录。 */
function SwitchAccount({transport, onSignedOut, label = "换个手机号登录"}: {transport: AuthTransport; onSignedOut: () => void; label?: string}) {
 const [busy, setBusy] = useState(false);
 return <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={async () => {
  setBusy(true);
  // 退出接口幂等；就算失败也照常重新核对，按服务端的真实状态显示。
  try {await transport.logout();} catch { /* 下面的核对会按 /session 的结果显示。 */ }
  onSignedOut();
 }}>{label}</button>;
}

function ClaimOverlay({transport, phone, mode, suppressed, deferCreate, onDone}: {transport: AuthTransport; phone: string; mode: "after_login" | "hint"; suppressed?: boolean; deferCreate?: boolean; onDone: (outcome: ClaimOutcome) => void}) {
 const [visible, setVisible] = useState(mode === "after_login");
 const probe = useMemo<AuthTransport>(() => mode === "after_login" ? transport : {
  captcha: () => transport.captcha(), sendSms: body => transport.sendSms(body), verifySms: body => transport.verifySms(body),
  logout: () => transport.logout(), logoutAll: () => transport.logoutAll(), me: () => transport.me(),
  claimCheck: () => transport.claimCheck().then(value => {if (value.claimable && value.candidate) setVisible(true); return value;}),
  claim: body => transport.claim(body), createWorkspace: () => transport.createWorkspace(),
 }, [transport, mode]);
 return <AuthDialog label="保存这台设备上的资料" hidden={!visible || suppressed} onClose={() => onDone("dismissed")}><ClaimFlow transport={probe} phoneMasked={phone} mode={mode} deferCreate={deferCreate} onDone={onDone}/></AuthDialog>;
}

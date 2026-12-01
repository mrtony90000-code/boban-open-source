/* 账号相关的小界面：未登录介绍页（P5-B）、提示页、横幅、陪跑中的小提示、侧栏账号入口、账号设置、浮层外壳。
   介绍页里的演示全部是写死的模拟数据，不调任何接口。 */
import {useEffect, useId, useRef, useState, type ReactNode} from "react";
import {AuthMessage} from "./AuthMessage";
import {authErrorText, type AuthTransport, type DeletionTransport, type MeResult} from "./authClient";
import {DeletionPanel} from "./AccountDeletion";
import {contactUs} from "./authState";
import "./auth.css";

export function AuthDialog({label, onClose, children, wide, hidden}: {label: string; onClose?: () => void; children: ReactNode; wide?: boolean; hidden?: boolean}) {
 const ref = useRef<HTMLElement | null>(null);
 useEffect(() => {
  if (hidden) return;
  const previous = document.activeElement as HTMLElement | null;
  // 里面还没有可聚焦的东西（例如「正在查看…」）时聚焦浮层本身，Esc 也能关。
  (ref.current?.querySelector<HTMLElement>("input") ?? ref.current?.querySelector<HTMLElement>("button:not([hidden])") ?? ref.current)?.focus();
  return () => {if (previous?.isConnected) previous.focus();};
 }, [hidden]);
 return <div className="backdrop auth-backdrop" hidden={hidden} onClick={() => onClose?.()}>
  <section ref={ref} tabIndex={-1} className={`modal auth-modal${wide ? " is-wide" : ""}`} role="dialog" aria-modal="true" aria-label={label} onClick={event => event.stopPropagation()} onKeyDown={event => {if (event.key === "Escape" && onClose) {event.stopPropagation(); onClose();}}}>
   {children}
  </section>
 </div>;
}

/** 整页外壳：品牌头 + 居中内容（介绍页、认领、提示页共用）。 */
export function AuthPage({children, action}: {children: ReactNode; action?: ReactNode}) {
 return <div className="ent-app-design auth-page">
  <header className="auth-page-top">
   <span className="auth-brand"><span className="brand-mark" aria-hidden="true"><img src="/icon.svg" width="32" height="32" alt=""/></span><span className="auth-brand-name">播伴AI</span></span>
   {action}
  </header>
  <main className="auth-page-main">{children}</main>
 </div>;
}

const FEATURES = [
 {title: "主播画像", body: "看懂你的风格、观众和擅长的内容，后面的建议都按你来。"},
 {title: "播前准备", body: "开播前把今晚的节奏、话题和开场白提前理一遍。"},
 {title: "实时陪跑", body: "直播时一次只给一条建议：点名谁、接什么话、什么时候促一下礼物。"},
 {title: "播后复盘", body: "下播后看这一场哪里好、哪里可以更好，重点自动带到下一场。"},
];

/** P5-B：没登录时只看介绍和演示（全部模拟数据）+ 登录入口。 */
export function IntroPage({onLogin, loginAvailable = true}: {onLogin: () => void; loginAvailable?: boolean}) {
 return <AuthPage action={loginAvailable ? <button type="button" className="btn btn-primary" onClick={onLogin}>登录</button> : undefined}>
  <section className="auth-hero">
   <h1 className="auth-hero-title">直播时的 AI 副驾驶</h1>
   <p className="auth-hero-lead">播伴AI陪你从开播前到下播后：先认识你，再在直播里一次给一条用得上的建议，帮你多聊、多留人、多收礼。</p>
   {loginAvailable
    ? <button type="button" className="btn btn-primary auth-hero-cta" onClick={onLogin}>用手机号登录</button>
    : <p className="auth-note">登录功能暂未开放，请稍后再来。</p>}
  </section>
  <section className="auth-features" aria-label="能做什么">
   {FEATURES.map(item => <article key={item.title} className="auth-feature"><h2>{item.title}</h2><p>{item.body}</p></article>)}
  </section>
  <section className="auth-demo" aria-label="演示（模拟数据）">
   <div className="auth-demo-head"><h2>演示：陪跑中的一条建议</h2><span className="auth-demo-tag">模拟数据</span></div>
   <div className="auth-demo-stage">
    <p className="auth-demo-meta">开播 42 分钟 · 在线 318 人</p>
    <article className="auth-demo-card">
     <strong>点名「小橘子」</strong>
     <p>她连着送了 3 次小心心，又问你今晚唱不唱上次那首。可以说：「小橘子记性真好，等下第三首就唱给你！」</p>
    </article>
    <article className="auth-demo-card is-soft">
     <strong>接住话题</strong>
     <p>弹幕在聊明天降温，可以顺口问大家那边冷不冷，再接到你准备的冬天歌单。</p>
    </article>
   </div>
   <p className="auth-demo-foot">登录后接入你自己的主播号，建议会按你的画像和直播间情况来。</p>
  </section>
 </AuthPage>;
}

/** 不再重试的提示页：工作区不可用、账号已停用。 */
export function AuthNotice({kind, action}: {kind: "unavailable" | "disabled"; action?: ReactNode}) {
 const body = kind === "disabled" ? `账号已停用，${contactUs()}。` : `你的资料暂时不能使用，${contactUs()}。`;
 return <AuthPage action={action}>
  <section className="auth-card auth-notice" role="alert">
   <h1 className="auth-title">{kind === "disabled" ? "账号已停用" : "资料暂时不能使用"}</h1>
   <p className="auth-body">{body}</p>
  </section>
 </AuthPage>;
}

/** optional 下用旧设备访问、还没登录：顶部横幅，可本次关闭。 */
export function AuthBanner({onLogin, onDismiss}: {onLogin: () => void; onDismiss: () => void}) {
 return <div className="auth-banner" role="region" aria-label="登录保存资料">
  <span>请登录，把这台设备上的资料存到你的账号下，换设备也能找回</span>
  <span className="auth-banner-actions">
   <button type="button" className="btn btn-primary btn-sm" onClick={onLogin}>登录</button>
   <button type="button" className="btn btn-ghost btn-sm" aria-label="本次不再提示" onClick={onDismiss}>关闭</button>
  </span>
 </div>;
}

/** 不挡操作的小提示：陪跑中登录失效等。 */
export function AuthHintBar({message, actionLabel, onAction}: {message: string; actionLabel?: string; onAction?: () => void}) {
 return <div className="auth-hint-bar" role="status">
  <span>{message}</span>
  {actionLabel && onAction && <button type="button" className="auth-hint-action" onClick={onAction}>{actionLabel}</button>}
 </div>;
}

/** 侧栏底部（桌面）/ 顶栏（手机）的账号入口。 */
export function AccountEntry({phoneMasked, onOpen, compact}: {phoneMasked: string; onOpen: () => void; compact?: boolean}) {
 const phoneId = useId();
 if (compact) return <button type="button" className="auth-account-compact" onClick={onOpen} aria-label={`账号设置（${phoneMasked}）`}>账号</button>;
 // 1280 宽以下的窄侧栏只放得下按钮，手机号藏起来（r7-visual.css），由按钮的说明带上。
 return <div className="auth-account">
  <span className="auth-account-phone" id={phoneId}>{phoneMasked}</span>
  <button type="button" className="auth-account-open" onClick={onOpen} title={phoneMasked} aria-describedby={phoneId}>账号设置</button>
 </div>;
}

function day(seconds: number | null | undefined) {
 if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) return "—";
 const date = new Date(seconds * 1000);
 return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

/** 账号设置：打码手机号、注册时间、登录设备数；退出登录、退出所有设备（二次确认）；
    给了 deletion 时还有「注销账号」。 */
export function AccountSettings({transport, liveActive, onClose, onSignedOut, initial, deletion, onDeletionRequested}: {
 transport: AuthTransport;
 liveActive: boolean;
 onClose: () => void;
 onSignedOut: () => void;
 initial?: MeResult;
 deletion?: DeletionTransport;
 onDeletionRequested?: () => void;
}) {
 const [deleting, setDeleting] = useState(false);
 const [me, setMe] = useState<MeResult | undefined>(initial);
 const [loading, setLoading] = useState(!initial);
 const [confirm, setConfirm] = useState<"" | "logout" | "all">("");
 const [busy, setBusy] = useState(false);
 const [error, setError] = useState<{message: string; publicCode?: string} | null>(null);
 const mounted = useRef(true);
 useEffect(() => {mounted.current = true; return () => {mounted.current = false;};}, []);
 async function read() {
  setLoading(true); setError(null);
  try {const value = await transport.me(); if (mounted.current) setMe(value);}
  catch (cause) {if (mounted.current) setError(authErrorText(cause, "账号信息没读到，请稍后再试。"));}
  finally {if (mounted.current) setLoading(false);}
 }
 useEffect(() => {if (!initial) void read();
  // eslint-disable-next-line react-hooks/exhaustive-deps
 }, []);
 async function signOut(kind: "logout" | "all") {
  setBusy(true); setError(null);
  // 退出成功就交给账号层，即使面板已经被卸载（例如页面切到了提示页）：服务端已经吊销了会话。
  try {await (kind === "all" ? transport.logoutAll() : transport.logout()); onSignedOut();}
  catch (cause) {if (mounted.current) {setError(authErrorText(cause)); setConfirm("");}}
  finally {if (mounted.current) setBusy(false);}
 }
 const liveNote = liveActive ? "陪跑本身不会停，但这个页面需要重新登录后才能继续看建议。" : "";
 if (deleting && deletion) return <AuthDialog label="注销账号" onClose={onClose}>
  <DeletionPanel transport={deletion} phoneMasked={me?.user.phone_masked || ""} liveActive={liveActive} onBack={() => setDeleting(false)} onRequested={() => onDeletionRequested?.()}/>
 </AuthDialog>;
 return <AuthDialog label="账号设置" onClose={busy ? undefined : onClose}>
  <div className="auth-login-head"><h2 className="auth-title">账号设置</h2><button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={onClose}>关闭</button></div>
  {loading && <p className="auth-lead" role="status">正在读取账号信息…</p>}
  {me && <dl className="auth-facts">
   <div><dt>手机号</dt><dd>{me.user.phone_masked}</dd></div>
   <div><dt>注册时间</dt><dd>{day(me.user.created_at)}</dd></div>
   <div><dt>登录中的设备</dt><dd>{me.sessions.count} 台</dd></div>
  </dl>}
  <AuthMessage value={error}/>
  {!loading && !me && <div className="auth-actions"><button type="button" className="btn btn-outline" onClick={() => void read()}>刷新</button></div>}
  {confirm ? <div className="auth-confirm" role="alertdialog" aria-label={confirm === "all" ? "确认退出所有设备" : "确认退出登录"}>
   <p className="auth-body">{confirm === "all" ? "所有设备上的登录都会退出，包括这一台。确定吗？" : "确定退出登录吗？"}{liveNote && <><br/>{liveNote}</>}</p>
   <div className="auth-actions">
    <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void signOut(confirm === "all" ? "all" : "logout")}>{busy ? "正在退出…" : "确定退出"}</button>
    <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => setConfirm("")}>取消</button>
   </div>
  </div> : <div className="auth-actions auth-actions-split">
   <button type="button" className="btn btn-outline" onClick={() => setConfirm("logout")}>退出登录</button>
   <button type="button" className="btn btn-ghost" onClick={() => setConfirm("all")}>退出所有设备</button>
  </div>}
  {deletion && !confirm && <div className="auth-deletion-entry"><button type="button" className="auth-link" onClick={() => setDeleting(true)}>注销账号</button></div>}
 </AuthDialog>;
}

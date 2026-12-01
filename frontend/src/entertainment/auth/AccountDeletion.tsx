/* 注销账号。
   - DeletionPanel：账号设置里的「注销账号」：说明后果 → 短信验证 → 勾选确认 → 提交。
   - DeletionPending：冷静期 / 删除中的整页：可撤销时给「撤销注销」，否则只说明。
   文案中性，不出现任何服务商名称；手机号只显示打码后的。 */
import {useEffect, useRef, useState} from "react";
import {AuthMessage} from "./AuthMessage";
import {type AuthErrorText, authErrorText, retryAfter, type DeletionBlocked, type DeletionOverview, type DeletionTransport} from "./authClient";
import {contactUs, type SessionDeletion} from "./authState";

const BLOCKED_TEXT: Record<DeletionBlocked, string> = {
 system: "这个账号下的资料在为其他人提供共用的登录，暂时不能在线注销，可以在「问题反馈」里告诉我们。",
 shared: "这个账号下的资料还有其他人在用，暂时不能在线注销，可以在「问题反馈」里告诉我们。",
 unavailable: "这个账号下有暂时不能使用的资料，可以在「问题反馈」里告诉我们，我们来处理注销。",
 resetting: "正在重新开始，请等完成后再申请注销。",
};

export function moment(seconds: number | null | undefined) {
 if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) return "—";
 const date = new Date(seconds * 1000);
 const pad = (value: number) => String(value).padStart(2, "0");
 return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

type Message = AuthErrorText | null;
function ErrorLine({error}: {error: Message}) {
 return <AuthMessage value={error}/>;
}

/** 账号设置里的注销流程。提交成功后调 onRequested（账号层重新核对 /session，进入冷静期页）。 */
export function DeletionPanel({transport, phoneMasked, liveActive, onBack, onRequested}: {
 transport: DeletionTransport;
 phoneMasked: string;
 liveActive: boolean;
 onBack: () => void;
 onRequested: () => void;
}) {
 const [overview, setOverview] = useState<DeletionOverview | undefined>();
 const [loading, setLoading] = useState(true);
 const [error, setError] = useState<Message>(null);
 const [challenge, setChallenge] = useState<string>("");
 const [code, setCode] = useState("");
 const [agreed, setAgreed] = useState(false);
 const [busy, setBusy] = useState<"" | "code" | "submit">("");
 const [wait, setWait] = useState(0);
 const mounted = useRef(true);
 useEffect(() => {mounted.current = true; return () => {mounted.current = false;};}, []);
 useEffect(() => {
  if (wait <= 0) return;
  const timer = setTimeout(() => setWait(value => Math.max(0, value - 1)), 1000);
  return () => clearTimeout(timer);
 }, [wait]);
 async function read() {
  setLoading(true); setError(null);
  try {const value = await transport.overview(); if (mounted.current) setOverview(value);}
  catch (cause) {if (mounted.current) setError(authErrorText(cause, "注销信息没读到，请稍后再试。"));}
  finally {if (mounted.current) setLoading(false);}
 }
 useEffect(() => {void read();
  // eslint-disable-next-line react-hooks/exhaustive-deps
 }, []);
 async function sendCode() {
  setBusy("code"); setError(null);
  try {
   const sent = await transport.sendCode();
   if (!mounted.current) return;
   setChallenge(sent.challenge_id); setWait(sent.resend_after || 60);
  } catch (cause) {
   if (!mounted.current) return;
   setError(authErrorText(cause, "验证码暂时发不出去，请稍后再试。"));
   const after = retryAfter(cause); if (after) setWait(after);
  } finally {if (mounted.current) setBusy("");}
 }
 async function submit() {
  if (!challenge || !/^\d{6}$/.test(code) || !agreed) return;
  setBusy("submit"); setError(null);
  try {await transport.request({challenge_id: challenge, code, confirmed: true}); onRequested();}
  catch (cause) {if (mounted.current) setError(authErrorText(cause));}
  finally {if (mounted.current) setBusy("");}
 }

 const preview = overview?.preview;
 const days = preview?.cooling_days ?? 15;
 return <div className="auth-deletion">
  <div className="auth-login-head"><h2 className="auth-title">注销账号</h2><button type="button" className="btn btn-ghost btn-sm" disabled={!!busy} onClick={onBack}>返回</button></div>
  {loading && <p className="auth-lead" role="status">正在读取…</p>}
  {overview?.deletion && <p className="auth-body">这个账号已经申请注销了。</p>}
  {preview?.blocked && <p className="auth-body" role="alert">{BLOCKED_TEXT[preview.blocked] ?? BLOCKED_TEXT.unavailable}</p>}
  {preview && !preview.blocked && <>
   <p className="auth-body">注销后，账号和账号下的全部资料都会被删除，<strong>不能恢复</strong>：</p>
   <ul className="auth-deletion-list">
    <li>已添加的主播号（{preview.account_count} 个）、画像和播前准备</li>
    <li>陪跑记录（{preview.live_count} 场）、建议、复盘和助理对话</li>
    <li>清空资料时留下的档案，以及已连接的抖音登录</li>
   </ul>
   <p className="auth-body">提交后有 {days} 天冷静期：期间账号下的资料停止使用，用这个手机号登录可以撤销注销。冷静期结束后，数据会被删除。服务器上的备份最长保留 30 天，到期自动清除。</p>
   {liveActive && <p className="auth-note" role="note">正在进行的陪跑会立即结束。</p>}
   <div className="auth-form">
    <div className="auth-field">
     <span className="auth-field-label" id="deletion-code-label">短信验证码</span>
     <div className="auth-code-row">
      <input className="auth-input" aria-labelledby="deletion-code-label" type="text" inputMode="numeric" autoComplete="one-time-code" maxLength={6} pattern="[0-9]*" placeholder="6 位数字" disabled={!challenge} value={code} onChange={event => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}/>
      <button type="button" className="btn btn-outline" disabled={!!busy || wait > 0} onClick={() => void sendCode()}>
       {busy === "code" ? "正在发送…" : wait > 0 ? `${wait} 秒后重发` : challenge ? "重新获取" : "获取验证码"}
      </button>
     </div>
     <span className="auth-lead">验证码会发到 {phoneMasked || "这个账号的手机号"}。</span>
    </div>
    <label className="auth-consent"><input type="checkbox" checked={agreed} onChange={event => setAgreed(event.target.checked)}/><span>我已了解，账号和数据删除后不能恢复</span></label>
   </div>
   <ErrorLine error={error}/>
   <div className="auth-actions">
    <button type="button" className="btn btn-danger" disabled={!!busy || !challenge || code.length !== 6 || !agreed} onClick={() => void submit()}>{busy === "submit" ? "正在提交…" : "确认注销"}</button>
    <button type="button" className="btn btn-ghost" disabled={!!busy} onClick={onBack}>先不注销</button>
   </div>
  </>}
  {!preview && <ErrorLine error={error}/>}
  {!loading && !overview && <div className="auth-actions"><button type="button" className="btn btn-outline" onClick={() => void read()}>刷新</button></div>}
 </div>;
}

/** 冷静期 / 删除中的整页内容（外面套 AuthPage）。 */
export function DeletionPending({deletion, transport, onCancelled}: {
 deletion: SessionDeletion;
 transport: DeletionTransport;
 onCancelled: () => void;
}) {
 const [asking, setAsking] = useState(false);
 const [busy, setBusy] = useState(false);
 const [error, setError] = useState<Message>(null);
 async function cancel() {
  setBusy(true); setError(null);
  try {await transport.cancel(); onCancelled();}
  catch (cause) {setError(authErrorText(cause)); setAsking(false);}
  finally {setBusy(false);}
 }
 if (!deletion.can_cancel) return <section className="auth-card auth-notice" role="alert">
  <h1 className="auth-title">账号已注销</h1>
  <p className="auth-body">冷静期已经结束，账号和数据正在等待删除，不能再撤销。如有疑问{contactUs()}。</p>
 </section>;
 return <section className="auth-card auth-notice" aria-label="账号注销中">
  <h1 className="auth-title">账号注销中</h1>
  <p className="auth-body">你已申请注销这个账号。冷静期到 <strong>{moment(deletion.cooling_until)}</strong>，在此之前可以撤销，撤销后账号和资料恢复正常。</p>
  <p className="auth-body">冷静期结束后，账号和全部数据会被删除，不能恢复。</p>
  <ErrorLine error={error}/>
  {asking ? <div className="auth-confirm" role="alertdialog" aria-label="确认撤销注销">
   <p className="auth-body">确定撤销注销，继续使用这个账号吗？</p>
   <div className="auth-actions">
    <button type="button" className="btn btn-primary" disabled={busy} onClick={() => void cancel()}>{busy ? "正在撤销…" : "确定撤销"}</button>
    <button type="button" className="btn btn-ghost" disabled={busy} onClick={() => setAsking(false)}>再想想</button>
   </div>
  </div> : <div className="auth-actions"><button type="button" className="btn btn-primary" onClick={() => setAsking(true)}>撤销注销</button></div>}
 </section>;
}

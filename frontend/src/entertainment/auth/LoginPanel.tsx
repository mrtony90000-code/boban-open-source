/* 手机号 + 验证码登录。
   手机号：不打日志、不放地址、不写存储；输入框不带 name，表单 method=post 且 onSubmit 拦下，
   脚本没加载时也不会被当成 GET 拼进地址栏。 */
import {useEffect, useId, useRef, useState, type FormEvent} from "react";
import {APIError} from "../client";
import {AuthMessage} from "./AuthMessage";
import type {Notice} from "../notice";
import {attemptsLeft, authErrorText, retryAfter, type AuthTransport, type CaptchaResult, type LegalDoc, type SmsVerifyResult} from "./authClient";
import type {ConsentVersions} from "./authState";

const PHONE = /^1[3-9]\d{9}$/;
export function normalizePhone(value: string) {
 const compact = value.replace(/[\s-]/g, "");
 if (compact.startsWith("+86")) return compact.slice(3);
 if (compact.length === 13 && compact.startsWith("86")) return compact.slice(2);
 return compact;
}
function waitText(seconds: number) {
 return seconds >= 120 ? `约 ${Math.ceil(seconds / 60)} 分钟后可以再试。` : `约 ${seconds} 秒后可以再试。`;
}
/** field：这条提示说的是哪一格（UX-29：挂到那一格的 aria-invalid / aria-describedby）。 */
type Field = "phone" | "captcha" | "code" | "consent";
type Message = {message: string; publicCode?: string; notice?: Notice; tone?: "error" | "ok"; field?: Field};
const FIELD_BY_CODE: Record<string, Field> = {phone_invalid: "phone", captcha_required: "captcha", captcha_invalid: "captcha", code_invalid: "code", challenge_expired: "code"};
function describe(error: unknown): Message {
 const base = authErrorText(error);
 const wait = retryAfter(error), left = attemptsLeft(error);
 const extra = error instanceof APIError && error.code === "code_invalid" && left !== undefined ? `还可以再试 ${left} 次。` : wait ? waitText(wait) : "";
 const field = error instanceof APIError && error.code ? FIELD_BY_CODE[error.code] : undefined;
 return {...(extra ? authErrorText(error, undefined, `${base.message}${extra}`) : base), tone: "error", field};
}

/** 演示页用：直接摆出某个中间状态。正式页面不传。 */
export type LoginPreset = {phone?: string; captcha?: CaptchaResult; challengeId?: string; resendIn?: number; code?: string; agreed?: boolean; message?: Message};

export function LoginPanel({transport, consent, claimHint, onSuccess, onClose, preset}: {
 transport: AuthTransport;
 consent: ConsentVersions | null;
 claimHint?: boolean;
 onSuccess: (result: SmsVerifyResult) => void;
 onClose?: () => void;
 preset?: LoginPreset;
}) {
 const ids = useId();
 const [phone, setPhone] = useState(preset?.phone ?? "");
 const [captcha, setCaptcha] = useState<CaptchaResult | null>(preset?.captcha ?? null);
 const [captchaAnswer, setCaptchaAnswer] = useState("");
 const [challenge, setChallenge] = useState<{id: string; phone: string} | null>(preset?.challengeId ? {id: preset.challengeId, phone: normalizePhone(preset.phone ?? "")} : null);
 const [countdown, setCountdown] = useState(preset?.resendIn ?? 0);
 const [code, setCode] = useState(preset?.code ?? "");
 const [agreed, setAgreed] = useState(preset?.agreed ?? false);
 const [busy, setBusy] = useState<"" | "send" | "verify" | "captcha">("");
 const [message, setMessage] = useState<Message | null>(preset?.message ?? null);
 const [doc, setDoc] = useState<"terms" | "privacy" | null>(null);
 const mounted = useRef(true);
 useEffect(() => {mounted.current = true; return () => {mounted.current = false;};}, []);
 useEffect(() => {
  if (countdown <= 0) return;
  const timer = window.setTimeout(() => setCountdown(value => Math.max(0, value - 1)), 1000);
  return () => window.clearTimeout(timer);
 }, [countdown]);

 async function loadCaptcha() {
  setBusy("captcha");
  try {const value = await transport.captcha(); if (mounted.current) {setCaptcha(value); setCaptchaAnswer("");}}
  catch (cause) {if (mounted.current) setMessage(describe(cause));}
  finally {if (mounted.current) setBusy("");}
 }

 async function sendCode() {
  if (busy || countdown > 0) return;
  const value = normalizePhone(phone);
  if (!PHONE.test(value)) {setMessage({message: "请输入正确的 11 位手机号。", tone: "error", field: "phone"}); return;}
  if (captcha && !captchaAnswer.trim()) {setMessage({message: "请先输入图片里的字符。", tone: "error", field: "captcha"}); return;}
  setBusy("send"); setMessage(null);
  try {
   const result = await transport.sendSms({phone: value, ...(captcha ? {captcha_id: captcha.captcha_id, captcha_answer: captchaAnswer.trim()} : {})});
   if (!mounted.current) return;
   setChallenge({id: result.challenge_id, phone: value});
   setCountdown(Math.max(0, Math.ceil(Number(result.resend_after) || 60)));
   setCaptcha(null); setCaptchaAnswer(""); setCode("");
   setMessage({message: "验证码已发出，5 分钟内有效。", tone: "ok"});
  } catch (cause) {
   if (!mounted.current) return;
   const problem = cause instanceof APIError ? cause.code : undefined;
   setMessage(describe(cause));
   setBusy("");
   // 需要图形验证、或答错了（这张已作废）：自动换一张。
   if (problem === "captcha_required" || problem === "captcha_invalid") await loadCaptcha();
   return;
  } finally {if (mounted.current) setBusy(current => current === "send" ? "" : current);}
 }

 async function submit(event: FormEvent) {
  event.preventDefault();
  if (busy) return;
  // 协议默认不勾；没勾只提示，不发请求。
  if (!agreed) {setMessage({message: "请先阅读并勾选同意《用户协议》和《隐私政策》。", tone: "error", field: "consent"}); return;}
  if (!consent) {setMessage({message: "登录暂时不可用，请刷新页面后再试。", tone: "error"}); return;}
  if (!challenge) {setMessage({message: "请先获取验证码。", tone: "error", field: "code"}); return;}
  if (normalizePhone(phone) !== challenge.phone) {setChallenge(null); setCountdown(0); setMessage({message: "手机号改过了，请重新获取验证码。", tone: "error", field: "code"}); return;}
  if (!/^\d{6}$/.test(code)) {setMessage({message: "请输入 6 位验证码。", tone: "error", field: "code"}); return;}
  setBusy("verify"); setMessage(null);
  try {
   const result = await transport.verifySms({challenge_id: challenge.id, phone: challenge.phone, code, consent: {terms: consent.terms, privacy: consent.privacy, agreed: true}});
   // 服务端已经写了登录 cookie：浮层在请求途中被关掉也要告诉账号层，否则页面还停在旧状态。
   if (mounted.current) {setPhone(""); setCode(""); setChallenge(null);}
   onSuccess(result);
  } catch (cause) {
   if (!mounted.current) return;
   if (cause instanceof APIError && cause.code === "challenge_expired") {setChallenge(null); setCountdown(0); setCode("");}
   setMessage(describe(cause));
  } finally {if (mounted.current) setBusy(current => current === "verify" ? "" : current);}
 }

 const invalid = (field: Field) => message?.tone !== "ok" && message?.field === field ? {"aria-invalid": true, "aria-describedby": `${ids}-message`} as const : {};
 const sendLabel = busy === "send" ? "正在发送…" : countdown > 0 ? `${countdown} 秒后可重发` : challenge ? "重新获取" : "获取验证码";
 return <div className="auth-login">
  <div className="auth-login-head">
   <h2 className="auth-title">登录播伴AI</h2>
   {onClose && <button type="button" className="btn btn-ghost btn-sm" onClick={onClose}>关闭</button>}
  </div>
  <p className="auth-lead">用手机号登录，没有账号会自动注册。</p>
  {claimHint && <p className="auth-note" role="note">登录后可以把这台设备上的资料存到你的账号下。</p>}
  <form className="auth-form" method="post" noValidate onSubmit={submit}>
   <label className="auth-field" htmlFor={`${ids}-phone`}><span>手机号</span>
    <input id={`${ids}-phone`} className="auth-input" type="tel" inputMode="numeric" autoComplete="tel" maxLength={16} placeholder="11 位手机号" {...invalid("phone")} value={phone} onChange={event => setPhone(event.target.value)}/>
   </label>
   {captcha && <div className="auth-captcha">
    <span className="auth-field-label" id={`${ids}-captcha-label`}>图形验证</span>
    <div className="auth-captcha-row">
     <img className="auth-captcha-img" src={captcha.image} alt="图形验证码，请输入图片里的 4 个字符" width={120} height={44}/>
     <button type="button" className="btn btn-ghost btn-sm" disabled={!!busy} onClick={() => void loadCaptcha()}>换一张</button>
    </div>
    <input className="auth-input" aria-labelledby={`${ids}-captcha-label`} autoComplete="off" maxLength={8} placeholder="图片里的字符" {...invalid("captcha")} value={captchaAnswer} onChange={event => setCaptchaAnswer(event.target.value)}/>
   </div>}
   <div className="auth-field">
    <label htmlFor={`${ids}-code`}>验证码</label>
    <div className="auth-code-row">
     <input id={`${ids}-code`} className="auth-input" type="text" inputMode="numeric" autoComplete="one-time-code" maxLength={6} pattern="[0-9]*" placeholder="6 位数字" {...invalid("code")} value={code} onChange={event => setCode(event.target.value.replace(/\D/g, "").slice(0, 6))}/>
     <button type="button" className="btn btn-outline" disabled={!!busy || countdown > 0} onClick={() => void sendCode()}>{sendLabel}</button>
    </div>
   </div>
   <label className="auth-consent">
    <input type="checkbox" {...invalid("consent")} checked={agreed} onChange={event => setAgreed(event.target.checked)}/>
    <span>我已阅读并同意<button type="button" className="auth-link" onClick={() => setDoc("terms")}>《用户协议》</button>和<button type="button" className="auth-link" onClick={() => setDoc("privacy")}>《隐私政策》</button></span>
   </label>
   {/* 输入框的 aria-describedby 只指向这句话本身，不念报错条里的按钮。 */}
   <AuthMessage value={message} textId={`${ids}-message`}/>
   <button type="submit" className="btn btn-primary auth-submit" disabled={busy === "verify"}>{busy === "verify" ? "正在登录…" : "登录"}</button>
   {/* 接微信扫码登录（开放平台审核通过后上线），现在先留位置、不显示。 */}
   <button type="button" className="btn btn-ghost auth-wechat" hidden>微信扫码登录</button>
  </form>
  {doc && <AgreementDialog doc={doc} onClose={() => setDoc(null)} load={transport.legal}/>}
 </div>;
}

/** 协议正文：从后端读 settings 指向的正文文件；没配置或读不到时显示「正文整理中」。 */
export function AgreementDialog({doc, onClose, load}: {doc: "terms" | "privacy"; onClose: () => void; load?: (kind: "terms" | "privacy") => Promise<LegalDoc>}) {
 const ref = useRef<HTMLElement | null>(null);
 // undefined 读取中；null 还没配置正文；"" 暂时读不到（网络等）。
 const [text, setText] = useState<string | null | undefined>(load ? undefined : null);
 useEffect(() => {
  if (!load) return;
  let alive = true;
  load(doc).then(value => {if (alive) setText(typeof value?.text === "string" && value.text.trim() ? value.text : null);}).catch(cause => {if (alive) setText((cause as {code?: string})?.code === "legal_doc_unavailable" ? null : "");});
  return () => {alive = false;};
 }, [doc, load]);
 useEffect(() => {
  const previous = document.activeElement as HTMLElement | null;
  ref.current?.querySelector<HTMLButtonElement>("button")?.focus();
  // 关掉后焦点回到「《用户协议》」链接，登录浮层里的 Esc 才继续有效。
  return () => {if (previous?.isConnected) previous.focus();};
 }, []);
 const title = doc === "terms" ? "用户协议" : "隐私政策";
 return <div className="backdrop auth-backdrop-top" onClick={onClose}>
  <section ref={ref} className="modal auth-doc" role="dialog" aria-modal="true" aria-label={title} onClick={event => event.stopPropagation()} onKeyDown={event => {if (event.key === "Escape") {event.stopPropagation(); onClose();}}}>
   <h2 className="auth-title">{title}</h2>
   {text === undefined ? <p className="auth-lead" role="status">正在读取…</p>
    : text === "" ? <p className="auth-lead" role="alert">暂时读不到正文，请稍后再试。</p>
    : text ? <div className="auth-doc-body">{text.split(/\n{2,}/).map((part, index) => <p key={index}>{part}</p>)}</div>
    : <p className="auth-lead">正文整理中，上线前会在这里提供完整内容。</p>}
   <div className="auth-actions"><button type="button" className="btn btn-primary" onClick={onClose}>知道了</button></div>
  </section>
 </div>;
}

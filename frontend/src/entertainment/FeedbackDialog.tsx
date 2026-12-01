/* 「问题反馈」弹窗：写一句遇到了什么、可选附截图；页面名、版本号、最近的错误码和追踪号自动带上。
   不带密码、登录信息和直播内容原文。提交后显示编号，方便之后对得上。 */
import {useMemo, useRef, useState} from "react";
import {DialogShell} from "./DialogShell";
import {ErrorNotice} from "./ErrorNotice";
import {feedbackContext, shrinkScreenshot, submitFeedback} from "./feedback";
import {toNotice, type Notice} from "./notice";
import "./feedback.css";

const MAX = 1000;
/** 没发出去就关掉时留着草稿，下次打开还在（Esc、右上角 × 都不会丢内容）。 */
let draft = "";
/** 换人登录、换工作区时清掉草稿。 */
export function clearFeedbackDraft() {draft = "";}
/** 测试用。 */
export const resetFeedbackDraftForTest = clearFeedbackDraft;

export function FeedbackDialog({onClose}: {onClose: () => void}) {
 const context = useMemo(() => feedbackContext(), []);
 const [text, setTextState] = useState(draft);
 const setText = (value: string) => {draft = value; setTextState(value);};
 const [shot, setShot] = useState<{data: string; name: string} | null>(null);
 const [shotError, setShotError] = useState("");
 const [busy, setBusy] = useState(false);
 const [error, setError] = useState<Notice | null>(null);
 const [done, setDone] = useState("");
 const file = useRef<HTMLInputElement>(null);
 const pick = async (picked?: File | null) => {
  setShotError("");
  if (!picked) return;
  try {setShot({data: await shrinkScreenshot(picked), name: picked.name});}
  catch {setShot(null); setShotError("这张截图没有读出来，换一张试试，或者不附截图直接提交。");}
  finally {if (file.current) file.current.value = "";}
 };
 const send = async () => {
  if (!text.trim() || busy) return;
  setBusy(true); setError(null);
  try {
   const answer = await submitFeedback({text: text.trim(), page: context.page, version: context.version, errors: context.errors, screenshot: shot?.data});
   draft = "";
   setDone(answer.id);
  } catch (cause) {setError(toNotice(cause, {fallback: "反馈这次没有发出去，请稍后再提交一次。"}));}
  finally {setBusy(false);}
 };
 // 发送中不让关：请求可能已经到了服务器，关掉就看不到编号。
 const close = () => {if (!busy) onClose();};
 // key 换一下，让外壳重新挂载，焦点落到「好的」上。
 if (done) return <DialogShell key="done" label="问题反馈" onClose={onClose} size="small" initialFocus=".fb-ok">
  <h2 className="bb-dialog-title">已收到，谢谢你</h2>
  <p className="bb-dialog-lead" role="status">反馈编号 <b className="fb-id">{done}</b>。网站的部署者可以看到这条反馈；之后再提到这个问题，说这个编号就能对上。</p>
  <div className="bb-dialog-actions"><button type="button" className="btn btn-primary fb-ok" onClick={onClose}>好的</button></div>
 </DialogShell>;
 return <DialogShell key="form" label="问题反馈" onClose={close} keepOnBackdrop={!!text.trim() || !!shot} initialFocus="#fb-text">
  <h2 className="bb-dialog-title">问题反馈</h2>
  <p className="bb-dialog-lead">反馈会发给这个网站的部署者，保存在网站服务器上；如果部署者开启了飞书通知，文字也会发到飞书群，截图不会。</p>
  <form className="fb-form" onSubmit={event => {event.preventDefault(); void send();}}>
   <label htmlFor="fb-text" className="fb-label">遇到了什么问题？</label>
   <textarea id="fb-text" className="fb-text" rows={5} maxLength={MAX} value={text} disabled={busy} onChange={event => setText(event.target.value)} placeholder="例如：在实时陪跑页点「开始陪跑」以后一直在转圈" aria-describedby="fb-count"/>
   <span id="fb-count" className="fb-count">{text.length}/{MAX}</span>
   <div className="fb-shot">
    <span className="fb-label">附一张截图（可选）</span>
    {shot ? <div className="fb-shot-preview"><img src={shot.data} alt="要附上的截图"/><button type="button" className="btn btn-outline" disabled={busy} onClick={() => setShot(null)}>去掉这张截图</button></div>
     : <><input ref={file} id="fb-file" type="file" accept="image/*" className="bb-sr-only" tabIndex={-1} aria-hidden="true" disabled={busy} onChange={event => void pick(event.target.files?.[0])}/><button type="button" className="btn btn-outline fb-file-btn" disabled={busy} onClick={() => file.current?.click()}>选一张截图</button></>}
    {shotError && <p className="fb-shot-error" role="status">{shotError}</p>}
   </div>
   <details className="fb-context">
    <summary>会一起发送的信息</summary>
    <ul>
     <li>所在页面：{context.page}</li>
     <li>浏览器型号（帮我们复现问题）</li>
     {context.version && <li>版本：{context.version}</li>}
     <li>最近的错误码：{context.errors.length ? context.errors.map(item => `${item.code} · ${item.trace_id.slice(0, 6)}`).join("，") : "没有"}</li>
    </ul>
    <p>程序不会自动附上密码、登录信息或直播内容。请不要在文字或截图里填写这些信息。</p>
   </details>
   {error && <ErrorNotice notice={error} feature="问题反馈" keep="你写的内容还在。" onDismiss={() => setError(null)} hideFeedback standalone/>}
   <div className="bb-dialog-actions">
    <button type="button" className="btn btn-outline" disabled={busy} onClick={() => {if (!busy) {draft = ""; onClose();}}}>先不发了</button>
    <button type="submit" className="btn btn-primary" disabled={busy || !text.trim()}>{busy ? "正在发送…" : "发送反馈"}</button>
   </div>
   {!text.trim() && <p className="fb-why">写一句遇到了什么，才能发送。</p>}
  </form>
 </DialogShell>;
}

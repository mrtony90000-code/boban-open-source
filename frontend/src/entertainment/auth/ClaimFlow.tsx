/* 认领。
   after_login：刚登录、或已登录但还没有工作区——必须走完（认领 / 新建 / 提示）。
   hint：已经在工作区里、服务端说这台设备上可能有可认领的旧工作区——只在真能认领时弹卡，否则什么都不显示。 */
import {useEffect, useRef, useState} from "react";
import {APIError} from "../client";
import {AuthMessage} from "./AuthMessage";
import {authErrorText, type AuthTransport, type ClaimCheckResult} from "./authClient";
import {contactUs} from "./authState";

/** recheck：认领 / 新建时发现登录失效、账号停用或工作区不可用，交给账号层重新核对 /session。
    has_workspace：hint 模式下账号已有工作区，账号层用一条不打断的提示说明。
    disabled / unavailable：账号停用、工作区被停用——直接显示提示页，不再核对、不再新建。 */
export type ClaimOutcome = "claimed" | "created" | "dismissed" | "none" | "recheck" | "has_workspace" | "disabled" | "unavailable";
const RECHECK_CODES = ["login_required", "session_required", "account_disabled", "workspace_unavailable"];
/** 这几种错误再试也没用，交给账号层。 */
function outcomeFor(cause: unknown): ClaimOutcome | undefined {
 if (!(cause instanceof APIError) || !RECHECK_CODES.includes(cause.code || "")) return undefined;
 if (cause.code === "account_disabled") return "disabled";
 if (cause.code === "workspace_unavailable") return "unavailable";
 return "recheck";
}

export function claimDate(seconds: number | null | undefined) {
 if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) return "";
 const date = new Date(seconds * 1000);
 return `${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

export function claimQuestion(check: ClaimCheckResult, phoneMasked: string) {
 const candidate = check.candidate;
 const accounts = candidate?.accounts || [];
 const first = accounts.find(item => item.current) || accounts[0];
 const others = Math.max(0, (candidate?.account_count ?? accounts.length) - (first ? 1 : 0));
 const who = first ? `：主播号 ${first.nickname}${others > 0 ? `（及其他 ${others} 个）` : ""}` : "";
 const when = claimDate(candidate?.last_used_at);
 return `这台设备上已经有资料${who}${when ? `，最近使用于 ${when}` : ""}。要存到你的账号 ${phoneMasked || "（当前账号）"} 下吗？`;
}

export const hasWorkspaceText = () => `你的账号下已经有资料，这台设备上的资料会保留，需要合并${contactUs()}。`;
/** 旧名字（测试和别处引用）：没配置联系方式时的原话。 */
export const HAS_WORKSPACE_TEXT = "你的账号下已经有资料，这台设备上的资料会保留，需要合并请联系我们。";
const RESETTING = "这台设备上正在重新开始，请稍后再试。";

export function ClaimFlow({transport, phoneMasked, mode, onDone, initial, deferCreate}: {
 transport: AuthTransport;
 phoneMasked: string;
 mode: "after_login" | "hint";
 onDone: (outcome: ClaimOutcome) => void;
 /** 演示页用：直接给出 claim-check 结果，不再请求。 */
 initial?: ClaimCheckResult;
 /** 陪跑中：不新建空工作区（会话一换，陪跑页就读不到正在进行的这一场），改成「陪跑结束后再处理」。 */
 deferCreate?: boolean;
}) {
 const [check, setCheck] = useState<ClaimCheckResult | undefined>(initial);
 const [busy, setBusy] = useState<"" | "check" | "claim" | "create">(initial ? "" : "check");
 const [error, setError] = useState<{message: string; publicCode?: string; code?: string} | null>(null);
 const done = useRef(onDone); done.current = onDone;
 const finished = useRef(false);
 const mounted = useRef(true);
 useEffect(() => {mounted.current = true; return () => {mounted.current = false;};}, []);
 const finish = (outcome: ClaimOutcome) => {if (finished.current) return; finished.current = true; done.current(outcome);};
 /** 这几种错误再试也没用：交给账号层重新核对，按 /session 的结果去介绍页或提示页。 */
 const fail = (cause: unknown) => {
  const outcome = outcomeFor(cause);
  if (outcome) {finish(outcome); return;}
  setError({...authErrorText(cause), code: cause instanceof APIError ? cause.code : undefined});
 };

 async function create() {
  setBusy("create"); setError(null);
  try {await transport.createWorkspace(); finish("created");}
  catch (cause) {if (mounted.current) fail(cause); else {const outcome = outcomeFor(cause); if (outcome) finish(outcome);}}
  finally {if (mounted.current) setBusy("");}
 }

 async function runCheck() {
  setBusy("check"); setError(null);
  let value: ClaimCheckResult;
  try {value = await transport.claimCheck();}
  catch (cause) {
   if (!mounted.current) return;
   setBusy("");
   // 顺手查一下失败了：已在工作区里就不打扰。
   if (mode === "hint") {finish(outcomeFor(cause) ?? "none"); return;}
   fail(cause);
   return;
  }
  if (!mounted.current) return;
  setBusy("");
  apply(value);
 }

 function apply(value: ClaimCheckResult) {
  setCheck(value);
  if (value.claimable && value.candidate) return; // 弹确认卡
  // hint 模式：账号已有工作区时说明一次（不弹卡）；其它不可认领的情形什么都不显示。
  if (mode === "hint") {finish(value.reason === "has_workspace" ? "has_workspace" : "none"); return;}
  if (value.user_workspace === "none" && value.reason !== "resetting" && value.reason !== "has_workspace") {if (deferCreate) finish("dismissed"); else void create(); return;}
  if (value.reason === "has_workspace" || value.reason === "resetting") return; // 显示提示
  // 账号有工作区、但这次登录的会话还没指向它（例如登录时工作区正被停用、后来恢复了）：
  // 只「关掉」的话 /session 仍说没有工作区，会回到这里循环。新建接口对已有工作区是幂等的，会把会话指过去。
  void enter();
 }

 /** 进入账号已有的工作区。刚登录（after_login）时走新建接口：已有就原样返回并让会话指向它，不会新建。 */
 function enter() {
  // 陪跑中不换会话指向（陪跑页会读不到正在进行的这一场）；陪跑结束后会自动补一次核对。
  if (mode === "after_login" && !deferCreate) return create();
  finish("dismissed");
 }

 useEffect(() => {
  if (initial) {apply(initial); return;}
  void runCheck();
  // eslint-disable-next-line react-hooks/exhaustive-deps
 }, []);

 async function claim() {
  if (!check?.candidate) return;
  setBusy("claim"); setError(null);
  // 成功就交给账号层，即使卡片已被关掉：服务端已经认领了，页面必须跟着换。
  try {await transport.claim({workspace_id: check.candidate.workspace_id, confirmed: true}); finish("claimed");}
  catch (cause) {if (mounted.current) fail(cause);}
  finally {if (mounted.current) setBusy("");}
 }

 const hasOwn = check ? check.user_workspace !== "none" : false;
 if (mode === "hint" && !(check?.claimable && check.candidate)) return null;

 if (busy === "check" || (!check && !error)) return <section className="auth-card" aria-busy="true"><p className="auth-lead" role="status">正在查看这台设备上的资料…</p></section>;
 if (busy === "create" && !check?.claimable) return <section className="auth-card" aria-busy="true"><p className="auth-lead" role="status">{hasOwn ? "正在打开你账号下的资料…" : "正在为你从头开始…"}</p></section>;

 const errorBlock = error && <AuthMessage value={error}/>;

 if (!check) return <section className="auth-card">
  <h2 className="auth-title">没能查到这台设备上的资料</h2>{errorBlock}
  <div className="auth-actions"><button type="button" className="btn btn-primary" onClick={() => void runCheck()}>再试一次</button></div>
 </section>;

 if (check.claimable && check.candidate) {
  // 认领失败后（已被认领、正在初始化等）不再给「归到我的账号」，按错误给下一步。
  const blocked = error?.code === "claim_unavailable" || error?.code === "claim_has_workspace";
  return <section className="auth-card" aria-labelledby="claim-title">
   <h2 className="auth-title" id="claim-title">保存这台设备上的资料</h2>
   <p className="auth-body">{claimQuestion(check, phoneMasked)}</p>
   {errorBlock}
   <div className="auth-actions">
    {!blocked && <button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => void claim()}>{busy === "claim" ? "正在保存…" : "归到我的账号"}</button>}
    {deferCreate && !hasOwn
     ? <button type="button" className="btn btn-ghost" disabled={!!busy} onClick={() => finish("dismissed")}>陪跑结束后再处理</button>
     : hasOwn
     ? <button type="button" className="btn btn-ghost" disabled={!!busy} onClick={() => void enter()}>关闭</button>
     : <button type="button" className="btn btn-outline" disabled={!!busy} onClick={() => void create()}>{busy === "create" ? "正在准备…" : "不要，从头开始"}</button>}
   </div>
  </section>;
 }

 if (check.reason === "has_workspace" || check.reason === "resetting") return <section className="auth-card">
  <h2 className="auth-title">{check.reason === "resetting" ? "请稍后再试" : "账号下已经有资料"}</h2>
  <p className="auth-body">{check.reason === "resetting" ? RESETTING : hasWorkspaceText()}</p>
  {errorBlock}
  <div className="auth-actions">
   {check.reason === "resetting" && <button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => void runCheck()}>再查一次</button>}
   {/* 设备上的旧工作区在初始化，但账号自己有工作区：不用等，可以直接进。 */}
   {check.reason === "resetting" && hasOwn && <button type="button" className="btn btn-outline" disabled={!!busy} onClick={() => void enter()}>打开我账号下的资料</button>}
   {check.reason === "has_workspace" && <button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => void enter()}>打开我账号下的资料</button>}
  </div>
 </section>;

 // 自动新建失败。
 return <section className="auth-card">
  <h2 className="auth-title">资料还没准备好</h2>{errorBlock}
  <div className="auth-actions"><button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => void create()}>再试一次</button></div>
 </section>;
}

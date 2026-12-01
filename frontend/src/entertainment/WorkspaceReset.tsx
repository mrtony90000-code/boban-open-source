import {useEffect, useRef, useState, useSyncExternalStore} from "react";
import {publicText} from "./publicWording";
import {ErrorNotice} from "./ErrorNotice";
import {toNotice, type Notice} from "./notice";
import {api, APIError, workspaceEpoch, workspaceFeaturesEvent, workspaceIdentity, workspaceReady, workspaceVerified} from "./client";
import "./workspace-reset.css";

// archive：旧工作区的记录整体留档在服务器上，新工作区读不到（不删除）；delete：旧行为。
type ResetMode = "archive" | "delete";
type Preview = {
 token: string; reset_id: string; mode?: ResetMode; accounts: {id: string; nickname?: string; platform?: string}[];
 scope_notice: string; excluded_notice: string; active_operations: Record<string, number>;
};
export type WorkspaceResetStatus = {
 reset_id: string; status: string; mode?: ResetMode; workspace_epoch: number; can_retry: boolean; can_cancel?: boolean;
 error?: {code: string; message: string} | null;
};
/* 入口不再常驻每一页左下角的「更多」，改放在手机「我的」最底部和桌面「账号接入」页最底部，
   名字叫「清空全部资料，重新开始」。入口（ResetEntry）只发一个打开事件，弹窗仍由框架里常驻的 WorkspaceReset 负责；
   清空进行中时左下角仍显示「查看进度」。 */
const openEvent = "boban:open-workspace-reset";
export const RESET_LABEL = "清空全部资料，重新开始";
/** 确认框里要手输的词（K6 防误点；F2 不再让主播输「初始化」），跟着实际动作走：
    存档模式（原记录留档）输「重新开始」，删除模式（含旧服务没有 mode）输「清空」。 */
export const CONFIRM_WORD_ARCHIVE = "重新开始";
export const CONFIRM_WORD_DELETE = "清空";
export const confirmWordFor = (mode?: string) => mode === "archive" ? CONFIRM_WORD_ARCHIVE : CONFIRM_WORD_DELETE;
const CANCEL_LABEL = "取消，保留资料";
const RETRY_LABEL = "再试一次";
let resetAvailable = false;
const resetListeners = new Set<() => void>();
function setResetAvailable(value: boolean) {
 if (resetAvailable === value) return;
 resetAvailable = value;
 resetListeners.forEach(listener => listener());
}
const subscribeReset = (listener: () => void) => {resetListeners.add(listener); return () => {resetListeners.delete(listener);};};
export function openWorkspaceReset() {window.dispatchEvent(new CustomEvent(openEvent));}

/** 「清空全部资料，重新开始」入口：放在页面最底部，旁边一句说清后果。功能关掉时不显示。 */
export function ResetEntry({onOpen, className}: {onOpen?: () => void; className?: string}) {
 const available = useSyncExternalStore(subscribeReset, () => resetAvailable, () => resetAvailable);
 if (!available) return null;
 return <div className={`workspace-reset-bottom${className ? ` ${className}` : ""}`}>
  <button type="button" className="workspace-reset-entry" onClick={() => {onOpen?.(); openWorkspaceReset();}}>{RESET_LABEL}</button>
  <small>清掉现在的所有账号、画像和记录，从头开始；清掉后在这里找不回来。</small>
 </div>;
}

type Props = {
 enabled?: boolean;
 /** 自己显示入口按钮（单独用这个组件时）；框架里传 false，入口用 ResetEntry 放到页面底部。 */
 entry?: boolean;
 onStarted?: () => void;
 onComplete: (workspaceEpoch: number) => void;
 onStateChange?: (state: "idle" | "confirming" | "resetting" | "blocked") => void;
};
const pendingKey = "boban.workspace.reset.pending";
type PendingConfirmation = {reset_id: string; request_id?: string; token?: string; confirmed?: true; unknown: boolean; workspace_id?: string; resolution?: "complete" | "rejected"; workspace_epoch?: number};
const sharedKey = () => workspaceIdentity() ? `${pendingKey}:${workspaceIdentity()}` : undefined;
function persistConfirmation(value: PendingConfirmation) {
 const key = sharedKey();
 if (!workspaceVerified() || !key) throw new Error("workspace identity unavailable");
 const raw = JSON.stringify({...value, workspace_id: workspaceIdentity()});
 const previousSession = sessionStorage.getItem(pendingKey), previousShared = localStorage.getItem(key);
 try {
  // Both this tab and a newly opened tab must be able to recover this exact body.
  sessionStorage.setItem(pendingKey, raw);
  localStorage.setItem(key, raw);
  if (sessionStorage.getItem(pendingKey) !== raw || localStorage.getItem(key) !== raw) throw new Error("storage verification failed");
 } catch (cause) {
  try {if (previousSession === null) sessionStorage.removeItem(pendingKey); else sessionStorage.setItem(pendingKey, previousSession);} catch { /* No request has been sent. */ }
  try {if (previousShared === null) localStorage.removeItem(key); else localStorage.setItem(key, previousShared);} catch { /* No request has been sent. */ }
  throw cause;
 }
}
async function withRecoveryLock<T>(run: () => T): Promise<T> {
 const identity = workspaceIdentity();
 if (!workspaceVerified() || !identity || !navigator.locks?.request) throw new Error("recovery storage unavailable");
 return navigator.locks.request(`boban-reset:${identity}`, run);
}
function sharedPending(): PendingConfirmation | undefined {
 const key = sharedKey(), raw = key && localStorage.getItem(key);
 if (!raw) return;
 const value = JSON.parse(raw);
 return value && typeof value.reset_id === "string" ? value : undefined;
}
async function rememberPending(value: PendingConfirmation): Promise<PendingConfirmation | undefined> {
 return withRecoveryLock(() => {
  const existing = sharedPending();
  if (existing && !existing.resolution && (existing.reset_id !== value.reset_id || existing.request_id !== value.request_id)) return existing;
  persistConfirmation(value);
  return undefined;
 });
}
function readPending(): PendingConfirmation | undefined {
 if (!workspaceVerified()) return;
  const key = sharedKey();
  let shared: string | null = null, local: string | null = null, unreadable = false;
  try {if (key) shared = localStorage.getItem(key);} catch {unreadable = true;}
  try {local = sessionStorage.getItem(pendingKey);} catch {unreadable = true;}
  const raw = shared || local;
  if (!raw) {if (unreadable) throw new Error("recovery storage unreadable"); return;}
  try {
   const value = JSON.parse(raw);
   if (value.workspace_id && value.workspace_id !== workspaceIdentity()) return;
   if (value.resolution && local && local !== raw) {
    let tab;
    try {tab = JSON.parse(local);} catch { /* An invalid old tab record cannot hide a valid shared receipt. */ }
    if (tab && typeof tab.reset_id === "string" && !tab.resolution && tab.reset_id !== value.reset_id &&
        (!tab.workspace_id || tab.workspace_id === workspaceIdentity())) return {...tab, unknown: tab.unknown !== false};
   }
   if (value && typeof value.reset_id === "string") return {...value, unknown: value.unknown !== false};
  } catch { /* Historical accepted/pending ID has no replay body. */ }
  return {reset_id: raw, unknown: true};
}
async function finishPending(value: PendingConfirmation | undefined, resolution: "complete" | "rejected", epoch?: number): Promise<PendingConfirmation | undefined> {
 return withRecoveryLock(() => {
  const key = sharedKey(), existing = sharedPending();
  // A late terminal response may only settle its own record.
  if (existing && value && existing.reset_id !== value.reset_id) return existing.resolution ? undefined : existing;
  if (key && value) {
   const raw = JSON.stringify({reset_id: value.reset_id, request_id: value.request_id, workspace_id: workspaceIdentity(), unknown: false, resolution, workspace_epoch: epoch});
   localStorage.setItem(key, raw);
   if (localStorage.getItem(key) !== raw) throw new Error("storage verification failed");
  }
  const current = sessionStorage.getItem(pendingKey);
  if (current && value) {
   try {if (JSON.parse(current).reset_id === value.reset_id) sessionStorage.removeItem(pendingKey);} catch {if (current === value.reset_id) sessionStorage.removeItem(pendingKey);}
  }
  return undefined;
 });
}
const definiteRejections = ["workspace_preview_expired", "workspace_preview_changed", "workspace_confirmation_required", "workspace_request_id_invalid", "workspace_reset_disabled"];
const stageText: Record<string, string> = {
 quiescing: "正在停止这台设备上正在进行的任务…",
 staging: "正在整理这台设备上的资料…",
 cleanup_pending: "正在完成数据清理…",
 blocked_drain: "任务尚未完全停止，资料还没有删除。",
 blocked_files: "清空还没完成，可以点「再试一次」继续。",
};
const archiveStageText: Record<string, string> = {
 quiescing: "正在停止这台设备上正在进行的任务，进行中的陪跑会自动结束…",
 staging: "正在保存原来的记录…",
 cleanup_pending: "正在准备重新开始…",
 blocked_drain: "任务尚未完全停止，原来的资料都还在。",
 blocked_files: "还没准备好重新开始，可以点「再试一次」继续。",
};

export function WorkspaceReset({enabled = true, entry = true, onStarted, onComplete, onStateChange}: Props) {
 const [open, setOpen] = useState(false), [loading, setLoading] = useState(false);
 const [preview, setPreview] = useState<Preview>(), [status, setStatus] = useState<WorkspaceResetStatus>();
 // M2：接口失败存 Notice（带错误码和追踪号）；浏览器本地存储这类没有请求的提示用 hint 纯文字。
 // keep：只在确定什么都没删时（还没确认、服务器明确没受理）才写「资料还没有删除」，由各调用点决定。
 const [error, setNoticeError] = useState<Notice | null>(null), [hint, setHint] = useState(""), [errorKeep, setErrorKeep] = useState(false);
 const setError = (value: Notice | null) => {setNoticeError(value); setHint(""); setErrorKeep(false);};
 const fail = (cause: unknown, fallback: string, message?: string, nothingDeleted = false) => {setError(toNotice(cause, message ? {fallback, message} : {fallback})); setErrorKeep(nothingDeleted);};
 const generation = useRef(0), submitting = useRef(false), completed = useRef("");
 const requestId = useRef(""), confirmationSent = useRef(false);
 const [typed, setTyped] = useState(""), typedInput = useRef<HTMLInputElement>(null);
 const pending = useRef<PendingConfirmation | undefined>(undefined);
 const [recovering, setRecovering] = useState(false), [cancelled, setCancelled] = useState(false);
 const storageUnavailable = useRef(false);
 const dialogRef = useRef<HTMLElement | null>(null);
 const mounted = useRef(true);
 useEffect(() => {mounted.current = true; return () => {mounted.current = false;};}, []);
 useEffect(() => {
  if (enabled) return;
  let stop = false;
  api<{reset: WorkspaceResetStatus | null}>("/workspace/reset").then(value => {
   if (!stop && value.reset) accept(value.reset);
  }).catch(() => { /* Existing pending IDs retain their explicit recovery path. */ });
  return () => {stop = true;};
 }, [enabled]);
 const callbacks = useRef({onStarted, onComplete, onStateChange});
 callbacks.current = {onStarted, onComplete, onStateChange};

 useEffect(() => {
  if (!open) return;
  const previous = document.activeElement as HTMLElement | null;
  dialogRef.current?.focus();
  return () => {
   // 打开它的按钮已经不在了（例如手机「我的」弹层已收起）：焦点退回页面底部的入口，不丢到页面上。
   const visible = previous && previous.isConnected && !previous.closest("details:not([open])");
   (visible ? previous : document.querySelector<HTMLElement>(".workspace-reset-bottom .workspace-reset-entry"))?.focus();
  };
 }, [open]);

 async function accept(value: WorkspaceResetStatus) {
  ++generation.current;
  setStatus(value); setPreview(undefined); setOpen(true);
  if (value.status === "cancelled") {
   // 作废的初始化：什么都没删，工作区按新的版本号恢复使用。
   try {await finishPending(pending.current || {reset_id: value.reset_id, unknown: false}, "complete", value.workspace_epoch);}
   catch { /* The server state is authoritative; the tombstone only avoids re-checking. */ }
   pending.current = undefined; setRecovering(false); confirmationSent.current = false;
   if (completed.current !== value.reset_id) {completed.current = value.reset_id; callbacks.current.onComplete(value.workspace_epoch);}
   callbacks.current.onStateChange?.("idle");
   setStatus(undefined); setCancelled(true); setError(null);
   return;
  }
  if (value.status === "complete") {
   try {
    const other = await finishPending(pending.current || {reset_id: value.reset_id, unknown: false}, "complete", value.workspace_epoch);
    if (other) {restoreConfirmation(other); void readOriginal(other); return;}
   } catch {setError(null); setHint("已经重新开始，但这次结果没能存在浏览器里。请允许网站存储后点「刷新进度」。"); return;}
   pending.current = undefined; setRecovering(false);
   if (completed.current !== value.reset_id) {
    completed.current = value.reset_id;
    callbacks.current.onComplete(value.workspace_epoch);
   }
   callbacks.current.onStateChange?.("idle");
   setOpen(false); setStatus(undefined);
   confirmationSent.current = false;
  } else {
   const previous = pending.current?.reset_id === value.reset_id ? pending.current : undefined;
   const {resolution: _resolution, ...original} = previous || {};
   pending.current = {...original, reset_id: value.reset_id, unknown: false};
   try {
    const other = await rememberPending(pending.current);
    if (other) {restoreConfirmation(other); void readOriginal(other); return;}
   } catch { /* Its original confirmed body remains fenced; the server status is authoritative. */ }
   setRecovering(false);
   callbacks.current.onStateChange?.(value.status.startsWith("blocked") ? "blocked" : "resetting");
  }
 }

 function restoreConfirmation(value: PendingConfirmation) {
  pending.current = value; requestId.current = value.request_id || "";
  confirmationSent.current = true; setRecovering(true); setOpen(true);
  callbacks.current.onStarted?.();
  if (value.token && value.request_id && value.confirmed) setPreview({token: value.token, reset_id: value.reset_id, accounts: [], scope_notice: "恢复的是你上次已经确认的同一操作。", excluded_notice: "不会再执行第二次。", active_operations: {}});
 }
 async function readOriginal(value: PendingConfirmation, valid = () => true) {
  const run = ++generation.current;
  try {
   // A persisted terminal record may be older than another accepted reset.
   // Without current ready-session proof, ask for this owner's current state.
   let result: WorkspaceResetStatus;
   if (value.resolution === "complete") {
    const current = (await api<{reset: WorkspaceResetStatus | null}>("/workspace/reset")).reset;
    result = current || await api<WorkspaceResetStatus>(`/workspace/reset/${encodeURIComponent(value.reset_id)}`);
    // No current reset means the server is ready. Its older receipt must never
    // move a client that already observed a newer epoch backwards.
    if (!current && result.status === "complete") result = {...result, workspace_epoch: Math.max(result.workspace_epoch, workspaceEpoch())};
   } else result = await api<WorkspaceResetStatus>(`/workspace/reset/${encodeURIComponent(value.reset_id)}`);
   if (!valid() || run !== generation.current) return;
   if (result.status === "preview") {
    restoreConfirmation(value);
    setError(null); setHint("上次确认是否受理尚未确定。可核对原确认请求，不会新建操作。");
   } else accept(result);
  } catch (cause) {
   if (!valid() || run !== generation.current) return;
   restoreConfirmation(value);
   fail(cause, "暂时无法核对上次确认结果。", "暂时无法核对上次确认结果。保留同一操作，请重试核对。");
  }
 }
 function restoreStoredConfirmation(valid = () => true) {
  if (!valid() || !workspaceVerified()) return;
  let value: PendingConfirmation | undefined;
  try {value = readPending();}
  catch {
   storageUnavailable.current = true; confirmationSent.current = true;
   setRecovering(true); setOpen(true); setPreview(undefined); setStatus(undefined);
   callbacks.current.onStarted?.();
   setError(null); setHint("没能读到上次操作的记录，暂时看不到进度。请允许网站存储后再试一次。");
   return;
  }
  if (value?.resolution === "complete" && pending.current && pending.current.reset_id !== value.reset_id) return;
  if (value?.resolution === "complete" && value.workspace_id === workspaceIdentity() &&
      Number.isSafeInteger(value.workspace_epoch) && value.workspace_epoch! <= workspaceEpoch() && workspaceReady()) {
   // A current ready session proves this old operation is settled. Replaying its
   // completion on every session/storage event would pause and remount forever.
   // Never let an old tombstone settle a different in-flight confirmation.
   if (pending.current && pending.current.reset_id !== value.reset_id) return;
   if (completed.current === value.reset_id && !pending.current && !confirmationSent.current && !storageUnavailable.current) return;
   ++generation.current; completed.current = value.reset_id;
   storageUnavailable.current = false; pending.current = undefined; confirmationSent.current = false;
   setRecovering(false); setPreview(undefined); setStatus(undefined); setOpen(false); setError(null);
   callbacks.current.onStateChange?.("idle");
   return;
  }
  if (storageUnavailable.current && (!value || value.resolution === "rejected")) {
   storageUnavailable.current = false; pending.current = undefined; confirmationSent.current = false;
   setRecovering(false); setPreview(undefined); setStatus(undefined); setOpen(false); setError(null);
   callbacks.current.onStateChange?.("idle");
   return;
  }
  storageUnavailable.current = false;
  if (!value) return;
  if (value.resolution === "rejected") {
   if (pending.current?.reset_id === value.reset_id) {
    ++generation.current; pending.current = undefined; confirmationSent.current = false;
    setRecovering(false); setPreview(undefined); setStatus(undefined); setOpen(false);
    callbacks.current.onStateChange?.("confirming");
   }
   return;
  }
  restoreConfirmation(value);
  void readOriginal(value, valid);
 }
 useEffect(() => {
  let cancelled = false;
  const restore = () => restoreStoredConfirmation(() => !cancelled);
  restore();
  const shared = (event: StorageEvent) => {if (event.key === sharedKey()) restore();};
  window.addEventListener(workspaceFeaturesEvent, restore);
  window.addEventListener("storage", shared);
  return () => {cancelled = true; window.removeEventListener(workspaceFeaturesEvent, restore); window.removeEventListener("storage", shared);};
 }, []);

 useEffect(() => {
  if (!status || status.can_retry || status.status.startsWith("blocked") || status.status === "complete") return;
  let cancelled = false;
  const timer = window.setTimeout(() => {
   api<WorkspaceResetStatus>(`/workspace/reset/${encodeURIComponent(status.reset_id)}`).then(value => {
    if (!cancelled) {setError(null); accept(value);}
   }).catch(cause => {if (!cancelled) fail(cause, "进度读取失败，请点「刷新进度」。");});
  }, 700);
  return () => {cancelled = true; window.clearTimeout(timer);};
 }, [status]);

 // A blocked reset that cannot be retried here (e.g. after a service restart) may be cancelled
 // by the user or settled by maintenance; keep checking so the page recovers by itself.
 useEffect(() => {
  if (!status || status.can_retry || !status.status.startsWith("blocked")) return;
  let cancelledTimer = false;
  const timer = window.setTimeout(() => {
   api<WorkspaceResetStatus>(`/workspace/reset/${encodeURIComponent(status.reset_id)}`).then(value => {
    if (!cancelledTimer) accept(value);
   }).catch(() => {if (!cancelledTimer) setStatus(current => current && {...current});});
  }, 15000);
  return () => {cancelledTimer = true; window.clearTimeout(timer);};
 }, [status]);

 async function cancelReset() {
  if (!status || submitting.current) return;
  submitting.current = true; setLoading(true); setError(null);
  try {
   const value = await api<WorkspaceResetStatus>(`/workspace/reset/${encodeURIComponent(status.reset_id)}/cancel`, "POST", {});
   if (mounted.current) await accept(value);
  } catch (cause) {if (mounted.current) fail(cause, "取消没有完成，请稍后重试。");}
  finally {submitting.current = false; if (mounted.current) setLoading(false);}
 }

 async function showPreview() {
  if (!enabled || submitting.current) return;
  const run = ++generation.current;
  setOpen(true); setLoading(true); setError(null); setPreview(undefined);
  callbacks.current.onStateChange?.("confirming");
  try {
   const value = await api<Preview>("/workspace/reset/preview", "POST", {});
   if (run === generation.current) {setPreview(value); setTyped(""); requestId.current = crypto.randomUUID(); confirmationSent.current = false;}
  } catch (cause) {
   if (run === generation.current && cause instanceof APIError && cause.code === "workspace_resetting") {
    try {
     const current = await api<{reset: WorkspaceResetStatus | null}>("/workspace/reset");
     if (run === generation.current && current.reset) accept(current.reset);
    } catch (failure) {if (run === generation.current) fail(failure, "没能读到这次操作的进度。");}
   } else if (run === generation.current) fail(cause, "没能读到这次会处理哪些资料。", undefined, true);
  } finally {if (run === generation.current) setLoading(false);}
 }

 function dismiss() {
  if (cancelled) {setCancelled(false); setOpen(false); return;}
  if (submitting.current || status || confirmationSent.current) return;
  ++generation.current; setOpen(false); setLoading(false); setPreview(undefined); setError(null);
  callbacks.current.onStateChange?.("idle");
 }

 async function confirm() {
  if (!preview || submitting.current) return;
  const wasSent = confirmationSent.current;
  const record: PendingConfirmation = {reset_id: preview.reset_id, request_id: requestId.current, token: preview.token, confirmed: true, unknown: true};
  submitting.current = true; setLoading(true); setError(null);
  try {
   const other = await rememberPending(record);
   if (other) {restoreConfirmation(other); void readOriginal(other); submitting.current = false; setLoading(false); return;}
  } catch {
   setError(null); setHint(wasSent ? "暂时无法保存核对信息。原确认结果仍在核对中，请允许网站存储或腾出空间后重试。" : "这个浏览器没法保存这次操作的记录，还没有开始。请允许网站存储或腾出空间后重试，也可使用支持此功能的浏览器。");
   submitting.current = false; setLoading(false); return;
  }
  ++generation.current;
  confirmationSent.current = true;
  pending.current = record;
  callbacks.current.onStarted?.();
  try {
   await accept(await api<WorkspaceResetStatus>("/workspace/reset", "POST", {
    token: preview.token, request_id: requestId.current, confirmed: true,
   }));
  } catch (cause) {
   if (cause instanceof APIError && definiteRejections.includes(cause.code || "")) {
    try {
     const other = await finishPending(pending.current, "rejected");
     if (other) {restoreConfirmation(other); void readOriginal(other); return;}
     confirmationSent.current = false; pending.current = undefined; setRecovering(false); setPreview(undefined);
     callbacks.current.onStateChange?.("confirming"); fail(cause, "服务没有受理这次确认。", undefined, true);
    } catch {fail(cause, "服务没有受理这次确认。", "服务未受理这次确认，但暂时无法保存核对结果。请允许网站存储后再次核对原操作。");}
   } else {fail(cause, "这次确认的结果还不确定。"); setHint("可以再确认一次，查的是同一次操作的结果，不会重复执行。");}
  } finally {submitting.current = false; setLoading(false);}
 }

 async function retry() {
  if (!status || submitting.current) return;
  submitting.current = true; setLoading(true); setError(null);
  try {accept(await api<WorkspaceResetStatus>(`/workspace/reset/${encodeURIComponent(status.reset_id)}/retry`, "POST", {}));}
  catch (cause) {fail(cause, "重试未完成，请稍后再试。");}
  finally {submitting.current = false; setLoading(false);}
 }

 async function refreshStatus() {
  if (!status || loading) return;
  setLoading(true);
  try {accept(await api<WorkspaceResetStatus>(`/workspace/reset/${encodeURIComponent(status.reset_id)}`)); setError(null);}
  catch (cause) {fail(cause, "进度读取失败，请稍后再试。");}
  finally {setLoading(false);}
 }

 function start() {if (confirmationSent.current) setOpen(true); else void showPreview();}
 const startRef = useRef(start); startRef.current = start;
 const enabledRef = useRef(enabled); enabledRef.current = enabled;
 useEffect(() => {setResetAvailable(enabled);}, [enabled]);
 useEffect(() => {
  const open = () => {if (enabledRef.current) startRef.current();};
  window.addEventListener(openEvent, open);
  return () => {window.removeEventListener(openEvent, open); setResetAvailable(false);};
 }, []);
 // 确认框出现输入框时把焦点直接给它（K6：先输入确认词才能确认；确认词按模式：删除「清空」，存档「重新开始」）。
 useEffect(() => {if (preview && !recovering && !confirmationSent.current) typedInput.current?.focus();}, [preview, recovering]);
 return <div className="workspace-reset">
  {/* 进行中时直接显示进度入口；平时入口在页面底部（E7）。 */}
  {status ? <button type="button" className="workspace-reset-entry" onClick={() => setOpen(true)}>{status.mode === "delete" ? "正在清空资料" : "正在重新开始"} · 查看进度</button>
   : entry && <button type="button" className="workspace-reset-entry" disabled={!enabled} onClick={start}>{enabled ? RESET_LABEL : "清空资料暂不可用"}</button>}
  {open && <div className="workspace-reset-backdrop" onClick={dismiss}>
   <section ref={dialogRef} tabIndex={-1} className="workspace-reset-dialog" role="dialog" aria-modal="true" aria-labelledby="workspace-reset-title" onClick={event => event.stopPropagation()} onKeyDown={event => {
    if (event.key === "Escape") dismiss();
    if (event.key !== "Tab") return;
    const buttons = Array.from(dialogRef.current?.querySelectorAll<HTMLElement>("button:not(:disabled), input:not(:disabled)") || []);
    const first = buttons[0], last = buttons[buttons.length - 1];
    if (!first) {event.preventDefault(); return;}
    if (event.shiftKey && (document.activeElement === first || document.activeElement === dialogRef.current)) {event.preventDefault(); last.focus();}
    else if (!event.shiftKey && document.activeElement === last) {event.preventDefault(); first.focus();}
   }}>
    {/* 归档模式（原来的记录在服务器留档）和还没读到范围时，不说「清空」；旧服务（预览里没有 mode）按删除说。 */}
    <h2 id="workspace-reset-title">{(status?.mode ?? preview?.mode) === "delete" || (preview && !preview.mode) ? RESET_LABEL : "重新开始"}</h2>
    {cancelled ? <>
     <p role="status">已取消，你的账号、画像和场次资料都还在，可以继续使用。</p>
    </> : status ? <>
     <p role="status">{status.error?.code === "reset_orphan_check_required" ? "这次没能继续：服务中途重启过。" : (status.mode === "archive" ? archiveStageText : stageText)[status.status] || "正在清空资料…"}</p>
     {status.error && <p role="alert">{publicText(status.error.message, "这次没有完成，请看下面的说明。")}</p>}
     {status.can_cancel ? (status.mode === "archive"
      ? <p>原来的资料都还在。可以点「{CANCEL_LABEL}」接着用原来的资料{status.can_retry ? `，也可以点「${RETRY_LABEL}」重新开始` : ""}。</p>
      : <p>资料还没有删除。可以点「{CANCEL_LABEL}」保留全部资料继续使用{status.can_retry ? `，也可以点「${RETRY_LABEL}」继续清空` : ""}。</p>)
      : <p>只处理这台设备上的资料。请等结果出来，再重新添加账号。</p>}
     {status.status.startsWith("blocked") && !status.can_retry && <p className="workspace-reset-auto">页面每 15 秒会自动查看一次进度，不用一直刷新。</p>}
    </> : recovering ? <>
     <p role="status">正在查上次已经确认的操作结果。结果出来前，先别做别的操作。</p><p>再试一次查的是同一次操作，不会再执行第二次。</p>
    </> : preview?.mode === "archive" ? <>
     <p>这台设备上会重新开始，回到第一次打开的样子；原来的账号、画像、陪跑记录和复盘不会再出现在页面上。</p>
     <p>{preview.scope_notice}</p>
     {preview.accounts.length ? <ul aria-label="重新开始后不再出现的账号">{preview.accounts.map(account => <li key={account.id}>{account.nickname || "已添加的主播"} · {account.platform === "douyin" ? "抖音" : account.platform === "kuaishou" ? "快手" : "已接入平台"}</li>)}</ul> : <p>现在没有已添加的账号，也会回到第一次打开的样子。</p>}
     <p className="workspace-reset-preserved">{preview.excluded_notice}</p>
     <p>重新开始后，原来的记录不会再出现在页面上，可以重新添加账号。</p>
     {!confirmationSent.current && <label className="workspace-reset-type">在下面输入「{confirmWordFor(preview?.mode)}」后才能确认<input ref={typedInput} value={typed} onChange={event => setTyped(event.target.value)} autoComplete="off"/></label>}
    </> : !preview ? <>
     <p>这台设备上会重新开始，回到第一次打开的样子。</p>
    </> : <>
     <p>这台设备上的账号、画像、陪跑记录和复盘都会清掉，回到第一次打开的样子。</p>
     {preview && <>
      <p>{preview.scope_notice}</p>
      {preview.accounts.length ? <ul aria-label="将清空的主播">{preview.accounts.map(account => <li key={account.id}>{account.nickname || "已添加的主播"} · {account.platform === "douyin" ? "抖音" : account.platform === "kuaishou" ? "快手" : "已接入平台"}</li>)}</ul> : <p>现在没有已添加的账号，仍会清掉这台设备上的其它记录。</p>}
      <p className="workspace-reset-preserved">{preview.excluded_notice}</p>
      <p>清空后这些记录找不回来。确认后，正在进行的任务会先停止。</p>
      {!confirmationSent.current && <label className="workspace-reset-type">在下面输入「{confirmWordFor(preview?.mode)}」后才能确认<input ref={typedInput} value={typed} onChange={event => setTyped(event.target.value)} autoComplete="off"/></label>}
     </>}
    </>}
    {loading && <p role="status">正在处理…</p>}
    {/* 同时有接口报错和本地提示时，提示放进同一个 ErrorNotice，读屏只播报一次。 */}
    {error && <ErrorNotice standalone notice={error} feature="重新开始" keep={errorKeep ? "资料都还在。" : undefined}>{hint && <p className="workspace-reset-hint">{hint}</p>}</ErrorNotice>}
    {!error && hint && <p className="workspace-reset-error" role="alert">{hint}</p>}
    <div className="workspace-reset-actions">
     {!status && !cancelled && <button type="button" className="btn btn-ghost" disabled={submitting.current || confirmationSent.current} onClick={dismiss}>取消</button>}
     {!status && !cancelled && preview && <button type="button" className="btn workspace-reset-confirm" disabled={loading || (!recovering && !confirmationSent.current && typed.trim() !== confirmWordFor(preview.mode))} onClick={() => void confirm()}>{recovering ? "查看上次结果" : preview.mode === "archive" ? "确认重新开始" : "确认清空"}</button>}
     {!status && !cancelled && !preview && !loading && <button type="button" className="btn btn-ghost" onClick={() => storageUnavailable.current ? restoreStoredConfirmation() : pending.current ? void readOriginal(pending.current) : void showPreview()}>{recovering ? "再试一次" : "刷新"}</button>}
     {cancelled && <button type="button" className="btn btn-primary" onClick={dismiss}>知道了</button>}
     {status?.can_cancel && <button type="button" className="btn btn-primary" disabled={loading} onClick={() => void cancelReset()}>{CANCEL_LABEL}</button>}
     {status?.can_retry && <button type="button" className="btn workspace-reset-confirm" disabled={loading} onClick={() => void retry()}>{RETRY_LABEL}</button>}
     {status && (error || hint) && <button type="button" className="btn btn-ghost" disabled={loading} onClick={() => void refreshStatus()}>刷新进度</button>}
    </div>
   </section>
  </div>}
 </div>;
}

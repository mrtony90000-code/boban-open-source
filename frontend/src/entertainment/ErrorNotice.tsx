/* 统一错误展示。所有失败提示都走这里。
   三种外观：inline 行内、card 卡片、toast 轻提示。
   - 文字：「说明（码 · 6 位号）」；码和号小号灰字；「复制错误信息」复制完整追踪号、本地时间、页面。
   - 按钮：按 action 自动给出（再试一次 / 刷新页面 / 重新连接），调用方给 onAction 才显示可点按钮；
     action=refresh 没有 onAction 时也给「刷新页面」。
     action=contact 时没有 onAction 也显示「问题反馈」，打开全站反馈弹窗。
   - 下一步：没有可点的动作按钮时补一行「现在怎么办」；调用方可用 next 写更贴切的一句。
   - 同一个原因（同码同说明）同时只显示一条：优先留有按钮的、红色的，其余先藏起来。
   - 颜色：tone=action 红（需要你动手），tone=system 琥珀（系统在处理）。
   - K5：feature 写明是哪个功能，keep 写明数据还在不在。 */
import {useEffect, useId, useMemo, useRef, useState, useSyncExternalStore, type ReactNode} from "react";
import {noticeClipboard, noticeFromFailure, toNotice, type FailureObject, type Notice, type NoticeAction} from "./notice";
import "./notice.css";
import {openFeedback, useFeedbackAvailable} from "./feedback";

const ACTION_LABEL: Record<NoticeAction, string> = {retry: "再试一次", refresh: "刷新页面", reconnect: "重新连接", wait: "", contact: "问题反馈", none: ""};
/** 没有可点的动作按钮时的「下一步」。wait 另有自动恢复的说法。 */
const NEXT_STEP: Partial<Record<NoticeAction, string>> = {
 retry: "可以过一会儿再操作一次；正在进行的陪跑不受影响。",
 reconnect: "可以过一会儿再连一次；正在进行的陪跑不受影响。",
 refresh: "请刷新页面后再试；已保存的资料都还在。",
 contact: "已保存的资料都还在，请稍后再试。",
};

/* 同一个原因只出一条：挂着的提示按「码 + 说明」登记，每组只显示排第一的那条。
   只在看得见的提示里选：藏起来的页面（hidden）、弹窗背后被 inert 的区域里的同款提示不算，
   否则后台页面先挂上的那条会把眼前这条藏掉。页面切换改了 hidden/inert 时重新选。
   被合并的那条留一个不显示的空锚点（不带 hidden 属性），用来判断它自己所在的区域看不看得见。 */
type Entry = {id: string; rank: number; order: number; node: () => Element | null};
const shown = new Map<string, Entry[]>();
const listeners = new Set<() => void>();
let order = 0;
let observer: MutationObserver | null = null;
const emit = () => listeners.forEach(fn => fn());
const subscribe = (fn: () => void) => {
 listeners.add(fn);
 if (!observer && typeof MutationObserver === "function" && document.body) {
  observer = new MutationObserver(emit);
  observer.observe(document.body, {subtree: true, attributes: true, attributeFilter: ["hidden", "inert"]});
 }
 return () => {listeners.delete(fn); if (!listeners.size) {observer?.disconnect(); observer = null;}};
};
function register(key: string, entry: Entry) {
 const list = (shown.get(key) ?? []).filter(item => item.id !== entry.id);
 list.push(entry);
 list.sort((a, b) => b.rank - a.rank || a.order - b.order);
 shown.set(key, list); emit();
}
function unregister(key: string, id: string) {
 const list = (shown.get(key) ?? []).filter(item => item.id !== id);
 if (list.length) shown.set(key, list); else shown.delete(key);
 emit();
}
const visible = (entry: Entry) => {
 const node = entry.node();
 return !!node && node.isConnected && !node.closest("[hidden],[inert]");
};
/** 排第一的看得见的那条；都看不见时返回空（各自照常渲染，反正看不见）。 */
const leader = (key: string) => shown.get(key)?.find(visible)?.id ?? "";
/** 测试用。 */
export function resetShownNoticesForTest() {shown.clear(); order = 0; emit();}

export type ErrorNoticeProps = {
 notice: Notice;
 variant?: "inline" | "card" | "toast";
 /** 哪个功能出的错，例如「改画像」「复盘」。 */
 feature?: string;
 /** 数据还在不在，例如「你说的话还在」。 */
 keep?: string;
 /** 主按钮文字，默认按 action 推出；例如「重新发送」。 */
 actionLabel?: string;
 onAction?: () => void;
 onDismiss?: () => void;
 /** 复制时带上的页面名；不给则用框架登记的当前页。 */
 page?: string;
 /** 调用方确实会自动重试时传 true，才显示「稍后会自动恢复」；否则 wait 只说「稍等一会儿再试」。 */
 autoRecover?: boolean;
 /** 在反馈弹窗里自己出错时不再给「问题反馈」入口。 */
 hideFeedback?: boolean;
 /** 没有可点按钮时的下一步，例如「不影响正在进行的陪跑」。不给就按 action 用默认说法。 */
 next?: string;
 /** 不参与「同一原因只出一条」的合并（例如弹窗里的报错，必须就地显示）。 */
 standalone?: boolean;
 /** 说明那一行的 id（给输入框的 aria-describedby 用）。 */
 textId?: string;
 children?: ReactNode;
};

async function copyText(text: string): Promise<boolean> {
 try {await navigator.clipboard.writeText(text); return true;}
 catch {
  // Safari 非安全上下文或权限拒绝时退回到选区复制。
  const active = document.activeElement as HTMLElement | null;
  try {
   const area = document.createElement("textarea");
   area.value = text; area.setAttribute("readonly", ""); area.style.position = "fixed"; area.style.opacity = "0";
   document.body.appendChild(area); area.select();
   const ok = document.execCommand("copy");
   area.remove();
   active?.focus();
   return ok;
  } catch {return false;}
 }
}

export function ErrorNotice({notice, variant = "inline", feature, keep, actionLabel, onAction, onDismiss, page, autoRecover, hideFeedback, next, standalone, textId, children}: ErrorNoticeProps) {
 const id = useId();
 const key = `${notice.code}\u0000${notice.message}`;
 const rank = (onAction ? 2 : 0) + (notice.tone === "action" ? 1 : 0);
 const anchor = useRef<HTMLElement | null>(null);
 useEffect(() => {
  if (standalone) return;
  register(key, {id, rank, order: ++order, node: () => anchor.current});
  return () => unregister(key, id);
 }, [key, id, rank, standalone]);
 const first = useSyncExternalStore(subscribe, () => leader(key), () => "");
 const [copied, setCopied] = useState<"" | "ok" | "fail">("");
 const timer = useRef<number | undefined>(undefined);
 useEffect(() => () => window.clearTimeout(timer.current), []);
 const copy = async () => {
  const ok = await copyText(noticeClipboard(notice, page));
  setCopied(ok ? "ok" : "fail");
  window.clearTimeout(timer.current);
  timer.current = window.setTimeout(() => setCopied(""), 2000);
 };
 const label = actionLabel ?? ACTION_LABEL[notice.action];
 const feedback = useFeedbackAvailable() && !hideFeedback;
 const contact = notice.action === "contact" && !onAction && feedback;
 const reload = notice.action === "refresh" && !onAction;
 const waiting = notice.action === "wait";
 const auto = waiting || notice.autoRetry;
 const hasButton = (!!onAction && !!label) || contact || reload;
 const nextLine = auto ? "" : next ?? (hasButton ? "" : NEXT_STEP[notice.action] ?? "");
 // 另一条一模一样的提示已经在显示：这一条先不出（登记前的第一帧照常显示，避免闪空）。
 if (!standalone && first && first !== id) return <span ref={anchor} style={{display: "none"}} data-notice-merged={notice.code}/>;
 return <div ref={element => {anchor.current = element;}} className={`bb-notice bb-notice-${variant} tone-${notice.tone}`} role={notice.tone === "action" ? "alert" : "status"} data-code={notice.code}>
  <span className="bb-notice-icon" aria-hidden="true">{notice.tone === "action" ? "!" : "…"}</span>
  <div className="bb-notice-body">
   {feature && <strong className="bb-notice-feature">{feature}</strong>}
   <p className="bb-notice-text" id={textId}>{notice.message}{keep && <> {keep}</>}<span className="bb-notice-code">（{notice.code} · {notice.traceId.slice(0, 6)}）</span></p>
   {auto && <p className="bb-notice-next">{autoRecover || notice.autoRetry ? "稍后会自动恢复，不用重复操作。" : "稍等一会儿再试。"}</p>}
   {nextLine && <p className="bb-notice-next">{nextLine}</p>}
   {children}
   <div className="bb-notice-actions">
    {onAction && label && <button type="button" className="bb-notice-btn primary" onClick={onAction}>{label}</button>}
    {reload && <button type="button" className="bb-notice-btn primary" onClick={() => window.location.reload()}>{actionLabel ?? "刷新页面"}</button>}
    {contact && <button type="button" className="bb-notice-btn primary" onClick={openFeedback}>问题反馈</button>}
    <button type="button" className="bb-notice-btn" onClick={() => void copy()}>{copied === "ok" ? "已复制" : copied === "fail" ? "复制没成功，可以截图" : "复制错误信息"}</button>
    {copied === "fail" && feedback && !contact && <button type="button" className="bb-notice-btn" onClick={openFeedback}>问题反馈</button>}
    <span className="bb-sr-only" aria-live="polite">{copied === "ok" ? "错误信息已复制" : copied === "fail" ? "复制没成功" : ""}</span>
    {onDismiss && <button type="button" className="bb-notice-btn ghost" onClick={onDismiss} aria-label="关闭提示">关闭</button>}
   </div>
  </div>
 </div>;
}

/** 便捷入口：直接传错误或后台 failure 对象。 */
export function ErrorNoticeFrom({error, failure, fallback, ...rest}: Omit<ErrorNoticeProps, "notice"> & {error?: unknown; failure?: FailureObject | null; fallback?: string}) {
 // 同一个错误对象只换算一次，避免每次重渲染换一个追踪号。
 const notice = useMemo(() => failure ? noticeFromFailure(failure, {fallback}) : error ? toNotice(error, {fallback}) : null, [error, failure, fallback]);
 return notice ? <ErrorNotice notice={notice} {...rest}/> : null;
}

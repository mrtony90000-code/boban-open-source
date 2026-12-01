/* 公共弹窗外壳：照试看弹窗（TrialGuide 的 Sheet）的做法——
   打开时焦点进弹窗、Tab 在弹窗里循环、Esc 关闭、关闭后焦点回到原来的位置；手机上从底部升起。
   新弹窗一律用它；旧弹窗逐个迁过来。 */
import {useEffect, useRef, type ReactNode, type RefObject} from "react";
import {createPortal} from "react-dom";
import {DesignIcon} from "./design";
import "./dialog.css";

/** 叠开的弹窗：只有最上面那个响应 Esc 和 Tab。 */
type Layer = {box: () => HTMLElement | null; previous: HTMLElement | null};
const stack: Layer[] = [];

const FOCUSABLE = ["button:not(:disabled)", "input:not(:disabled)", "textarea:not(:disabled)", "select:not(:disabled)", "a[href]", "summary", "[tabindex='0']"].map(item => `${item}:not([tabindex='-1'])`).join(", ");

export type ModalFocusOptions = {
 /** 打开后先聚焦的元素选择器；默认聚焦弹窗本身。 */
 initialFocus?: string;
 /** false：Esc 不关（例如发送中）。可以每次渲染传新值。 */
 escape?: boolean;
};

/** 模态弹层的键盘规矩（E8 / UX-21）：打开时焦点进来、Tab 在里面循环、Esc 关闭（只有最上面那个响应）、
   关闭后焦点回到打开它的地方。焦点掉到弹层外（例如刚点的按钮变成不可点）时，下一次 Tab 回到弹层里。
   公共弹窗外壳和手机「我的」、离开提醒、试看弹层、页面说明弹窗都用它。 */
export function useModalFocus(box: RefObject<HTMLElement | null>, onClose: () => void, {initialFocus, escape = true}: ModalFocusOptions = {}) {
 const close = useRef(onClose); close.current = onClose;
 const canEscape = useRef(escape); canEscape.current = escape;
 useEffect(() => {
  const previous = document.activeElement as HTMLElement | null;
  // 从另一个弹窗里的按钮打开的（例如连着两个确认框）：那个弹窗关掉后按钮就没了，关这个时退回它的来处。
  const outer = stack.find(layer => previous && layer.box()?.contains(previous));
  const token: Layer = {box: () => box.current, previous};
  stack.push(token);
  const first = initialFocus ? box.current?.querySelector<HTMLElement>(initialFocus) : null;
  (first ?? box.current)?.focus();
  const onKey = (event: KeyboardEvent) => {
   if (stack[stack.length - 1] !== token) return;
   if (event.key === "Escape") {event.stopPropagation(); if (canEscape.current) close.current(); return;}
   if (event.key !== "Tab" || !box.current) return;
   const items = Array.from(box.current.querySelectorAll<HTMLElement>(FOCUSABLE));
   if (!items.length) {event.preventDefault(); return;}
   const head = items[0], tail = items[items.length - 1], active = document.activeElement;
   if (!box.current.contains(active)) {event.preventDefault(); head.focus(); return;}
   if (event.shiftKey && (active === head || active === box.current)) {event.preventDefault(); tail.focus();}
   else if (!event.shiftKey && active === tail) {event.preventDefault(); head.focus();}
  };
  document.addEventListener("keydown", onKey, true);
  return () => {
   stack.splice(stack.indexOf(token), 1); document.removeEventListener("keydown", onKey, true);
   // 焦点已经在别的弹窗里（下一个弹窗先打开了）就不抢回来。
   const active = document.activeElement, own = box.current;
   if (active && active !== document.body && !(own && own.contains(active))) return;
   const target = previous && previous !== document.body && previous.isConnected ? previous : outer?.previous;
   // A2：还焦点时不让浏览器把页面滚到焦点处（曾把首页主卡横向滚出 90px）。进入时照常滚，弹层里的输入框要看得见。
   if (target && target !== document.body && target.isConnected) target.focus?.({preventScroll: true});
  };
 }, []);
}

export type DialogShellProps = {
 /** 读屏念的弹窗名；没有可见标题时必填。 */
 label: string;
 onClose: () => void;
 children: ReactNode;
 size?: "small" | "medium" | "large";
 /** 点遮罩不关（有没提交的输入时用）。 */
 keepOnBackdrop?: boolean;
 /** 不显示右上角的关闭按钮（例如确认弹窗，用底部按钮关）。 */
 hideClose?: boolean;
 role?: "dialog" | "alertdialog";
 /** 打开后先聚焦的元素选择器；默认聚焦弹窗本身。 */
 initialFocus?: string;
 /** 读屏在弹窗名之后念的说明（元素 id）。 */
 describedBy?: string;
 className?: string;
};

export function DialogShell({label, onClose, children, size = "medium", keepOnBackdrop, hideClose, role = "dialog", initialFocus, describedBy, className}: DialogShellProps) {
 const box = useRef<HTMLElement>(null);
 useModalFocus(box, onClose, {initialFocus});
 return createPortal(<div className="bb-dialog-backdrop" onClick={keepOnBackdrop ? undefined : onClose}>
  <section ref={box} tabIndex={-1} className={`bb-dialog bb-dialog-${size}${className ? ` ${className}` : ""}`} role={role} aria-modal="true" aria-label={label} aria-describedby={describedBy} onClick={event => event.stopPropagation()}>
   {!hideClose && <button type="button" className="bb-dialog-x" aria-label="关闭" onClick={onClose}><DesignIcon name="x"/></button>}
   {children}
  </section>
 </div>, document.body);
}

/** 页面里已有样式的弹层（例如「当前数据接入范围」）：外观不变，只补上 useModalFocus 的键盘规矩。 */
export function ModalSection({label, onClose, className, children, escape, initialFocus}: {label: string; onClose: () => void; className?: string; children: ReactNode; escape?: boolean; initialFocus?: string}) {
 const box = useRef<HTMLElement>(null);
 useModalFocus(box, onClose, {escape, initialFocus});
 return <section ref={box} tabIndex={-1} className={className} role="dialog" aria-modal="true" aria-label={label} onClick={event => event.stopPropagation()}>{children}</section>;
}

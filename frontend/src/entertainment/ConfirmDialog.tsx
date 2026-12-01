/* 通用确认弹窗：替换浏览器自带的确认框。
   按钮写动作本身（「删掉试看账号 / 先不删」），不写「确定 / 取消」；默认焦点在「不做」那一边，
   危险操作的确认按钮是红色。外壳用公共弹窗 DialogShell（圈住焦点、Esc 关闭、关后焦点回位）。
   用法：if (!(await askConfirm({...}))) return; —— 不需要在页面上预先挂载什么。 */
import {useId, type ReactNode} from "react";
import {createRoot} from "react-dom/client";
import {flushSync} from "react-dom";
import {DialogShell} from "./DialogShell";

export type ConfirmOptions = {
 title: string;
 body?: ReactNode;
 /** 确认按钮：写动作本身，例如「切换并停止陪跑」。 */
 confirmLabel: string;
 /** 取消按钮：例如「留在这一场」。 */
 cancelLabel: string;
 /** 会删东西或停掉进行中的事：确认按钮用红色。 */
 danger?: boolean;
};

export function ConfirmDialog({title, body, confirmLabel, cancelLabel, danger, onChoose}: ConfirmOptions & {onChoose: (ok: boolean) => void}) {
 const id = useId();
 return <DialogShell label={title} onClose={() => onChoose(false)} size="small" role="alertdialog" hideClose initialFocus=".bb-confirm-cancel" describedBy={body ? `${id}-d` : undefined}>
  <h2 className="bb-dialog-title" id={`${id}-t`}>{title}</h2>
  {body && <div className="bb-dialog-lead" id={`${id}-d`}>{body}</div>}
  <div className="bb-dialog-actions">
   <button type="button" className="btn btn-outline bb-confirm-cancel" onClick={() => onChoose(false)}>{cancelLabel}</button>
   <button type="button" className={`btn ${danger ? "btn-danger" : "btn-primary"} bb-confirm-ok`} onClick={() => onChoose(true)}>{confirmLabel}</button>
  </div>
 </DialogShell>;
}

let open: Promise<boolean> | null = null;

/** 弹出确认框，主播选了确认返回 true。同一时间只开一个；再次调用时直接按「不做」处理。 */
export function askConfirm(options: ConfirmOptions): Promise<boolean> {
 if (open) return Promise.resolve(false);
 const host = document.createElement("div");
 document.body.appendChild(host);
 const root = createRoot(host);
 open = new Promise<boolean>(resolve => {
  let done = false;
  const choose = (ok: boolean) => {
   if (done) return;
   done = true; open = null;
   resolve(ok);
   // 事件处理完再卸载（弹窗外壳在卸载时把焦点还给原来的按钮）。
   window.setTimeout(() => {root.unmount(); host.remove();}, 0);
  };
  flushSync(() => root.render(<ConfirmDialog {...options} onChoose={choose}/>));
 });
 return open;
}

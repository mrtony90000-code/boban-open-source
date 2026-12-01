import {useRef} from "react";
import {useModalFocus} from "./DialogShell";

export type LeaveChoice = "save" | "discard" | "stay";

/** 离开前的未保存提醒（第四批 F 线 B1）：页面内弹窗，写明是哪一项没保存；不用 window.confirm。 */
export function LeaveDialog({items, action, canSave, saving, onChoose}: {items: string[]; action: string; canSave: boolean; saving?: boolean; onChoose: (choice: LeaveChoice) => void}) {
 const dialog = useRef<HTMLElement | null>(null);
 // E8 / UX-21：焦点先落在第一个按钮，Tab 圈在弹窗里；保存中 Esc 不关。
 useModalFocus(dialog, () => onChoose("stay"), {initialFocus: "button", escape: !saving});
 return <div className="backdrop leave-backdrop" onClick={() => !saving && onChoose("stay")}>
  <section ref={dialog} className="modal leave-dialog" role="alertdialog" aria-modal="true" aria-labelledby="leave-title" aria-describedby="leave-body" tabIndex={-1} onClick={event => event.stopPropagation()}>
   <h2 id="leave-title">还有没保存的修改</h2>
   <div id="leave-body"><p>{action}前，以下内容还没保存：</p><ul>{items.map(item => <li key={item}>{item}</li>)}</ul></div>
   <div className="leave-actions">
    {canSave && <button type="button" className="btn btn-primary" disabled={saving} onClick={() => onChoose("save")}>{saving ? "正在保存…" : "保存并离开"}</button>}
    <button type="button" className="btn btn-outline" disabled={saving} onClick={() => onChoose("discard")}>放弃并离开</button>
    <button type="button" className="btn btn-ghost" disabled={saving} onClick={() => onChoose("stay")}>留在这里</button>
   </div>
  </section>
 </div>;
}

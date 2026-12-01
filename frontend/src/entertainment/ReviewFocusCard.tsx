import {useState} from "react";

type Focus = {id: string; text: string};

/** 播前准备页顶部固定显示「来自上场复盘」（第四批 F 线 B1 / Q-12）：每条可改、可删，保存到本场计划。 */
export function ReviewFocusCard({focuses, busy, onSave}: {focuses: Focus[]; busy: boolean; onSave: (next: Focus[]) => Promise<boolean>}) {
 const [editing, setEditing] = useState<string>(), [draft, setDraft] = useState("");
 const save = async (next: Focus[]) => {if (await onSave(next)) setEditing(undefined);};
 return <section className="card review-focus-card" aria-labelledby="review-focus-title">
  <h2 id="review-focus-title" className="card-title">来自上场复盘 · {focuses.length} 条重点</h2>
  <p className="hint">这些是你从复盘里带进下一场的重点，AI 出方案和陪跑时会参考。可以改，也可以删掉。</p>
  <ol className="review-focus-list">{focuses.map(item => <li key={item.id}>
   {editing === item.id ? <form onSubmit={event => {event.preventDefault(); if (draft.trim()) void save(focuses.map(focus => focus.id === item.id ? {...focus, text: draft.trim()} : focus));}}>
    <label className="sr-only" htmlFor={`focus-${item.id}`}>修改这条重点</label>
    <textarea id={`focus-${item.id}`} className="input" rows={2} maxLength={1200} value={draft} disabled={busy} onChange={event => setDraft(event.target.value)}/>
    <div className="review-focus-actions"><button type="submit" className="btn btn-primary btn-sm" disabled={busy || !draft.trim()}>保存</button><button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => setEditing(undefined)}>取消</button></div>
   </form> : <>
    <span>{item.text}</span>
    <span className="review-focus-actions">
     <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => {setEditing(item.id); setDraft(item.text);}}>修改</button>
     <button type="button" className="btn btn-ghost btn-sm" disabled={busy} aria-label={`删除：${item.text}`} onClick={() => void save(focuses.filter(focus => focus.id !== item.id))}>删除</button>
    </span>
   </>}
  </li>)}</ol>
 </section>;
}

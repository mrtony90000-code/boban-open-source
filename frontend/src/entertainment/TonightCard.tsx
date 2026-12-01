/* 今晚卡 (chose design A): tonight's plan on one card instead of a
   question-by-question chat.
   - Prefilled from the last confirmed plan and the portrait, each value marked with its source.
   - 状态 / PK / 连麦 / 福袋 change every night: never carried over, flagged until tapped.
   - One row = one question; follow-up rows open on the page as the streamer taps (no AI wait).
   - "说一句": the AI splits a sentence into the card (relevance-checked on the server).
   - 「就这样，出方案」: what nobody touched uses the defaults written under the button.
   Taps are kept locally at once and saved in the background, several at a time. */
import {useEffect, useRef, useState} from "react";
import {Icon} from "./design";
import {publicText} from "./publicWording";
import type {CardRow, OpsSession} from "./prelive-ops-types";
import "./prelive-tonight.css";

type Slots = Record<string, string | null>;

// Starts like the server's prelive_ops NEGATIVE (plus the card's own "no" options).
const LONELY = /^(?:没有|没|不发|不|无|都没有|没有特别的|就自己上|暂时没|今天没|今天不|没什么)/;
// Same words as the server's prelive_ops UNDECIDED_VALUE / SAID_YES / EITHER_WAY.
const UNDECIDED = /还没定|没定|待定|不确定|不知道|没想好|看情况|再说|还在商量|未提/;
const SAID_YES = /^有(?!点|些|一点)|(?<!没)有PK|(?<!没)有pk|有连麦|有嘉宾|发福袋|要发|跟.{1,6}(?:PK|pk|打|连麦)|约了|约好/;
const EITHER_WAY = /(?:有没有|要不要|会不会|是不是|是否|打不打|连不连|发不发)[^，,。；;！!]*/g;
export const SAMPLES = ["今晚10点和小雨PK，输了做俯卧撑", "有点累，播两个小时就下", "中段发个福袋，老周今天会来"];

const items = (value: string | null | undefined) => String(value || "").split(/[、,，]/).map(v => v.trim()).filter(Boolean);
/** A real "yes": not a "no", not all "还没定" (same rule as the server's positive()):
    "有PK，时间还没定" is a yes, "还没定" / "今晚未提" is not. */
export function yes(value: string | null | undefined) {
 const text = String(value || "").trim();
 if (!text || LONELY.test(text)) return false;
 return !UNDECIDED.test(text) || SAID_YES.test(text.replace(EITHER_WAY, ""));
}
/** Whether a follow-up row shows (same rule as the server's row_open()). */
export function rowOpen(row: CardRow, slots: Slots) {
 const cond = row.show_if;
 if (!cond) return true;
 if (cond === "talents") return !!String(slots.talents || "").trim() && !LONELY.test(String(slots.talents));
 if (cond === "pk_not_random") return yes(slots.pk) && !String(slots.pk_opponent || "").includes("随机匹配");
 return yes(slots[cond]);
}
/** 「PK 或连麦」 shows what the pk / guests slots say. */
export function activityChosen(slots: Slots) {
 const pk = String(slots.pk || ""), guests = String(slots.guests || "");
 const chosen: string[] = [];
 if (yes(pk)) chosen.push("有PK");
 if (yes(guests)) chosen.push("有连麦/嘉宾");
 if (!chosen.length && UNDECIDED.test(pk) && UNDECIDED.test(guests)) chosen.push("还没定");
 else if (!chosen.length && pk && guests) chosen.push("没有");
 return chosen;
}
/** "还是小雨" (last show's opponent, offered) and "小雨" are the same pick. */
const bare = (option: string) => option.replace(/^还是/, "");
const SOURCE_TEXT: Record<string, string> = {"上一场": "按上一场", "画像": "按画像", "刚听到": "刚听你说的", "默认": "按默认"};
/** Rows that close when their parent is not a yes (the server drops their values the same way). */
const CHILDREN: Record<string, string[]> = {pk: ["pk_opponent", "pk_time", "pk_stakes", "pk_backers"], guests: ["guest_who", "guest_time"], giveaway: ["giveaway_time"]};
const MAX_SAVE_TRIES = 3;
/** A multi-pick item that rules out the others: the row's own "没有…" option, or a plain "no"
    the server wrote (not a typed "不聊前任" / "别聊收入", which are ordinary items). */
const exclusive = (row: CardRow, value: string) => (row.options.includes(value) && LONELY.test(value)) || /^(?:没有|无|都没有|没什么)/.test(value);

export function TonightCard({session, rows, defaultNotes, busy, onSave, onHear, onGenerate, voice, text, via, setText, micOff, micWhy}: {
 session: OpsSession;
 rows: CardRow[];
 defaultNotes: Record<string, string>;
 busy: string;
 /** saves the taps not yet on the server (several slots at once) */
 onSave: (slots: Slots) => Promise<unknown>;
 onHear: (pending: Slots, words: string, via: "text" | "voice") => Promise<unknown>;
 onGenerate: (pending: Slots) => Promise<unknown>;
 voice: {state: string; start: () => void; stop: () => void};
 text: string;
 /** "voice" when the words in the box came from 按住说 */
 via: "text" | "voice";
 setText: (value: string) => void;
 micOff: boolean;
 micWhy?: string;
}) {
 const [draft, setDraft] = useState<Slots>(session.slots);
 const [more, setMore] = useState(false);
 const [typing, setTyping] = useState<string | null>(null), [typed, setTyped] = useState("");
 const pending = useRef<Slots>({});
 const failures = useRef(0);
 const [unsaved, setUnsaved] = useState(false);
 const sources = session.card_sources || {}, hints = session.card_hints || {};
 // The server is the truth for every slot that has no tap waiting to be saved.
 useEffect(() => {
  setDraft(current => {
   const next = {...session.slots};
   for (const [slot, value] of Object.entries(pending.current)) next[slot] = value;
   return JSON.stringify(next) === JSON.stringify(current) ? current : next;
  });
  if (session.last_heard?.some(slot => rows.find(r => r.slot === slot)?.group === "more")) setMore(true);
 }, [session.id, session.version]);
 // Taps are saved shortly after, a few at a time; never two saves at once. A failed save
 // keeps them waiting and tries again later (backing off, a few times; the next tap, 说一句
 // or 出方案 sends them too).
 useEffect(() => {
  if (busy || !Object.keys(pending.current).length || failures.current >= MAX_SAVE_TRIES) return;
  const timer = window.setTimeout(() => {
   const batch = take();
   void onSave(batch).then(ok => sent(batch, ok));
  }, 350 * 2 ** failures.current);
  return () => window.clearTimeout(timer);
 });
 /** The taps waiting to be saved; they stay waiting until a call that carries them succeeds. */
 const take = () => ({...pending.current});
 function sent(batch: Slots, ok: unknown) {
  if (ok === false) {failures.current += 1; if (failures.current >= MAX_SAVE_TRIES) setUnsaved(true); return;}
  failures.current = 0; setUnsaved(false);
  const left = {...pending.current};
  for (const [slot, value] of Object.entries(batch)) if (left[slot] === value) delete left[slot];
  pending.current = left;
 }

 function set(slot: string, value: string | null) {
  const changes: Slots = {[slot]: value};
  // a closed row's picks must not ride along (or come back when the row opens again)
  if (CHILDREN[slot] && !yes(value)) for (const child of CHILDREN[slot]) if (draft[child]) changes[child] = null;
  if (slot === "pk_opponent" && String(value || "").includes("随机匹配") && draft.pk_stakes) changes.pk_stakes = null;
  failures.current = 0; setUnsaved(false);
  pending.current = {...pending.current, ...changes};
  setDraft(current => ({...current, ...changes}));
 }
 function tap(row: CardRow, option: string) {
  if (row.writes) return tapWrites(row, option);
  const now = items(draft[row.slot]);
  if (!row.multi) return set(row.slot, now[0] === option && now.length === 1 ? null : option);
  if (now.includes(option)) return set(row.slot, now.filter(v => v !== option).join("、") || null);
  const kept = exclusive(row, option) ? [] : now.filter(v => !exclusive(row, v));
  set(row.slot, [...kept, option].join("、"));
 }
 /** 「PK 或连麦」: "没有" / "还没定" set both; 有PK / 有连麦 toggle their own slot. */
 function tapWrites(row: CardRow, option: string) {
  const writes = row.writes?.[option] || {};
  const on = activityChosen(draft).includes(option);
  if (option === "有PK" || option === "有连麦/嘉宾") {
   const [slot, value] = Object.entries(writes)[0];
   if (on) return set(slot, null);
   set(slot, value);
   const other = slot === "pk" ? "guests" : "pk";
   if (UNDECIDED.test(String(draft[other] || ""))) set(other, null);
   return;
  }
  for (const [slot, value] of Object.entries(writes)) set(slot, on ? null : value);
 }
 function addTyped(row: CardRow) {
  const word = typed.trim();
  setTyping(null); setTyped("");
  if (!word) return;
  if (!row.multi) return set(row.slot, word);
  const now = items(draft[row.slot]).filter(v => !exclusive(row, v));
  if (!now.includes(word)) set(row.slot, [...now, word].join("、"));
 }

 const visible = rows.filter(row => rowOpen(row, draft));
 const main = visible.filter(row => row.group === "main"), extra = visible.filter(row => row.group === "more");
 const openNightly = main.filter(row => row.changes && !(row.writes ? activityChosen(draft).length : String(draft[row.slot] || "").trim()));
 const defaults = Object.entries(defaultNotes).filter(([slot]) => !String(draft[slot] || "").trim() && !(slot === "duration_minutes" && draft.end_time)).map(([, note]) => note);
 const heardMessages = session.messages.filter(m => m.role === "assistant").slice(-2);
 const generating = busy === "generate", hearing = busy === "hear";
 const prefilled = Object.values(sources).filter(s => s === "上一场" || s === "画像").length;
 const hasLast = Object.values(sources).includes("上一场");

 const rowView = (row: CardRow) => {
  const chosen = row.writes ? activityChosen(draft) : items(draft[row.slot]);
  const hinted = hints[row.slot] || [];
  const options = [...new Set([...hinted, ...row.options, ...chosen.filter(value => !hinted.some(hint => bare(hint) === value))])];
  const open = row.changes && !chosen.length;
  const source = row.writes ? Object.keys(Object.assign({}, ...Object.values(row.writes))).map(slot => sources[slot]).find(Boolean) : sources[row.slot];
  const sub = !!row.show_if;
  return <div key={row.slot} className={`tc-row${sub ? " sub" : ""}${open ? " open" : ""}${source === "刚听到" ? " heard" : ""}`} data-row={row.slot}>
   <div className="tc-label">
    <b id={`tc-${row.slot}`}>{row.label}</b>
    {row.multi && <small>可多选</small>}
    {row.optional && <small>可不填</small>}
    {open && <em className="tc-flag">每场会变 · 点一下</em>}
    {source && <em className={`tc-src${source === "刚听到" ? " heard" : ""}`}>{SOURCE_TEXT[source]}</em>}
   </div>
   <div className="tc-chips" role="group" aria-labelledby={`tc-${row.slot}`}>
    {options.map(option => {
     const on = chosen.includes(option) || (hinted.includes(option) && chosen.includes(bare(option)));
     return <button key={option} type="button" className={`tc-chip${on ? " on" : ""}`} aria-pressed={on} disabled={generating} onClick={() => tap(row, hinted.includes(option) ? bare(option) : option)}>{on && <Icon name="check"/>}{option}</button>;
    })}
    {row.custom && (typing === row.slot
     ? <form className="tc-type" onSubmit={event => {event.preventDefault(); addTyped(row);}}>
       <input autoFocus aria-label={`${row.label}：自己写`} value={typed} maxLength={40} placeholder={row.custom.replace(/…$/, "")} onChange={event => setTyped(event.target.value)} onBlur={() => addTyped(row)}/>
       <button type="submit" className="btn btn-primary btn-sm">好</button>
      </form>
     : <button type="button" className="tc-chip ghost" disabled={generating} onClick={() => {setTyping(row.slot); setTyped("");}}>{row.custom}</button>)}
   </div>
  </div>;
 };

 return <div className="tc-wrap">
  <section className="card tc-card" aria-label="播前准备">
   <header className="tc-head">
    <h2>今晚怎么播？</h2>
    <p>{hasLast
     ? `按上一场和你的画像先填好了 ${prefilled} 项。没变化的不用管，有变化点一下就改。`
     : `${prefilled ? `按你的画像先填好了 ${prefilled} 项，` : ""}点几下把今晚定下来。不确定的可以先不点：出方案时按底部写的默认值，没有默认值的标「待定」。`}</p>
   </header>
   {main.map(rowView)}
   <button type="button" className="tc-more" aria-expanded={more} onClick={() => setMore(!more)}>{more ? "收起" : "更多（可不填）：重点接待、不想聊的话题"}{!more && extra.some(row => items(draft[row.slot]).length) ? <small> · 已填</small> : null}</button>
   {more && extra.map(rowView)}
   <p className="tc-auto-note">来不及填也没关系：直接点「开始陪跑」，播伴AI会按这张卡自动出今晚方案，不用你操作。</p>
  </section>

  <aside className="tc-side">
   <section className="card tc-ai" aria-label="播伴AI助理">
    <div className="tc-ai-who"><span className="bot"><Icon name="robot"/></span><div><b>播伴AI助理</b><small>开播前在线</small></div></div>
    <div className="tc-say-log" role="log" aria-live="polite">
     {heardMessages.map(m => <p key={m.id} className={`tc-bubble${m.heard?.length ? " heard" : ""}`}>{publicText(m.text, m.heard?.length ? "记下啦，已经填进卡片。" : "这句我没听出今晚的安排，可以直接在卡片上点。")}</p>)}
     {hearing && <p className="tc-bubble wait" role="status">正在听懂你说的…</p>}
    </div>
    <form className="tc-say" autoComplete="off" onSubmit={event => {event.preventDefault(); const words = text.trim(); if (words && !busy) {const batch = take(); void onHear(batch, words, via).then(ok => sent(batch, ok));}}}>
     <button type="button" className={`btn btn-outline tc-mic${voice.state === "recording" ? " down" : ""}`} disabled={micOff} title={micWhy} aria-describedby={micOff && micWhy ? "tc-mic-why" : undefined}
      onPointerDown={event => {event.preventDefault(); if (!micOff) voice.start();}} onPointerUp={voice.stop} onPointerLeave={voice.stop} onPointerCancel={voice.stop}
      onKeyDown={event => {if (event.key === " " && !event.repeat && !micOff) {event.preventDefault(); void voice.start();}}} onKeyUp={event => {if (event.key === " ") voice.stop();}} onBlur={() => {if (voice.state === "recording") voice.stop();}}>
      <Icon name="mic"/>{voice.state === "recording" ? "松开结束" : busy === "voice" ? "识别中…" : "按住说"}</button>
     <input aria-label="说一句今晚的安排" placeholder="比如：今晚10点和小雨PK，输了做俯卧撑" value={text} maxLength={500} disabled={generating} onChange={event => setText(event.target.value)}/>
     <button type="submit" className="btn btn-primary btn-sm" disabled={!text.trim() || !!busy}>填进去</button>
    </form>
    {/* F5（UX-27）：「按住说」置灰的原因写在旁边，手机和键盘用户也能看到。 */}
    {micOff && micWhy && <small id="tc-mic-why" className="disabled-why">{micWhy}</small>}
    <div className="tc-samples" aria-label="可以这样说">{SAMPLES.map(sample => <button key={sample} type="button" disabled={!!busy} onClick={() => setText(sample)}>{sample}</button>)}</div>
   </section>
  </aside>

  <footer className="tc-bar">
   <div className="tc-bar-note">
    {/* 出方案时按钮旁写要等多久。 */}
    {generating && <b role="status">正在出方案，大约十几秒，出完自动同步到陪跑。</b>}
    {unsaved && <b role="status">刚点的还没保存上，再点一下或出方案时会一起带上。</b>}
    {openNightly.length > 0 && <b>还有 {openNightly.length} 项每场会变的没点：{openNightly.map(row => row.label).join("、")}。</b>}
    {defaults.length ? <>没点的按默认：{defaults.join("、")}</> : <>都选好了，出方案大约十几秒</>}
    <small>来不及填也没关系：直接点「开始陪跑」，播伴AI会按这张卡自动出今晚方案，不用你操作。</small>
   </div>
   <button type="button" className="btn btn-primary btn-lg" disabled={!!busy || !session.can_generate} onClick={() => {const batch = take(); void onGenerate(batch).then(ok => sent(batch, ok));}}>{generating ? "正在出方案…" : <>就这样，出方案 <Icon name="arrow"/></>}</button>
  </footer>
 </div>;
}

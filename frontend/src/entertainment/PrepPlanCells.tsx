/* G6（PM-PROPOSAL-R2 5.2，设计原则「播前准备边聊边成形，不用手动保存」）：「今晚方案」五个格子。
   格子本身就是清单：没聊的是灰色虚线，聊好了白底绿勾；聊完一件事，对应格子亮 1.2 秒。
   节奏表等前四项聊完、方案出来后才排出来，不先摆一张空表。每一条记下的内容点一下就能改。 */
import {useEffect, useId, useRef, useState} from "react";
import {Icon} from "./design";
import type {OpsSession, SessionPlan} from "./prelive-ops-types";
import "./prep-plan.css";
import {usePhone} from "./usePhone";

/* P-2：格子有内容就打勾、计数加 1；还缺的追问照旧列在助理那边的「还差」里。
   右栏进度条和这里用同一套名字（CELLS 的 title），不再另起「状态 / 内容 / 活动」。 */
type Cell = {key: string; title: string; slots: [string, string][]; covers: string[]};
const FOCUS_SLOTS: [string, string][] = [["talents", "才艺/节目"], ["highlights", "具体歌/话题"], ["new_content", "新内容"], ["topics", "话题"], ["pk", "PK"], ["pk_opponent", "PK 对手"], ["pk_time", "PK 时间"], ["pk_stakes", "惩罚/福利"], ["pk_backers", "助阵"], ["guests", "连麦/嘉宾"], ["guest_who", "嘉宾"], ["guest_time", "嘉宾时间"], ["giveaway", "福袋/福利"], ["giveaway_time", "福袋时间"], ["goal", "目标"]];
export const CELLS: Cell[] = [
 {key: "state", title: "今天状态", slots: [["mood", "心情"], ["body", "身体"], ["worries", "烦心事"]], covers: ["mood", "body", "worries"]},
 {key: "time", title: "开播和时长", slots: [["start_time", "开播"], ["duration_minutes", "时长"], ["end_time", "下播"]], covers: ["start_time", "duration_minutes", "end_time"]},
 {key: "focus", title: "今晚重点", slots: FOCUS_SLOTS, covers: [...FOCUS_SLOTS.map(([slot]) => slot), "activity_confirm"]},
 {key: "people", title: "观众和雷区", slots: [["key_users", "重点接待"], ["taboos", "别碰的话题"]], covers: ["key_users", "taboos"]},
];
/** 这一格聊到了：有任何一项内容；`answering` 是主播刚回答、还在等助理回复的那一项（先打勾）。 */
export function cellDone(cell: Cell, session: OpsSession, answering?: string | null) {
 return cell.slots.some(([slot]) => session.slots[slot]) || (!!answering && cell.covers.includes(answering));
}
/** 正在问的那一项属于哪个格子（含「确认今天没有活动」这类追问）。 */
export const SLOT_CELL: Record<string, string> = Object.fromEntries(CELLS.flatMap(cell => cell.covers.map(slot => [slot, cell.key])));
export const RHYTHM_TITLE = "节奏表";
/** 五格（四格 + 节奏表）的名字，右栏进度条照用。 */
export const CELL_NAMES: {key: string; title: string}[] = [...CELLS.map(({key, title}) => ({key, title})), {key: "rhythm", title: RHYTHM_TITLE}];
export const CELL_TOTAL = CELLS.length + 1;

/** 180 → 「3 小时」，150 → 「2 小时 30 分钟」（和后端 length_text 一样）。 */
export function lengthText(minutes: number) {
 const hours = Math.floor(minutes / 60), rest = minutes % 60;
 return hours ? `${hours} 小时${rest ? ` ${rest} 分钟` : ""}` : `${rest} 分钟`;
}

export function slotText(slot: string, value: string) {
 const text = String(value).trim();
 if (slot === "duration_minutes" && /^\d+$/.test(text)) {
  const minutes = Number(text);
  return minutes >= 60 && minutes % 30 === 0 ? `${minutes / 60} 小时` : `${minutes} 分钟`;
 }
 return text;
}
function clock(start: number | null | undefined, minutes: number) {
 if (start == null) return `第${minutes}分钟`;
 const value = (start + minutes) % (24 * 60);
 return `${Math.floor(value / 60)}:${String(value % 60).padStart(2, "0")}`;
}

/** 已聊好的格子（节奏表要等方案出来才算），右栏进度和左边格子共用。 */
export function doneCellKeys(session: OpsSession | null, answering?: string | null) {
 if (!session) return [];
 return [...CELLS.filter(cell => cellDone(cell, session, answering)).map(cell => cell.key), ...(session.plan ? ["rhythm"] : [])];
}
export function cellsDone(session: OpsSession | null, answering?: string | null) {
 return doneCellKeys(session, answering).length;
}

/** 五段进度点一下，跳到「今晚方案」里对应那一项（PrepPlanCells 收到后在手机上先展开）。 */
export const PREP_JUMP_EVENT = "boban:prep-jump";
export const cellAnchor = (key: string) => `prep-cell-${key}`;
export function jumpToCell(key: string) {window.dispatchEvent(new CustomEvent(PREP_JUMP_EVENT, {detail: key}));}

export function PrepPlanCells({session, plan, busy, editable, where, generating, onEdit, onGenerate, waitingPortrait = false, answering}: {
 session: OpsSession | null; plan: SessionPlan | null; busy: boolean; editable: boolean; where: string; generating: boolean;
 /** 主播刚回答、助理还没回的那一项：对应格子先打勾（P-2：1 秒内）。 */
 answering?: string | null;
 /** 画像还没生成好：格子里说等画像，不叫主播「跟助理说一句」。 */
 waitingPortrait?: boolean;
 onEdit: (slot: string, value: string) => void; onGenerate?: () => void;
}) {
 const [editing, setEditing] = useState(""), [value, setValue] = useState("");
 // （mobile-fit 后续）：手机上对话在上面，五项清单默认收进「看今晚方案」入口，点开再看/改；电脑不变。
 const phone = usePhone(), [planOpen, setPlanOpen] = useState(false), folded = phone && !planOpen, cellsId = useId();
 const [jump, setJump] = useState<{key: string; n: number} | null>(null);
 useEffect(() => {
  const onJump = (event: Event) => {const key = (event as CustomEvent<string>).detail; setPlanOpen(true); setJump(last => ({key, n: (last?.n || 0) + 1}));};
  window.addEventListener(PREP_JUMP_EVENT, onJump);
  return () => window.removeEventListener(PREP_JUMP_EVENT, onJump);
 }, []);
 // 展开后再滚：目标格子带 scroll-margin-top，停下时不被顶栏盖住。
 useEffect(() => {if (jump) document.getElementById(cellAnchor(jump.key))?.scrollIntoView?.({behavior: "smooth", block: "start"});}, [jump]);
 // 聊完一件事，对应格子亮一下（1.2 秒）。第一次读到的状态不算「刚聊完」。
 const [flash, setFlash] = useState<ReadonlySet<string>>(() => new Set());
 const seen = useRef<{id: string; keys: Set<string>} | null>(null), timer = useRef(0);
 useEffect(() => () => window.clearTimeout(timer.current), []);
 const doneKeys = [...CELLS.filter(cell => session && cellDone(cell, session, answering)).map(cell => cell.key), ...(plan ? ["rhythm"] : [])];
 const doneKey = doneKeys.join(",");
 useEffect(() => {
  // 第一次读到某一场（包括先空、后读到别处聊了一半的会话）只作起点，不亮。
  const now = new Set(doneKeys), before = seen.current, id = session?.id || "";
  seen.current = {id, keys: now};
  // 刚亮起又变回没聊好：那一格立刻不亮。
  setFlash(current => [...current].every(key => now.has(key)) ? current : new Set([...current].filter(key => now.has(key))));
  if (!before || !id || before.id !== id) return;
  const fresh = new Set([...now].filter(key => !before.keys.has(key)));
  if (!fresh.size) return;
  // 定时器放在 ref 里：紧接着再变一次也不会把清除弄丢。
  window.clearTimeout(timer.current);
  setFlash(fresh);
  timer.current = window.setTimeout(() => setFlash(new Set()), 1200);
 }, [doneKey, session?.id]);

 const asking = session?.status === "chatting" ? SLOT_CELL[session.asking_slot || ""] : undefined;
 const count = doneKeys.length;
 const remaining0 = (session?.progress.remaining ?? 1) === 0;
 const fourDone = !!session && remaining0 && CELLS.every(cell => cellDone(cell, session));
 const remaining = session?.progress.remaining ?? 0;
 // 宽屏助理在右边，窄屏在方案下面（K9 说法保留：「在右边跟助理说一句就行」）。
 const hint = waitingPortrait ? <>主播画像生成后就能开始聊</> : where === "右边" ? <><span className="ops-where-wide">在右边</span><span className="ops-where-narrow">在下面</span>跟助理说一句就行</> : <>在{where}跟助理说一句就行</>;
 const start = session?.start_clock_minutes;

 return <section className="card prep-plan" aria-label="今晚方案" data-folded={phone ? String(folded) : undefined}>
  <div className="prep-plan-head"><h2>今晚方案</h2><span role="status">已聊好 {count} / {CELL_TOTAL} · 不聊完也能直接去陪跑</span>
   {phone && <button type="button" className="btn btn-outline btn-sm prep-plan-toggle" aria-expanded={planOpen} aria-controls={cellsId} onClick={() => setPlanOpen(value => !value)}>{planOpen ? "收起方案" : "看今晚方案"}</button>}
   {/* 窄屏助理在方案下面：给一个直接跳过去的按钮（宽屏隐藏）。 */}
   {where === "右边" && <button type="button" className="btn btn-outline btn-sm prep-jump" onClick={() => {const chat = document.querySelector<HTMLElement>(".ops-prep .ops-chat"); chat?.scrollIntoView({behavior: "smooth", block: "start"}); chat?.querySelector<HTMLElement>(".ops-compose textarea:not(:disabled), .ops-compose input:not(:disabled), .ops-start .go, .ops-quick button")?.focus({preventScroll: true});}}>去跟助理聊 <Icon name="arrow"/></button>}
  </div>
  <ol className="prep-cells" id={phone ? cellsId : undefined} hidden={folded}>
   {CELLS.map(cell => {
    const ok = !!session && cellDone(cell, session, answering), items = cell.slots.filter(([slot]) => session?.slots[slot]);
    // P-1：时长按程序算出的一个数显示，和方案摘要、节奏表一致。
    const planned = cell.key === "time" && items.length && session?.planned_minutes ? session.planned_minutes : 0;
    return <li key={cell.key} id={cellAnchor(cell.key)} className={`prep-cell${ok ? " done" : ""}${asking === cell.key ? " now" : ""}${flash.has(cell.key) ? " flash" : ""}`} aria-label={`${cell.title}${ok ? "（已聊好）" : ""}`}>
     <span className="prep-dot" aria-hidden="true">{ok && <Icon name="check"/>}</span>
     <div className="prep-body"><h3>{cell.title}</h3>
      {items.length ? <ul className="prep-items">{items.map(([slot, label]) => <li key={slot}>{editing === slot
       ? <form className="ops-slot-edit" onSubmit={event => {event.preventDefault(); onEdit(slot, value); setEditing("");}}><span>{label}</span><input className="input" aria-label={`改${label}`} value={value} autoFocus onChange={event => setValue(event.target.value)}/><button className="btn btn-primary btn-sm" type="submit" disabled={busy}>保存</button><button className="btn btn-ghost btn-sm" type="button" onClick={() => setEditing("")}>取消</button></form>
       : <button type="button" className="prep-item" disabled={busy || !editable} title={editable ? "点一下直接改" : undefined} onClick={() => {setEditing(slot); setValue(String(session?.slots[slot] || ""));}}><span>{label}：</span>{slotText(slot, String(session?.slots[slot]))}{session?.slot_edits?.[slot] && <i className="ops-chg">已改</i>}{editable && <Icon name="edit"/>}</button>}</li>)}</ul>
       : <p>{answering && cell.covers.includes(answering) ? "记下了，助理在回你…" : asking === cell.key ? "正在聊…" : hint}</p>}
      {planned > 0 && <small className="prep-planned">{session?.slots.duration_minutes || session?.slots.end_time ? "" : "还没说播多久，先"}按 {lengthText(planned)}排{start != null ? `（${clock(start, 0)}–${clock(start, planned)}）` : ""}</small>}
     </div>
    </li>;
   })}
   <li id={cellAnchor("rhythm")} className={`prep-cell rhythm${plan ? " done" : ""}${flash.has("rhythm") ? " flash" : ""}`} aria-label={`节奏表${plan ? "（已排好）" : ""}`}>
    <span className="prep-dot" aria-hidden="true">{plan && <Icon name="check"/>}</span>
    <div className="prep-body"><h3>{RHYTHM_TITLE}</h3>
     {plan ? <><ol className="prep-rhythm">{plan.rhythm.slice(0, 6).map((item, index) => <li key={index}><b>{clock(start, item.start_min)}–{clock(start, item.end_min)}</b>{item.title}</li>)}</ol>{plan.rhythm.length > 0 && <small>每一段要做什么、话术和提醒在下面。</small>}</>
      : <p>{generating ? "正在排时间段…" : fourDone && session?.finish_ready && session.can_generate ? "上面几项都聊好了，马上排出时间段。" : fourDone ? "上面几项都聊好了，点下面「出今晚方案」就排出来。" : "聊完上面几项，助理会排出时间段。"}</p>}
    </div>
   </li>
  </ol>
  {session?.status === "chatting" && onGenerate && <div className="prep-gen">
   <p className="hint">{!session.can_generate ? session.generate_blocked || "现在出不了方案。" : remaining > 0 ? "信息不全也能先出，缺的我会标出来。" : "都聊好了，可以出方案。"}</p>
   <button className="btn btn-primary" type="button" disabled={busy || !session.can_generate} title={!session.can_generate ? session.generate_blocked || undefined : undefined} onClick={onGenerate}>{remaining > 0 ? "先出方案" : "出今晚方案"} <Icon name="arrow"/></button>
  </div>}
 </section>;
}

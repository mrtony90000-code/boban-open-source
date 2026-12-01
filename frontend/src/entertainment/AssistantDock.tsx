import {Fragment, useCallback, useEffect, useRef, useState, type ReactNode} from "react";
import {createPortal} from "react-dom";
import {api, APIError, streamApi, workspaceEpoch, workspaceIdentity} from "./client";
import {Icon} from "./design";
import "./assistant.css";
import {ErrorNotice} from "./ErrorNotice";
import {toNotice, type Notice} from "./notice";

/* 播伴AI助理: a customer-service style launcher at the bottom-right of every page. It stays
   mounted for the whole app, so switching pages keeps the conversation. On the prep page
   (when prelive ops is on) it also hosts the prelive ops chat in a "准备本场" tab; the
   prep page portals its chat column into `onPrepHost`. */

export type NextStep = {label: string; page?: string; say?: string};
export type AssistantMessage = {id: string; role: "user" | "assistant"; text: string; at?: string; status?: string; account_id?: string | null; note?: string;
 changes?: {text: string}[]; actions?: NextStep[]; sources?: string[]};
export type AssistantConversation = {id: string; title: string; account_id?: string | null; account_label?: string | null; updated_at?: string; turns: number; max_turns: number; messages: AssistantMessage[]};
type Summary = {id: string; title: string; account_id?: string | null; account_label?: string | null; updated_at?: string; turns: number};
type View = {enabled: boolean; limits: {max_message_chars: number; max_turns: number}; conversations: Summary[]};
type Meta = {account_id?: string | null; persona_status?: string; lives?: number; intent?: string; sources?: string[]};

export const SUGGESTIONS = ["我今晚想冲 PK 怎么准备", "昨天那场哪里做得不好", "粉丝团怎么拉", "今天有点累，陪我聊聊"];
const PERSONA: Record<string, string> = {confirmed: "画像", draft: "画像（还在整理）", missing: "还没有画像"};
const WIDE = "(min-width: 1100px)";

function wide() {
 return typeof window.matchMedia === "function" && window.matchMedia(WIDE).matches;
}
const PHONE = "(max-width: 760px)";
/* H-2：手机宽度时入口放进顶栏，不再浮在页面内容上。 */
function usePhone() {
 const query = () => typeof window.matchMedia === "function" && window.matchMedia(PHONE).matches;
 const [phone, setPhone] = useState(query);
 useEffect(() => {
  if (typeof window.matchMedia !== "function") return;
  const list = window.matchMedia(PHONE), changed = () => setPhone(list.matches);
  changed(); list.addEventListener?.("change", changed);
  return () => list.removeEventListener?.("change", changed);
 }, []);
 return phone;
}

/* Minimal, safe Markdown: paragraphs, "-"/"1." lists, "#" headings and **bold**. */
function inline(text: string): ReactNode[] {
 return text.split(/(\*\*[^*]+\*\*)/g).map((part, index) => part.startsWith("**") && part.endsWith("**") && part.length > 4 ? <strong key={index}>{part.slice(2, -2)}</strong> : <Fragment key={index}>{part}</Fragment>);
}
export function RichText({text}: {text: string}) {
 const blocks: ReactNode[] = [];
 let list: {ordered: boolean; items: string[]} | null = null;
 const close = () => {
  if (!list) return;
  const items = list.items.map((item, index) => <li key={index}>{inline(item)}</li>);
  blocks.push(list.ordered ? <ol key={blocks.length}>{items}</ol> : <ul key={blocks.length}>{items}</ul>);
  list = null;
 };
 for (const raw of text.split("\n")) {
  const line = raw.trimEnd();
  const bullet = /^\s*[-*•]\s+(.*)$/.exec(line), ordered = /^\s*\d+[.、)]\s+(.*)$/.exec(line), heading = /^#{1,4}\s+(.*)$/.exec(line);
  if (bullet || ordered) {
   const isOrdered = !!ordered;
   if (!list || list.ordered !== isOrdered) {close(); list = {ordered: isOrdered, items: []};}
   list.items.push((bullet || ordered)![1]);
   continue;
  }
  close();
  if (!line.trim()) continue;
  blocks.push(heading ? <p key={blocks.length} className="ast-h">{inline(heading[1].replace(/\*\*/g, ""))}</p> : <p key={blocks.length}>{inline(line)}</p>);
 }
 close();
 return <>{blocks}</>;
}

/* Conversations belong to one streamer account (J2): the dock opens the current account's
   latest conversation, never another account's, and the list names each streamer. */
const mine = (item: {account_id?: string | null}, accountId?: string) => (item.account_id || "") === (accountId || "");
function summarize(value: AssistantConversation, label?: string | null): Summary {
 return {id: value.id, title: value.title, account_id: value.account_id, account_label: value.account_label ?? label ?? null, turns: value.turns, updated_at: value.updated_at};
}

/** 两份同一段对话取消息多的（后端只追加，多就是新）。 */
function newer(closed: Map<string, AssistantConversation>, value: AssistantConversation | null) {
 const kept = value && closed.get(value.id);
 return kept && value && kept.messages.length > value.messages.length ? kept : value;
}

export function AssistantDock({accountId, accountLabel, page, prepAvailable, onPrepHost, suppressed, onSwitchAccount, headerHost, onNavigate, refreshKey, onPersonaChanged}: {
 accountId?: string; accountLabel?: string; page: string; prepAvailable: boolean; onPrepHost?: (element: HTMLElement | null) => void; suppressed?: boolean;
 onSwitchAccount?: (accountId: string) => void;
 /* The page header's action area: on the live page (wide screens) the entry is a small
    "问助理" button there, beside the live controls, instead of floating over the cards. */
 headerHost?: HTMLElement | null;
 /* Next-step buttons that go to a page (account/profile/prep/live/review). */
 onNavigate?: (page: string) => void;
 /* Changes when the persona/plan may have changed elsewhere, to refresh the next steps. */
 refreshKey?: string;
 /* Called after the assistant changed the persona, so the page can reload it. */
 onPersonaChanged?: () => void;
}) {
 const [open, setOpen] = useState(false), [tab, setTab] = useState<"prep" | "chat">("chat");
 const [view, setView] = useState<View | null>(null), [conversation, setConversation] = useState<AssistantConversation | null>(null);
 const [draft, setDraft] = useState(""), [streaming, setStreaming] = useState<{text: string; note?: string; tool?: string} | null>(null);
 const pageRef = useRef(page); pageRef.current = page;
 const [steps, setSteps] = useState<NextStep[]>([]), [carry, setCarry] = useState<{text: string; title?: string}[]>([]);
 const [error, setError] = useState<Notice | null>(null), retryText = useRef("") /* 只记「上一次发送失败」的那句：其它报错不给「重新发送」 */, acceptedFailure = useRef(false) /* 服务器已收下、回答半路断了 */, [history, setHistory] = useState(false), [meta, setMeta] = useState<Meta | null>(null);
 const [everyone, setEveryone] = useState(false);
 const abort = useRef<AbortController | null>(null), thread = useRef<HTMLDivElement | null>(null), composing = useRef(false), input = useRef<HTMLTextAreaElement | null>(null);
 const launcher = useRef<HTMLButtonElement | null>(null), headButton = useRef<HTMLButtonElement | null>(null), lastPage = useRef(""), sending = useRef<object | null>(null) /* 当前这次发送的令牌：切账号时释放，旧发送收尾只放自己的锁 */, generation = useRef(0);
 // The conversation to show after "切到「X」继续"; forgotten if the switch does not happen soon
 // (declined confirm, busy page), so a later manual switch still opens that account's latest.
 const wanted = useRef<{id: string; at: number} | undefined>(undefined);
 const switchedAt = useRef(0) /* 上次切账号（或工作区）的时间 */;
 const scope = `${workspaceIdentity() || ""}:${workspaceEpoch()}`;
 const draftNow = useRef(""); draftNow.current = draft;
 /** 切换后「忙」的自动再发正在等：停止按钮、切账号、卸载都要能取消它。cancel(true) 时把这句还给主播。 */
 /** 切走后旧回答收尾时读到的存档（按对话 id）：切回来时，它和重新加载读到的哪份新用哪份，先到后到都一样。 */
 const closed = useRef(new Map<string, AssistantConversation>());
 const pendingRetry = useRef<{timer: number; cancel: (giveBack: boolean) => void} | null>(null);
 /** D2：画像页「我来说」打开时带上这道题的栏目；主播接着开头那句说完发出去时一起带给助理。 */
 const slotHint = useRef<{slot: string; draft: string} | null>(null);

 // Page rules: the live page starts collapsed (never covers the advice cards); arriving at
 // the prep page on a wide screen opens the prelive chat; leaving it falls back to free chat.
 useEffect(() => {
  // Keyed on availability too: a direct load of #/prep becomes available once the account loads.
  const key = `${page}:${prepAvailable}`;
  if (lastPage.current === key) return;
  const previous = lastPage.current;
  lastPage.current = key;
  // G6：播前页的助理是页面右栏，悬浮的这个收起；离开播前页也保持收起，不自己弹回来。
  // H-1：换到任何一页都先收起，不盖住新页面（768 宽曾盖住首页的三个入口）；第一次进来不算换页。
  const changed = previous !== "" && previous.split(":")[0] !== page;
  if (changed || page === "live" || (page === "prep" && !prepAvailable)) {
   // 焦点在面板里时收起，焦点交回入口，不掉到页面最上面。
   if (document.activeElement?.closest?.("#ast-panel")) window.setTimeout(() => [launcher.current, headButton.current].find(el => el && el.isConnected)?.focus(), 0);
   setOpen(false);
  }
  if (page === "prep" && prepAvailable) {setTab("prep"); if (wide()) setOpen(true);}
 }, [page, prepAvailable]);
 useEffect(() => {if (!prepAvailable) setTab("chat");}, [prepAvailable]);
 // K7：滚到页面底部时把悬浮入口收成小圆钮，不压住页面最后的主按钮。
 const [atEnd, setAtEnd] = useState(false);
 useEffect(() => {
  const check = () => setAtEnd(window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 96 && document.documentElement.scrollHeight > window.innerHeight + 8);
  check();
  window.addEventListener("scroll", check, {passive: true}); window.addEventListener("resize", check);
  return () => {window.removeEventListener("scroll", check); window.removeEventListener("resize", check);};
 }, [page]);
 useEffect(() => {
  const opened = (event: Event) => {
   const detail = (event as CustomEvent).detail || {};
   pendingOpen = null;
   setTab(detail.tab === "prep" && prepAvailable ? "prep" : "chat"); setOpen(true); setHistory(false);
   slotHint.current = typeof detail.slot === "string" && detail.slot ? {slot: detail.slot, draft: String(detail.draft || "").trim()} : null;
   // A starter sentence goes into the box (the streamer finishes and sends it).
   if (typeof detail.draft === "string" && detail.draft) {setDraft(detail.draft); window.setTimeout(() => {const box = input.current; if (box) {box.focus(); box.setSelectionRange?.(box.value.length, box.value.length);}}, 0);}
  };
  window.addEventListener(OPEN_EVENT, opened);
  // A request sent while this (lazily loaded) dock was not listening yet: honour it once.
  if (pendingOpen && Date.now() - pendingOpen.at < PENDING_OPEN_MS) opened(new CustomEvent(OPEN_EVENT, {detail: pendingOpen.detail}));
  return () => window.removeEventListener(OPEN_EVENT, opened);
 }, [prepAvailable]);

 // Next steps follow the page and progress (persona saved, plan confirmed…) without
 // touching the open conversation.
 const refreshSteps = useCallback(async () => {
  const started = generation.current;
  const query = new URLSearchParams();
  if (accountId) query.set("account_id", accountId);
  query.set("page", pageRef.current);
  const value = await api<{next_steps: NextStep[]; carryover?: {text: string; title?: string}[]}>(`/assistant/next-steps?${query}`).catch(() => null);
  if (value && Array.isArray(value.next_steps) && started === generation.current) {setSteps(value.next_steps); setCarry(Array.isArray(value.carryover) ? value.carryover : []);}
 }, [accountId]);
 const load = useCallback(async (keep?: string) => {
  const started = generation.current; // a later account switch wins over this slower load
  const value = await api<View>("/assistant");
  if (started !== generation.current) return;
  setView(value);
  const pick = keep && value.conversations.some(c => c.id === keep && mine(c, accountId)) ? keep : value.conversations.find(c => mine(c, accountId))?.id;
  const next = pick ? await api<AssistantConversation>(`/assistant/conversations/${pick}`) : null;
  if (started === generation.current) {setConversation(newer(closed.current, next)); void refreshSteps();}
 }, [accountId, refreshSteps]);
 const stepsKey = useRef("");
 useEffect(() => {
  const key = `${page}:${refreshKey || ""}`;
  if (!stepsKey.current) {stepsKey.current = key; return;}
  if (stepsKey.current === key) return;
  stepsKey.current = key;
  void refreshSteps();
 }, [page, refreshKey, refreshSteps]);
 // (Re)load when the workspace or the streamer account changes: each account opens its own
 // latest conversation, or the welcome screen when it has none.
 useEffect(() => {
  generation.current += 1;
  // 换了账号：上一位主播的「我来说」不再算数（首次加载不算，打开助理时可能刚带上栏目）。
  if (generation.current > 1) slotHint.current = null;
  abort.current?.abort();
  pendingRetry.current?.cancel(false);
  // 旧账号那次回答不再挡住新账号发送；它的收尾只放自己的锁（见 send）。
  sending.current = null;
  if (generation.current > 1) switchedAt.current = Date.now(); // 首次加载不算切换
  const keep = wanted.current && Date.now() - wanted.current.at < 5000 ? wanted.current.id : undefined; wanted.current = undefined;
  retryText.current = ""; acceptedFailure.current = false;
  setConversation(null); setView(null); setMeta(null); setError(null); setHistory(false); setEveryone(false); setStreaming(null); setSteps([]); setCarry([]);
  void load(keep).catch(() => undefined);
 }, [scope, load]);

 // The panel floats over pages (they are laid out for the full viewport); only the prep
 // page, whose chat lives in the panel, makes room for it (see assistant.css).
 useEffect(() => {
  document.body.classList.toggle("assistant-open", open && !suppressed);
  return () => document.body.classList.remove("assistant-open");
 }, [open, suppressed]);
 useEffect(() => {thread.current?.scrollTo?.({top: thread.current.scrollHeight});}, [conversation?.messages.length, streaming?.text, open, tab]);
 useEffect(() => () => {abort.current?.abort(); pendingRetry.current?.cancel(false);}, []);

 async function fresh() {
  if (streaming) return;
  retryText.current = ""; acceptedFailure.current = false; setError(null); setHistory(false); setMeta(null);
  const started = generation.current;
  try {
   const value = await api<AssistantConversation>("/assistant/conversations", "POST", {account_id: accountId || null});
   if (started !== generation.current) return null;
   setConversation(value);
   setView(current => current && {...current, conversations: [summarize(value, accountLabel), ...current.conversations]});
   input.current?.focus();
   return value;
  } catch (cause) {if (started === generation.current) setError(toNotice(cause, {fallback: "没能新开对话，请重试。"})); return null;}
 }

 /** retry：从「重新发送」来——输入框里和这句不一样的新字一律不动。
  *  auto：刚切账号时服务器还在收尾旧回答（忙）而自动再发的那一次，带上原来那段对话（不另开新对话）。 */
 async function send(raw: string, retry = false, auto?: AssistantConversation) {
  const text = raw.trim();
  // Synchronous lock: a double click must not open two conversations or two streams.
  if (!text || streaming || sending.current) return;
  const lock = {}; sending.current = lock;
  const release = () => {if (sending.current === lock) sending.current = null;};
  const started = generation.current;
  // 自动再发时，主播在等待间隙打的新字一律不动。
  const keepDraft = auto ? !!draftNow.current.trim() : retry && draft.trim() !== text;
  const giveBack = (value: string) => {if (!keepDraft) setDraft(value);};
  setError(null); if (!keepDraft) setDraft(""); retryText.current = ""; acceptedFailure.current = false;
  if (conversation && conversation.account_id && !mine(conversation, accountId)) {giveBack(text); release(); return;}
  const target = auto || (conversation && conversation.turns < conversation.max_turns ? conversation : await fresh());
  if (!target) {if (started === generation.current) giveBack(text); release(); return;}
  const pending: AssistantMessage = {id: `local-${Date.now()}`, role: "user", text, account_id: accountId || null};
  if (started !== generation.current) {release(); return;} // 等新开对话时已切了账号
  setConversation({...target, messages: [...target.messages, pending]});
  setStreaming({text: ""});
  const controller = new AbortController(); abort.current = controller;
  let failure: Notice | null = null, accepted = false, busy = false;
  // 只有接着「我来说」的开头说下去的那句才算在回答这道题。
  const hint = slotHint.current && text.startsWith(slotHint.current.draft) ? slotHint.current.slot : undefined;
  // 发的不是接着「我来说」那句开头说的话：这道题算放下了，后面的话都不再带栏目。
  if (!hint) slotHint.current = null;
  try {
   await streamApi(`/assistant/conversations/${target.id}/messages`, {text, account_id: accountId || null, page, ...(hint ? {slot_hint: hint} : {})}, (event, data) => {
    // 切了账号：旧账号这次回答后来的字一律不上屏（中止前已到达或缓冲里的也一样）。
    if (started !== generation.current) return;
    if (event === "start") {accepted = true; setMeta(data.meta || null);}
    else if (event === "delta") setStreaming(current => ({...(current || {text: ""}), tool: undefined, text: (current?.text || "") + data.text}));
    else if (event === "replace") setStreaming({text: data.text, note: data.note});
    else if (event === "tool") setStreaming(current => ({...(current || {text: ""}), tool: data.label}));
    // SSE 里的错误：带码和追踪号；回答到一半断了属于外部依赖（类别 5）。
    // 回答流里的「忙」：这句服务器已经存下了（下一句会合并它），不自动再发，免得重复提问。
    else if (event === "error") {failure = toNotice({message: data.message, code: data.code, publicCode: data.public_code, traceId: data.trace_id, action: data.action, retryable: data.retryable, status: 502}, {fallback: "助理暂时没接上，请再试一次。"});}
   }, {signal: controller.signal});
  } catch (cause) {
   failure = cause instanceof APIError && cause.code === "aborted" ? null : toNotice(cause, {fallback: "助理暂时没接上，请再试一次。"});
   busy = cause instanceof APIError && cause.code === "assistant_busy";
   if (cause instanceof APIError && cause.code === "assistant_turn_limit" && started === generation.current) setConversation(current => current && {...current, turns: current.max_turns});
  } finally {
   // The server is the record: re-read what was saved (including an interrupted answer).
   // 中止句柄等读完再清：读取期间点「停止」或卸载，照样能挡住下面的自动再发。
   const saved = await api<AssistantConversation>(`/assistant/conversations/${target.id}`).catch(() => null);
   if (abort.current === controller) abort.current = null; // 新账号可能已经开始了自己的回答
   if (controller.signal.aborted && busy) failure = null; // 主播点了停止：不再提示「忙」
   const moved = started !== generation.current; // the account changed mid-answer: keep its view
   // 切走又切回、同一段对话正显示着：用服务器存下的这份（含旧回答），不必等刷新。
   if (saved && moved) {
    closed.current.set(saved.id, saved);
    if (!sending.current) setConversation(current => current && current.id === saved.id && saved.messages.length > current.messages.length ? saved : current);
   }
   // 服务器是否收下这句：收到 start，或者重新读到的对话里多了这句（后端在开始回答前就存了它，例如另一个标签页正在问）。
   const lastUser = saved ? [...saved.messages].reverse().find(m => m.role === "user") : undefined;
   const kept = accepted || (!!saved && saved.messages.length > target.messages.length && lastUser?.text === text);
   if (kept && hint) slotHint.current = null;
   // 刚切账号（3 秒内），服务器还在收尾上一个账号的回答、拒收了这句：等一下自动再发一次，不让主播看到「忙」。
   // 等待期间锁不放、「正在想」不撤、这句也不退回输入框。
   const again = !moved && !controller.signal.aborted && !!failure && busy && !kept && !auto && Date.now() - switchedAt.current < 3000;
   if (saved && !moved && !again) {
    setConversation(saved);
    void refreshSteps();
    const last = saved.messages[saved.messages.length - 1];
    if (last?.role === "assistant" && last.changes?.length) onPersonaChanged?.();
    setView(current => current && {...current, conversations: [summarize(saved, saved.account_id === accountId ? accountLabel : null), ...current.conversations.filter(c => c.id !== saved.id)]});
   }
   if (again) {
    const into = saved || target;
    const entry = {timer: 0, cancel: (back: boolean) => {
     window.clearTimeout(entry.timer);
     if (pendingRetry.current === entry) pendingRetry.current = null;
     release();
     if (back && started === generation.current) {if (!draftNow.current.trim()) setDraft(text); setStreaming(null); setConversation(saved || target);}
    }};
    entry.timer = window.setTimeout(() => {
     if (pendingRetry.current === entry) pendingRetry.current = null;
     release(); if (started === generation.current) void send(text, true, into);
    }, 700);
    pendingRetry.current = entry;
   } else {
    if (!kept && !moved) giveBack(text); // the server never took the message: give it back
    release();
    // 切了账号：新账号的界面（包括它自己正在进行的回答）不归这次发送管。
    if (!moved) {
     setStreaming(null);
     // 服务器没收下这句才给「重新发送」；已收下的，再发会多一条重复提问。
     if (failure) {retryText.current = kept ? "" : text; acceptedFailure.current = kept; setError(failure);}
    }
   }
  }
 }

 async function pick(id: string) {
  if (streaming || sending.current) return;
  retryText.current = ""; acceptedFailure.current = false; setHistory(false); setError(null); setMeta(null);
  const started = generation.current;
  try {const value = await api<AssistantConversation>(`/assistant/conversations/${id}`); if (started === generation.current) setConversation(newer(closed.current, value));}
  catch (cause) {if (started === generation.current) setError(toNotice(cause, {fallback: "没能打开这段对话。"}));}
 }

 function toggle(next = !open) {
  setOpen(next);
  // Focus goes back to what opened the assistant: its own launcher, or (live page on a phone, where the launcher
  // is hidden and the entry sits in the drawer bar) the 「助理」 button there.
  if (!next) window.setTimeout(() => {const shown = (el: HTMLElement | null) => !!el && getComputedStyle(el).display !== "none" && getComputedStyle(el).visibility !== "hidden"; [launcher.current, document.querySelector<HTMLElement>(".live-side-assistant"), headButton.current].find(shown)?.focus();}, 0);
  else window.setTimeout(() => (tab === "chat" ? input.current?.focus() : undefined), 0);
 }

 const messages = conversation?.messages || [];
 const foreign = !!conversation?.account_id && !mine(conversation, accountId);
 const foreignKnown = foreign ? conversation?.account_label || view?.conversations.find(c => c.id === conversation?.id)?.account_label || "" : "";
 const foreignLabel = foreignKnown || "已移除的账号";
 const listed = (view?.conversations || []).filter(item => everyone || mine(item, accountId));
 const full = !!conversation && conversation.turns >= conversation.max_turns;
 const limit = view?.limits.max_message_chars ?? 2000;
 const showPrep = prepAvailable && tab === "prep";
 const context = accountId ? `带着「${accountLabel || "当前主播"}」的${meta?.persona_status ? PERSONA[meta.persona_status] || "画像" : "画像"}、直播数据和直播经验` : "还没选主播账号：先在「账号接入」选中账号，我就能结合你的数据回答";

 const phone = usePhone();
 // 陪跑页（宽屏）和手机宽度的其它页面：入口在页头，不浮在内容上（H-2）。手机陪跑页仍用抽屉条里的入口。
 const headed = !!headerHost && !suppressed && (page === "live" || phone);
 const headMobile = phone && page !== "live" && !!headerHost;
 function step(item: NextStep) {
  if (item.say) {void send(item.say); return;}
  if (item.page && onNavigate) {
   onNavigate(item.page);
   // On a phone the panel covers the page: get out of the way.
   if (!wide()) toggle(false);
  }
 }
 const lastMessage = messages[messages.length - 1];
 // Fresh program steps win (progress may have moved since that answer); an answer's own
 // buttons only fill in until they load.
 const nextSteps = (steps.length ? steps : lastMessage?.role === "assistant" && lastMessage.actions?.length ? lastMessage.actions : []).filter(item => typeof item?.label === "string" && item.label.trim() && (item.say || onNavigate)); // 没有文字的「下一步」不出空白按钮
 const stepRow = (items: NextStep[], label: string) => items.length ? <div className="ast-next" role="group" aria-label={label}>
  <small>{label}</small>
  {items.map(item => <button key={item.label} type="button" className={item.page ? "go" : "say"} onClick={() => step(item)}>{item.label}{item.page && <Icon name="arrow"/>}</button>)}
 </div> : null;
 return <div className={`ast-root${suppressed ? " ast-suppressed" : ""}`}>
  {/* G5: on the persona page the 人设名片 owns the 「跟助理说哪里不准」 entry; the header no longer repeats it. */}
  {headed && createPortal(<button ref={headButton} type="button" className={`btn btn-outline ast-head-btn${headMobile ? " ast-head-mobile" : ""}`} title="问助理" aria-label={headMobile ? "打开播伴AI助理" : undefined} aria-expanded={open} aria-controls="ast-panel" onClick={() => toggle(!open)}><Icon name="robot"/><span className="ast-head-label">问助理</span></button>, headerHost!)}
  {!open && !headMobile && <button ref={launcher} type="button" className={`ast-launcher${page === "live" ? " compact" : " round"}${headed ? " headed" : ""}${atEnd && page !== "live" ? " at-end" : ""}`} aria-expanded={false} aria-controls="ast-panel" onClick={() => toggle(true)}>
   <span className="ast-mark"><Icon name="robot"/></span><span><b>播伴AI助理</b><small>{prepAvailable && page === "prep" ? "播前准备 · 随时问" : "直播的问题、闲聊都可以"}</small></span>
  </button>}
  <section id="ast-panel" className="ast-panel" hidden={!open} role="dialog" aria-modal={false} aria-label="播伴AI助理"
   // A13：Esc 收起，焦点回到「问助理」；输入框里有字时不收起（避免误丢内容），输入法组字时不算。
   onKeyDown={event => {
    if (event.key !== "Escape" || event.defaultPrevented || composing.current || event.nativeEvent.isComposing) return;
    const target = event.target as HTMLElement;
    if ((target instanceof HTMLTextAreaElement || target instanceof HTMLInputElement) && target.value.trim()) return;
    event.stopPropagation();
    toggle(false);
   }}>
   <header className="ast-head">
    <span className="ast-mark"><Icon name="robot"/></span>
    <div className="ast-title"><h2>播伴AI助理</h2><p>{showPrep ? "和助理聊几句，出今晚方案" : context}</p></div>
    {!showPrep && <>
     <button type="button" className="ast-icon" title="历史对话" aria-label="历史对话" aria-pressed={history} disabled={!!streaming} onClick={() => setHistory(value => !value)}><Icon name="clock"/></button>
     <button type="button" className="ast-icon" title="新对话" aria-label="新对话" disabled={!!streaming} onClick={() => void fresh()}><Icon name="edit"/></button>
    </>}
    <button type="button" className="ast-icon" title="收起" aria-label="收起助理" onClick={() => toggle(false)}><Icon name="x"/></button>
   </header>
   {prepAvailable && <div className="ast-tabs" role="tablist" aria-label="助理模式">
    <button type="button" role="tab" aria-selected={tab === "prep"} className={tab === "prep" ? "on" : ""} onClick={() => setTab("prep")}>播前准备</button>
    <button type="button" role="tab" aria-selected={tab === "chat"} className={tab === "chat" ? "on" : ""} onClick={() => setTab("chat")}>随便问</button>
   </div>}
   <div className="ast-prep" ref={onPrepHost} hidden={!showPrep}/>
   {!showPrep && <>
    {history ? <div className="ast-history-wrap">
     <div className="ast-filter" role="group" aria-label="显示哪些对话">
      <button type="button" aria-pressed={!everyone} className={!everyone ? "on" : ""} onClick={() => setEveryone(false)}>{accountId ? `「${accountLabel || "当前主播"}」的对话` : "未选账号的对话"}</button>
      <button type="button" aria-pressed={everyone} className={everyone ? "on" : ""} onClick={() => setEveryone(true)}>全部</button>
     </div>
     <div className="ast-history" role="list" aria-label="历史对话">
      {!listed.length && <p className="ast-empty">{everyone ? "还没有历史对话。" : "这个账号还没有对话，直接发消息就会新开一个。"}</p>}
      {listed.map(item => <button key={item.id} type="button" role="listitem" className={item.id === conversation?.id ? "on" : ""} onClick={() => void pick(item.id)}><b>{item.title || "新对话"}</b><small><span className="ast-who">{item.account_id ? item.account_label || "已移除的账号" : "未选账号"}</span> · {item.updated_at ? new Date(item.updated_at).toLocaleString("zh-CN", {month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"}) : ""} · {item.turns} 轮</small></button>)}
     </div>
    </div> : <div className="ast-thread" ref={thread} role="log" aria-live="polite" aria-label="和播伴AI助理的对话">
     {!messages.length && !streaming && <div className="ast-welcome">
      <p><b>嗨，我是你的播伴AI助理。</b>直播的事、生活的事都可以问我。我会结合你的画像、最近几场的数据和直播经验来回答；画像哪里不准，直接跟我说，我帮你改。</p>
      {!!carry.length && <div className="ast-carry" role="note" aria-label="复盘带到这场的重点">
       <b>上一场复盘带到这场的重点</b>
       <ul>{carry.map((item, index) => <li key={index}>{item.title && <b>{item.title}：</b>}{item.text}</li>)}</ul>
       <button type="button" className="ast-link" onClick={() => void send("复盘带到这场的这几条重点，今晚具体怎么做到？")}>问我今晚怎么做到</button>
      </div>}
      {stepRow(nextSteps, "接下来可以")}
      <div className="ast-chips" aria-label="试试这样问">{SUGGESTIONS.map(item => <button key={item} type="button" onClick={() => void send(item)}>{item}</button>)}</div>
     </div>}
     {messages.map(message => <div key={message.id} className={`ast-row ${message.role === "user" ? "me" : "ai"}`}>
      <div className={`ast-bubble${message.status === "interrupted" ? " cut" : ""}`}>{message.role === "assistant" ? <RichText text={message.text}/> : message.text}
       {message.role === "assistant" && !!message.changes?.length && <div className="ast-changes" role="note" aria-label="画像已更新">
        <b><Icon name="check"/>画像已更新</b>
        <ul>{message.changes.map((change, index) => <li key={index}>{change.text}</li>)}</ul>
        {/* D2：已经在画像页时，改动就在眼前，不再叫主播「去画像页看看」。 */}
        {onNavigate && page !== "profile" && <button type="button" className="ast-link" onClick={() => step({label: "去画像页看看", page: "profile"})}>去画像页看看</button>}
       </div>}
       {message.role === "assistant" && !!message.sources?.length && <small className="ast-src">参考：{message.sources.join("、")}</small>}
       {(message.note || message.status === "interrupted") && <small className="ast-note">{message.note || "回答中断了，可以让我接着说"}</small>}</div>
     </div>)}
     {streaming && <div className="ast-row ai" aria-busy="true"><div className="ast-bubble">{streaming.text && <RichText text={streaming.text}/>}{(!streaming.text || streaming.tool) && <span className="ast-typing" aria-label={streaming.tool || "正在思考"}><i/><i/><i/>{streaming.tool && <em>{streaming.tool}</em>}</span>}{streaming.note && <small className="ast-note">{streaming.note}</small>}</div></div>}
     {!streaming && messages.length > 0 && lastMessage?.role === "assistant" && stepRow(nextSteps, "接下来可以")}
    </div>}
    <form className="ast-compose" autoComplete="off" onSubmit={event => {event.preventDefault(); void send(draft);}}>
     {foreign && !history && <div className="ast-foreign" role="status">
      <p>这是在「{foreignLabel}」下的对话，用的是那个主播的画像和数据。</p>
      <div>{onSwitchAccount && conversation?.account_id && foreignKnown && <button type="button" className="ast-link" onClick={() => {wanted.current = {id: conversation.id, at: Date.now()}; onSwitchAccount(conversation.account_id!);}}>切到「{foreignLabel}」继续</button>}
       <button type="button" className="ast-link" onClick={() => void fresh()}>{accountId ? `给「${accountLabel || "当前主播"}」新开对话` : "新开对话"}</button></div>
     </div>}
     {error && <ErrorNotice standalone notice={error} keep={acceptedFailure.current ? "你的问题已经记下了，直接发一句「继续」就行。" : draft ? "你说的话还在输入框里。" : undefined} actionLabel={error.retryable && retryText.current ? "重新发送" : undefined}
      onAction={error.retryable && retryText.current && !streaming ? () => void send(retryText.current, true) : undefined} onDismiss={() => setError(null)}/>}
     {full && <p className="ast-hint">这段对话已经很长了，<button type="button" className="ast-link" onClick={() => void fresh()}>点这里新开一个</button>，我仍然记得你的画像和数据。</p>}
     <div className="ast-crow">
      <textarea ref={input} rows={1} aria-label="给播伴AI助理发消息" placeholder={full ? "新开对话后继续聊" : foreign ? "先切回这个主播，或新开对话" : "问直播运营上的事，或者随便聊聊…"} value={draft} maxLength={limit} disabled={full || foreign}
       onChange={event => setDraft(event.target.value)} onCompositionStart={() => {composing.current = true;}} onCompositionEnd={() => {composing.current = false;}}
       onKeyDown={event => {if (event.key === "Enter" && !event.shiftKey && !composing.current && !(event.nativeEvent as KeyboardEvent).isComposing) {event.preventDefault(); void send(draft);}}}/>
      {streaming ? <button type="button" className="btn btn-outline ast-send" onClick={() => {if (pendingRetry.current) pendingRetry.current.cancel(true); else abort.current?.abort();}}>停止</button>
       : <button type="submit" className="btn btn-primary ast-send" disabled={!draft.trim() || full || foreign}>发送</button>}
     </div>
     <small className="ast-foot">AI 生成，仅供参考；数据来自已保存的记录，礼物金额按标价估算。</small>
    </form>
   </>}
  </section>
 </div>;
}

const OPEN_EVENT = "boban:assistant-open";
/* Ask the dock to open (e.g. the prep page's "打开播伴AI助理开始聊" button); `draft` puts a
   starter sentence in the box for the streamer to finish (e.g. persona calibration). */
const PENDING_OPEN_MS = 5000;
let pendingOpen: {at: number; detail: {tab: "prep" | "chat"; draft?: string; slot?: string}} | null = null;
/** `slot`（D2）：这句开头是在回答画像里哪一栏的问题（如 dialect_region、goal），助理按它写进对应栏。 */
export function openAssistant(tab: "prep" | "chat" = "chat", draft?: string, slot?: string) {
 pendingOpen = {at: Date.now(), detail: {tab, draft, slot}};
 window.dispatchEvent(new CustomEvent(OPEN_EVENT, {detail: {tab, draft, slot}}));
}
/* Persona-page entries ("让播伴AI助理帮我改画像"): open the assistant ready to calibrate.
   Signature for other pages: openAssistant("chat", draft?) / calibrateInAssistant("fix" | "intro"). */
export const CALIBRATE_DRAFT = {fix: "画像里有地方不准：", intro: "我先介绍一下自己："};
export function calibrateInAssistant(kind: "fix" | "intro" = "fix") {
 openAssistant("chat", CALIBRATE_DRAFT[kind]);
}
export const assistantOpenEvent = OPEN_EVENT;

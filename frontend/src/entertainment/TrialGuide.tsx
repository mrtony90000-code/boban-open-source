/* 新用户引导（欢迎卡 + 「?」小圆点）。
   - 欢迎卡：第一次来、工作区里还没有自己的账号时出现一次，告诉用户可以让系统帮着找一个正在开播的主播先体验。
   - 「试看」不再是独立模块。系统帮找的账号（account_source=system_pick）和自己填的账号功能
     完全一致，只是账号由系统来找；同时保留 1 个，「换一个」时上一个移除（在播也能换，先结束那一场）。
   - 让系统帮我找一个正在开播的主播：打开列表时搜索（10 分钟内全站共用；卡片带在看人数，没有人数就不写），
     不满时如实写「此刻有 N 位」并留填抖音号 / 粘贴分享链接的入口。
   - 「?」小圆点：陪跑页各区域旁边，点开一两句说明；不压暗、不挡操作，看过变灰。
   - 自己的账号正在陪跑时，什么都不自动弹（App 里判断）；小圆点也不闪。
   文案不出现任何服务商名称；数据来源统一写「数据源资料」。 */
import {useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type KeyboardEvent as ReactKeyboardEvent, type ReactNode} from "react";
import {createPortal} from "react-dom";
import {api} from "./client";
import {Avatar, DesignIcon} from "./design";
import "./trialGuide.css";
import "./changelog.css";
import {usePhone} from "./usePhone";
import {useFeedbackAvailable} from "./feedback";
import {ErrorNotice} from "./ErrorNotice";
import {toNotice, type Notice} from "./notice";
import {useModalFocus} from "./DialogShell";

export type OnboardingProgress = {welcome_seen: boolean; tour_done: boolean; tips_seen: string[]};
export type TrialAccount = {id: string; nickname?: string; trial?: boolean};
type Room = {id: string; nickname: string; tag: string | null; online?: number | null; online_age_seconds?: number | null};
type RoomsAnswer = {rooms: Room[]; target?: number; limited?: boolean};
type Candidate = {id: string; nickname?: string; handle?: string; avatar_url?: string; platform?: string; signature?: string};
type Found = {candidate: Candidate; live: boolean | null};

export const readOnboardingProgress = () => api<OnboardingProgress>("/onboarding");
export const saveOnboardingProgress = (patch: Partial<OnboardingProgress>) => api<OnboardingProgress>("/onboarding", "PUT", patch);
/** 系统帮找的体验账号。旧数据的 trial / mode=trial 是同一个意思。 */
export const isSystemPick = (account?: {account_source?: string; trial?: boolean; mode?: string} | null) => account?.account_source === "system_pick" || account?.trial === true || account?.mode === "trial";
/** 旧名，同 isSystemPick。 */
export const isTrial = isSystemPick;

const SAFE_LINE = "只接收公开的直播内容和资料，不会发弹幕、送礼或点赞。这些内容可能包含主播和观众的个人信息，请先确认你有权使用，并遵守平台规则。";
const PAGE = 6;
const TARGET = 6;
const LIST_MAX = 6; // 服务端一次最多给 6 个（room_finder.py ROOMS_MAX）

/** 在看人数取整：<100 原数；100–999 到十位；≥1000「1.2 千」；≥10000「1.2 万」。 */
export function onlineText(value: number) {
 const n = Math.max(0, Math.round(value));
 if (n < 100) return String(n);
 const tens = Math.round(n / 10) * 10;
 if (tens < 1000) return String(tens);
 const short = (unit: number) => String(Math.round(n / unit * 10) / 10);
 if (n < 10000 && Number(short(1000)) < 10) return `${short(1000)} 千`;
 return `${short(10000)} 万`;
}

/** 人数测了多久：不到 1 分钟写「刚刚」，否则「X 分钟前」。 */
export function ageText(seconds: number) {
 const minutes = Math.floor(Math.max(0, seconds) / 60);
 return minutes < 1 ? "刚刚" : `${minutes} 分钟前`;
}

/** 卡片上的「约 N 人在看 · X 分钟前」；没有人数（null）或人数为 0 就不显示这一行。 */
export function viewersLine(room: Pick<Room, "online" | "online_age_seconds">) {
 if (typeof room.online !== "number" || !Number.isFinite(room.online) || room.online <= 0) return null;
 const age = typeof room.online_age_seconds === "number" ? ` · ${ageText(room.online_age_seconds)}` : "";
 return `约 ${onlineText(room.online)} 人在看${age}`;
}


/** 弹层外壳：桌面居中，手机（≤767px）从底部升起。Esc 关闭，焦点留在弹层里。 */
function Sheet({label, onClose, children, wide, fixed}: {label: string; onClose: () => void; children: ReactNode; wide?: boolean; fixed?: boolean}) {
 const box = useRef<HTMLElement>(null);
 // E8：和公共弹窗外壳同一套键盘规矩（叠开时只有最上面的响应 Esc）。
 useModalFocus(box, onClose);
 return createPortal(<div className="tg-backdrop" onClick={onClose}>
  <section ref={box} tabIndex={-1} className={`tg-sheet${wide ? " wide" : ""}${fixed ? " fixed" : ""}`} role="dialog" aria-modal="true" aria-label={label} onClick={event => event.stopPropagation()}>
   <button type="button" className="tg-x" aria-label="关闭" onClick={onClose}><DesignIcon name="x"/></button>
   {children}
  </section>
 </div>, document.body);
}

/** 欢迎卡：第一次来时出现一次；从「帮助 → 新手引导」重开时 again=true，角标改「新手引导」（D16）；不再写「第一次来」（UX-26）。 */
export function WelcomeCard({onTry, onOwn, onSkip, again = false}: {onTry: () => void; onOwn: () => void; onSkip: () => void; again?: boolean}) {
 // 手机上「帮助」收在底部「我的」里（mobile-fit），不在右上角。
 const phone = usePhone();
 return <Sheet label="欢迎使用播伴AI" onClose={onSkip}>
  <div className="tg-welcome">
   <span className="tg-badge">{again ? "新手引导" : "第一次来"}</span>
   <h2 className="tg-title">先看看播伴AI在直播里怎么帮你</h2>
   <p className="tg-lead">不用等自己开播：让系统帮你找一个<b>正在开播</b>的抖音主播，马上看到陪跑效果。</p>
   <ul className="tg-points">
    {/* D16 / UX-26：按时间顺序 开播前 → 直播中 → 下播后。 */}
    <li><b>开播前</b><span>播前准备，一分钟理好今晚的节奏</span></li>
    <li><b>直播中</b><span>一次一条建议，观众的问题帮你想好怎么接</span></li>
    <li><b>下播后</b><span>自动出复盘，要点带到下一场</span></li>
   </ul>
   <button type="button" className="btn btn-primary tg-big" onClick={onTry}>让系统帮我找一个正在开播的主播</button>
   <div className="tg-alt"><button type="button" className="tg-link" onClick={onOwn}>填我自己的账号</button><button type="button" className="tg-link muted" onClick={onSkip}>跳过</button></div>
   <p className="tg-note">以后可以在{phone ? "底部「我的」→「帮助」" : "右上角「帮助」"}里再打开。</p>
  </div>
 </Sheet>;
}

/** 让系统帮我找一个正在开播的主播：精选池里此刻在播的、自己填抖音号，或粘贴分享链接。成功后交回新的系统帮找的账号
 （后端换掉上一个；在播的那一场先结束）。 */
export function TrialPicker({onClose, onStarted, confirmSwitch}: {onClose: () => void; onStarted: (account: TrialAccount, from: "pool" | "link") => void;
 /** 换之前问一句（系统帮找的账号正在陪跑时会先结束那一场）。target 是要加的主播（知道时）；返回 false 就不换。 */
 confirmSwitch?: (target?: string) => Promise<boolean>}) {
 const [tab, setTab] = useState<"hot" | "own" | "link">("hot");
 const tabsId = useId().replace(/:/g, "");
 const [own, setOwn] = useState(""), [found, setFound] = useState<Found | null>(null);
 const [rooms, setRooms] = useState<Room[] | null>(null), [roomsError, setRoomsError] = useState<Notice | null>(null);
 const [page, setPage] = useState(0), [target, setTarget] = useState(TARGET), [limited, setLimited] = useState(false);
 const [busy, setBusy] = useState(""), [error, setError] = useState<Notice | null>(null);
 const [link, setLink] = useState(""), [howOpen, setHowOpen] = useState(false);
 const [candidates, setCandidates] = useState<Candidate[] | null>(null);
 const alive = useRef(true);
 useEffect(() => () => {alive.current = false;}, []);
 useEffect(() => {
  api<RoomsAnswer>("/trial/rooms").then(value => {if (alive.current) {setRooms(value.rooms || []); setLimited(value.limited === true); if (typeof value.target === "number" && value.target > 0) setTarget(value.target);}})
   .catch(cause => {if (alive.current) {setRooms([]); setRoomsError(toNotice(cause, {fallback: "正在热播的列表暂时没读到。"}));}});
 }, []);

 async function act(key: string, work: () => Promise<TrialAccount | void>, from?: "pool" | "link") {
  if (busy) return;
  // 只在真正加账号的动作前问（查抖音号不问）。
  if (key !== "own-find" && confirmSwitch && !(await confirmSwitch(key.startsWith("dy-") ? key : undefined))) return;
  setBusy(key); setError(null);
  try {const account = await work(); if (account && alive.current) onStarted(account, from || (key === "link" || candidates?.some(item => item.id === key) ? "link" : "pool"));}
  // E5：带错误码和追踪号。
  catch (cause) {if (alive.current) setError(toNotice(cause, {fallback: "这次没能打开，请换一个或稍后再试。"}));}
  finally {if (alive.current) setBusy("");}
 }
 const confirm = (candidate: string) => api<TrialAccount>("/confirm", "POST", {candidate_id: candidate, confirmed: true, platform: "douyin", trial: true});
 const lookup = () => act("link", async () => {
  setCandidates(null);
  const result = await api<{candidates: Candidate[]; notice?: string}>("/resolve", "POST", {platform: "douyin", query: link.trim()});
  const found = (result.candidates || []).filter(item => !item.platform || item.platform === "douyin");
  if (found.length === 1) return confirm(found[0].id);
  if (!found.length) throw new Error("没找到这个主播。请粘贴主播主页或直播间的分享链接再试。");
  if (alive.current) setCandidates(found.slice(0, 6));
 });
 // 自己填账号：抖音号精确查（或主页链接），同时看对方此刻在不在播。
 const ownSeq = useRef(0);
 const findOwn = () => act("own-find", async () => {
  setFound(null);
  const seq = ++ownSeq.current;
  const value = await api<Found>("/trial/lookup", "POST", {query: own.trim()});
  // 查询途中改了输入：旧答案不再显示。
  if (alive.current && seq === ownSeq.current) setFound(value);
 });
 const shown = (rooms || []).slice(page * PAGE, page * PAGE + PAGE);
 const pages = Math.ceil((rooms?.length || 0) / PAGE);
 // 只有比目标（且不超过一次最多给的 12 个）少时才如实提示、留别的入口。
 const short = !!rooms && rooms.length < Math.min(target, LIST_MAX);

 // 三个标签切换时弹层高度不变（fixed），手指原来的位置不会变成遮罩、一点就关。
 return <Sheet label="让系统帮你找一个正在开播的主播" onClose={() => {if (!busy) onClose();}} wide fixed>
  <h2 className="tg-title">让系统帮你找一个正在开播的主播</h2>
  <p className="tg-lead">选一个正在直播的主播，加进来后和你自己的账号一样用：画像、播前准备、陪跑、复盘都有。目前只支持抖音主播，快手主播暂时不能在这里找。</p>
  <p className="tg-safe">{SAFE_LINE}系统帮你找的账号同时只留 1 个，换一个时上一个会移除（正在陪跑的那一场先结束，记录保留）。</p>
  {/* UX-25：左右方向键、Home/End 切页签；只有选中的页签在 Tab 顺序里。 */}
  <div className="tg-tabs" role="tablist" aria-label="找主播的方式" onKeyDown={event => {
   const order = ["hot", "own", "link"] as const, at = order.indexOf(tab);
   const next = event.key === "ArrowRight" ? order[(at + 1) % 3] : event.key === "ArrowLeft" ? order[(at + 2) % 3] : event.key === "Home" ? order[0] : event.key === "End" ? order[2] : null;
   if (!next) return;
   event.preventDefault(); setTab(next); setError(null);
   event.currentTarget.querySelector<HTMLElement>(`#${tabsId}-${next}`)?.focus();
  }}>
   {([["hot", "正在热播"], ["own", "填抖音号"], ["link", "粘贴分享链接"]] as const).map(([key, name]) => <button key={key} id={`${tabsId}-${key}`} type="button" role="tab" aria-selected={tab === key} aria-controls={tab === key ? `${tabsId}-panel` : undefined} tabIndex={tab === key ? 0 : -1} className={tab === key ? "on" : ""} onClick={() => {setTab(key); setError(null);}}>{name}</button>)}
  </div>
  {error && <ErrorNotice notice={error} standalone onDismiss={() => setError(null)}/>}
  {tab === "hot" ? <div role="tabpanel" id={`${tabsId}-panel`} aria-labelledby={`${tabsId}-hot`}>
   {rooms === null ? <p className="tg-muted" role="status">正在看谁在直播…</p>
    : !rooms.length ? <div className="tg-empty">{roomsError ? <ErrorNotice notice={roomsError} standalone next="可以填任意一位正在直播的主播的抖音号，或粘贴分享链接。"/> : <p>{limited ? "已达到部署者设置的查找次数上限，请稍后再试。" : "这次没找到正在直播的主播，10 分钟后可以再试。"}也可以填抖音号，或粘贴分享链接。</p>}<div className="tg-other"><button type="button" className="btn btn-outline" onClick={() => {setTab("own"); setError(null);}}>填抖音号</button><button type="button" className="btn btn-outline" onClick={() => {setTab("link"); setError(null);}}>粘贴分享链接</button></div></div>
    : <>
     {short && <p className="tg-count" role="status">这次找到 {rooms.length} 位正在直播的主播{limited ? "（已达到查找次数上限）" : ""}</p>}
     <ul className="tg-rooms">
      {shown.map(room => <li key={room.id}>
       <button type="button" className="tg-room" disabled={!!busy} onClick={() => void act(room.id, () => api<TrialAccount>("/trial/start", "POST", {room_id: room.id}))}>
        <span className="tg-room-av"><Avatar account={{nickname: room.nickname}} size={44}/><i className="tg-livering" aria-hidden="true"/></span>
        <span className="tg-room-text"><b>{room.nickname}</b><small>{room.tag ? <em>{room.tag}</em> : null}正在直播</small>{viewersLine(room) && <small className="tg-viewers">{viewersLine(room)}</small>}</span>
        <span className="tg-room-go">{busy === room.id ? "正在打开…" : "选这位"}</span>
       </button>
      </li>)}
     </ul>
     <div className="tg-rooms-foot"><span>来自数据源资料，人数是查找时的数据</span>{pages > 1 && <button type="button" className="tg-link" onClick={() => setPage((page + 1) % pages)}>换一批</button>}</div>
     {short && <div className="tg-other"><span>想看别的主播？</span><button type="button" className="tg-link" onClick={() => {setTab("own"); setError(null);}}>填抖音号</button><button type="button" className="tg-link" onClick={() => {setTab("link"); setError(null);}}>粘贴分享链接</button></div>}
    </>}
  </div> : tab === "own" ? <div role="tabpanel" id={`${tabsId}-panel`} aria-labelledby={`${tabsId}-own`} className="tg-linkbox">
   <form onSubmit={event => {event.preventDefault(); if (own.trim()) void findOwn();}}>
    <label htmlFor="tg-own-input">填主播的抖音号</label>
    <div className="tg-linkrow">
     <input id="tg-own-input" value={own} autoComplete="off" onChange={event => {++ownSeq.current; setOwn(event.target.value); setFound(null);}} placeholder="抖音号，或主播主页链接"/>
     <button type="submit" className="btn btn-primary" disabled={!own.trim() || !!busy}>{busy === "own-find" ? "正在查…" : "查一下"}</button>
    </div>
   </form>
   <p className="tg-note">抖音号在主播主页名字下面（「抖音号：」后面那串）。昵称可能重名，这里不按昵称找。</p>
   {found && <div className="tg-found" role="group" aria-label="查到的主播">
    <span className="tg-room-av"><Avatar account={found.candidate} size={48}/>{found.live && <i className="tg-livering" aria-hidden="true"/>}</span>
    <span className="tg-room-text"><b>{found.candidate.nickname || "未返回昵称"}</b>{found.candidate.handle && <small>抖音号 {found.candidate.handle}</small>}
     <span className={`tg-live-pill ${found.live ? "on" : found.live === false ? "off" : "unknown"}`}>{found.live ? "正在直播" : found.live === false ? "现在没在播" : "暂时看不出在不在播"}</span></span>
    {found.live ? <button type="button" className="btn btn-primary" disabled={!!busy} onClick={() => void act("own", () => confirm(found.candidate.id), "pool")}>{busy === "own" ? "正在打开…" : "选这位"}</button>
     : found.live === null ? <button type="button" className="btn btn-outline" disabled={!!busy} onClick={() => void act("own", () => confirm(found.candidate.id), "link")}>{busy === "own" ? "正在添加…" : "添加这位主播"}</button> : null}
   </div>}
   {found?.live === false && <p className="tg-muted" role="status">对方现在没在播，换一个试试。</p>}
   {found?.live === null && <p className="tg-note">加进来后，对方开播时在首页点「开始陪跑」就能用。</p>}
  </div> : <div role="tabpanel" id={`${tabsId}-panel`} aria-labelledby={`${tabsId}-link`} className="tg-linkbox">
   <form onSubmit={event => {event.preventDefault(); if (link.trim()) void lookup();}}>
    <label htmlFor="tg-link-input">粘贴主播的主页或直播间分享链接</label>
    <div className="tg-linkrow">
     <input id="tg-link-input" value={link} autoComplete="off" onChange={event => {setLink(event.target.value); setCandidates(null);}} placeholder="长按复制的整段分享文字也可以"/>
     <button type="submit" className="btn btn-primary" disabled={!link.trim() || !!busy}>{busy === "link" ? "正在找…" : "添加这位主播"}</button>
    </div>
   </form>
   {candidates && <div className="tg-candidates" role="group" aria-label="找到的主播">
    <p>找到几位，是哪一位？</p>
    {candidates.map(item => <button type="button" key={item.id} className="tg-room" disabled={!!busy} onClick={() => void act(item.id, () => confirm(item.id))}>
     <span className="tg-room-av"><Avatar account={item} size={40}/></span>
     <span className="tg-room-text"><b>{item.nickname || "未返回昵称"}</b>{item.handle && <small>抖音号 {item.handle}</small>}</span>
     <span className="tg-room-go">{busy === item.id ? "正在打开…" : "选这位"}</span>
    </button>)}
   </div>}
   <button type="button" className="tg-link" aria-expanded={howOpen} onClick={() => setHowOpen(!howOpen)}>{howOpen ? "收起" : "怎么复制分享链接？"}</button>
   {howOpen && <ol className="tg-how">
    <li>在抖音里打开想体验的主播主页（正在直播的，头像外面有一圈「直播」）。</li>
    <li>点右上角「…」→「分享」→「复制链接」。在直播间里点「分享」→「复制链接」也行。</li>
    <li>回到这里粘贴，点「添加这位主播」。</li>
   </ol>}
   <p className="tg-note">对方没在直播也能加进来，但要等他开播才能看到陪跑效果。</p>
  </div>}
 </Sheet>;
}

/** 右上角「帮助」：新手引导、找个正在播的主播、看教学视频、问题反馈、更新日志。
    changelogNew：有没看过的更新时「帮助」上有个小红点；自己在陪跑时不显示（直播中不打扰）。 */
export function HelpMenu({onWelcome, onTry, onFeedback, onPrivacy, onChangelog, changelogNew, liveNow, trialEnabled}: {onWelcome: () => void; onTry: () => void; onFeedback?: () => void; onPrivacy?: () => void; onChangelog?: () => void; changelogNew?: boolean; liveNow: boolean; trialEnabled: boolean}) {
 const feedback = useFeedbackAvailable() && !!onFeedback;
 const ref = useRef<HTMLDetailsElement>(null);
 // 先把焦点放回「帮助」按钮再打开弹窗：弹窗关闭后焦点能回到看得见的地方。
 const pick = (fn: () => void) => () => {ref.current?.removeAttribute("open"); ref.current?.querySelector("summary")?.focus(); fn();};
 // UX-25：菜单里上下方向键、Home/End 移动；在「帮助」上按下方向键打开并进到第一项。
 const move = (event: ReactKeyboardEvent<HTMLDetailsElement>) => {
  const box = event.currentTarget;
  if (event.key === "Escape") {box.removeAttribute("open"); box.querySelector("summary")?.focus(); return;}
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  const items = Array.from(box.querySelectorAll<HTMLElement>("[role='menuitem']:not(:disabled)"));
  if (!items.length) return;
  event.preventDefault();
  if (!box.open) box.setAttribute("open", "");
  const at = items.indexOf(document.activeElement as HTMLElement);
  const next = event.key === "Home" || (at < 0 && event.key === "ArrowDown") ? 0 : event.key === "End" || (at < 0 && event.key === "ArrowUp") ? items.length - 1 : event.key === "ArrowDown" ? (at + 1) % items.length : (at - 1 + items.length) % items.length;
  items[next].focus();
 };
 return <details ref={ref} className="tg-help" data-popover onKeyDown={move}>
  <summary aria-label={changelogNew && !liveNow ? "帮助（有新的更新）" : "帮助"} aria-haspopup="menu"><DesignIcon name="info"/><span className="tg-help-label">帮助</span>{changelogNew && !liveNow && <span className="bb-new-dot" aria-hidden="true"/>}</summary>
  <div className="tg-menu" role="menu">
   {trialEnabled && <button type="button" role="menuitem" disabled={liveNow} onClick={pick(onWelcome)}>新手引导<small>{liveNow ? "正在陪跑，下播后再看" : "从头再看一遍"}</small></button>}
   {trialEnabled && <button type="button" role="menuitem" disabled={liveNow} onClick={pick(onTry)}>让系统帮我找一个正在开播的主播<small>{liveNow ? "正在陪跑，下播后再试" : "不影响对方"}</small></button>}
   {onPrivacy && <button type="button" role="menuitem" onClick={pick(onPrivacy)}>数据与隐私<small>看什么、存在哪、怎么删</small></button>}
   {feedback && onFeedback && <button type="button" role="menuitem" onClick={pick(onFeedback)}>问题反馈<small>遇到问题或有想法，直接告诉我们</small></button>}
   {onChangelog && <button type="button" role="menuitem" aria-label={changelogNew && !liveNow ? "更新日志（有新的更新），最近改了什么" : undefined} onClick={pick(onChangelog)}>更新日志{changelogNew && !liveNow && <span className="bb-new-badge" aria-hidden="true">新</span>}<small>最近改了什么</small></button>}
  </div>
 </details>;
}

export const TIPS: Record<string, {title: string; body: string}> = {
 advice: {title: "建议卡", body: "一次一条：现在最值得做的一件事。照着说就行，用完点「用上了」或「不合适」，下一条会更准。"},
 reply: {title: "值得回的弹幕", body: "观众的问题和可以怎么接，新的在上。顾不上的跳过就行，不会一直提醒你。"},
 feed: {title: "实时互动和观众小标", body: "弹幕、礼物、进场都在这里。名字旁的小标来自数据源资料：「榜」是本场贡献榜，◆ 是财富等级，「团」是粉丝团等级。点名字能看这位观众的资料。"},
 stats: {title: "在线人数", body: "当前在线是平台给的数，开播后自己更新，不用管。"},
};

/** 「?」小圆点：点开一两句说明，不压暗、不挡操作。calm=自己正在直播，不闪。 */
export function InfoDot({tip, seen, calm, onSeen}: {tip: string; seen: boolean; calm: boolean; onSeen: (tip: string) => void}) {
 const [open, setOpen] = useState(false);
 const [place, setPlace] = useState<CSSProperties>();
 const wrap = useRef<HTMLSpanElement>(null), button = useRef<HTMLButtonElement>(null);
 const info = TIPS[tip];
 // 说明框按屏幕定位：圆点贴着右边时也整块留在屏幕里（390 宽不出界）。
 useLayoutEffect(() => {
  if (!open || !button.current) {setPlace(undefined); return;}
  const box = button.current.getBoundingClientRect(), width = Math.min(260, window.innerWidth - 24);
  const left = Math.min(Math.max(12, box.left + box.width / 2 - width / 2), window.innerWidth - width - 12);
  setPlace({position: "fixed", top: box.bottom + 8, left, width, transform: "none"});
 }, [open]);
 useEffect(() => {
  if (!open) return;
  const away = (event: PointerEvent) => {const target = event.target as Element; if (wrap.current && !wrap.current.contains(target) && !target.closest?.(".tg-tip")) setOpen(false);};
  const key = (event: KeyboardEvent) => {if (event.key === "Escape") setOpen(false);};
  const scrolled = () => setOpen(false);
  document.addEventListener("pointerdown", away); document.addEventListener("keydown", key); window.addEventListener("scroll", scrolled, true); window.addEventListener("resize", scrolled);
  return () => {document.removeEventListener("pointerdown", away); document.removeEventListener("keydown", key); window.removeEventListener("scroll", scrolled, true); window.removeEventListener("resize", scrolled);};
 }, [open]);
 if (!info) return null;
 return <span className="tg-dot-wrap" ref={wrap}>
  <button ref={button} type="button" className={`tg-dot${seen ? " seen" : ""}${calm ? " calm" : ""}`} aria-expanded={open} aria-label={`这是什么：${info.title}`} onClick={() => {setOpen(!open); if (!seen) onSeen(tip);}}>?</button>
  {open && place && createPortal(<span className="tg-tip" role="note" style={place}><b>{info.title}</b>{info.body}</span>, document.body)}
 </span>;
}

/** 页面顶部的小字标识：系统帮你找的体验账号。 */
export function SystemPickNote({className = ""}: {className?: string}) {
 return <small className={`sp-note ${className}`.trim()}>系统帮你找的体验账号</small>;
}
/** 「换一个」（决定 5）：只放在画像页、陪跑页顶部和账号接入页。手机上按钮 44px 高。 */
export function SwitchPickBar({onSwitch}: {onSwitch: () => void}) {
 return <div className="sp-switch-bar" role="group" aria-label="系统帮你找的体验账号"><span>想看别的主播？</span><button type="button" className="btn btn-outline sp-switch" onClick={onSwitch}>换一个</button></div>;
}
/** 旧名：账号旁的小字标识。 */
export const TrialBadge = () => <SystemPickNote/>;

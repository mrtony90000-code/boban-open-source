/* 首页（G7，D7 已定；决定⑧由「今晚」改名为「首页」，路由仍是 #/tonight，旧链接照常打开）：
   老用户打开工作台先落在这里，一眼知道现在该做什么。
   - 开播了吗：正在直播就给一个大按钮「开始陪跑」，点了直接开始（直播中能自动就自动）；
     正在陪跑就是「回到陪跑」。没开播时页面开着会自己隔几分钟再看一次，不用主播刷新。
   - 画像状态、上一场复盘的一句话结论；
   - 三个入口：开始陪跑、播前聊两句、看复盘；右上角「添加账号」接入新账号。
   - W-5：先出已知内容，开播判断后补；时长按服务器时间算；一句话人设和画像页同一规则。
   开播状态走数据服务（服务端一分钟内复用上次结果）；其余只读本地。 */
import {useEffect, useRef, useState} from "react";
import {api, APIError} from "./client";
import {Avatar, Icon} from "./design";
import {TONE_MISSING, TONE_MISSING_LINE, personaOf, profileConfirmed, type PersonaEntry} from "./profile-draft";
import {publicDataWording} from "./publicWording";
import {SystemPickNote, isSystemPick} from "./TrialGuide";
import "./tonight.css";

type TonightView = {
 account_id: string;
 /** 服务器当前时间（ISO），用来校正本机时钟，时长按服务器的开始时间算（W-5）。 */
 server_now?: string;
 enabled: boolean;
 session: {id: string; status: string; started_at?: string} | null;
 last: {session_id: string; started_at?: string; stopped_at?: string; review_status: string | null; headline: string | null} | null;
 /** 今晚方案的状态（播前准备入口的副标题）；功能关着时为 null。 */
 prep?: {status: "synced" | "used" | "withdrawn" | "none"; synced_at?: string | null; facts?: string[]} | null;
};
type OnAir = {account_id: string; live: boolean; status: string};
type AirState = {kind: "checking"} | {kind: "live"} | {kind: "offline"} | {kind: "unknown"};

/** 没开播时页面开着，隔这么久自己再看一次；最多看这么多次（之后停，主播点「再看一次」）。 */
export const ON_AIR_RECHECK_MS = 3 * 60_000;
export const ON_AIR_AUTO_CHECKS = 10;
const READ_RETRY_MS = 15_000;
/** 正在陪跑或复盘正在生成时，隔这么久重读一次本地情况（陪跑在后台结束、复盘出来了，首页跟着变）。 */
export const TONIGHT_REFRESH_MS = 30_000;

type Props = {
 account: {id: string; nickname?: string; platform?: string; avatar_url?: string; trial?: boolean; account_source?: string};
 profile: any;
 visible: boolean;
 onStartLive: () => void;
 onOpenLive: () => void;
 onPrep: () => void;
 onReview: (sessionId?: string) => void;
 onProfile: () => void;
 onAddAccount: () => void;
 /** 让系统帮我找一个正在开播的主播；当前就是系统帮找的账号时是「换一个」。 */
 onTryOthers?: () => void;
};

const WEEK = "日一二三四五六";
/** 首页「播前聊两句」的副标题写今晚方案的状态。 */
export function prepLine(prep?: TonightView["prep"]) {
 if (prep?.status === "synced") return `今晚方案已备好${prep.facts?.length ? `：${prep.facts.join("、")}` : ""}`;
 // 今天已经被某场陪跑用过，不说「还没准备」；今天点了「不用这份」也照实说。
 if (prep?.status === "used") return "今晚方案已用于今天的陪跑";
 if (prep?.status === "withdrawn") return "今晚先不用方案（想要可以随时再准备）";
 if (prep?.status === "none") return "今晚还没准备（可选，不做也能开播）";
 return "把这一场的节奏理一理，不聊完也能直接去陪跑";
}

export function tonightDate(now = new Date()) {
 return `${now.getMonth() + 1}月${now.getDate()}日 周${WEEK[now.getDay()]}`;
}
export function minutesSince(at?: string, now = Date.now()) {
 const start = at ? Date.parse(at) : NaN;
 return Number.isFinite(start) ? Math.max(0, Math.floor((now - start) / 60_000)) : null;
}
/** 按开播时间说是哪一场：凌晨 6 点前开播算前一晚；当天 18 点后或跨夜算「晚」。 */
export function dayWord(at?: string, now = new Date()) {
 const date = at ? new Date(at) : null;
 if (!date || Number.isNaN(date.getTime())) return "上一场";
 const night = date.getHours() < 6 || date.getHours() >= 18;
 const day = new Date(date.getFullYear(), date.getMonth(), date.getDate() - (date.getHours() < 6 ? 1 : 0));
 const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
 const diff = Math.round((today.getTime() - day.getTime()) / 86_400_000);
 if (diff === 0) return night ? "今晚那场" : "今天那场";
 if (diff === 1) return night ? "昨晚那场" : "昨天那场";
 return `${day.getMonth() + 1}月${day.getDate()}日那场`;
}

/** 一句话人设：和画像页名片同一条规则（W-5「两页人设一字不差」）——本人说的 > 直播里的 > AI 整理的，
    同来源再按是否留下、是否有把握；去掉主播删掉的和「仅供参考」的弱推测；都没有时用直播画像的一句话。
    规则抄自 PersonaCard（rank / shownOnCard），改那边时这里一起改；有测试对照两处输出。 */
function lineRank(entry: PersonaEntry) {
 return (entry.origin === "streamer" ? 20 : entry.origin === "live_session" ? 10 : 0) + (entry.status === "confirmed" ? 2 : 0) + (entry.strength === "solid" ? 1 : 0);
}
// 不从 PersonaCard 导入：首页在首屏包里，不把名片组件和它的样式一起拉进来。
function shownOnCard(entry: PersonaEntry) {
 return entry.status !== "rejected" && !!entry.value?.trim() && !(entry.status === "draft" && entry.strength === "hint" && entry.origin !== "data");
}
export function oneLine(profile: any): string | null {
 const persona = personaOf(profile);
 const tone = (persona?.entries || []).filter(entry => entry.slot === "tone" && shownOnCard(entry)).sort((a, b) => lineRank(b) - lineRank(a))[0];
 const line = tone ? publicDataWording(tone.value.trim()) : persona?.live_portrait?.one_line?.trim() || "";
 return line || null;
}

export function portraitStatus(profile: any): {label: string; tone: "ok" | "busy" | "todo"} {
 if (!profile) return {label: "正在读取画像", tone: "busy"};
 const running = ["running", "queued", "pending"].includes(profile.job?.status);
 // D10：缺一句话人设时标签直说，和画像页名片说法一致。
 if (profileConfirmed(profile)) return running ? {label: "画像在用 · 还在补全", tone: "ok"} : oneLine(profile) ? {label: "画像已就绪", tone: "ok"} : {label: `画像已保存 · ${TONE_MISSING}`, tone: "ok"};
 if (running) return {label: "画像正在生成", tone: "busy"};
 if (personaOf(profile)) return {label: "画像还没生效", tone: "todo"};
 return {label: "还没有画像", tone: "todo"};
}

export function TonightPage({account, profile, visible, onStartLive, onOpenLive, onPrep, onReview, onProfile, onAddAccount, onTryOthers}: Props) {
 // 系统帮找的账号功能和自己的账号一样；只有开播状态的称呼不说「你」（直播的是别人），顶部有小字标识。
 const trial = isSystemPick(account);
 const [view, setView] = useState<TonightView | null>(null);
 const [readFailed, setReadFailed] = useState(false);
 const [air, setAir] = useState<AirState>({kind: "checking"});
 const [checks, setChecks] = useState(0);
 const [now, setNow] = useState(() => Date.now());
 const key = account.id;
 const current = useRef(key); current.current = key;
 const checking = useRef(false);
 /** 有正在进行的事（陪跑中、复盘生成中）才需要定时重读。 */
 const live = useRef(false);
 /** 服务器时间 - 本机时间（毫秒）。时长按服务器记录的开始时间和服务器的现在算，不受本机时钟快慢影响。 */
 const skew = useRef(0);

 // 首页的本地情况：进页、回到这一页时读一次；没读到隔一会儿自己再读。
 useEffect(() => {
  if (!visible) return;
  let cancelled = false, timer = 0;
  const read = () => api<TonightView>(`/accounts/${encodeURIComponent(key)}/tonight`).then(value => {
   if (cancelled || value.account_id !== key) return;
   const server = value.server_now ? Date.parse(value.server_now) : NaN;
   if (Number.isFinite(server)) skew.current = server - Date.now();
   setNow(Date.now()); setView(value); setReadFailed(false);
  }).catch(() => {
   if (cancelled) return;
   setReadFailed(true); timer = window.setTimeout(read, READ_RETRY_MS);
  });
  void read();
  // 正在陪跑、复盘正在生成时隔一会儿重读；标签页回到前台也重读。
  const refresh = window.setInterval(() => {if (live.current && document.visibilityState !== "hidden") void read();}, TONIGHT_REFRESH_MS);
  const onVisible = () => {if (document.visibilityState === "visible") void read();};
  document.addEventListener("visibilitychange", onVisible);
  return () => {cancelled = true; window.clearTimeout(timer); window.clearInterval(refresh); document.removeEventListener("visibilitychange", onVisible);};
 }, [key, visible]);

 async function checkAir() {
  if (checking.current) return;
  checking.current = true; setAir(state => state.kind === "live" ? state : {kind: "checking"});
  try {
   const value = await api<OnAir>(`/accounts/${encodeURIComponent(key)}/live/on-air`, "POST", {});
   if (current.current !== key || value.account_id !== key) return;
   setAir({kind: value.live ? "live" : value.status === "offline" ? "offline" : "unknown"});
  } catch (cause) {
   if (current.current !== key) return;
   setAir({kind: "unknown"});
   if (cause instanceof APIError && cause.code === "live_disabled") setView(value => value && {...value, enabled: false});
  } finally {checking.current = false; setChecks(count => count + 1);}
 }

 const active = !!view?.session;
 const enabled = view?.enabled !== false;
 const reviewPending = ["running", "pending", "queued"].includes(view?.last?.review_status || "") && !view?.last?.headline;
 live.current = active || reviewPending;
 // 开播状态：页面看得见、没在陪跑时查一次；没开播就隔几分钟再看，最多看几次。
 useEffect(() => {
  if (!visible || !view || active || !enabled) return;
  if (checks === 0) {void checkAir(); return;}
  if (air.kind === "live" || checks >= ON_AIR_AUTO_CHECKS) return;
  // 到点时标签页在后台就先不查，等回到前台立刻补查一次。
  let due = false;
  const timer = window.setTimeout(() => {if (document.visibilityState !== "hidden") void checkAir(); else due = true;}, ON_AIR_RECHECK_MS);
  const onVisible = () => {if (due && document.visibilityState === "visible") {due = false; void checkAir();}};
  document.addEventListener("visibilitychange", onVisible);
  return () => {window.clearTimeout(timer); document.removeEventListener("visibilitychange", onVisible);};
 }, [visible, !!view, active, enabled, checks, air.kind]);
 useEffect(() => {
  if (!active || !visible) return;
  const timer = window.setInterval(() => setNow(Date.now()), 15_000);
  return () => window.clearInterval(timer);
 }, [active, visible]);

 const minutes = active ? minutesSince(view!.session!.started_at, now + skew.current) : null;
 const portrait = portraitStatus(profile), line = oneLine(profile);
 const last = view?.last;
 const reviewLine = !view ? "正在读取…"
  : !last ? "还没有陪跑过的场次，播完这里会出一句话结论。"
  : last.headline ? `${dayWord(last.started_at || last.stopped_at)}：${last.headline}`
  : reviewPending ? `${dayWord(last.started_at || last.stopped_at)}的复盘正在生成。`
  : `${dayWord(last.started_at || last.stopped_at)}还没出复盘，点进去生成。`;

 let status: {title: string; body: string; tone: "live" | "idle" | "checking" | "unknown"};
 if (!view) status = {title: readFailed ? "暂时没读到最新情况" : "正在读取最新情况…", body: readFailed ? "网络可能断了一下，稍后会自己再读，不用刷新。下面的入口照常能用。" : "开播了就直接点下面的「开始陪跑」。", tone: "checking"};
 else if (active) status = {title: "正在陪跑", body: minutes !== null ? `这一场已经陪了 ${minutes} 分钟。离开这一页不会停。` : "离开这一页不会停。", tone: "live"};
 else if (!enabled) status = {title: "陪跑暂时还没开放", body: "画像和播前准备照常可以用。", tone: "unknown"};
 else if (air.kind === "live") status = trial ? {title: "正在直播", body: "点「开始陪跑」，建议和弹幕整理马上就来。", tone: "live"} : {title: "你正在直播", body: "点「开始陪跑」，建议和弹幕整理马上就来。", tone: "live"};
 else if (air.kind === "offline" && trial) status = {title: "这位主播还没开播", body: "等他开播后这里会亮起「开始陪跑」；想看别的主播，可以在画像页或陪跑页点「换一个」。", tone: "idle"};
 else if (air.kind === "offline") status = {title: "还没开播", body: checks >= ON_AIR_AUTO_CHECKS ? "开播后点「开始陪跑」就行。" : "开播后这里会自己亮起「开始陪跑」，不用刷新；也可以先跟助理聊聊这一场怎么播。", tone: "idle"};
 // W-5：判断开播要十几秒，先把能做的给出来——开始前还会再核对一次，直接点不会出错。
 else if (air.kind === "checking") status = {title: "正在看你开播了没…", body: "开播了就直接点「开始陪跑」，不用等这里。", tone: "checking"};
 else status = {title: "暂时没看出你开播了没", body: "开播了就直接点「开始陪跑」，开始前会再核对一次。", tone: "unknown"};

 // A9：「暂时没看出你开播了没」的文案让点「开始陪跑」，大按钮也要在（开始前还会再核对一次）。
 const big = active ? {label: "回到陪跑", action: onOpenLive} : view && enabled && ["live", "checking", "unknown"].includes(air.kind) ? {label: "开始陪跑", action: onStartLive} : null;

 return <div className="tonight" aria-label="首页">
  <section className={`tonight-hero tone-${status.tone}`} aria-labelledby="tonight-status">
   <div className="tonight-hero-head">
    <Avatar account={account} size={44}/>
    <div><strong>{account.nickname || "当前账号"}</strong>{trial && <SystemPickNote/>}<small>{tonightDate()}</small></div>
    <button type="button" className="tonight-add" onClick={onAddAccount}><Icon name="userplus"/>添加账号</button>
   </div>
   <div className="tonight-hero-body" aria-live="polite">
    <h2 id="tonight-status">{status.tone === "live" && <i className="tonight-dot" aria-hidden="true"/>}{status.title}</h2>
    {status.body && <p>{status.body}</p>}
   </div>
   <div className="tonight-hero-actions">
    {big && <button type="button" className="tonight-big" onClick={big.action}><Icon name="play"/>{big.label}</button>}
    {!active && enabled && view && air.kind !== "live" && <button type="button" className="tonight-recheck" disabled={air.kind === "checking"} onClick={() => void checkAir()}><Icon name="refresh"/>{air.kind === "checking" ? "正在看…" : "再看一次"}</button>}
   </div>
  </section>

  <nav className="tonight-entries" aria-label="可以做的事">
   <button type="button" className="tonight-entry" onClick={active ? onOpenLive : onStartLive} disabled={!enabled && !active}>
    <span className="tonight-entry-icon" aria-hidden="true"><Icon name="play"/></span>
    <span><b>{active ? "回到陪跑" : "开始陪跑"}</b><small>{active ? "正在陪跑，点回去看建议" : "开播后点这里，一次一条建议"}</small></span>
    <Icon name="right" className="tonight-chev"/>
   </button>
   <button type="button" className="tonight-entry" onClick={onPrep}>
    <span className="tonight-entry-icon" aria-hidden="true"><Icon name="chat"/></span>
    <span><b>播前准备</b><small className="tonight-prep-line">{prepLine(view?.prep)}</small></span>
    <Icon name="right" className="tonight-chev"/>
   </button>
   <button type="button" className="tonight-entry" onClick={() => onReview(last?.session_id)}>
    <span className="tonight-entry-icon" aria-hidden="true"><Icon name="chart"/></span>
    <span><b>看复盘</b><small className="tonight-review-line">{reviewLine}</small></span>
    <Icon name="right" className="tonight-chev"/>
   </button>
  </nav>

  {!trial && onTryOthers && !active && air.kind === "offline" && <section className="tonight-portrait tg-try-card" aria-label="让系统帮我找一个正在开播的主播"><p className="tonight-line">自己还没开播？可以让系统帮你找一个正在开播的主播，先看看陪跑效果。</p><button type="button" className="btn btn-outline" onClick={onTryOthers}>让系统帮我找一个正在开播的主播</button></section>}
  <section className="tonight-portrait" aria-label="画像">
   <div className="tonight-portrait-head"><h3>我的画像</h3><span className={`tonight-chip ${portrait.tone}`}>{portrait.label}</span></div>
   <p className="tonight-line">{line ? `「${line}」` : portrait.tone === "busy" ? "画像出来后，一句话人设会显示在这里。" : personaOf(profile) ? TONE_MISSING_LINE : "还没有画像，去画像页看看。"}</p>
   <button type="button" className="link tonight-more" onClick={onProfile}>看画像 <Icon name="right"/></button>
  </section>

 </div>;
}

/* 账号接入页 = 「已接入的账号」列表。
   页面里那套「选平台 / 输入 / 确认」表单和 40px 大标题去掉了（顶栏已有「账号接入」），接入新账号一律走向导。
   每行：头像、昵称、当前标签、「系统帮你找的体验账号」小字、平台和账号、画像进度、抖音连接状态，行尾「设为当前」「移除」。
   「移除」先弹页面内确认，一律归档（POST /remove）；系统帮找的账号和自己的账号一样。 */
import {useEffect, useRef, useState, type ReactNode} from "react";
import {analysisPhase, analysisMessage} from "./display";
import {DesignAvatar, DesignIcon, PlatformLogo} from "./design";
import {AnalysisProgress} from "./AnalysisProgress";
import {APIError} from "./client";
import {SystemPickNote, isTrial} from "./TrialGuide";
import {KS_CONNECT_NOTE} from "./display";
import "./accounts.css";

export interface AccountOverview {
  /** none 还没分析 · running 正在分析 · first 第一版（还在补全）· first_done 第一版 · done 已完成 · stopped 分析暂停 · failed 这次没整理出来 */
  portrait: "none" | "running" | "first" | "first_done" | "done" | "stopped" | "failed" | null;
  douyin_connected: boolean | null;
  sessions: number;
}

export interface ClaudeAccountPageProps {
  accounts: any[];
  currentId: string;
  busy: boolean;
  onSelect: (key: string) => void;
  onAdd: () => void;
  /** 「让系统帮我找一个正在开播的主播」（已有系统帮找的账号时是「换一个」）；功能没开时不传。 */
  onTry?: () => void;
  /** 归档这个账号（自己的和系统帮找的一样）；失败时抛出（弹窗里给人话提示）。 */
  onRemove: (account: any) => Promise<void>;
  onAuthorization?: () => void;
  profile?: any;
  analysisStarting?: boolean;
  progressUnavailable?: boolean;
  onReloadProgress?: () => void;
  analysisWaiting?: boolean;
  onRetryAnalysis?: () => void;
  onShowProfile?: () => void;
  connectionPanel?: ReactNode;
}

const platformName = (platform: string) => platform === "kuaishou" ? "快手" : "抖音";
const PORTRAIT_TEXT: Record<string, [string, "ok" | "work" | "muted"]> = {
  none: ["还没分析", "muted"],
  running: ["正在分析", "work"],
  first: ["第一版（还在补全）", "work"],
  first_done: ["第一版", "ok"],
  done: ["已完成", "ok"],
  stopped: ["分析暂停", "work"],
  failed: ["这次没整理出来", "work"],
};

/** 移除后会切到哪个账号：最近接入的另一个自己的账号 → 系统帮找的账号 → 没有（和后端同一个顺序）。 */
export function successorOf(accounts: any[], removedId: string): any | null {
  // 后端 _next_current 按（自己的账号, confirmed_at, rowid）倒序；/workspace 的账号按 rowid 排，
  // 所以接入时间相同或缺失时，列表里靠后的（后加入的）优先。
  const rest = accounts.map((item, index) => ({item, index})).filter(({item}) => item.id !== removedId);
  rest.sort((a, b) => Number(!isTrial(b.item)) - Number(!isTrial(a.item))
    || String(b.item.confirmed_at || "").localeCompare(String(a.item.confirmed_at || ""))
    || b.index - a.index);
  return rest[0]?.item || null;
}

/** 被拒或失败时的人话提示（不带服务商名、不带错误码原文）。 */
export function removeProblem(cause: unknown, _trial = false): string {
  const code = cause instanceof APIError ? cause.code || "" : "";
  if (code === "account_live_running" || code === "account_closing") return "这个账号正在陪跑或还在整理复盘。先停止陪跑，等复盘整理完再移除。";
  if (code === "account_analysis_stopping") return "正在停止这个账号的分析，过几秒再点一次「移除这个账号」。";
  if (code === "account_not_found") return "这个账号已经不在了，刷新页面看看。";
  if (code === "unsaved_changes") return "当前账号还有没保存的修改。先保存或放弃本页修改，再移除。";
  if (code === "account_busy") return "上一次切换或移除还没完成，稍等几秒再试。";
  return "这次没能移除，原来的资料都还在，请稍后再试。";
}

function RemoveDialog({account, accounts, currentId, onCancel, onRemove}: {account: any; accounts: any[]; currentId: string; onCancel: () => void; onRemove: (account: any) => Promise<void>}) {
  const [pending, setPending] = useState(false), [problem, setProblem] = useState("");
  const cancel = useRef<HTMLButtonElement>(null), box = useRef<HTMLDivElement>(null);
  const sessions = (account.overview as AccountOverview | undefined)?.sessions ?? 0;
  const next = account.id === currentId ? successorOf(accounts, account.id) : undefined;
  // 打开时焦点到「先不移除」；关掉后回到打开它的「移除」按钮（还在页面上时）。
  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    cancel.current?.focus();
    return () => {if (opener?.isConnected) opener.focus();};
  }, []);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !pending) {event.preventDefault(); onCancel(); return;}
      if (event.key !== "Tab" || !box.current) return;
      // 焦点只在弹窗里循环。
      const items = Array.from(box.current.querySelectorAll<HTMLElement>("button:not(:disabled), [href], [tabindex]:not([tabindex='-1'])"));
      if (!items.length) {event.preventDefault(); return;}
      const first = items[0], last = items[items.length - 1], inside = box.current.contains(document.activeElement);
      if (event.shiftKey && (!inside || document.activeElement === first)) {event.preventDefault(); last.focus();}
      else if (!event.shiftKey && (!inside || document.activeElement === last)) {event.preventDefault(); first.focus();}
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pending, onCancel]);
  async function confirm() {
    setPending(true); setProblem("");
    try {await onRemove(account);}
    catch (cause) {setProblem(removeProblem(cause)); setPending(false);}
  }
  return <div className="backdrop acct-remove-backdrop" role="presentation" onClick={event => {if (event.target === event.currentTarget && !pending) onCancel();}}>
    <div ref={box} className="modal acct-remove" role="alertdialog" aria-modal="true" aria-labelledby="acct-remove-title" aria-describedby="acct-remove-body">
      <h2 className="modal-title" id="acct-remove-title">移除「{account.nickname || "这个账号"}」？</h2>
      <p className="modal-body" id="acct-remove-body">{`这个账号的画像、${sessions} 场陪跑和复盘、观众记忆都不再显示。以后可以重新接入，但会从头开始分析。`}</p>
      {next !== undefined && <p className="acct-remove-note">这是当前账号，移除后{next ? `会切到「${next.nickname || "另一个账号"}」` : "会回到「接入你的直播账号」"}。</p>}
      {problem && <p className="acct-remove-problem" role="alert">{problem}</p>}
      <div className="modal-actions">
        <button ref={cancel} type="button" className="btn btn-ghost" disabled={pending} onClick={onCancel}>先不移除</button>
        <button type="button" className="btn btn-danger" disabled={pending} onClick={() => void confirm()}>{pending ? "正在移除…" : "移除这个账号"}</button>
      </div>
    </div>
  </div>;
}

function AccountRow({account, current, busy, onSelect, onRemove}: {account: any; current: boolean; busy: boolean; onSelect: () => void; onRemove: () => void}) {
  const trial = isTrial(account);
  const overview = account.overview as AccountOverview | undefined;
  const portrait = overview?.portrait ? PORTRAIT_TEXT[overview.portrait] : undefined;
  const handle = account.handle || account.uid;
  return <li className={`acct-row${current ? " current" : ""}`}>
    <DesignAvatar account={account} size={48}/>
    <div className="acct-row-main">
      <div className="acct-row-name"><b>{account.nickname || "未命名账号"}</b>{current && <span className="acct-tag now">当前</span>}</div>
      {trial && <SystemPickNote className="acct-sp-note"/>}
      <div className="acct-row-meta">
        <span className="acct-plat"><PlatformLogo platform={account.platform} size={16}/>{platformName(account.platform)}{handle ? ` · ${handle}` : ""}</span>
        {portrait && <span className={`acct-state ${portrait[1]}`}>画像：{portrait[0]}</span>}
        {/* 抖音连接核对的是登录的人就是这个账号本人：系统帮找的是别人的账号，不提示连接。 */}
      </div>
      {/* 快手没有连接入口，说清楚不影响使用。 */}
      {!trial && account.platform === "kuaishou" && <small className="acct-ks-note">{KS_CONNECT_NOTE}</small>}
    </div>
    <div className="acct-row-actions">
      {!current && <button type="button" className="btn btn-outline btn-sm acct-set" disabled={busy} onClick={onSelect}>设为当前</button>}
      <button type="button" className="acct-remove-btn" disabled={busy} aria-label={`移除「${account.nickname || "这个账号"}」`} onClick={onRemove}>移除</button>
    </div>
  </li>;
}

function AnalysisStatus(props: ClaudeAccountPageProps) {
  const {profile, analysisStarting, progressUnavailable, onReloadProgress, analysisWaiting, onRetryAnalysis, onShowProfile, busy} = props;
  const job = profile?.job, state = profile?.analysis_state;
  const running = analysisStarting || job?.status === "running";
  const stopped = job && !running && !state?.ready;
  if (running && !analysisStarting && !progressUnavailable && profile?.analysis_progress) return <AnalysisProgress progress={profile.analysis_progress}/>;
  // 已有画像且没在跑：列表那一行已经写了「画像：已完成」，这里不再重复一张卡。
  if (!(analysisStarting || running || stopped || progressUnavailable)) return null;
  return <section className={`card analysis-progress acct-analysis ${stopped ? "analysis-stopped" : ""}`} role={job?.status === "failed" ? "alert" : "status"} aria-live="polite" aria-label="账号分析进度">
    <div className="analysis-progress-title">{running && !progressUnavailable && <span className="spinner" aria-hidden="true"/>}<div><h3>{progressUnavailable ? "暂时无法读取分析进度" : analysisStarting ? "正在启动账号分析" : running ? "正在分析账号资料" : job?.status === "failed" ? "本次分析未完成" : ["paused", "cancelled"].includes(job?.status) ? "本次分析已暂停" : "本次暂未生成可展示画像"}</h3><strong>{analysisStarting ? "正在确认账号并建立分析任务" : analysisPhase(job?.phase)}</strong></div></div>
    <p>{analysisStarting ? "请稍候，任务建立后会显示真实处理阶段。" : analysisMessage(job)}</p>
    {running && !progressUnavailable && <p className="hint">{analysisWaiting ? "第一版画像出来后，会为你打开画像页。" : "当前任务仍在进行，可以稍后回到此页查看。"}</p>}
    {progressUnavailable && <><p>连续读取状态失败，已暂停自动检查；后台任务状态尚未确认。</p><button type="button" className="btn btn-primary" disabled={busy} onClick={onReloadProgress}>刷新进度</button></>}
    {stopped && <><p className="hint">已保存的资料保留。你可以核对账号后手动重试，不会自动重复调用。</p>{onRetryAnalysis && <button type="button" className="btn btn-primary" disabled={busy} onClick={onRetryAnalysis}>{job?.pause_reason === "index_incomplete" || job?.pause_reason === "index_failed" ? "继续分析" : "重试分析"}</button>}</>}
    {state?.ready && !running && onShowProfile && <button type="button" className="btn btn-primary" disabled={busy} onClick={onShowProfile}>查看主播画像</button>}
  </section>;
}

/** MOB-25 ①：可折叠卡右侧「展开 ▾ / 收起 ▴」。 */
function Fold({title, sub, children}: {title: string; sub: string; children: ReactNode}) {
  const [open, setOpen] = useState(false);
  return <details className="card account-fold acct-fold" open={open} onToggle={event => setOpen((event.currentTarget as HTMLDetailsElement).open)}>
    <summary><span className="acct-fold-title"><b>{title}</b><small>{sub}</small></span><span className="acct-fold-hint" aria-hidden="true">{open ? "收起 ▴" : "展开 ▾"}</span></summary>
    {children}
  </details>;
}

export function ClaudeAccountPage(props: ClaudeAccountPageProps) {
  const {accounts, currentId, busy, onSelect, onAdd, onTry, onRemove, onAuthorization} = props;
  const [removing, setRemoving] = useState<any | null>(null);
  // 列表变了（移除成功、别处删了）就关掉弹窗。
  useEffect(() => {if (removing && !accounts.some(item => item.id === removing.id)) setRemoving(null);}, [accounts, removing]);
  if (!accounts.length) return <div className="page acct-page">
    <section className="card acct-empty">
      <span className="acct-empty-ic" aria-hidden="true"><DesignIcon name="userplus"/></span>
      <h2>接入你的直播账号</h2>
      <p>填一下你的抖音或快手账号，资料来自部署者接入的数据源；演示模式只用虚构内容。之后开播陪跑、播前准备、播后复盘都按你来。</p>
      <div className="acct-empty-actions">
        <button type="button" className="btn btn-primary btn-lg" disabled={busy} onClick={onAdd}>填我自己的账号 <DesignIcon name="arrow"/></button>
        {onTry && <button type="button" className="btn btn-outline btn-lg" disabled={busy} onClick={onTry}>让系统帮我找一个正在开播的主播</button>}
      </div>
      <p className="acct-empty-foot">不用提供平台登录密码。</p>
    </section>
  </div>;
  const current = accounts.find(item => item.id === currentId);
  return <div className="page acct-page">
    {current && <AnalysisStatus {...props}/>}
    <section className="card acct-list-card" aria-labelledby="acct-list-title">
      <div className="acct-list-head"><h2 id="acct-list-title">已接入的账号</h2><span>{accounts.length} 个</span></div>
      <ul className="acct-list" aria-label="已接入的账号">
        {accounts.map(item => <AccountRow key={item.id} account={item} current={item.id === currentId} busy={busy} onSelect={() => onSelect(item.id)} onRemove={() => setRemoving(item)}/>)}
      </ul>
      <button type="button" className="btn btn-outline acct-add" disabled={busy} onClick={onAdd}><DesignIcon name="userplus"/>再添加一个账号</button>
      {onTry && <button type="button" className="btn btn-ghost acct-add acct-pick" disabled={busy} onClick={onTry}>{accounts.some(item => isTrial(item)) ? "换一个系统帮找的主播" : "让系统帮我找一个正在开播的主播"}</button>}
    </section>
    {current?.platform === "douyin" && !isTrial(current) && props.connectionPanel}
    {onAuthorization && <Fold title="数据接入范围" sub="哪些能拿到、哪些还没接">
      <p className="acct-fold-body">当前可分析公开主页、作品、可见评论与实际可得的数据源资料（受众分布）。授权粉丝明细、精确场次统计和礼物收益还没接入。</p>
      <button type="button" className="btn btn-outline" onClick={onAuthorization}>查看数据接入范围</button>
    </Fold>}
    {removing && <RemoveDialog account={removing} accounts={accounts} currentId={currentId} onCancel={() => setRemoving(null)} onRemove={async account => {await onRemove(account); setRemoving(null);}}/>}
  </div>;
}

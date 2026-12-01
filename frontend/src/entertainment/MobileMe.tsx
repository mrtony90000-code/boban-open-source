import {useEffect, useRef} from "react";
import {Icon} from "./design";
import {useBottomSheet} from "./sheetGestures";
import "./mobile.css";
import "./changelog.css";
import {useFeedbackAvailable} from "./feedback";
import {ResetEntry} from "./WorkspaceReset";
import {useModalFocus} from "./DialogShell";

/* 手机版（≤760px）「我的」：底部标签栏只留 首页 / 画像 / 陪跑 / 复盘 / 我的（确认）。
   主播账号切换与接入、账号接入页、播前准备入口、帮助（含问题反馈）、账号设置都收在这里；桌面版不显示这个入口。 */
type MeAccount = {id: string; nickname?: string; platform?: string; trial?: boolean; mode?: string; account_source?: string};
export type MobileMeProps = {
 accounts: MeAccount[];
 currentId: string;
 switchDisabled?: boolean;
 onSelect: (id: string) => void;
 onAddAccount: () => void;
 onOpenConnection: () => void;
 onOpenPrep?: () => void;
 trialEnabled: boolean;
 liveNow: boolean;
 onWelcome: () => void;
 onTry: () => void;
 onFeedback?: () => void;
 onPrivacy?: () => void;
 onChangelog?: () => void;
 changelogNew?: boolean;
 phoneMasked?: string;
 onAccountSettings?: () => void;
 onClose: () => void;
};

const platformName = (platform?: string) => platform === "kuaishou" ? "快手" : "抖音";
const isTrialAccount = (item: MeAccount) => item.account_source === "system_pick" || item.trial === true || item.mode === "trial";

export function MobileMe({accounts, currentId, switchDisabled, onSelect, onAddAccount, onOpenConnection, onOpenPrep, trialEnabled, liveNow, onWelcome, onTry, onFeedback, onPrivacy, onChangelog, changelogNew, phoneMasked, onAccountSettings, onClose}: MobileMeProps) {
 const sheet = useRef<HTMLElement>(null);
 useBottomSheet(sheet, onClose);
 const feedback = useFeedbackAvailable() && !!onFeedback;
 // 屏幕变宽（转横屏超过 760px）时这个弹层没有样式，直接关掉。
 useEffect(() => {
  if (typeof window.matchMedia !== "function") return;
  const query = window.matchMedia("(max-width: 760px)");
  const change = () => {if (!query.matches) onClose();};
  change();
  query.addEventListener?.("change", change);
  return () => query.removeEventListener?.("change", change);
 }, []);
 // E8 / UX-21：Tab 圈在面板里，Esc 关闭，关后焦点回到「我的」。
 useModalFocus(sheet, onClose);
 const pick = (fn: () => void) => () => {onClose(); fn();};
 return <div className="mm-backdrop" onClick={event => {if (event.target === event.currentTarget) onClose();}}>
  <section ref={sheet} className="mm-sheet" role="dialog" aria-modal="true" aria-label="我的" tabIndex={-1}>
   <div className="mm-grab" aria-hidden="true" data-sheet-handle/>
   <header className="mm-head" data-sheet-handle><h2>我的</h2><button type="button" className="mm-close" aria-label="关闭" onClick={onClose}><Icon name="x"/></button></header>
   {/* 播前准备是「播前—播中—播后」的第一步，单独提到最上面。 */}
   {onOpenPrep && <div className="mm-group" role="group" aria-label="直播">
    <h3>直播</h3>
    {onOpenPrep && <button type="button" className="mm-row" onClick={pick(onOpenPrep)}><Icon name="calendar"/><span className="mm-text"><b>播前准备</b><small>可选：把今晚的节奏提前准备好</small></span><Icon name="right" className="mm-chev"/></button>}
   </div>}
   <div className="mm-group" role="group" aria-label="主播账号">
    <h3>主播账号</h3>
    {accounts.map(item => <button key={item.id} type="button" className="mm-row" aria-current={item.id === currentId ? "true" : undefined} disabled={switchDisabled && item.id !== currentId} onClick={pick(() => {if (item.id !== currentId) onSelect(item.id);})}>
     <span className="mm-ava" aria-hidden="true">{(item.nickname || "?").slice(0, 1)}</span>
     <span className="mm-text"><b>{item.nickname || "未命名账号"}</b><small>{platformName(item.platform)}{isTrialAccount(item) ? " · 系统帮你找的体验账号" : ""}</small></span>
     {item.id === currentId ? <span className="mm-tag">当前</span> : <Icon name="right" className="mm-chev"/>}
    </button>)}
    <button type="button" className="mm-row mm-add" onClick={pick(onAddAccount)}><Icon name="userplus"/><span className="mm-text"><b>接入新账号</b></span></button>
    <button type="button" className="mm-row" onClick={pick(onOpenConnection)}><Icon name="link"/><span className="mm-text"><b>账号接入与连接</b><small>查账号；连接抖音登录要在电脑上操作</small></span><Icon name="right" className="mm-chev"/></button>
   </div>
   <div className="mm-group" role="group" aria-label="帮助">
    <h3>帮助</h3>
    {trialEnabled && <button type="button" className="mm-row" disabled={liveNow} onClick={pick(onWelcome)}><span className="mm-text"><b>新手引导</b><small>{liveNow ? "正在陪跑，下播后再看" : "从头再看一遍"}</small></span><Icon name="right" className="mm-chev"/></button>}
    {trialEnabled && <button type="button" className="mm-row" disabled={liveNow} onClick={pick(onTry)}><span className="mm-text"><b>让系统帮我找一个正在开播的主播</b><small>{liveNow ? "正在陪跑，下播后再试" : "和自己的账号一样用，不影响对方"}</small></span><Icon name="right" className="mm-chev"/></button>}
    {onPrivacy && <button type="button" className="mm-row" onClick={pick(onPrivacy)}><span className="mm-text"><b>数据与隐私</b><small>看什么、存在哪、怎么删</small></span><Icon name="right" className="mm-chev"/></button>}
    {feedback && onFeedback && <button type="button" className="mm-row" onClick={pick(onFeedback)}><span className="mm-text"><b>问题反馈</b><small>遇到问题或有想法，直接告诉我们</small></span><Icon name="right" className="mm-chev"/></button>}
    {onChangelog && <button type="button" className="mm-row" aria-label={changelogNew && !liveNow ? "更新日志（有新的更新），最近改了什么" : undefined} onClick={pick(onChangelog)}><span className="mm-text"><b>更新日志{changelogNew && !liveNow && <span className="bb-new-badge" aria-hidden="true">新</span>}</b><small>最近改了什么</small></span><Icon name="right" className="mm-chev"/></button>}
   </div>
   {onAccountSettings && <div className="mm-group" role="group" aria-label="账号设置">
    <h3>账号设置</h3>
    <button type="button" className="mm-row" onClick={pick(onAccountSettings)}><Icon name="user"/><span className="mm-text"><b>账号设置</b><small>{phoneMasked ? `${phoneMasked} · ` : ""}退出登录、注销账号</small></span><Icon name="right" className="mm-chev"/></button>
   </div>}
   {/* 清空全部资料放在「我的」最底部。 */}
   <ResetEntry className="mm-reset" onOpen={onClose}/>
  </section>
 </div>;
}

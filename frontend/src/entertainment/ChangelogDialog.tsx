/* 「更新日志」弹窗：按日期从新到旧，每条说「你会感受到什么变化」。
   入口在帮助菜单和手机「我的」；全站 openChangelog() 打开同一个弹窗。打开即算看过，红点消失。
   规则：不提外部服务商、不写技术细节（内容由 npm run check:changelog 检查）。 */
import {useEffect, useState} from "react";
import {DialogShell} from "./DialogShell";
import {dayLabel, loadChangelog, markChangelogSeen, TYPE_LABEL, type ChangeDay} from "./changelog";
import "./changelog.css";

export function ChangelogDialog({onClose}: {onClose: () => void}) {
 const [days, setDays] = useState<ChangeDay[] | null>(null), [failed, setFailed] = useState(false);
 useEffect(() => {
  let alive = true;
  loadChangelog().then(value => {if (!alive) return; setDays(value); markChangelogSeen(value);}).catch(() => {if (alive) setFailed(true);});
  return () => {alive = false;};
 }, []);
 return <DialogShell label="更新日志" onClose={onClose} size="large" className="bb-changelog">
  <h2 className="bb-dialog-title">更新日志</h2>
  <p className="bb-dialog-lead">播伴AI最近改了什么，用起来会有哪些不一样。</p>
  {failed ? <p className="bb-changelog-empty">暂时打不开更新日志，稍后再试。</p>
   : !days ? <p className="bb-changelog-empty" role="status">正在打开…</p>
   : !days.length ? <p className="bb-changelog-empty">还没有更新记录。</p>
   : days.map(day => <section key={day.date} className="bb-changelog-day" aria-labelledby={`changelog-${day.date}`}>
    <h3 id={`changelog-${day.date}`}>{dayLabel(day.date)}</h3>
    <ul>{day.items.map((item, index) => <li key={index}><span className={`bb-changelog-tag bb-changelog-${item.type}`}>{TYPE_LABEL[item.type] || "优化"}</span><span className="bb-changelog-text">{item.text}</span></li>)}</ul>
   </section>)}
  <div className="bb-dialog-actions"><button type="button" className="btn btn-primary" onClick={onClose}>知道了</button></div>
 </DialogShell>;
}

/* L-8（R3）：同时陪跑的场次到上限时，直接列出正在陪跑的场次，每场带「停止这场」「去看看」。
   列表来自 B-3 的 GET /live/running；停止沿用 POST /live/{sid}/stop（按工作区，不按账号）。
   接口暂不可用时只留报错原文，不猜场次。 */
import {useEffect, useRef, useState} from "react";
import {api} from "./client";
import {loadRunningSessions, runningFor, type RunningSession} from "./liveRoomR3";

type Props = {
 /** 当前页面的账号：它本身没在陪跑，不在列表里。 */
 accountId: string;
 /** 服务器时间（本页时钟 + 测得的偏差）。 */
 serverNow: () => number;
 /** 「去看看」：切到那个账号的陪跑页；外面没给时不显示这个按钮。 */
 onOpenAccount?: (accountId: string) => void;
 /** 停掉一场之后，「开始这一场」。 */
 onStart: () => void;
 busy?: boolean;
};

export function LiveLimitPanel({accountId, serverNow, onOpenAccount, onStart, busy}: Props) {
 const [sessions, setSessions] = useState<RunningSession[] | null>(null);
 const [globalFull, setGlobalFull] = useState(false);
 const [failed, setFailed] = useState(false);
 const [stopping, setStopping] = useState<string | null>(null);
 const [stopped, setStopped] = useState<string | null>(null);
 const [stopError, setStopError] = useState("");
 const alive = useRef(true);
 useEffect(() => () => {alive.current = false;}, []);
 async function refresh() {
  try {
   const value = await loadRunningSessions();
   if (!alive.current) return;
   setSessions(value.sessions.filter(item => item.account_id !== accountId)); setGlobalFull(!!value.global_full); setFailed(false);
  } catch {
   if (alive.current) setFailed(true);
  }
 }
 useEffect(() => {void refresh();}, [accountId]);
 async function stop(item: RunningSession) {
  setStopping(item.id); setStopError("");
  try {
   await api(`/live/${encodeURIComponent(item.id)}/stop`, "POST", {});
   if (!alive.current) return;
   setStopped(item.nickname || "这一场");
   await refresh();
  } catch {
   if (alive.current) setStopError("这一场没停下来，请再点一次，或去那个账号的陪跑页停止。");
  } finally {
   if (alive.current) setStopping(null);
  }
 }
 if (failed) return null;
 if (!sessions) return <p className="live-limit-loading" role="status">正在列出陪跑中的场次…</p>;
 return <div className="live-limit" aria-label="正在陪跑的场次">
  {stopped && <div className="live-limit-done" role="status"><span>已停止「{stopped}」，现在可以开始这一场了。</span><button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={onStart}>开始陪跑</button></div>}
  {sessions.length ? <ul className="live-limit-list">{sessions.map(item => <li key={item.id}>
   <div className="live-limit-who"><strong>{item.nickname || "另一个账号"}</strong><small>{item.status === "stopping" ? "正在停止" : runningFor(item.started_at, serverNow())}</small></div>
   <div className="live-limit-actions">
    {item.status !== "stopping" && <button type="button" className="btn btn-outline btn-sm" disabled={!!stopping || busy} onClick={() => void stop(item)}>{stopping === item.id ? "正在停止…" : "停止这场"}</button>}
    {onOpenAccount && <button type="button" className="btn btn-ghost btn-sm" disabled={busy} onClick={() => onOpenAccount(item.account_id)}>去看看</button>}
   </div>
  </li>)}</ul> : !stopped && <p className="live-limit-empty">{globalFull ? "现在同时陪跑的主播太多，名额满了。请过几分钟再点「开始陪跑」。" : "刚才的场次已经停下，现在可以开始。"}</p>}
  {!sessions.length && !stopped && !globalFull && <button type="button" className="btn btn-primary btn-sm" disabled={busy} onClick={onStart}>开始陪跑</button>}
  {stopError && <p className="live-limit-error" role="status">{stopError}</p>}
 </div>;
}

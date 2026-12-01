import {useEffect, useState} from "react";
import {DesignIcon} from "./design";
import {type ConnectionView, type DouyinConnectionPanelProps} from "./connectionTypes";
import {useDouyinConnection} from "./useDouyinConnection";
import {ErrorNotice} from "./ErrorNotice";
import {toNotice} from "./notice";
import {usePhone} from "./usePhone";
import "./douyinConnection.css";

const INSTALL_NOTE = "助手只能访问抖音创作者平台、douyin.com 和这个播伴AI网站。你确认前不会读取 Cookie。这不是抖音官方授权，可能违反平台规则，并导致登录失效或账号受限。";
const INTRO_NOTE = "用 Chrome 连接助手，在抖音官网由你本人登录并核对账号。";
const VERIFY_NOTE = "服务器会向抖音官网核对账号。只有和你选择的账号一致，才会加密保存 Cookie。";
const BOUNDARY_NOTE = "能读到哪些数据，以实际结果为准。粉丝明细、礼物收益等数据不一定能读到。";

/** Only trusted installation artifacts are linked; a missing package is not a download. */
export function connectionDownload(view: ConnectionView | null): string | null {
  const installation = view?.installation;
  if (!installation?.download_url || !installation.sha256 || !/^[a-f0-9]{64}$/i.test(installation.sha256)) return null;
  try {
    const url = new URL(installation.download_url, window.location.origin);
    if (url.origin !== window.location.origin || url.username || url.password || url.search || url.hash || !url.pathname.endsWith(".zip")) return null;
    return url.href;
  } catch {return null;}
}

function resultDescription(view: ConnectionView): string {
  const attempt = view.attempt;
  if (!attempt) return "登录后还需核对账号并确认，一次连接验证不会自动替你开始分析。";
  if (attempt.state === "awaiting_confirmation") return "请在抖音官网完成登录，再到连接助手窗口核对账号并确认。确认前不会读取登录信息。";
  if (attempt.state === "validating") return "正在核对本次连接结果，请稍候。不要重复提交登录信息。";
  if (attempt.state === "cancelled") return "本次连接验证已取消；公开账号分析和已有资料保留。";
  if (attempt.state === "expired") return "本次连接验证已过期，请重新开始并在助手窗口确认。";
  if (attempt.state === "interrupted") return "上次连接验证已中断，不会自动重新发送登录信息；可以重新开始。";
  if (attempt.result_detail === "new_connection_available") return "旧版验证未建立连接。新版已支持向抖音官网核实账号归属，请更新连接助手到最新版后点击开始连接，并本人确认新的加密保存与数据使用范围。";
  if (attempt.state === "identity_unverified") return attempt.result_detail === "identity_verification_unavailable" ? "本次未建立新连接，也未保存本次登录信息。当前验证方式无法确认账号归属，重复操作不会解决。这不表示你登录了不同账号。" : "尚未核实登录账号身份，未建立新连接，也未保存本次登录信息。请查看当前验证能力或点「刷新」再看一次。";
  if (attempt.state === "verified" && view.connection.state === "connected" && view.connection.identity_state === "matched") return `已核实账号：${view.account.nickname}${view.account.handle ? `（抖音号：${view.account.handle}）` : ""}`;
  const result = attempt.result_code;
  const descriptions: Record<string, string> = {
    identity_unverified: "尚未核实登录账号的身份，未建立新连接或保存本次登录信息。",
    identity_mismatch: "登录账号与所选账号不一致；本次登录信息未保存，请核对后再试。",
    provider_forbidden: "本次数据读取未获允许，未建立新连接；公开资料仍可使用。",
    provider_rate_limited: "数据服务暂时繁忙，请稍后再试；不会自动重复请求。",
    provider_timeout: "本次验证等待超时，请稍后重新开始；不会自动重复请求。",
    capability_empty: "本次未取得可核验的数据，未建立新连接。",
    cookie_scope_unsupported: "当前登录状态暂不受连接助手支持，本次未建立新连接。",
    preview_unavailable: "尚未取得官网账号线索，请在抖音官网核对登录状态后再试。",
    connection_handle_conflict: "页面抖音号与当前记录不一致，请切换官网账号或更新播伴AI里的账号资料。",
    connection_preview_unavailable: "尚未取得官网账号线索，请在抖音官网核对登录状态后再试。",
    connection_upstream_timeout: "本次连接验证等待超时，未建立新连接；可以重新开始。",
    connection_upstream_unavailable: "数据服务暂时未能响应，未建立新连接；可以稍后重试。",
    connection_identity_mismatch: "官网登录的账号和播伴AI里要连接的账号不同，没有连接上。请核对官网账号后重新连接。",
    connection_session_expired: "登录信息已失效。请在抖音官网本人重新登录，再开始连接；不用清空资料。",
    connection_identity_response_invalid: "官网身份响应未能核对，未建立新连接。请不要连续重复提交，可以稍后再试。",
    connection_identity_rejected: "官网未接受本次身份核验。未建立新连接，请稍后重试或反馈结果。",
    connection_provider_unavailable: "连接验证暂时无法使用，未建立新连接；公开资料分析仍可继续。",
    connection_capability_empty: "本次没有返回可核验的数据；尚未连接，也未保存本次登录信息。",
    connection_upstream_rejected: "数据服务未接受本次验证；尚未连接，也不会自动重试。",
    connection_response_limit: "本次返回结果未能完成核验，未建立新连接；请稍后再试。",
  };
  return descriptions[result ?? ""] || "本次连接验证未完成，没有连接上；可以点「刷新」后再试一次。";
}
function stateTitle(view: ConnectionView | null): string {
  if (view?.attempt?.state === "validating") return "正在验证连接";
  if (view?.attempt?.state === "awaiting_confirmation") return "等待你在助手中确认";
  if (view?.attempt?.state === "identity_unverified") return "本次未连接";
  if (view?.attempt?.state === "failed") return "本次连接验证失败";
  if (view?.attempt?.state === "verified" && view.connection.state === "connected" && view.connection.identity_state === "matched") return "已连接";
  if (view?.connection.state === "connected" && view.connection.identity_state === "matched") return "已有连接记录，本次尚未核验";
  if (view?.connection.state === "reconnect_required") return "需要重新连接";
  if (view?.connection.state === "disconnected") return "已从播伴AI断开";
  return "尚未连接抖音账号";
}

export function DouyinConnectionPanel(props: DouyinConnectionPanelProps) {
  const connection = useDouyinConnection(props);
  const [installationOpen, setInstallationOpen] = useState(false), [confirmDisconnect, setConfirmDisconnect] = useState(false);
  // a read error from before the streamer did anything here is not shown in red.
  const [acted, setActed] = useState(false);
  const {view, action, loading, error, helper, preview, pending} = connection;
  const accountKey = `${props.workspace.identity ?? ""}:${props.workspace.epoch}:${props.account?.id ?? ""}:${props.account?.revision ?? ""}`;
  useEffect(() => {setInstallationOpen(false); setConfirmDisconnect(false); setActed(false);}, [accountKey]);
  useEffect(() => {if (helper === "missing" || helper === "incompatible") setInstallationOpen(true);}, [helper]);
  const download = connectionDownload(view);
  const disabled = !connection.canUse || loading || !!action;
  const activeConnection = view?.connection.state === "connected" && view.connection.identity_state === "matched";
  const canDisconnect = !!view?.connection.id && (activeConnection || view.connection.state === "reconnect_required");
  const oldConnection = activeConnection && !!view?.attempt && view.attempt.state !== "verified";
  // 已连接时只留一行状态和一个「断开连接」；重新读取、检查有效性、重新验证收进「连接有问题？」。
  const compact = activeConnection && !pending;
  // 手机上做不了连接（要电脑 Chrome 装连接助手），直接说清楚，不给走不通的按钮。
  const phone = usePhone();
  const phoneOnly = phone && !activeConnection && !pending;
  /** 授权三条和「详细说明」：完整卡片和一行状态共用同一段原文。 */
  const dataUse = () => <div className="dc-data-use" role="note" aria-label="连接后的数据用途">
        <ol className="dc-consent-lines" aria-label="授权说明">
          <li>① <b>用途</b>：读取你本人账号的直播和粉丝统计，用于主播画像和直播建议；实时陪跑时，接收你本人直播间的互动和礼物，不会发弹幕、送礼或点赞；</li>
          <li>② <b>发送给谁</b>：Cookie 会发送给这个网站的服务器、抖音，以及第三方数据服务 TikHub；</li>
          <li>③ <b>随时断开</b>：断开后停止使用并删除网站保存的 Cookie，但无法撤回已经发送给 TikHub 的 Cookie。</li>
        </ol>
        <details className="dc-consent-detail">
          <summary>详细说明</summary>
          <p>更新主播画像时，Cookie 会发送给 TikHub，用来读取你本人账号的直播场次、观看、粉丝和作品受众等统计。TikHub 如何处理 Cookie，以它的条款为准。</p>
          <p>整理后的统计数据会用于画像和直播建议；如果开启了 AI 分析，这些数据会发送给网站配置的 AI 服务。</p>
          <p>更新画像时会读取数据；网站管理员开启自动更新后，也会定期读取，不再单独询问。</p>
          <p>持有这些 Cookie 的人可能可以使用你的抖音账号。请只在你信任的网站上连接；如果担心泄露，请在抖音里退出登录或修改密码。</p>
        </details>
      </div>;
  const [expanded, setExpanded] = useState(false);
  useEffect(() => {setExpanded(false);}, [accountKey]);
  const row = props.variant === "row" && !!props.account;
  // 一行状态：没有进行中的验证、没在确认断开、也没有要看的错误时才收成一行。
  const settled = !pending && !action && !(error && acted) && !connection.pollingPaused && !connection.checkMessage
    && (!view?.attempt || ["verified", "cancelled", "expired"].includes(view.attempt.state));
  if (row && !expanded && settled) {
    const open = !props.enabled || (view && !view.enabled) ? null : () => setExpanded(true);
    return <section className="card acct-conn" aria-label="抖音账号连接">
      <div className="acct-conn-line">
        <span className="acct-conn-title"><b>连接抖音账号</b><small>当前账号：{props.account!.nickname}</small></span>
        {loading && !view ? <span className="acct-conn-state" role="status">正在读取连接状态…</span>
          : activeConnection ? <>
            <span className="acct-conn-state ok" role="status"><DesignIcon name="check"/>已连接</span>
            {canDisconnect && <button type="button" className="btn btn-ghost btn-sm" disabled={disabled} onClick={() => {setExpanded(true); setConfirmDisconnect(true);}}>断开连接</button>}
          </> : <>
            <span className="acct-conn-state">{view?.connection.state === "reconnect_required" ? "连接已失效：重新连接后还可能用上直播粉占比、粉丝团、打赏时段等数据，建议更准（以实际接入结果为准）" : "可选：连接后还可能用上直播粉占比、粉丝团、打赏时段等数据，建议更准（以实际接入结果为准）"}</span>
            {open ? <button type="button" className="btn btn-outline btn-sm acct-conn-desktop" onClick={open}>{view?.connection.state === "reconnect_required" ? "重新连接" : "去连接"}</button>
              : <span className="acct-conn-state">这个网站没有开启抖音登录，不连接也能用。</span>}
            <p className="acct-conn-phone">要在电脑的 Chrome 上操作，不连接也能用。</p>
          </>}
      </div>
      {/* 一行状态下合规 / 免责说明照样在——数据边界句直接显示，其余原文收进折叠。 */}
      <p className="dc-note dc-boundary">{BOUNDARY_NOTE}</p>
      <details className="dc-use-fold"><summary>{activeConnection ? "数据怎么用" : "连接助手说明"}</summary>{dataUse()}<p className="dc-note">{INTRO_NOTE}</p><p className="dc-note">{VERIFY_NOTE}</p><p className="dc-note">{INSTALL_NOTE}</p></details>
    </section>;
  }

  return <section className="card douyin-connection" aria-label="抖音账号连接">
    {row && settled && <button type="button" className="btn btn-ghost btn-sm dc-collapse" onClick={() => {setExpanded(false); setConfirmDisconnect(false);}}>收起 ▴</button>}
    <div className="dc-heading"><span className="fi fi-violet"><DesignIcon name="link"/></span><h3 className="card-title">连接抖音账号</h3></div>
    {!compact && <p className="card-sub">连接后还可能用上直播粉占比、粉丝团和打赏时段等数据，画像和直播建议会更准（以实际接入结果为准）。不连接也能用。</p>}
    {phoneOnly ? <p className="dc-notice dc-phone" role="note">连接抖音账号要在电脑的 Chrome 浏览器上操作。不连接也能用：画像、陪跑、复盘都不受影响。</p>
      : !compact && <p className="dc-note">{INTRO_NOTE}</p>}
    {!props.account ? <p className="dc-notice">先查询并确认主播账号，再连接该账号。公开资料分析无需登录。</p> : <>
      {!compact && <div className="dc-target"><span>播伴AI里的账号</span><strong>{props.account.nickname}</strong><small>{props.account.handle || "抖音号暂未取得"}</small></div>}
      <div className={`dc-status dc-status-${view?.attempt?.state === "identity_unverified" || view?.attempt?.state === "failed" ? "warning" : view?.attempt?.state === "verified" && view.connection.state === "connected" && view.connection.identity_state === "matched" ? "success" : "neutral"}`} role="status" aria-live="polite">
        <strong>{loading && !view ? "正在读取连接状态" : stateTitle(view)}</strong>
        {view && <p>{resultDescription(view)}</p>}
        {view?.attempt?.result_detail === "identity_verification_unavailable" && <p className="dc-next-step">下一步：继续使用本页的公开资料分析与已有准备内容，等待连接功能完善。无需换账号、退出登录或再次提交登录信息。</p>}
        {oldConnection && <p>原有连接保留。本次验证的结果不代表新连接成功。</p>}
      </div>
      {/* 已连接时数据边界这句直接显示在状态行下方，不收进折叠。 */}
      {compact && <p className="dc-note dc-boundary">{BOUNDARY_NOTE}</p>}
      {!props.enabled || (view && !view.enabled) ? <p className="dc-notice">这个网站没有开启抖音登录。你仍可继续使用公开资料分析和已有准备内容。</p> : !compact && !phoneOnly && <p className="dc-note">{VERIFY_NOTE}</p>}
      {/* 已连接时授权说明原文不删，只默认收进「数据怎么用」。 */}
      {(() => {const use = dataUse();
      return compact ? <details className="dc-use-fold"><summary>数据怎么用</summary>{use}<p className="dc-note">{INTRO_NOTE}</p><p className="dc-note">{VERIFY_NOTE}</p><p className="dc-note">{INSTALL_NOTE}</p></details> : use;})()}
      {!props.workspace.ready && <p className="dc-notice">页面还没准备好，稍等一下再操作。</p>}
      {connection.checkMessage && <p className="dc-notice" role="status">{connection.checkMessage}</p>}
      {error && acted && (typeof error === "string" ? <p className="dc-error" role="alert">{error}</p> : <ErrorNotice notice={connection.pollingPaused ? toNotice(error, {autoRetry: false, tone: "action"}) : error} feature="抖音连接" keep="已有的分析资料都保留。"/>)}
      {error && !acted && !phoneOnly && <p className="dc-notice">连接状态这次没读到，可以点「刷新」再试一次。</p>}
      {connection.pollingPaused && <p className="dc-notice">连续读取状态失败，已暂停自动检查。你可以手动点「刷新」。</p>}
      {view?.attempt?.state === "awaiting_confirmation" && <div className="dc-helper-state">
        {connection.helperAttached ? <>
          {helper === "unavailable" ? <p>未能继续读取助手状态。请查看连接助手窗口，或取消本次验证后重新开始。</p>
            : helper === "cancelled" ? <p>连接助手已取消操作。请取消本次验证后重新开始。</p>
              : helper === "submitted" ? <p>助手已发送本次验证，正在核对服务器状态；这不代表已经连接成功。</p>
                : <p>请在助手窗口中继续，登录与最终确认由你本人完成。</p>}
          {preview ? <div className="dc-preview"><span>官网当前显示的账号线索</span><strong>{preview.nickname || "官网未显示昵称"}</strong><small>{preview.handle || "官网未显示抖音号"}</small><p>这只是页面线索，账号身份仍待服务器核验。</p></div>
            : <p className="dc-note">尚未取得官网账号线索。完成登录后点「刷新」再看；不会拿播伴AI里的账号资料代替。</p>}
        </> : <p>本次验证仍待确认。页面刷新或切换后不会恢复登录票据，请取消本次验证后重新开始。</p>}
      </div>}
      {compact ? <>
        {canDisconnect && <div className="dc-actions"><button type="button" className="btn btn-ghost dc-disconnect-btn" disabled={disabled} onClick={() => setConfirmDisconnect(true)}>断开连接</button></div>}
        <details className="dc-trouble"><summary>连接有问题？</summary><div className="dc-actions">
          {props.transport.check && <button type="button" className="btn btn-outline" disabled={disabled} onClick={() => {setActed(true); void connection.checkConnection();}}>{action === "check" ? "正在检查…" : "检查连接有效性"}</button>}
          <button type="button" className="btn btn-ghost" disabled={disabled} onClick={() => {setActed(true); void connection.refresh();}}>{action === "refresh" || loading ? "正在刷新…" : "刷新"}</button>
          {view?.attempt?.result_detail !== "identity_verification_unavailable" && !phone && <button type="button" className="btn btn-ghost" disabled={disabled || !view?.can_start} onClick={() => {setActed(true); void connection.start();}}>{action === "start" ? "正在打开连接助手…" : "重新验证连接"}</button>}
        </div></details>
      </> : !phoneOnly && <div className="dc-actions">
        {!pending && view?.attempt?.result_detail !== "identity_verification_unavailable" && <button type="button" className="btn btn-primary" disabled={disabled || !view?.can_start} onClick={() => {setActed(true); void connection.start();}}>{action === "start" ? "正在打开连接助手…" : activeConnection ? "重新验证连接" : "开始连接验证"}</button>}
        {pending && <button type="button" className="btn btn-outline" disabled={disabled} onClick={() => {setActed(true); void connection.cancel();}}>{action === "cancel" ? "正在取消…" : "取消本次验证"}</button>}
        <button type="button" className="btn btn-ghost" disabled={disabled} onClick={() => {setActed(true); void connection.refresh();}}>{action === "refresh" || loading ? "正在刷新…" : "刷新"}</button>
        {activeConnection && props.transport.check && <button type="button" className="btn btn-outline" disabled={disabled} onClick={() => {setActed(true); void connection.checkConnection();}}>{action === "check" ? "正在检查…" : "检查连接有效性"}</button>}
        {canDisconnect && <button type="button" className="btn btn-ghost" disabled={disabled} onClick={() => setConfirmDisconnect(true)}>断开连接</button>}
      </div>}
      {phoneOnly && canDisconnect && <div className="dc-actions"><button type="button" className="btn btn-ghost" disabled={disabled} onClick={() => setConfirmDisconnect(true)}>断开连接</button></div>}
      {confirmDisconnect && canDisconnect && <div className="dc-disconnect" role="group" aria-label="确认断开抖音连接">
        <strong>从播伴断开这个账号？</strong><p>断开后会停止使用并删除播伴AI保存的 Cookie，已有分析资料会保留。已经发送给 TikHub 的 Cookie 无法撤回，浏览器里的抖音也不会退出登录。如果担心泄露，请在抖音里退出登录或修改密码。</p>
        <div className="dc-actions"><button type="button" className="btn btn-outline" disabled={disabled} onClick={() => {setActed(true); void connection.disconnect().then(() => setConfirmDisconnect(false));}}>确认断开</button><button type="button" className="btn btn-ghost" disabled={disabled} onClick={() => setConfirmDisconnect(false)}>暂不断开</button></div>
      </div>}
    </>}
    {!compact && !phoneOnly && <><button type="button" className="dc-install-toggle" aria-expanded={installationOpen} onClick={() => setInstallationOpen(value => !value)}><DesignIcon name="info"/>{installationOpen ? "收起安装说明" : "安装 Chrome 连接助手"}</button>
    {installationOpen && <div className="dc-install">
      <p>连接助手仅用于登录连接；无需另装桌面应用。请选择电脑上的 Chrome 浏览器。</p>
      {download ? <a className="btn btn-outline" href={download} download rel="noreferrer">下载连接助手</a> : <p className="dc-notice">没有找到安装包，请重启播伴AI后再试；不要安装来源不明的同名插件。</p>}
      <ol><li>下载并解压连接助手。</li><li>在 Chrome 地址栏输入 chrome://extensions 打开扩展程序页，打开右上角「开发者模式」，点「加载未打包的扩展程序」（部分版本叫「加载已解压的扩展程序」），选中解压出的文件夹。</li><li>返回播伴AI开始连接验证，由你本人在抖音官网扫码登录，并在助手中核对确认。</li></ol>
      <p className="dc-note">{INSTALL_NOTE}</p>
      {view?.installation && <details><summary>核对安装包信息</summary><dl><dt>版本</dt><dd>{view.installation.version}</dd><dt>扩展 ID</dt><dd>{view.installation.extension_id}</dd><dt>文件校验值</dt><dd>{download ? view.installation.sha256 : "安装包尚未就绪"}</dd></dl></details>}
    </div>}
    <p className="dc-note dc-boundary">{BOUNDARY_NOTE}</p></>}
    {/* 手机上不给安装入口，但助手说明和数据范围说明照样在（收进「连接助手说明」） */}
    {phoneOnly && <><details className="dc-use-fold"><summary>连接助手说明</summary><p className="dc-note">{INTRO_NOTE}</p><p className="dc-note">{VERIFY_NOTE}</p><p className="dc-note">{INSTALL_NOTE}</p></details><p className="dc-note dc-boundary">{BOUNDARY_NOTE}</p></>}
  </section>;
}

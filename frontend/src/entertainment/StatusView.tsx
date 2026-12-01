/* 统一状态组件：空、加载、通道异常、出错——一个组件，同一个结构。
   每个状态回答三件事：现在怎样（title）、要不要我做什么（body + 按钮）、接下来会怎样（next）。
   - loading：立即出骨架；能先出的内容放 children，骨架在下面。
   - channel：琥珀色，系统在处理、你照常用（D9）。
   - error：就是 ErrorNotice 的卡片外观。 */
import type {ReactNode} from "react";
import {ErrorNotice, type ErrorNoticeProps} from "./ErrorNotice";
import type {Notice} from "./notice";
import "./notice.css";

type Common = {title: string; body?: ReactNode; next?: ReactNode; actionLabel?: string; onAction?: () => void; children?: ReactNode; compact?: boolean};
export type StatusViewProps =
 | ({tone: "empty"} & Common)
 | ({tone: "loading"; lines?: number} & Common)
 | ({tone: "channel"} & Common)
 | ({tone: "error"; notice: Notice} & Omit<ErrorNoticeProps, "notice" | "variant"> & Partial<Pick<Common, "title" | "compact">>);

const ICON = {empty: "○", loading: "…", channel: "!"} as const;

export function StatusView(props: StatusViewProps) {
 if (props.tone === "error") {
  const {tone: _tone, notice, title, compact: _compact, ...rest} = props;
  return <ErrorNotice {...rest} notice={notice} variant="card" feature={title ?? rest.feature}/>;
 }
 const {tone, title, body, next, actionLabel, onAction, children, compact} = props;
 const loading = tone === "loading";
 return <section className={`bb-status bb-status-${tone}${compact ? " compact" : ""}`} role={tone === "channel" ? "status" : undefined}
  aria-live={loading || tone === "channel" ? "polite" : undefined} aria-busy={loading || undefined}>
  <span className="bb-status-icon" aria-hidden="true">{ICON[tone]}</span>
  <div className="bb-status-body">
   <h4>{title}</h4>
   {body && <p>{body}</p>}
   {children}
   {loading && <div className="bb-skeleton" aria-hidden="true">{Array.from({length: props.lines ?? 3}, (_, i) => <i key={i} style={{width: `${[90, 70, 80, 60][i % 4]}%`}}/>)}</div>}
   {next && <p className="bb-status-next">{next}</p>}
   {onAction && actionLabel && <button type="button" className={`bb-notice-btn${tone === "empty" ? " primary" : ""}`} onClick={onAction}>{actionLabel}</button>}
  </div>
 </section>;
}

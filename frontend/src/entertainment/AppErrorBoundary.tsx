/* 顶层兜底：外壳渲染崩溃时不再白屏，显示
   「页面出了点问题，刷新后可以继续（BB-SYS-8003 · xxxxxx）」，可复制错误信息。 */
import {Component, type ReactNode} from "react";
import {ErrorNotice} from "./ErrorNotice";
import {toNotice, type Notice} from "./notice";
import {reportClientError} from "./client-errors";

export class AppErrorBoundary extends Component<{children: ReactNode}, {notice?: Notice}> {
 state: {notice?: Notice} = {};
 static getDerivedStateFromError(): {notice: Notice} {
  return {notice: toNotice({code: "render_failed"}, {fallback: "页面出了点问题，刷新后可以继续，已保存的内容都在。", action: "refresh"})};
 }
 componentDidCatch(error: unknown) {
  // 追踪号和堆栈一起留在控制台，方便和截图对照。
  console.error(`[${this.state.notice?.code} · ${this.state.notice?.traceId}]`, error);
  const notice = this.state.notice;
  if (notice?.code && notice.traceId) reportClientError({code: notice.code, trace_id: notice.traceId, legacy: "render_failed", page: document.body.dataset.route, asset: "外壳", message: error instanceof Error ? `${error.name}: ${error.message}` : String(error)});
 }
 render() {
  const {notice} = this.state;
  if (!notice) return this.props.children;
  return <main className="app-crash"><ErrorNotice notice={notice} variant="card" feature="播伴AI" onAction={() => location.reload()} actionLabel="刷新页面"/></main>;
 }
}

import {Component, lazy, Suspense, type ComponentType, type ReactNode} from "react";
import {checkForUpdate} from "./version-check";
import {ErrorNotice} from "./ErrorNotice";
import {toNotice, type Notice} from "./notice";
import {reportClientError} from "./client-errors";

/* 分页懒加载（第四批 F 线 A1/H3）：
   - 分包加载失败先自动重试一次（网络抖动）；仍失败再查一次是否已发新版本。
   - 失败时只在这一块显示中文提示和「重新加载」，不让整页白屏。 */
export class ChunkLoadError extends Error {
 constructor(public newVersion: boolean) {super(newVersion ? "播伴AI已更新，需要刷新页面后继续。" : "这部分页面没有加载出来，请检查网络后重新加载。");}
}

const wait = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));

export function loadWithRetry<T>(loader: () => Promise<T>, retryDelay = 600): Promise<T> {
 return loader().catch(async () => {
  await wait(retryDelay);
  try {return await loader();}
  catch {throw new ChunkLoadError(await checkForUpdate(true));}
 });
}

export function lazyNamed<M, K extends keyof M>(loader: () => Promise<M>, name: K): M[K] extends ComponentType<any> ? M[K] : never {
 return lazy(() => loadWithRetry(loader).then(module => ({default: module[name] as ComponentType<any>}))) as never;
}

type BoundaryProps = {children: ReactNode; fallback?: ReactNode; label?: string};
class ChunkBoundary extends Component<BoundaryProps, {error?: Error; notice?: Notice}> {
 state: {error?: Error; notice?: Notice} = {};
 static getDerivedStateFromError(error: Error) {
  const message = error instanceof ChunkLoadError ? error.message : "这部分页面出错了，重新加载后可以继续。";
  return {error, notice: toNotice({message, code: error instanceof ChunkLoadError ? "chunk_load_failed" : "render_failed"}, {action: "refresh"})};
 }
 componentDidCatch(error: Error) {
  // H-6：服务器看不到这类失败，报一条（错误码、追踪号、哪一块、截短的原因）。
  const notice = this.state.notice;
  if (notice?.code && notice.traceId) reportClientError({code: notice.code, trace_id: notice.traceId, legacy: error instanceof ChunkLoadError ? "chunk_load_failed" : "render_failed", page: document.body.dataset.route, asset: this.props.label, message: `${error.name}: ${error.message}`});
 }
 render() {
  const {error, notice} = this.state;
  if (!error || !notice) return this.props.children;
  return <section className="chunk-error"><ErrorNotice notice={notice} variant="card" feature={this.props.label} keep="已保存的内容都在。" actionLabel="重新加载" onAction={() => location.reload()}/></section>;
 }
}

/** Page-area skeleton shown while a page's code or first data is loading (≤300ms visible). */
export function PageSkeleton({label = "正在加载"}: {label?: string}) {
 // G9：顶部一条细加载条，告诉主播「在加载」，不用把整页压暗。
 return <section className="card page-skeleton" role="status" aria-live="polite" aria-label={label}>
  <div className="page-loading-bar" aria-hidden="true"><i/></div>
  <div className="skeleton-card"><div className="sk sk-circle"/><div className="sk-lines"><div className="sk"/><div className="sk"/><div className="sk short"/></div></div>
  <div className="sk"/><div className="sk short"/><span className="sr-only">{label}…</span>
 </section>;
}

export function Lazy({children, fallback, label}: BoundaryProps) {
 return <ChunkBoundary label={label}><Suspense fallback={fallback === undefined ? <PageSkeleton label={label ? `正在加载${label}` : undefined}/> : fallback}>{children}</Suspense></ChunkBoundary>;
}

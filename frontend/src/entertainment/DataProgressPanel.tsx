import {DesignIcon} from "./design";
import {dataNumber, dataTime, type DataCounts, type DataProgressV1, type DataTextCoverage} from "./data-view-types";
import "./data-progress.css";

export interface DataProgressPanelProps {
  /** G5: "line" = one row under the 人设名片 (no title; the loading badge stays). */
  variant?: "card" | "line";
  progress: DataProgressV1 | null;
  busy?: boolean;
  loading?: boolean;
  error?: string;
  onAnalyze?: () => void;
  onRefreshCollection?: () => void;
  onReloadStatus?: () => void;
}

const indexLabels: Record<string, string> = {
  not_started: "作品列表尚未读取", running: "作品列表仍在读取", partial: "作品列表尚未读完",
  complete: "已读到作品列表终点", failed: "作品列表本次读取未完成",
};
const attemptLabels: Record<string, string> = {
  queued: "等待更新", pending: "等待更新", running: "正在更新", complete: "最近更新已结束",
  completed: "最近更新已结束", failed: "本次更新未完成", paused: "本次更新已暂停", cancelled: "本次更新已取消",
  partial: "最近更新仍有资料缺项",
};

function CountLine({counts, label}: {counts: DataCounts | null; label: string}) {
  return <dl className="data-progress-counts" aria-label={label}>
    {([['works', '作品'], ['comments', '主评'], ['replies', '回复']] as const).map(([key, title]) => <div key={key}><dt>{title}</dt><dd>{dataNumber(counts?.[key])}</dd></div>)}
  </dl>;
}

function TextCoverage({coverage}: {coverage?: DataTextCoverage}) {
  const known = coverage?.known === true && [coverage.truncated_fields, coverage.provided_chars, coverage.available_chars].every(value => typeof value === "number" && Number.isSafeInteger(value) && value >= 0) && (coverage.truncated_fields === 0 ? coverage.provided_chars === coverage.available_chars : coverage.provided_chars! < coverage.available_chars!);
  if (!known) return null;
  return <div className="data-progress-text-coverage">
    <p className="data-progress-note">{coverage!.truncated_fields! > 0 ? "有些文字太长，只用了其中一段。" : "文字资料都完整用上了。"}</p>
    <details className="data-progress-text-detail"><summary>查看文字用量</summary>
      <dl><div><dt>用到的字数</dt><dd>{dataNumber(coverage!.provided_chars)}</dd></div><div><dt>可用的字数</dt><dd>{dataNumber(coverage!.available_chars)}</dd></div><div><dt>只用了一段的文字</dt><dd>{dataNumber(coverage!.truncated_fields)}</dd></div></dl>
      <p className="data-progress-note">同一条资料可能有几段文字。</p>
    </details>
  </div>;
}

/** K11: one plain line first; what was read, when and how far sits in 「查看资料明细」.
    No version numbers or engineering terms on the page. Never mutates the user's draft. */
export function progressLine(data: DataProgressV1 | null, running: boolean, stopped = false): string {
  if (!data) return "";
  const works = data.collection.counts?.works, comments = data.collection.counts?.comments;
  const parts = [typeof works === "number" && `${works.toLocaleString("zh-CN")} 条作品`, typeof comments === "number" && `${comments.toLocaleString("zh-CN")} 条评论`].filter(Boolean);
  const read = parts.length ? `已读 ${parts.join("、")}` : "读到多少资料暂时不清楚";
  // a failed or paused update is said as such, with what to do next.
  if (stopped && !running) return `${read}；这次整理没有完成，已读到的都保留着，可以点「继续补全分析」再试`;
  if (running || data.collection.index.status === "running") return `${read}，还在补全，不影响开播使用`;
  // Nothing is reading now but the list is not finished: say so, and how to go on.
  if (["not_started", "partial"].includes(data.collection.index.status)) return `${read}；作品还没读完，可以点「继续补全分析」接着读，不影响开播使用`;
  return read;
}

export function DataProgressPanel({progress, busy = false, loading = false, error, onAnalyze, onRefreshCollection, onReloadStatus, variant = "card"}: DataProgressPanelProps) {
  const data = progress?.version === 1 ? progress : null;
  const published = data?.published_analysis;
  const attempt = data?.latest_attempt;
  const running = ["running", "queued", "pending"].includes(attempt?.status || "");
  const stopped = ["failed", "paused", "cancelled"].includes(attempt?.status || "");
  return <section className={`card data-progress${variant === "line" ? " is-line" : ""}`} aria-label="资料进度">
    {variant === "line" ? loading && <span className="data-progress-badge" role="status">正在读取状态…</span>
     : <div className="data-progress-head"><h3 className="card-title"><DesignIcon name="file"/>资料进度</h3>{loading && <span className="data-progress-badge" role="status">正在读取状态…</span>}</div>}
    {error && <div className="data-progress-error" role="alert">状态暂未更新，已有内容保留。{onReloadStatus && <button type="button" className="link" disabled={busy || loading} onClick={onReloadStatus}>刷新</button>}</div>}
    {!data ? <p className="data-progress-note">{loading ? "正在读取资料进度。" : "还没有资料进度。"}</p> : <>
      <p className="data-progress-line" role="status">{progressLine(data, running, stopped)}</p>
      {stopped && published && <p className="data-progress-note">画像仍是上一次整理好的内容。</p>}
      <details className="data-progress-more"><summary>查看资料明细</summary>
        <section className="data-progress-section" aria-label="已读到的资料">
          <div className="data-progress-label"><span className="data-progress-dot"/><h4>已读到的资料</h4></div>
          <p className="data-progress-note">主页显示作品 <b>{dataNumber(data.collection.declared_works)}</b> 条；{data.collection.index.status === "complete" ? "已读到作品列表末尾，个别作品平台可能不开放读取" : "作品还在陆续读"}；评论和回复是能看到的一部分。</p>
          <CountLine counts={data.collection.counts} label="已读到的数量"/>
          <p className="data-progress-index">{indexLabels[data.collection.index.status] || "作品列表读取情况未知"}{data.collection.index.pages != null && ` · 已读取 ${dataNumber(data.collection.index.pages)} 页`}</p>
          <p className="data-progress-time">最近读取：{dataTime(data.collection.updated_at)}</p>
        </section>
        <section className="data-progress-section data-progress-published" aria-label="当前画像用到的资料">
          <div className="data-progress-label"><span className="data-progress-dot"/><h4>当前画像用到的资料</h4></div>
          {published ? <>
            <p className="data-progress-time">整理时间：{dataTime(published.created_at)}</p>
            <CountLine counts={published.input_counts} label="当前画像用到的数量"/>
            {!published.known && <p className="data-progress-note">早期画像没有完整记下用了哪些资料，未知的不按现在的数量补写。</p>}
            <TextCoverage coverage={published.text_coverage}/>
          </> : <p className="data-progress-note">画像还没整理好，已读到的资料都保留着。</p>}
        </section>
        {attempt && <section className={`data-progress-section ${stopped ? "data-progress-stopped" : ""}`} aria-label="最近一次整理" role={attempt.status === "failed" ? "status" : undefined}>
          <div className="data-progress-label"><span className="data-progress-dot"/><h4>{attemptLabels[attempt.status] || "最近一次整理情况未知"}</h4></div>
          {running && <p className="data-progress-note">正在整理已读到的资料；整理完之前，画像仍以现在显示的为准。</p>}
          <p className="data-progress-time">{attempt.finished_at ? `结束时间：${dataTime(attempt.finished_at)}` : `开始时间：${dataTime(attempt.started_at)}`}</p>
        </section>}
        {published && data.gap.known && <section className="data-progress-section" aria-label="画像还没用上的资料">
          <div className="data-progress-label"><span className="data-progress-dot"/><h4>画像还没用上的资料</h4></div>
          <CountLine counts={data.gap.unread_counts} label="已读到但画像还没用上的数量"/>
          <p className="data-progress-note">之后整理画像时会尽量用上。</p>
        </section>}
        <p className="data-progress-zone">时间按当前设备时区显示；你改过的画像内容单独保存，不会被重新整理覆盖。</p>
      </details>
    </>}
    {(onAnalyze || onRefreshCollection || onReloadStatus) && <div className="data-progress-actions">
      {onAnalyze && <button type="button" className="btn btn-outline" disabled={busy || running} onClick={onAnalyze}>继续补全分析</button>}
      {onRefreshCollection && <button type="button" className="link" disabled={busy || running} onClick={onRefreshCollection}>重新分析</button>}
      {!error && onReloadStatus && <button type="button" className="link" disabled={busy || loading} onClick={onReloadStatus}>刷新进度</button>}
    </div>}
  </section>;
}

import {useCallback, useEffect, useRef, useState, type ReactNode} from "react";
import {DesignIcon} from "./design";
import {evidenceKind, evidenceSource, mediaStatus, plainTime, saysSomething} from "./display";
import {dataNumber, dataTime, type EvidenceItem, type EvidenceKind, type EvidencePage, type EvidencePageLoader, type EvidenceSort} from "./data-view-types";
import "./data-evidence.css";

export interface EvidenceBrowserProps {
  /** Must include account, workspace epoch, snapshot and explicit reference membership. */
  scopeKey: string;
  mode?: "current" | "snapshot";
  /** Current collection revision; do not put it in scopeKey or discard reading progress. */
  dataVersion?: string | number | null;
  loadPage: EvidencePageLoader;
  initialKinds?: readonly EvidenceKind[];
  initialSort?: EvidenceSort;
  enabled?: boolean;
  disabled?: boolean;
  title?: string;
  variant?: "card" | "dialog";
  onOpenEvidence?: (item: EvidenceItem) => void;
  /** Parent owns authenticated media URLs and the existing media viewer. */
  renderMedia?: (item: EvidenceItem) => ReactNode;
  /** -3（画像页）：不显示空评论、只有表情的评论、秒级时间和内部编号。 */
  plain?: boolean;
}

const allKinds: EvidenceKind[] = ["work", "comment", "reply"];
const discussionKinds: EvidenceKind[] = ["comment", "reply"];
const emptyPage = {items: [] as EvidenceItem[], page: null as EvidencePage | null};
type PageError = "unavailable" | "changed" | "invalid";
type BrowserState = {
  key: string;
  items: EvidenceItem[];
  page: EvidencePage | null;
  loading: "initial" | "more" | null;
  error: PageError | null;
  stale: boolean;
};

function validLikes(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export function evidenceLikes(item: EvidenceItem): string {
  if (item.likes_status === "observed" && validLikes(item.likes)) return `${dataNumber(item.likes)} 赞`;
  if (item.likes_status === "legacy_reported" && validLikes(item.likes) && item.likes > 0) return `${dataNumber(item.likes)} 赞 · 历史记录`;
  if (item.likes_status === "legacy_unverified" && validLikes(item.likes)) return `历史记录 ${dataNumber(item.likes)} · 赞数未核对`;
  // Older positive values may be displayed as unverified; absent provenance is not observed.
  if (!item.likes_status && validLikes(item.likes)) return `历史记录 ${dataNumber(item.likes)} · 赞数未核对`;
  return "赞数未知";
}

function publicLink(value: string | null | undefined): string | undefined {
  if (!value) return;
  try {const url = new URL(value); if (["https:", "http:"].includes(url.protocol)) return url.href;} catch { /* No unsafe or relative links. */ }
}

export function EvidenceEntry({item, frozen = false, onOpenEvidence, renderMedia, plain = false}: {item: EvidenceItem; frozen?: boolean; onOpenEvidence?: (item: EvidenceItem) => void; renderMedia?: (item: EvidenceItem) => ReactNode; plain?: boolean}) {
  const link = publicLink(item.url);
  const root = item.root_comment_id;
  const parent = item.parent_comment_id;
  return <article className="data-evidence-entry" aria-label={`${evidenceKind(item.kind)}依据`}>
    <div className="data-evidence-meta"><span className="data-evidence-kind"><DesignIcon name={item.kind === "work" ? "file" : "chat"}/>{item.kind === "comment" ? "主评" : evidenceKind(item.kind)}</span>{item.kind !== "comment" && item.kind !== "reply" && evidenceSource(item.source) !== "来源待核对" && <span>{evidenceSource(item.source)}</span>}{(frozen || item.frozen_snapshot) && <span>生成时依据</span>}{item.historical && !frozen && <span>历史记录</span>}</div>
    <p className="data-evidence-text">{item.text || (item.kind === "work" ? "未返回作品文字" : "未返回评论文字")}</p>
    {plain ? <div className="data-evidence-stats">{evidenceLikes(item) !== "赞数未知" && <span><DesignIcon name="heart"/>{evidenceLikes(item)}</span>}{plainTime(item.created_at) && <span><DesignIcon name="clock"/>{plainTime(item.created_at)}</span>}</div>
    : <div className="data-evidence-stats"><span><DesignIcon name="heart"/>{evidenceLikes(item)}</span><span><DesignIcon name="clock"/>{item.created_at && dataTime(item.created_at) !== "时间未记录" ? `发布于 ${dataTime(item.created_at)}` : "发布时间未提供"}</span></div>}
    {item.kind === "reply" && !plain && <p className="data-evidence-relation">{parent ? `回复评论 ${parent}` : "直接回复对象未提供"}{root && root !== parent ? ` · 关联主评 ${root}` : ""}{!root && !parent ? " · 关联主评未提供" : ""}</p>}
    {item.kind === "work" && <p className="data-evidence-note">画面：{mediaStatus(item.visual_status)}；语音：{mediaStatus(item.asr_status, true)}{item.audio_complete === false ? " · 语音仍有未覆盖部分" : ""}</p>}
    {renderMedia?.(item)}
    {item.transcript && <details className="data-evidence-detail"><summary>查看语音文字</summary><p>{item.transcript}</p>{item.transcript_merge_note && <p className="data-evidence-note">{item.transcript_merge_note}</p>}</details>}
    {item.visual_observation && <details className="data-evidence-detail"><summary>查看画面观察</summary><p>{item.visual_observation}</p></details>}
    {(frozen || item.frozen_snapshot) && <p className="data-evidence-note">这是生成时保留的文字与转写记录，不随当前作品更新。</p>}
    <div className="data-evidence-foot">{item.sampled_at && !plain && <span>读到于 {dataTime(item.sampled_at)}</span>}{onOpenEvidence && <button type="button" className="link" onClick={() => onOpenEvidence(item)}>查看完整依据</button>}{link && <a className="link" href={link} target="_blank" rel="noreferrer">打开原作品 ↗</a>}</div>
  </article>;
}

/** Keying a session prevents even one render of another account's cached entries. */
export function EvidenceBrowser(props: EvidenceBrowserProps) {
  return <EvidenceBrowserSession key={`${props.scopeKey}:${props.mode || "current"}`} {...props}/>;
}

function EvidenceBrowserSession({scopeKey, mode = "current", dataVersion, loadPage, initialKinds, initialSort = "likes_desc", enabled = true, disabled = false, title, variant = "card", onOpenEvidence, renderMedia, plain = false}: EvidenceBrowserProps) {
  const availableKinds = useRef<EvidenceKind[]>([...new Set(initialKinds?.length ? initialKinds : mode === "snapshot" ? allKinds : discussionKinds)]).current;
  const [filter, setFilter] = useState<EvidenceKind | "all">("all");
  const [sort, setSort] = useState<EvidenceSort>(mode === "snapshot" ? "source_order" : initialSort);
  const kinds = filter === "all" ? availableKinds : [filter];
  const queryKey = `${scopeKey}:${mode}:${kinds.join(",")}:${sort}`;
  const [state, setState] = useState<BrowserState>({key: queryKey, ...emptyPage, loading: null, error: null, stale: false});
  const stateRef = useRef(state); stateRef.current = state;
  const loaderRef = useRef(loadPage); loaderRef.current = loadPage;
  const identityRef = useRef(queryKey); identityRef.current = queryKey;
  const enabledRef = useRef(enabled); enabledRef.current = enabled;
  const disabledRef = useRef(disabled); disabledRef.current = disabled;
  const versionRef = useRef(dataVersion); versionRef.current = dataVersion;
  const observedVersionRef = useRef(dataVersion);
  const requestRef = useRef<{generation: number; controller: AbortController | null; inFlight: boolean; cursors: Set<string>}>({generation: 0, controller: null, inFlight: false, cursors: new Set()});
  const listRef = useRef<HTMLDivElement>(null);
  const sentinelRef = useRef<HTMLDivElement>(null);
  const intersectionLatched = useRef(false);

  const invalidate = useCallback(() => {
    const request = requestRef.current;
    request.generation++;
    request.controller?.abort();
    request.controller = null;
    request.inFlight = false;
  }, []);

  const requestPage = useCallback(async (cursor?: string, reset = false) => {
    const request = requestRef.current;
    if (!enabledRef.current || request.inFlight || (cursor && disabledRef.current)) return;
    const current = stateRef.current;
    if (cursor && (current.key !== queryKey || current.stale || !current.page?.has_more || current.page.next_cursor !== cursor)) return;
    const cursorKey = cursor || "<first>";
    if (cursor && request.cursors.has(cursorKey)) return;
    if (reset) request.cursors.clear();
    const generation = ++request.generation;
    const controller = new AbortController();
    request.controller = controller; request.inFlight = true;
    const previousPage = cursor ? current.page : null;
    const requestedVersion = versionRef.current;
    setState(previous => ({key: queryKey, ...(cursor && previous.key === queryKey ? {items: previous.items, page: previous.page} : emptyPage), loading: cursor ? "more" : "initial", error: null, stale: false}));
    try {
      const result = await loaderRef.current({kinds: [...kinds], sort: mode === "snapshot" ? "source_order" : sort, ...(cursor ? {cursor} : {})}, controller.signal);
      if (controller.signal.aborted || !enabledRef.current || generation !== request.generation || identityRef.current !== queryKey) return;
      if (!Array.isArray(result.items) || typeof result.dataset_revision !== "string" || !result.dataset_revision || typeof result.has_more !== "boolean" || result.items.some(item => !item || typeof item.id !== "string" || !allKinds.includes(item.kind))) throw {code: "evidence_response_invalid"};
      if (previousPage && result.dataset_revision !== previousPage.dataset_revision) throw {code: "evidence_dataset_changed"};
      request.cursors.add(cursorKey);
      const invalidNext = result.has_more && (!result.next_cursor || result.next_cursor === cursor || request.cursors.has(result.next_cursor));
      const versionChanged = mode === "current" && requestedVersion != null && versionRef.current != null && requestedVersion !== versionRef.current;
      setState(previous => {
        const existing = cursor && previous.key === queryKey ? previous.items : [];
        const seen = new Set(existing.map(item => item.id));
        const additions = result.items.filter(item => {if (seen.has(item.id)) return false; seen.add(item.id); return true;});
        const noProgress = !!cursor && result.has_more && additions.length === 0;
        return {key: queryKey, items: [...existing, ...additions], page: result, loading: null, error: versionChanged ? "changed" : invalidNext || noProgress ? "invalid" : null, stale: versionChanged || !!invalidNext || noProgress};
      });
    } catch (cause) {
      if (controller.signal.aborted || !enabledRef.current || generation !== request.generation || identityRef.current !== queryKey) return;
      const code = (cause as {code?: string})?.code;
      const error = code === "evidence_dataset_changed" ? "changed" : code === "evidence_response_invalid" ? "invalid" : "unavailable";
      setState(previous => ({key: queryKey, ...(previous.key === queryKey ? {items: previous.items, page: previous.page} : emptyPage), loading: null, error, stale: error !== "unavailable"}));
    } finally {
      if (generation === request.generation) {request.inFlight = false; request.controller = null;}
    }
  // The serialized query is authoritative; changing a callback alone must not refetch.
  }, [queryKey, mode, sort, kinds.join(",")]);

  useEffect(() => {
    invalidate(); requestRef.current.cursors.clear(); intersectionLatched.current = false;
    if (listRef.current) listRef.current.scrollTop = 0;
    setState({key: queryKey, ...emptyPage, loading: enabled ? "initial" : null, error: null, stale: false});
    if (enabled) void requestPage(undefined, true);
    return invalidate;
  }, [queryKey, enabled, invalidate, requestPage]);

  useEffect(() => {
    const previous = observedVersionRef.current;
    observedVersionRef.current = dataVersion;
    if (mode !== "current" || previous == null || dataVersion == null || previous === dataVersion || !enabled) return;
    invalidate();
    setState(current => current.key === queryKey ? {...current, loading: null, error: "changed", stale: true} : current);
  }, [dataVersion, mode, enabled, queryKey, invalidate]);

  const visible = state.key === queryKey && enabled ? state : {key: queryKey, ...emptyPage, loading: enabled ? "initial" as const : null, error: null, stale: false};
  const canLoadMore = enabled && !disabled && !visible.loading && !visible.error && !visible.stale && !!visible.page?.has_more && !!visible.page.next_cursor;
  const loadMoreRef = useRef<() => void>(() => {});
  loadMoreRef.current = () => {if (canLoadMore) void requestPage(visible.page!.next_cursor!);};
  useEffect(() => {
    if (!enabled || typeof IntersectionObserver === "undefined" || !sentinelRef.current) return;
    const observer = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) intersectionLatched.current = false;
        else if (!intersectionLatched.current) {intersectionLatched.current = true; loadMoreRef.current();}
      }
    }, {root: listRef.current, rootMargin: "80px"});
    observer.observe(sentinelRef.current);
    return () => observer.disconnect();
  }, [enabled]);

  function changeFilter(next: EvidenceKind | "all") {invalidate(); setFilter(next);}
  function changeSort(next: EvidenceSort) {invalidate(); setSort(next);}
  function restart() {
    if (disabled) return;
    invalidate(); intersectionLatched.current = false;
    if (listRef.current) listRef.current.scrollTop = 0;
    void requestPage(undefined, true);
  }
  if (!enabled) return null;
  const totals = visible.page?.total_saved_by_kind;
  const currentTitle = title || (availableKinds.length === 1 && availableKinds[0] === "work" ? "已保存作品" : "观众评论与反馈");
  return <section className={`data-evidence data-evidence-${variant} ${variant === "card" ? "card" : ""}`} aria-label={currentTitle}>
    <div className="data-evidence-head"><h3 className="card-title">{currentTitle}{availableKinds.some(kind => kind === "comment" || kind === "reply") && <small className="data-evidence-origin">来自公开评论</small>}</h3><span className="data-evidence-count">{plain ? `显示 ${visible.items.filter(item => item.kind === "work" || saysSomething(item.text)).length} 条` : `已加载 ${visible.items.length} 条`}</span></div>
    <p className="data-evidence-note">{mode === "snapshot" ? "这里是当时整理画像用到的资料，不会再变。" : "下面是读到的资料，能看到的只是一部分。"}</p>
    {mode === "current" && <div className="data-evidence-controls">
      {availableKinds.length > 1 && <div className="data-evidence-filters" role="group" aria-label="资料类型">{(["all", ...availableKinds] as const).map(value => <button key={value} type="button" aria-pressed={filter === value} disabled={disabled} onClick={() => changeFilter(value)}>{value === "all" ? "全部" : value === "comment" ? "主评" : evidenceKind(value)}</button>)}</div>}
      <label>排序<select aria-label="资料排序" disabled={disabled} value={sort} onChange={event => changeSort(event.target.value as EvidenceSort)}><option value="likes_desc">高赞优先</option><option value="recent_desc">最新优先</option><option value="source_order">读到的先后</option></select></label>
    </div>}
    {totals && <p className="data-evidence-totals">{mode === "snapshot" ? "当时用到" : "已读到"}：{availableKinds.map(kind => `${kind === "comment" ? "主评" : evidenceKind(kind)} ${dataNumber(totals[kind])} 条`).join(" · ")}</p>}
    <div className="data-evidence-scroll" ref={listRef} tabIndex={0} aria-label="依据列表" aria-busy={!!visible.loading}>
      {(plain ? visible.items.filter(item => item.kind === "work" || saysSomething(item.text)) : visible.items).map(item => <EvidenceEntry key={item.id} item={item} frozen={mode === "snapshot"} onOpenEvidence={onOpenEvidence} renderMedia={renderMedia} plain={plain}/>)}
      {visible.loading === "initial" && <p className="data-evidence-empty" role="status">正在读取已保存资料…</p>}
      {!visible.loading && !visible.error && visible.page && !visible.items.length && <p className="data-evidence-empty">当前筛选暂无已保存资料。</p>}
      <div ref={sentinelRef} className="data-evidence-sentinel" aria-hidden="true"/>
    </div>
    {visible.error && <div className="data-evidence-error" role="alert"><p>{visible.error === "changed" ? "资料刚刚更新过。这里先保留原来的列表，刷新后再继续看。" : visible.error === "invalid" ? "分页未能继续，当前内容已保留。请刷新资料。" : "资料暂时读取失败，已加载内容保留。"}</p><button type="button" className="btn btn-outline" disabled={disabled || !!visible.loading} onClick={() => visible.stale || !visible.page ? restart() : void requestPage(visible.page.next_cursor || undefined)}>{visible.stale ? "刷新资料" : "再试一次"}</button></div>}
    <div className="data-evidence-footer">
      {visible.loading === "more" && <p role="status">正在加载更多…</p>}
      {canLoadMore && <button type="button" className="btn btn-outline" onClick={() => loadMoreRef.current()}>加载更多</button>}
      {visible.page && !visible.loading && !visible.error && !visible.page.has_more && <p className="data-evidence-note">{mode === "snapshot" ? "当时用到的资料都在这里了。" : "已读到的资料都在这里了。"}{mode === "current" && "平台上可能还有没读到的。"}</p>}
    </div>
  </section>;
}

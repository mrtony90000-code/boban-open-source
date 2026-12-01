// 画像分析这一步反馈慢，要让客户愿意等、实时看到变化。
// Each step says what it is doing and how much has been read; a local clock keeps the elapsed
// time and the typical remaining time moving between the 2-second status reads.
import { useEffect, useRef, useState } from "react";
import { DesignIcon } from "./design";
import "./analysisProgress.css";

export type ProgressStep = {
  key: string;
  title: string;
  does: string;
  status: "done" | "current" | "pending" | "partial" | "stopped";
  detail: string;
  /** 这一步通常要多少秒（服务端按平台给，快手没有快照段、深读更慢；C 线）。 */
  typical_seconds?: number;
};
export type AnalysisProgressView = {
  job_id: string;
  running: boolean;
  stage: string;
  steps: ProgressStep[];
  counts: { works: number; comments: number; replies: number; media_done: number; media_total: number };
  first_version_ready: boolean;
  elapsed_seconds: number | null;
  remaining_seconds: number | null;
  /** the current step is past its usual length (the server's flag). */
  slower_than_usual?: boolean;
  recent_works: string[];
  entries_so_far: number;
};

const ICONS: Record<string, string> = {
  snapshot: "users",
  quick_portrait: "spark",
  deepening: "chat",
  media: "play",
  deep_portrait: "focus",
};
// Typical seconds per step (same table as the server) for the progress bar.
const TYPICAL: Record<string, number> = { snapshot: 12, quick_portrait: 21, deepening: 100, media: 80, deep_portrait: 57 };

/** 向导第 3 步顶部的时间预估，按平台（快手没有快照段，第一版只等第一页作品；
    之后每次读取更慢，整轮更长）。是通常速度下的估计，不是承诺。 */
export function analysisEta(platform?: string | null): string {
  return platform === "kuaishou"
    ? "约半分钟出第一版，全部完成大约 6–8 分钟。"
    : "约 1–2 分钟出第一版，全部完成大约 4–5 分钟。";
}

/** 画像没整理出来时那一句说明，按真实状态：不再一律说「资料可能较少」。 */
export function stoppedHint(job: any): string {
  const status = job?.status;
  if (status === "paused" && (job?.pause_reason === "index_incomplete" || job?.pause_reason === "index_failed"))
    return "上次只读了一部分作品就停下了，再分析一次会接着读，并直接按读到的作品整理画像。";
  if (status === "paused") return "分析中途停了，已读到的资料都保留，再分析一次会接着读。";
  if (status === "failed") return "已读到的资料都保留。可以重新分析，或打开右下角的播伴AI助理介绍你自己。";
  if (status === "complete" || status === "partial")
    return "公开资料太少，整理不出画像。可以打开右下角的播伴AI助理介绍你自己，开播陪跑后也会自动补全。";
  return "可以重新试一次，或打开右下角的播伴AI助理介绍你自己。";
}

export function clock(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${String(s % 60).padStart(2, "0")} 秒`;
}
export function remainingText(seconds: number | null, running: boolean, firstReady = false, slower = false): string {
  if (!running || seconds === null) return "";
  // a step running long would otherwise sit on one number for minutes.
  if (slower) return "比平时慢一些，还在读";
  // K11: by stage, in coarse words, so small server corrections never show as a jump back.
  if (!firstReady) return seconds <= 15 ? "第一版快好了" : "约 1–2 分钟出第一版";
  if (seconds <= 15) return "快好了，正在收尾";
  if (seconds < 60) return "全部完成大约还要不到 1 分钟";
  return `全部完成大约还要 ${Math.ceil(seconds / 60)} 分钟`;
}

/** Counts that just went up get a short highlight so the page visibly moves. */
function Count({ value, label, of }: { value: number; label: string; of?: number }) {
  const previous = useRef(value);
  const [bumped, setBumped] = useState(false);
  useEffect(() => {
    if (value > previous.current) {
      setBumped(true);
      const t = window.setTimeout(() => setBumped(false), 900);
      previous.current = value;
      return () => window.clearTimeout(t);
    }
    previous.current = value;
  }, [value]);
  return (
    <div className={`ap-count${bumped ? " bumped" : ""}`}>
      <b>
        {value.toLocaleString("zh-CN")}
        {of !== undefined && <i>/{of}</i>}
      </b>
      <small>{label}</small>
    </div>
  );
}

export function AnalysisProgress({
  progress,
  compact = false,
}: {
  progress: AnalysisProgressView | null | undefined;
  compact?: boolean;
}) {
  const [now, setNow] = useState(() => Date.now());
  // When this read arrived, taken during render so the first frame of a new read has no drift.
  const read = useRef<{ key: string; at: number }>({ key: "", at: Date.now() });
  const readKey = `${progress?.job_id}|${progress?.elapsed_seconds}|${progress?.remaining_seconds}|${progress?.stage}`;
  if (read.current.key !== readKey) read.current = { key: readKey, at: Date.now() };
  const received = read.current.at;
  useEffect(() => {
    if (!progress?.running) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [progress?.running]);
  // K11: what is shown never runs backwards within one job — elapsed only grows, the estimate
  // only shrinks — even when a fresh server read is behind the local clock.
  // the shown estimate keeps counting down from where it was (a later, larger server
  // estimate never makes it jump back up or freeze); when it has fallen well below what the
  // server now expects, the page says 比平时慢一些 instead of promising a near finish.
  const shown = useRef<{ job: string; step: string; elapsed: number; remaining: number; at: number; slow: boolean }>({ job: "", step: "", elapsed: 0, remaining: Infinity, at: 0, slow: false });
  if (!progress) return null;
  if (shown.current.job !== progress.job_id) shown.current = { job: progress.job_id, step: "", elapsed: 0, remaining: Infinity, at: now, slow: false };
  // After a slow step (the page said 「慢一些」, no number shown) the next step starts again from
  // the server's estimate, so one slow step does not leave that sentence up for the whole job.
  // Otherwise a shown number never goes up.
  const stepKey = progress.steps.find((s) => s.status === "current")?.key || progress.stage;
  if (shown.current.step !== stepKey) shown.current = { ...shown.current, step: stepKey, ...(shown.current.slow ? { remaining: Infinity, at: now, slow: false } : {}) };
  const drift = progress.running ? Math.max(0, now - received) / 1000 : 0;
  const rawElapsed = progress.elapsed_seconds === null ? null : progress.elapsed_seconds + drift;
  const rawRemaining = progress.remaining_seconds === null ? null : Math.max(0, progress.remaining_seconds - drift);
  const elapsed = rawElapsed === null ? null : (shown.current.elapsed = Math.max(shown.current.elapsed, rawElapsed));
  const carried = shown.current.remaining - Math.max(0, now - shown.current.at) / 1000;
  const remaining = rawRemaining === null ? null : (shown.current.remaining = Math.min(carried, rawRemaining));
  shown.current.at = now;
  // Slower: the server says this step runs past its usual length, or the local countdown is
  // about to say 「快好了」 while the server still expects more than a minute (never promise a near
  // finish that is not coming). A larger server estimate alone only keeps the number from rising.
  const slower = !!progress.slower_than_usual || (rawRemaining !== null && remaining !== null && remaining <= 15 && rawRemaining > 60);
  shown.current.slow = slower;
  const typical = (step: ProgressStep) => step.typical_seconds ?? TYPICAL[step.key] ?? 0;
  const total = progress.steps.length ? progress.steps.reduce((a, step) => a + typical(step), 0) : Object.values(TYPICAL).reduce((a, b) => a + b, 0);
  const done = progress.steps.reduce(
    (sum, step) => sum + (step.status === "done" || step.status === "partial" ? typical(step) : 0),
    0,
  );
  const percent = progress.running
    ? Math.min(97, Math.max(3, Math.round(((total - (remaining ?? total - done)) / total) * 100)))
    : 100;
  const current = progress.steps.find((s) => s.status === "current");
  const c = progress.counts;
  return (
    <section className={`analysis-live${compact ? " compact" : ""}`} aria-label="画像分析进度">
      <header className="ap-head">
        <div>
          <h4 aria-live="polite">
            {progress.running ? current ? `正在${current.title}` : "正在认识你" : "这次分析已结束"}
          </h4>
          <p>
            {elapsed !== null && <>已用 {clock(elapsed)}</>}
            {progress.running && remaining !== null && (slower
              ? <> · {remainingText(remaining, progress.running, progress.first_version_ready, true)}</>
              : <> · {remainingText(remaining, progress.running, progress.first_version_ready)}（按通常速度估计）</>)}
          </p>
        </div>
        {progress.first_version_ready && <span className="ap-ready">第一版已出，可以先看</span>}
      </header>
      <div
        className="ap-bar"
        role="progressbar"
        aria-label="分析进度"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
      >
        <i style={{ width: `${percent}%` }} className={progress.running ? "moving" : ""} />
      </div>
      <ol className="ap-steps">
        {progress.steps.map((step) => (
          <li key={step.key} className={`ap-step ${step.status}`} aria-current={step.status === "current" ? "step" : undefined}>
            <span className="ap-icon" aria-hidden="true">
              <DesignIcon name={step.status === "done" ? "check" : ICONS[step.key] || "spark"} />
            </span>
            <div>
              <b>{step.title}</b>
              <small>
                {step.status === "pending" ? step.does : step.detail || step.does}
                {step.status === "partial" && "（这一步有部分没取到，已按未知处理）"}
                {step.status === "stopped" && "（这次停在这一步，已读到的资料都保留）"}
              </small>
            </div>
          </li>
        ))}
      </ol>
      {!compact && (
        <div className="ap-counts" aria-label="已读到的资料">
          <Count value={c.works} label="条作品" />
          <Count value={c.comments} label="条评论" />
          <Count value={c.replies} label="条回复" />
          {c.media_total > 0 && <Count value={c.media_done} of={c.media_total} label="代表作看过" />}
        </div>
      )}
      {!compact && progress.recent_works.length > 0 && (
        <div className="ap-recent">
          <small>刚读到</small>
          <ul>
            {progress.recent_works.map((title, index) => (
              <li key={`${index}-${title}`}>《{title}》</li>
            ))}
          </ul>
        </div>
      )}
      {progress.running && (
        <p className="ap-note">
          <DesignIcon name="info" />
          可以先去别的页面，读到的资料都会保存；画像生成后自动保存，不用再点确认。
        </p>
      )}
    </section>
  );
}

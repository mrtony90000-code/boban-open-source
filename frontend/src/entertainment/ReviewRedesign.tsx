/* 播后复盘改版（方案 A）：一页报告。
   结论 + 这场怎么过的 → 关键数（和上一场比）→ 这场的问题 → 下一场怎么改（先核对上场重点）
   → 该记住的人 → 明细（整场时间线、观众、礼物、PK、陪跑建议、数据完整度）。
   这里放新增的几块；数据都来自复盘接口，旧场次没有的项如实写「这场没有记录」。 */
import { useEffect, useRef, useState } from "react";
import "./review-redesign.css";
import { Icon } from "./design";
import { track } from "./analytics";
import { displayNickname, displayText } from "./display-text";

export type SegmentView = { id: string; activity: string | null; label: string; from_i: number; to_i: number; clock: string; minutes: number };
export type MoodView = { mood: "热" | "冷"; clock: string; minutes: number };
export type StatsView = Partial<Record<string, number | null>>;
export type KpiView = { key: string; label: string; value: string; note?: string | null };

/** 话题段颜色：同一种在做什么永远同一个颜色（图例在色条下面）。 */
const SEGMENT_CLASS: Record<string, string> = { 聊天: "chat", 唱歌: "sing", PK: "pk", 念弹幕答谢: "thanks", 表演: "show", 其他: "other" };
export const segmentClass = (activity: string | null) => `rv-seg-${activity ? SEGMENT_CLASS[activity] || "other" : "none"}`;

export function SegmentBar({ segments, total }: { segments: SegmentView[]; total: number }) {
  if (!segments.length || total <= 0) return null;
  const kinds = [...new Map(segments.map((s) => [s.activity ?? "", s])).values()];
  return (
    <div className="rv-segbar-wrap">
      <div className="rv-segbar" role="img" aria-label={`话题段：${segments.map((s) => `${s.clock} ${s.label}`).join("，")}`}>
        {segments.map((s) => (
          <span key={s.id} className={`rv-seg ${segmentClass(s.activity)}`} style={{ flexGrow: s.to_i - s.from_i + 1 }} title={`${s.clock} · ${s.label} · ${s.minutes} 分钟`}>
            {(s.to_i - s.from_i + 1) / total >= 0.12 ? s.label : ""}
          </span>
        ))}
      </div>
      <p className="rv-seg-legend">
        {kinds.map((s) => (
          <span key={s.activity ?? "none"}>
            <i className={`rv-seg ${segmentClass(s.activity)}`} />
            {s.label}
          </span>
        ))}
      </p>
    </div>
  );
}

/** 「这场怎么过的」：实时陪跑「总结」迁过来的整场版。 */
export function StoryBlock({
  story,
  storyMissing,
  segments,
  moods,
  intent,
  total,
  prose,
}: {
  story: string[];
  /** 复盘已整理好但这版没有整场故事线（改版前整理的），提示重新整理后会有。 */
  storyMissing: boolean;
  segments: SegmentView[] | null | undefined;
  moods: MoodView[] | null | undefined;
  intent?: string | null;
  total: number;
  prose: (text?: string | null) => string;
}) {
  const hasAny = story.length > 0 || !!segments?.length || !!moods?.length || !!intent || storyMissing;
  if (!hasAny) return null;
  return (
    <div className="rv-story" aria-label="这场怎么过的" role="group">
      <h3 className="rv-story-title">这场怎么过的</h3>
      {segments?.length ? <SegmentBar segments={segments} total={total} /> : <p className="rv-muted rv-small">这场没有记录话题分段。</p>}
      {story.length > 0 ? (
        <ul className="rv-story-lines">
          {story.map((line, index) => (
            <li key={index}>{prose(line)}</li>
          ))}
        </ul>
      ) : storyMissing ? (
        <p className="rv-muted rv-small">这版复盘没有整场经过，重新整理一次就会有。</p>
      ) : null}
      {!!moods?.length && (
        <p className="rv-moods">
          {moods.map((m) => (
            <span key={`${m.mood}${m.clock}`} className={`rv-mood rv-mood-${m.mood === "热" ? "hot" : "cold"}`}>
              气氛{m.mood} · {m.clock}
            </span>
          ))}
        </p>
      )}
      {intent && <p className="rv-intent"><b>你说过的打算</b>{prose(intent)}</p>}
    </div>
  );
}

/* ------------------------------------------------------------ 和上一场比 */

/** 关键数的哪一项对应上一场的哪个原始值。 */
const KPI_STAT: Record<string, string> = {
  duration: "duration_s",
  online: "online_avg",
  chat: "chat",
  like: "like_taps",
  follow: "follow",
  fanclub: "fanclub",
  gift: "gift_count",
  pk: "pk_rounds",
};

export type Delta = { dir: "up" | "down" | "flat"; text: string };

/** 和上一场比：两边都有数才比；小数字说差几个，大数字说百分比；时长按分钟说。 */
export function kpiDelta(key: string, now: StatsView | null | undefined, before: StatsView | null | undefined): Delta | null {
  const stat = KPI_STAT[key];
  const a = stat ? now?.[stat] : undefined, b = stat ? before?.[stat] : undefined;
  if (typeof a !== "number" || typeof b !== "number" || !Number.isFinite(a) || !Number.isFinite(b)) return null;
  const diff = a - b;
  const dir = diff > 0 ? "up" : diff < 0 ? "down" : "flat";
  if (stat === "duration_s") {
    const minutes = Math.round(diff / 60);
    return minutes === 0 ? { dir: "flat", text: "和上场差不多" } : { dir, text: `${minutes > 0 ? "+" : "−"}${Math.abs(minutes)} 分钟` };
  }
  if (diff === 0) return { dir: "flat", text: "和上场一样" };
  if (Math.abs(b) >= 20) {
    const pct = Math.round((diff / b) * 100);
    if (pct === 0) return { dir: "flat", text: "和上场差不多" };
    return { dir, text: `${pct > 0 ? "+" : "−"}${Math.abs(pct)}%` };
  }
  return { dir, text: `${diff > 0 ? "+" : "−"}${Math.abs(diff)}` };
}

export function DeltaTag({ delta }: { delta: Delta | null }) {
  if (!delta) return null;
  const arrow = delta.dir === "up" ? "↑" : delta.dir === "down" ? "↓" : "";
  const words = delta.dir === "up" ? "比上场多" : delta.dir === "down" ? "比上场少" : "";
  return (
    <span className={`rv-delta rv-delta-${delta.dir}`} aria-label={`${words}${delta.text}`}>
      {arrow}
      {delta.text}
    </span>
  );
}

/* ------------------------------------------------------------ 这场的问题 */

export type IssueMoment = {
  id: string;
  type: string;
  clock: string;
  title?: string;
  what?: string;
  facts: string;
  drop: number;
  seconds: number;
};
const ISSUE_NAMES: Record<string, string> = { cold: "冷场", drop: "掉人", busy_drop: "热但在掉人", likes: "只点赞没说话" };
export const ISSUE_TYPES = new Set(Object.keys(ISSUE_NAMES));

/** 按影响大小排：掉的人多的在前（不管是冷场还是掉人）；一样多时掉人在冷场前、冷场在只点赞前，再看持续多久。 */
export function rankIssues(items: IssueMoment[]) {
  const weight = (m: IssueMoment) => (m.type === "drop" || m.type === "busy_drop" ? 2 : m.type === "cold" ? 1 : 0);
  return [...items].sort((a, b) => b.drop - a.drop || weight(b) - weight(a) || b.seconds - a.seconds);
}

export function IssuesCard({
  issues,
  missed,
  questionsJudged = true,
  firstMissed,
  prose,
}: {
  issues: IssueMoment[];
  missed: number;
  /** 提问都判断过了（复盘已整理、没有没判断的）；否则不说「没接住的提问」一项。 */
  questionsJudged?: boolean;
  firstMissed?: { who: string; text: string; clock: string } | null;
  prose: (text?: string | null) => string;
}) {
  const shown = rankIssues(issues).slice(0, 4);
  return (
    <section className="card rv-issues" aria-label="这场的问题">
      <div className="card-head">
        <h3 className="card-title">
          <Icon name="info" /> 这场的问题 <small>按影响大小排</small>
        </h3>
      </div>
      {shown.length || missed ? (
        <ol className="rv-issue-list">
          {shown.map((item) => (
            <li key={item.id} className={`rv-issue rv-issue-${item.type}`}>
              <span className={`rv-badge rv-badge-${item.type}`}>{ISSUE_NAMES[item.type]}</span>
              <div>
                <b>
                  {item.title ? prose(item.title) : null}
                  <span className="rv-moment-time">{item.clock}</span>
                </b>
                <p>{item.what ? prose(item.what) : item.facts}</p>
                {item.what && <small className="rv-muted">{item.facts}</small>}
              </div>
            </li>
          ))}
          {missed > 0 && (
            <li className="rv-issue rv-issue-missed">
              <span className="rv-badge rv-badge-missed">没接住</span>
              <div>
                <b>{missed} 个提问没接住</b>
                {firstMissed && (
                  <p>
                    最要紧的：{displayNickname(firstMissed.who) || "观众"}（{firstMissed.clock}）问「{displayText(firstMissed.text, { names: [firstMissed.who] }) || "（表情）"}」。下面「该记住的人」里有下次怎么接。
                  </p>
                )}
              </div>
            </li>
          )}
        </ol>
      ) : (
        <p className="rv-muted">{questionsJudged ? "这场没找到明显的冷场、掉人或没接住的提问。" : "这场没找到明显的冷场或掉人。"}</p>
      )}
      {!questionsJudged && <p className="rv-muted rv-small">观众的提问还没判断完，整理好后会写进来。</p>}
    </section>
  );
}

/* ------------------------------------------------------------ 上场带进来的重点 */

const DONE_NAMES = { yes: "做到了", partly: "做了一部分", no: "没做到", unclear: "看不出来" } as const;

export function FocusCheckBlock({
  focuses,
  checks,
  reviewed,
  prose,
}: {
  focuses: { id: string; text: string; title?: string | null }[] | null | undefined;
  checks: { id: string; done: keyof typeof DONE_NAMES; note?: string }[] | undefined;
  /** AI 整理已经出来了（没有 checks 说明这版复盘是改版前整理的）。 */
  reviewed: boolean;
  prose: (text?: string | null) => string;
}) {
  if (!focuses?.length) return null;
  const byId = new Map((checks || []).map((c) => [c.id, c]));
  return (
    <div className="rv-focus-check" role="group" aria-label="上场带进来的重点">
      <b>上场带进来的重点，这场做到没有</b>
      <ul>
        {focuses.map((focus) => {
          const check = byId.get(focus.id);
          const done = check?.done;
          return (
            <li key={focus.id}>
              <span className={`rv-done-tag rv-done-${done || "none"}`}>{done ? DONE_NAMES[done] : reviewed ? "没核对" : "整理中"}</span>
              <span>
                {focus.title ? <b>{focus.title}：</b> : null}
                {focus.text}
                {check?.note && <small className="rv-muted">　{prose(check.note)}</small>}
              </span>
            </li>
          );
        })}
      </ul>
      {reviewed && !checks && <p className="rv-muted rv-small">这版复盘是改版前整理的，没有逐条核对；重新整理一次就会有。</p>}
    </div>
  );
}

/* ------------------------------------------------------------ 该记住的人 */

type Person = { nickname: string; clock: string; chatted: boolean; gifted: boolean };

export function RosterList({ title, people, total, you = "你" }: { title: string; people: Person[]; total: number; you?: string }) {
  if (!people.length) return null;
  const shown = people.slice(0, 6);
  return (
    <div className="rv-roster">
      <p className="rv-sub">
        {title} <small className="rv-muted">共 {total} 人</small>
      </p>
      <ul className="rv-roster-list">
        {shown.map((p) => (
          <li key={p.nickname}>
            <b>{displayNickname(p.nickname) || "观众"}</b>
            <small className="rv-muted">
              {p.clock}
              {p.gifted ? " · 送了礼" : ""}
              {p.chatted ? " · 发过弹幕" : ""}
            </small>
          </li>
        ))}
      </ul>
      {total > shown.length && <p className="rv-muted rv-small">先列发过弹幕、送过礼的；另有 {total - shown.length} 人没列出。下次叫得出名字，{you}会更有亲近感。</p>}
    </div>
  );
}

/* ------------------------------------------------------------ 明细里的新块 */

export function GiftTimelineTable({ timeline }: { timeline: NonNullable<GiftTimelineView> }) {
  const unit = timeline.unit || "钻";
  const max = Math.max(1, ...timeline.rows.map((r) => (timeline.priced ? r.value ?? 0 : r.count)));
  return (
    <div className="rv-gift-time">
      <p className="rv-sub">{timeline.by === "segment" ? "按话题段" : "按时段"}</p>
      <table className="rv-table">
        <tbody>
          {timeline.rows.map((row) => {
            const amount = timeline.priced ? row.value ?? 0 : row.count;
            return (
              <tr key={row.clock}>
                <th scope="row">
                  {row.label}
                  <small className="rv-muted"> {row.clock}</small>
                </th>
                <td className="rv-bar-cell">
                  <i style={{ width: `${(amount / max) * 100}%` }} />
                </td>
                <td className="rv-num">{timeline.priced ? `${amount} ${unit}` : `${amount} 个`}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {timeline.untimed > 0 && <p className="rv-muted rv-small">另有 {timeline.untimed} 个礼物没有时间，没算进上面。</p>}
    </div>
  );
}
type GiftTimelineView = { by: "segment" | "half_hour"; priced: boolean; unit: string; rows: { label: string; clock: string; count: number; value: number | null }[]; untimed: number } | null;

export function HealthList({ items }: { items: { key: string; level: "ok" | "warn" | "off"; text: string }[] | null | undefined }) {
  if (!items?.length) return <p className="rv-muted">这场没有记录数据完整度。</p>;
  return (
    <ul className="rv-health">
      {items.map((item) => (
        <li key={item.key} className={`rv-health-${item.level}`}>
          {item.text}
        </li>
      ))}
    </ul>
  );
}

/* ------------------------------------------------------------ 复制这场摘要 */

export function summaryText({
  name,
  good,
  fix,
  headline,
  kpis,
  deltas,
  improvements,
}: {
  name: string;
  good?: string;
  fix?: string;
  headline?: string;
  kpis: KpiView[];
  deltas: Record<string, Delta | null>;
  improvements: { title: string; text: string }[];
}) {
  const lines = [`【播后复盘】${name}`];
  if (good) lines.push(`做得好：${good}`);
  if (fix) lines.push(`要改：${fix}`);
  if (!good && !fix && headline) lines.push(`结论：${headline}`);
  if (kpis.length) {
    lines.push(
      "关键数：" +
        kpis
          .map((k) => {
            const d = deltas[k.key];
            return `${k.label} ${k.value}${d && d.dir !== "flat" ? `（比上场 ${d.text}）` : ""}`;
          })
          .join("；"),
    );
  }
  if (improvements.length) {
    lines.push("下一场要改：");
    improvements.slice(0, 3).forEach((item, index) => lines.push(`${index + 1}. ${item.title}：${item.text}`));
  }
  return lines.join("\n");
}

async function copyText(text: string) {
  let area: HTMLTextAreaElement | null = null;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* 退回下面的老办法 */
  }
  try {
    area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    area?.remove();
  }
}

export function CopySummaryButton({ build, disabled }: { build: () => string; disabled?: boolean }) {
  const [state, setState] = useState<"idle" | "done" | "failed">("idle");
  // 复制失败时把摘要放进一个只读文本框并选中，主播长按就能自己复制。
  const [fallback, setFallback] = useState("");
  const timer = useRef<number | undefined>(undefined);
  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  useEffect(() => {
    if (fallback) box.current?.select();
  }, [fallback]);
  return (
    <span className="rv-copy">
      <button
        type="button"
        className="btn btn-ghost btn-sm"
        disabled={disabled}
        onClick={async () => {
          const text = build();
          track("review_copy", { part: "summary" }, "review"); // 运营统计 P1
          const ok = await copyText(text);
          setState(ok ? "done" : "failed");
          setFallback(ok ? "" : text);
          window.clearTimeout(timer.current);
          if (ok) timer.current = window.setTimeout(() => setState("idle"), 4000);
        }}
      >
        <Icon name="copy" /> 复制这场摘要
      </button>
      <span className="rv-copy-state" role="status">
        {state === "done" ? "已复制，可以直接粘贴发给运营" : state === "failed" ? "这次没复制上，下面的文字已选中，长按或右键复制" : ""}
      </span>
      {fallback && (
        <textarea ref={box} className="rv-copy-box" readOnly rows={6} aria-label="这场摘要" value={fallback} onFocus={(event) => event.currentTarget.select()} />
      )}
    </span>
  );
}

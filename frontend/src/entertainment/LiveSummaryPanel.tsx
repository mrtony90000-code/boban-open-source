import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import type { AdviceState, LiveScene, SpeechLabel } from "./AdvicePanel";
import "./live-summary.css";

export type SpeechView = "summary" | "transcript";
export const SPEECH_VIEW_STORAGE_KEY = "boban.live.speechView";

const shownLabels = new Set<SpeechLabel>(["主播自述", "念弹幕", "唱歌歌词", "答谢点名"]);
const moodClass: Record<string, string> = { 热: "hot", 平: "flat", 冷: "cold" };

/** The summary view only exists when the v2 engine reports a `scene` field (even if still null). */
export function hasSummary(advice?: AdviceState | null) {
  return !!advice && advice.engine === "v2" && "scene" in advice;
}

/** Speech label for one transcript item from the v2 scene; null when absent, unclear or not v2. */
export function speechTagFor(advice: AdviceState | null | undefined, id?: string): SpeechLabel | null {
  if (!id || !hasSummary(advice)) return null;
  const label = advice?.scene?.speech_labels?.[id];
  return label && shownLabels.has(label) ? label : null;
}

export function SpeechTag({ label }: { label: SpeechLabel | null }) {
  if (!label) return null;
  return <span className={`speech-tag ${label === "唱歌歌词" ? "lyric" : ""}`}>{label}</span>;
}

/** Who is speaking in one transcript segment (PK split). Filled by the backend once available; absent on older data. */
export type TranscriptSpeaker = "host" | "opponent" | "unknown" | "mixed";
export type SpeakerTagKind = "host" | "opponent" | "sing" | "unresolved";
const speakerNames: Record<SpeakerTagKind, string> = { host: "我们主播", opponent: "对面", sing: "唱歌", unresolved: "连麦中 · 未分辨" };
const PK_TIME = new Set(["linkmic", "matching", "battle", "double", "punish", "ended"]);

/** The piece was transcribed while linked with another anchor (backend `pk_phase`). */
export const inPkTime = (pkPhase?: string | null) => !!pkPhase && PK_TIME.has(pkPhase);

/**
 * Speaker tag for one transcript segment: 唱歌 when the scene marks it as lyrics, otherwise 我们主播 / 对面
 * from the segment's `speaker`; during 连麦/PK a voice the program could not attribute says so
 * (it may be the other anchor). Outside 连麦 unknown or missing shows nothing (no guessing).
 */
export function speakerTagFor(speaker: TranscriptSpeaker | string | null | undefined, label: SpeechLabel | null, pkPhase?: string | null): SpeakerTagKind | null {
  if (label === "唱歌歌词") return "sing";
  if (speaker === "host" || speaker === "opponent") return speaker;
  if ((speaker === "unknown" || speaker === "mixed") && inPkTime(pkPhase)) return "unresolved";
  return null;
}

/** 「主播自述」 is never shown next to words that are, or may be, the other anchor's. */
export function shownSpeechTag(label: SpeechLabel | null, speaker?: string | null, pkPhase?: string | null): SpeechLabel | null {
  if (label !== "主播自述") return label;
  if (speaker === "opponent") return null;
  if ((speaker === "unknown" || speaker === "mixed") && inPkTime(pkPhase)) return null;
  return label;
}

export function SpeakerTag({ kind }: { kind: SpeakerTagKind | null }) {
  if (!kind) return null;
  return <span className={`speaker-tag speaker-${kind}`}>{speakerNames[kind]}</span>;
}

/** One chat line from the interaction feed, used to split a viewer's thread into timed lines. */
export type ViewerMessage = { nickname?: string | null; text: string; received_at?: string; seq?: number; masked?: boolean };
type Thread = LiveScene["threads"][number];
type Question = LiveScene["open_questions"][number];

/** Chat lines whose nickname matches the thread viewer exactly, oldest first. */
export function messagesFor(viewer: string | undefined, messages: ViewerMessage[] | undefined): ViewerMessage[] {
  const name = viewer?.trim();
  if (!name || !messages?.length) return [];
  return messages
    .filter(item => item.nickname?.trim() === name && item.text?.trim())
    .map((item, index) => ({ item, index, time: Date.parse(item.received_at || "") }))
    .sort((a, b) => (Number.isFinite(a.time) && Number.isFinite(b.time) ? a.time - b.time : 0) || (a.item.seq ?? a.index) - (b.item.seq ?? b.index))
    .map(({ item }) => item);
}

/** Words a viewer uses for the streamer herself after 「@」. */
const ANCHOR_WORDS = /^(?:主播|姐姐|姐|哥哥|哥|老师|宝贝|宝宝|宝|老板|美女|帅哥)/;

/** B14: 「@某位观众 你想听什么歌？」 is viewers talking to each other — not a question for her. */
export function asksSomeoneElse(question: string, anchorNames: (string | undefined | null)[] = []): boolean {
  const targets = [...question.matchAll(/[@＠]([^\s@＠，,。！!？?：:、]+)/g)].map(match => match[1]);
  if (!targets.length) return false;
  const names = anchorNames.map(name => name?.trim()).filter((name): name is string => !!name && name.length >= 2);
  return !targets.some(target => ANCHOR_WORDS.test(target) || names.some(name => target.includes(name) || name.includes(target)));
}

/** A line of what was heard (the streamer's transcript), for 「已回」 by itself. */
export type HeardLine = { text: string; received_at?: string; speaker?: string; /** a song line (not her talking) */ lyric?: boolean };

/** Words a streamer says to everyone; a viewer nicknamed like this is not taken as answered. */
const COMMON_WORDS = new Set("宝贝 宝宝 宝子 家人 家人们 老铁 兄弟 姐妹 姐姐 哥哥 大哥 老板 美女 帅哥 小可爱 可爱 开心 快乐 谢谢 欢迎 主播 朋友 大家 亲爱的 晚安 早安 你好".split(" "));
/** The part of a nickname she can say aloud: letters and digits (「糖糖🍬」 → 「糖糖」). */
export const spokenName = (name: string | undefined) => (name || "").replace(/[^\p{L}\p{N}]/gu, "");

/** B15: she said the viewer's name after the viewer's last message — taken as answered. */
export function answeredAloud(viewer: string | undefined, messages: ViewerMessage[] | undefined, heard: HeardLine[] | undefined): boolean {
  const raw = viewer?.trim(), name = spokenName(raw);
  if (!raw || name.length < 2 || COMMON_WORDS.has(name.replace(/们$/, "")) || !heard?.length) return false;
  const last = messagesFor(raw, messages).at(-1);
  const since = Date.parse(last?.received_at || "");
  if (!Number.isFinite(since)) return false;
  return heard.some(line => {
    if (line.speaker === "opponent") return false; // 连麦对面 saying the name is not her answer
    if (line.lyric) return false; // a song line that happens to contain the name
    const at = Date.parse(line.received_at || "");
    return Number.isFinite(at) && at >= since && line.text.includes(name);
  });
}

/** The questions the 「问题」 tab lists (and counts): not viewer-to-viewer, not already answered aloud. */
export function liveQuestions(scene: LiveScene | null | undefined, options: { anchorNames?: (string | undefined | null)[]; messages?: ViewerMessage[]; heard?: HeardLine[] } = {}): Question[] {
  const seen = new Set<string>();
  return (scene?.open_questions || []).filter(item => {
    if (!item?.question?.trim()) return false;
    const key = questionKey(item);
    if (seen.has(key)) return false;
    seen.add(key);
    if (asksSomeoneElse(item.question, options.anchorNames)) return false;
    return !answeredAloud(item.viewer, options.messages, options.heard);
  });
}

/** Threads waiting for a reply first; otherwise the model's order. */
export function orderThreads(threads: Thread[]): { thread: Thread; key: string }[] {
  // Keys follow the viewer (plus repeat count), not the sorted position, so an expanded thread stays open when the order changes.
  const seen = new Map<string, number>();
  return threads
    .map((thread, index) => {
      const name = thread.viewer?.trim() || "";
      const count = seen.get(name) || 0;
      seen.set(name, count + 1);
      return { thread, index, key: `${name}#${count}` };
    })
    .sort((a, b) => Number(!!b.thread.waiting_reply) - Number(!!a.thread.waiting_reply) || a.index - b.index)
    .map(({ thread, key }) => ({ thread, key }));
}

export const ANSWERED_STORAGE_KEY = "boban.live.answeredQuestions";
export const questionKey = (item: Question) => `${item.viewer?.trim() || ""}\u0000${item.question.trim()}`;
function readAnswered(sessionId?: string): string[] {
  if (!sessionId) return [];
  try {
    const saved = JSON.parse(window.localStorage.getItem(ANSWERED_STORAGE_KEY) || "null");
    return saved && saved.session === sessionId && Array.isArray(saved.keys) ? saved.keys.filter((key: unknown) => typeof key === "string") : [];
  } catch {
    return [];
  }
}
function saveAnswered(sessionId: string | undefined, keys: string[]) {
  if (!sessionId) return;
  try {
    window.localStorage.setItem(ANSWERED_STORAGE_KEY, JSON.stringify({ session: sessionId, keys: keys.slice(-100) }));
  } catch {
    /* storage unavailable: the marks last for this page only */
  }
}

function readView(): SpeechView {
  try {
    return window.localStorage.getItem(SPEECH_VIEW_STORAGE_KEY) === "transcript" ? "transcript" : "summary";
  } catch {
    return "summary";
  }
}
function saveView(view: SpeechView) {
  try {
    window.localStorage.setItem(SPEECH_VIEW_STORAGE_KEY, view);
  } catch {
    /* storage unavailable: the choice lasts for this page only */
  }
}
const clock = (value?: string) => {
  const time = value ? Date.parse(value) : NaN;
  return Number.isFinite(time) ? new Date(time).toLocaleTimeString("zh-CN", { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
};

/** Lines shown per thread before 「展开」. */
export const THREAD_LINES_FOLDED = 3;
/** A single line longer than this is clamped until the thread is expanded. */
const LONG_LINE = 40;

function ThreadItem({ thread, messages }: { thread: Thread; messages?: ViewerMessage[] }) {
  const [open, setOpen] = useState(false);
  const lines = messagesFor(thread.viewer, messages);
  const story = thread.story?.trim() || "";
  const shown = open ? lines : lines.slice(-THREAD_LINES_FOLDED);
  const hidden = lines.length - shown.length;
  const foldable = lines.length > THREAD_LINES_FOLDED || story.length > LONG_LINE || lines.some(line => line.text.length > LONG_LINE);
  const status = thread.waiting_reply ? "待回应" : "已回应";
  return (
    <li className={`live-thread ${thread.waiting_reply ? "waiting" : "answered"}`} data-open={open || undefined}>
      <div className="live-thread-head">
        <b className="live-thread-who">{thread.viewer || "观众"}</b>
        <span className={`a-tag ${thread.waiting_reply ? "waiting-tag" : "answered-tag"}`}>{status}</span>
        {lines.length > 0 && <small className="live-thread-count">{lines.length} 条</small>}
        {foldable && (
          <button type="button" className="chip-btn live-thread-toggle" aria-expanded={open} onClick={() => setOpen(value => !value)}>
            {open ? "收起" : hidden > 0 ? `展开全部 ${lines.length} 条` : "展开"}
          </button>
        )}
      </div>
      {lines.length > 0 ? (
        <ol className="live-thread-lines" aria-label={`${thread.viewer || "观众"}的发言`}>
          {hidden > 0 && <li className="live-thread-more">更早 {hidden} 条已折叠</li>}
          {shown.map((line, index) => {
            const last = index === shown.length - 1;
            return (
              <li key={line.seq ?? `${line.received_at}:${index}`} className={last && thread.waiting_reply ? "pending" : undefined}>
                <time dateTime={line.received_at}>{clock(line.received_at) || "--:--:--"}</time>
                <span className={`live-thread-text ${!open && line.text.length > LONG_LINE ? "clamped" : ""}`}>{line.text}</span>
                {last && thread.waiting_reply && <span className="live-thread-pending">待回应</span>}
              </li>
            );
          })}
        </ol>
      ) : null}
      {lines.some(line => line.masked) && <p className="live-thread-masked">打码昵称：同名弹幕可能来自不同观众</p>}
      {story && <p className={`live-thread-story ${!open && story.length > LONG_LINE ? "clamped" : ""}`}><small>来龙去脉</small>{story}</p>}
    </li>
  );
}

function SceneView({ scene, messages, onShowTranscript }: { scene: LiveScene | null | undefined; messages?: ViewerMessage[]; onShowTranscript: () => void }) {
  if (!scene)
    return (
      <div className="feed-empty live-summary-empty">
        <strong>正在理解现场，约半分钟后出现总结</strong>
        <p>总结由 AI 分析根据最近的转写和互动整理，原文可随时查看。</p>
        <button className="chip-btn" onClick={onShowTranscript}>看实时转写</button>
      </div>
    );
  const summary = (scene.summary || []).filter(line => line?.trim());
  const threads = (scene.threads || []).filter(item => item?.viewer || item?.story);
  const updated = clock(scene.updated_at);
  return (
    <>
      <div className="live-summary-meta">
        {scene.topic?.trim() && <span className="live-summary-topic"><small>当前话题</small><b>{scene.topic}</b></span>}
        {scene.mood && <span className={`a-tag mood-tag mood-${moodClass[scene.mood] || "flat"}`} aria-label={`气氛：${scene.mood}`}>气氛 {scene.mood}</span>}
        {scene.activity?.trim() && <span className="a-tag activity-tag">{scene.activity}</span>}
      </div>
      {summary.length > 0 && <ul className="live-summary-lines" aria-label="现场总结">{summary.map((line, index) => <li key={index}>{line}</li>)}</ul>}
      {scene.streamer_intent?.trim() && <p className="live-summary-intent"><small>主播打算</small>{scene.streamer_intent}</p>}
      {threads.length > 0 && (
        <section className="live-summary-group live-threads" aria-label="观众对话线">
          <h4>观众对话线</h4>
          <ul>{orderThreads(threads).map(({ thread, key }) => <ThreadItem key={key} thread={thread} messages={messages} />)}</ul>
        </section>
      )}
      {updated && <p className="live-summary-updated">更新于 {updated}</p>}
    </>
  );
}

/**
 * Shell around the live transcript card: with the v2 advice engine it adds a 「实时总结」/「实时转写」 switch.
 * The transcript (children) stays mounted while hidden so its scroll-follow state survives switching.
 */
export function LiveSummaryPanel({
  advice,
  messages,
  transcriptHead,
  onTranscriptShown,
  children,
  view: controlledView,
  hideTabs = false,
  onView,
}: {
  advice?: AdviceState | null;
  /** Chat lines from the interaction feed; threads use them to show each viewer's messages with times. */
  messages?: ViewerMessage[];
  /** Status / explanation shown next to the title while the transcript is visible. */
  transcriptHead?: ReactNode;
  /** Called after the transcript becomes visible again, e.g. to scroll it back to the newest line. */
  onTranscriptShown?: () => void;
  children: ReactNode;
  /** G1: the live page's own tabs (总结 / 转写) choose the view; the panel then hides its tab strip. */
  view?: SpeechView;
  hideTabs?: boolean;
  /** Called when the panel itself asks for another view (e.g. 「看转写」 from the summary). */
  onView?: (view: SpeechView) => void;
}) {
  const switchable = hasSummary(advice);
  const [stored, setStored] = useState<SpeechView>(readView);
  const view: SpeechView = switchable ? controlledView ?? stored : "transcript";
  const choose = (next: SpeechView) => {
    setStored(next);
    saveView(next);
    onView?.(next);
  };
  const shownCallback = useRef(onTranscriptShown);
  useEffect(() => {
    shownCallback.current = onTranscriptShown;
  });
  const previous = useRef(view);
  useLayoutEffect(() => {
    if (view === "transcript" && previous.current !== "transcript") shownCallback.current?.();
    previous.current = view;
  }, [view]);
  return (
    <section className="card live-text-card live-speech-card" data-view={view} aria-label={switchable ? "实时总结与转写" : "实时转写"}>
      <div className="live-text-head">
        {hideTabs ? (
          <h3>{view === "summary" ? "实时总结" : "实时转写"}</h3>
        ) : switchable ? (
          <div className="live-summary-tabs" role="tablist" aria-label="现场文字视图">
            {(["summary", "transcript"] as const).map(item => (
              <button key={item} type="button" role="tab" className={`live-summary-tab ${view === item ? "on" : ""}`} aria-selected={view === item} onClick={() => choose(item)}>
                {item === "summary" ? "实时总结" : "实时转写"}
              </button>
            ))}
          </div>
        ) : (
          <h3>实时转写</h3>
        )}
        {view === "transcript" && transcriptHead}
      </div>
      {view === "summary" && (
        <div className="live-summary-body" role="tabpanel" aria-label="实时总结" tabIndex={0}>
          <SceneView scene={advice?.scene} messages={messages} onShowTranscript={() => choose("transcript")} />
        </div>
      )}
      <div className="live-summary-pane" hidden={view !== "transcript"}>{children}</div>
    </section>
  );
}

/**
 * 「还没回答的问题」 as its own card (v2 scene only). 「已回」 hides a question on this device for this session;
 * it does not tell the model (the scene drops answered questions on its own on a later update).
 */
export function OpenQuestionsPanel({ advice, sessionId, messages, anchorNames, heard }: { advice?: AdviceState | null; sessionId?: string; messages?: ViewerMessage[]; /** B14 */ anchorNames?: (string | undefined | null)[]; /** B15 */ heard?: HeardLine[] }) {
  const [answered, setAnswered] = useState<{ session?: string; keys: string[] }>(() => ({ session: sessionId, keys: readAnswered(sessionId) }));
  const stored = useMemo(() => readAnswered(sessionId), [sessionId]);
  const keys = answered.session === sessionId ? answered.keys : stored;
  const scene = advice?.scene;
  const all = useMemo(() => liveQuestions(scene, { anchorNames, messages, heard }), [scene, anchorNames, messages, heard]);
  const hiddenKeys = new Set(keys);
  const questions = all.filter(item => !hiddenKeys.has(questionKey(item)));
  const hiddenCount = all.length - questions.length;
  const update = (next: string[]) => {
    setAnswered({ session: sessionId, keys: next });
    saveAnswered(sessionId, next);
  };
  return (
    <section className="card live-text-card live-questions-card" aria-label="还没回答的问题">
      <div className="live-text-head">
        <h3>还没回答的问题</h3>
        {questions.length > 0 && <span className="live-questions-count">{questions.length}</span>}
        {hiddenCount > 0 && (
          <button type="button" className="chip-btn live-questions-restore" onClick={() => update(keys.filter(key => !all.some(item => questionKey(item) === key)))}>
            恢复已回 {hiddenCount} 条
          </button>
        )}
      </div>
      <div className="live-questions-body" role="group" tabIndex={0} aria-label="问题列表">
        {!scene ? (
          <p className="live-questions-empty">正在理解现场，观众问了还没回答的问题会列在这里。</p>
        ) : !questions.length ? (
          <p className="live-questions-empty">{hiddenCount ? "都标记为已回了。" : "暂时没有待回答的问题。"}</p>
        ) : (
          <ol className="live-questions-list">
            {questions.map(item => {
              const key = questionKey(item);
              const last = messagesFor(item.viewer, messages).at(-1);
              return (
                <li key={key} className="live-question">
                  <div className="live-question-main">
                    <div className="live-question-who">
                      {item.viewer?.trim() ? <b>{item.viewer}</b> : <b>观众</b>}
                      {last?.received_at && <time dateTime={last.received_at} title="这位观众最近一条弹幕的时间">最近发言 {clock(last.received_at)}</time>}
                    </div>
                    <p>{item.question}</p>
                  </div>
                  <button type="button" className="chip-btn live-question-done" aria-label={`标记已回：${item.question}`} onClick={() => update([...keys, key])}>
                    已回
                  </button>
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </section>
  );
}

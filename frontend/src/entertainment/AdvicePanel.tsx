import "./prelive-ops.css";
import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Icon } from "./design";
import { displayNickname, displayText } from "./display-text";
import { ReplyFlowStage, type ReplyFlowState } from "./ReplyFlow";
import "./live.css";
import "./advice-stage.css";

export type LiveAdvice = {
  id: string;
  session_id: string;
  account_id: string;
  round_id?: string;
  kind?: "reply" | "topic" | "game" | "rescue" | "retain" | "follow_guide" | "fallback" | "plan_node" | "smooth" | "companion";
  hook?: "retain" | "interact" | "follow" | "fanclub" | "gift" | "share" | "none";
  meme?: "none" | "hot" | "drama";
  /** ⑪: `tags` such as 「大哥」「常送礼」「管理员」; never a percentage. */
  /** pay_grade 财富等级 / fanclub_level·fanclub_name 粉丝团 / board_rank 本场贡献榜 / avatar_url 头像（后端 viewer_badges）。 */
  target?: { event_id: string; nickname: string; layer: string; tags?: string[]; pay_grade?: number; fanclub_level?: number; fanclub_name?: string; board_rank?: number; avatar_url?: string } | null;
  /** ④D: who the line is said to. Optional; older cards have none. */
  addressee?: AdviceAddressee | null;
  /** ⑨: 节目桥段 — 2–3 lines to read out after a big gift / a 大哥's gift. */
  bridge?: string[] | null;
  /** ④A: gifts the streamer thanked out loud that the card is based on. */
  spoken_gifts?: { gift?: string; sender?: string; basis?: string }[] | null;
  say: string;
  why: string;
  persona_refs?: string[];
  ttl_seconds?: number;
  created_at: string;
  expires_at: string;
  evidence_ids?: string[];
  topic_ids?: string[];
  plan_ref?: string;
  plan_ref_label?: string;
  /** Batch 4 (A, a-pacing-interface): pacing signal of this card. */
  pace?: {
    mode?: "companion" | "normal" | "lively";
    /** A viewer question / PK change / the streamer's own priority mark: may replace a held card at once (still queues while the streamer reads). */
    urgent?: boolean;
    /** The next ordinary card comes no sooner than this; the front end holds this card at least this long. */
    next_after_seconds?: number;
    density?: AdviceDensity;
  } | null;
  /** Explicit hold end (optional; otherwise created_at + pace.next_after_seconds). */
  hold_until?: string;
  /** Same as pace.urgent (either is honoured). */
  urgent?: boolean;
  /** 陪伴带播 (pace.mode "companion"): 鼓励 / 话题 / 小故事 / 带播步骤. */
  angle?: string;
  /** 陪伴带播: a word of encouragement for the streamer — not a line to read out. */
  cheer?: string;
  /** 陪伴带播: 「第一步、第二步」 guidance. */
  steps?: string[];
  /** "interactions_only" while the live sound was down: the card only used chat/gifts. */
  basis?: "interactions_only" | "speech_and_picture_only";
  /** User-facing note on what the card was based on (set while the sound is interrupted). */
  basis_note?: string;
};
export type AdviceDensity = "more" | "standard" | "less";
export type AdviceAddressee = {
  type?: "viewer" | "all" | "opponent";
  nickname?: string | null;
  /** The nickname is masked on the platform (「悟***」): shown, but not something to read out. */
  masked?: boolean;
  event_id?: string | null;
  tags?: string[];
};
/** ④D: 「对 小鱼 说」「对全场说」「对连麦的主播说」(B17); null when the card does not say (older cards). */
export function addresseeLabel(card: Pick<LiveAdvice, "addressee">): string | null {
  const to = card.addressee;
  if (!to || typeof to !== "object") return null;
  if (to.type === "all") return "对全场说";
  if (to.type === "opponent") return "对连麦的主播说";
  if (to.type === "viewer") {
    const name = typeof to.nickname === "string" || typeof to.nickname === "number" ? displayNickname(String(to.nickname)) : "";
    // A masked platform nickname is shown as it is, marked so nobody reads it out.
    return name ? `对 ${name}${to.masked === true ? "（打码）" : ""} 说` : "对这位观众说";
  }
  return null;
}
/** Whether the card's `target` is the person the line is said to (no addressee, or the same viewer):
 * only then are the target's layer and tags shown, so 「对全场说」 never carries a 大哥 tag. */
export function targetIsAddressee(card: Pick<LiveAdvice, "target" | "addressee">): boolean {
  const to = card.addressee;
  if (!to || typeof to !== "object" || !to.type) return true;
  if (to.type !== "viewer") return false;
  return !to.event_id || !card.target?.event_id || to.event_id === card.target.event_id;
}
/** ⑪: the viewer tags shown on the card (「大哥」「常送礼」…), de-duplicated (also against the layer tag
 * shown next to them); anything with a number or a percentage is left out (no percentages on screen). */
export function viewerTags(card: Pick<LiveAdvice, "target" | "addressee">): string[] {
  const list = (value: unknown): unknown[] => (Array.isArray(value) ? value : []);
  const raw = [
    ...(targetIsAddressee(card) ? list(card.target?.tags) : []),
    ...(card.addressee?.type === "viewer" ? list(card.addressee.tags) : []),
  ];
  const out: string[] = [];
  for (const tag of raw) {
    const text = typeof tag === "string" ? tag.trim() : "";
    if (text && text.length <= 6 && !/[\d%％]/.test(text) && !out.includes(text) && !(targetIsAddressee(card) && text === card.target?.layer)) out.push(text);
  }
  return out.slice(0, 3);
}
/** ⑨: the bridge lines worth showing (non-empty strings, at most three). */
export function bridgeLines(card: Pick<LiveAdvice, "bridge">): string[] {
  return Array.isArray(card.bridge)
    ? card.bridge.filter((line): line is string => typeof line === "string" && !!line.trim()).map((line) => line.trim()).slice(0, 3)
    : [];
}
/** ④A: 「小鱼 · 玫瑰」 for each gift the streamer thanked out loud. */
export function spokenGiftText(card: Pick<LiveAdvice, "spoken_gifts">): string | null {
  if (!Array.isArray(card.spoken_gifts)) return null;
  const items = card.spoken_gifts
    .filter((item) => item && typeof item === "object")
    .map((item) => {
      const text = (value: unknown) => (typeof value === "string" || typeof value === "number" ? String(value).trim() : "");
      return [text(item.sender) && displayNickname(text(item.sender)), text(item.gift) && displayText(text(item.gift))].filter(Boolean).join(" · ");
    })
    .filter(Boolean);
  return items.length ? items.slice(0, 3).join("、") : null;
}
export const ADVICE_DENSITY_LABELS: Record<AdviceDensity, string> = {more: "多", standard: "标准", less: "少"};
export type AdviceState = {
  status:
    | "disabled"
    | "waiting"
    | "running"
    | "paused"
    | "budget_paused"
    | "error"
    | "stopped";
  version?: number;
  snapshot_at?: string;
  available?: boolean;
  active_advice?: LiveAdvice | null;
  current?: LiveAdvice | null;
  cards?: LiveAdvice[];
  /** v2: cards shown before the current ones (newest first); history only, may be expired. */
  recent_cards?: LiveAdvice[];
  /** v2: why the most recent round produced no card; `message` is already user-facing Chinese. */
  last_skip?: { code: string; message: string; at: string } | null;
  engine?: "v1" | "v2";
  scene?: LiveScene | null;
  rollcall?: RollCall | null;
  round?: { status?: string };
  warning?: string;
  /** Batch 4 (A): the 建议 多/标准/少 setting the engine is using. */
  density?: AdviceDensity;
};
export type SpeechLabel = "主播自述" | "念弹幕" | "唱歌歌词" | "答谢点名" | "不清楚";
export type LiveScene = {
  summary: string[];
  topic: string;
  mood: "热" | "平" | "冷";
  streamer_intent: string;
  activity: string;
  threads: { viewer: string; story: string; waiting_reply: boolean }[];
  open_questions: { viewer: string; question: string }[];
  speech_labels: Record<string, SpeechLabel>;
  updated_at: string;
};
/** K2: a card stays on stage for at least this long before the next one replaces it. */
export const ADVICE_PROTECT_MS = 10_000;
/** The same in whole seconds, for text that tells the streamer about it (「每条至少停 10 秒」). */
export const ADVICE_PROTECT_SECONDS = Math.round(ADVICE_PROTECT_MS / 1000);
/** D4: only the newest two cards wait in the queue; older ones are out of date and dropped. */
export const ADVICE_QUEUE_MAX = 2;
/** K10: 「用上了 / 不合适」 can be taken back for this long before it is reported. */
export const ADVICE_UNDO_MS = 5_000;
/** v2: once the newest card is older than this, the last "no card" reason is shown. */
export const ADVICE_SKIP_AFTER_MS = 60_000;
/** Hovering or pressing a card holds it for at most this long (C2: 在读最长保留 60 秒). */
export const ADVICE_READ_HOLD_MS = 60_000;
/** The "约 N 秒后撤下" countdown only shows in the last few seconds (C2: 不催主播). */
export const ADVICE_COUNTDOWN_MS = 5_000;
/** Length band of the main line, used to step the font down so it always fits (C1). */
export function adviceLength(say: string): "s" | "m" | "l" | "xl" {
  const n = [...say.trim()].length;
  return n <= 28 ? "s" : n <= 48 ? "m" : n <= 72 ? "l" : "xl";
}
const holdEnd = (card: LiveAdvice) => {
  const at = card.hold_until ? Date.parse(card.hold_until) : NaN;
  if (Number.isFinite(at)) return at;
  const created = Date.parse(card.created_at), after = card.pace?.next_after_seconds;
  return Number.isFinite(created) && typeof after === "number" && after > 0 ? created + after * 1000 : 0;
};
export const isUrgent = (card: LiveAdvice) => card.urgent === true || card.pace?.urgent === true;
export const isCompanion = (card: LiveAdvice) => card.kind === "companion" || card.pace?.mode === "companion";
export function ago(createdAt: string, now: number) {
  const ms = now - Date.parse(createdAt);
  if (!Number.isFinite(ms)) return "";
  const seconds = Math.max(0, Math.floor(ms / 1000));
  if (seconds < 1) return "刚刚";
  if (seconds < 60) return `${seconds} 秒前`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} 分钟前`;
  return `${Math.floor(minutes / 60)} 小时前`;
}
export type RollCall = {
  rows: {
    reason: "礼物" | "加团" | "关注" | "熟面孔" | "夸赞" | "进场";
    names: string[];
    more: number;
    say: string;
    tier?: "大" | "中" | "小";
    key_user?: string;
  }[];
  through_seq: number;
};
type FrozenAdvice = { scope: string; advice: LiveAdvice; visibleIds: string[] };
/** The card on stage. `shownAt` only counts time the streamer could see the card: it is moved forward
 * by the time the stage was out of sight (page switched away, tab hidden, 放大阅读 open, session not
 * active), see S-2. `hiddenSince` is when the stage went out of sight (null while seen). */
type Stage = { scope: string; id: string | null; shownAt: number; seen: Set<string>; hiddenSince: number | null };
const freshStage = (scope: string): Stage => ({ scope, id: null, shownAt: 0, seen: new Set(), hiddenSince: null });
const pageHidden = () => typeof document !== "undefined" && document.visibilityState === "hidden";
/** D4: 「自动换」 (default) or 「点了才换」, remembered per account in this browser. */
export type AdviceSwitchMode = "auto" | "manual";
const switchKey = (accountId: string) => `boban.live.adviceSwitch.${accountId}`;
function readSwitchMode(accountId: string): AdviceSwitchMode {
  try { return localStorage.getItem(switchKey(accountId)) === "manual" ? "manual" : "auto"; } catch { return "auto"; }
}
/** ⑨: 节目桥段 shown (default) or hidden, remembered per account in this browser. */
const bridgeKey = (accountId: string) => `boban.live.adviceBridge.${accountId}`;
function readBridgeOn(accountId: string): boolean {
  try { return localStorage.getItem(bridgeKey(accountId)) !== "off"; } catch { return true; }
}
/** 「为什么这样说」 open by default; the last 展开 / 收起 the streamer clicked on any card
 *  becomes the preference for every later card (and after a reload). Kept in this browser only. */
export const WHY_OPEN_KEY = "boban.live.adviceWhyOpen";
export function readWhyOpen(): boolean {
  try { return localStorage.getItem(WHY_OPEN_KEY) !== "closed"; } catch { return true; }
}
function writeWhyOpen(value: boolean) {
  try { localStorage.setItem(WHY_OPEN_KEY, value ? "open" : "closed"); } catch { /* applies to this page */ }
}
type FeedbackValue = "used" | "unsuitable";
type DisplayInput = {
  state?: AdviceState | null;
  accountId: string;
  sessionId?: string;
  active: boolean;
  /** K10: where an answer goes once its 5-second undo window is over (or when flushed before a stop). */
  onReport?: (value: FeedbackValue, adviceId: string) => void | Promise<unknown>;
};

function eligible(
  advice: LiveAdvice | null | undefined,
  input: DisplayInput,
  now: number,
): advice is LiveAdvice {
  return (
    !!advice &&
    input.active &&
    !!input.sessionId &&
    !!advice.id &&
    advice.session_id === input.sessionId &&
    advice.account_id === input.accountId &&
    typeof advice.say === "string" &&
    !!advice.say.trim() &&
    Number.isFinite(Date.parse(advice.expires_at)) &&
    Date.parse(advice.expires_at) > now
  );
}

/** Keep the clicked object stable, including its original expiry, while only retaining one newer suggestion. */
export function useAdviceDisplay(input: DisplayInput) {
  const [now, setNow] = useState(Date.now());
  const [frozen, setFrozen] = useState<FrozenAdvice | null>(null);
  // v2: cards the streamer already answered (用上了/不合适) are never kept on screen by the dwell.
  const [dismissed, setDismissed] = useState<Set<string>>(() => new Set());
  // C2: hovering (mouse) or pressing (touch) the card counts as reading; new cards queue meanwhile.
  const [hold, setHold] = useState<{scope: string; since: number} | null>(null);
  // The streamer pulled the next card in by hand (「下一条」).
  const forceNext = useRef(false);
  const [, bump] = useState(0);
  // K10: one pending answer at a time; reported after ADVICE_UNDO_MS, on the next answer, on flush() or on unmount.
  const [answered, setAnswered] = useState<{ id: string; value: FeedbackValue } | null>(null);
  const pendingAnswer = useRef<{ id: string; value: FeedbackValue } | null>(null);
  const answerTimer = useRef<number | null>(null);
  const reporter = useRef(input.onReport);
  const fallbackReporter = useRef<DisplayInput["onReport"]>(undefined);
  reporter.current = input.onReport;
  /** Reports a pending answer now; resolves once the report has been sent (never rejects). */
  const flushAnswer = (): Promise<void> => {
    const pending = pendingAnswer.current;
    if (answerTimer.current !== null) window.clearTimeout(answerTimer.current);
    answerTimer.current = null;
    pendingAnswer.current = null;
    setAnswered(null);
    if (!pending) return Promise.resolve();
    return Promise.resolve((reporter.current || fallbackReporter.current)?.(pending.value, pending.id)).then(() => undefined, () => undefined);
  };
  useEffect(() => () => void flushAnswer(), []);
  const stage = useRef<Stage>(freshStage(""));
  // S-2: whether the stage is on screen (AdvicePanel reports its `visible`), and the tab's visibility.
  const stageVisible = useRef(true);
  const setStageVisible = useCallback((value: boolean) => {
    if (stageVisible.current === value) return;
    stageVisible.current = value;
    bump((count) => count + 1);
  }, []);
  useEffect(() => {
    const changed = () => bump((value) => value + 1);
    document.addEventListener("visibilitychange", changed);
    return () => document.removeEventListener("visibilitychange", changed);
  }, []);
  const [switchMode, setSwitchModeState] = useState<AdviceSwitchMode>(() => readSwitchMode(input.accountId));
  useEffect(() => setSwitchModeState(readSwitchMode(input.accountId)), [input.accountId]);
  const [bridgeOn, setBridgeOnState] = useState<boolean>(() => readBridgeOn(input.accountId));
  useEffect(() => setBridgeOnState(readBridgeOn(input.accountId)), [input.accountId]);
  const [whyOpen, setWhyOpenState] = useState<boolean>(readWhyOpen);
  const scope = `${input.accountId}:${input.sessionId || ""}`;
  const immutable = useRef({ scope, accountId: input.accountId, items: new Map<string, LiveAdvice>() });
  // S-2: a poll that briefly comes back without a session id does not wipe the stage (nothing is
  // eligible without a session anyway); only a real switch to another account/session starts over.
  const settledScope = !!input.sessionId || immutable.current.accountId !== input.accountId;
  if (immutable.current.scope !== scope && settledScope)
    immutable.current = { scope, accountId: input.accountId, items: new Map() };
  const raws = (
    input.state?.cards || [input.state?.current || input.state?.active_advice]
  )
    .filter((item): item is LiveAdvice => !!item)
    .slice(0, 2);
  let validCards: LiveAdvice[] = [];
  for (const item of raws) {
    const saved = immutable.current.items.get(item.id) || item;
    if (eligible(saved, input, now)) {
      if (!immutable.current.items.has(item.id))
        immutable.current.items.set(item.id, structuredClone(item));
      if (!validCards.some((card) => card.id === item.id))
        validCards.push(immutable.current.items.get(item.id)!);
    }
  }
  // D4 / K2: one card on stage. A new card waits in a queue (newest two only) until the
  // current one has been up for at least ADVICE_PROTECT_MS (and its own pacing hold has passed), then
  // comes in by itself; 「点了才换」 (manual) waits for a click instead. Cards never come back
  // once replaced, and older queued cards are dropped.
  let queued: LiveAdvice[] = [];
  let protectUntil = 0;
  let stageEnd = 0;
  const holding =
    !!hold && hold.scope === scope && input.active && hold.since + ADVICE_READ_HOLD_MS > now;
  if (stage.current.scope !== scope && settledScope) stage.current = freshStage(scope);
  let latest: LiveAdvice | null = null;
  if (input.state?.engine === "v2") {
    const st = stage.current;
    const clock = Date.now();
    // S-2: the protection counts only while the streamer can see the card. While the stage is
    // out of sight nothing is swapped in, and when it comes back the protection carries on where it was.
    const inSight =
      input.active && stageVisible.current && !pageHidden() && !(frozen && frozen.scope === scope);
    let away = 0;
    let awayFrom = 0;
    if (!inSight) {
      if (st.hiddenSince === null) st.hiddenSince = clock;
    } else if (st.hiddenSince !== null) {
      awayFrom = st.hiddenSince;
      away = clock - st.hiddenSince;
      st.shownAt += away;
      st.hiddenSince = null;
    }
    const pool = [...immutable.current.items.values()].filter(
      (card) => eligible(card, input, now) && !dismissed.has(card.id),
    );
    const own = (card: LiveAdvice | undefined): card is LiveAdvice =>
      !!card &&
      input.active &&
      !!input.sessionId &&
      card.session_id === input.sessionId &&
      card.account_id === input.accountId &&
      !dismissed.has(card.id);
    // S-2: the card on stage keeps its full protection even when its own lifetime runs out first
    // (a card that waited in the queue can reach the stage with only a few seconds left), and while
    // the streamer holds it. A card that expired while the stage was out of sight is let go when she
    // comes back (director): the current valid card shows instead. One still valid — or one that had
    // already expired before she looked away and was only being kept by the protection — keeps the rest
    // of its protection.
    const keepUntil = (card: LiveAdvice) =>
      Math.max(
        Date.parse(card.expires_at) || 0,
        st.shownAt + ADVICE_PROTECT_MS,
        holding ? hold!.since + ADVICE_READ_HOLD_MS : 0,
      );
    const onStage = st.id ? immutable.current.items.get(st.id) : undefined;
    let current: LiveAdvice | null =
      pool.find((card) => card.id === st.id) ||
      (own(onStage) &&
      // Out of sight nothing changes; the card is judged again when she comes back.
      (!inSight ||
        ((away === 0 || (Date.parse(onStage.expires_at) || 0) <= awayFrom) && clock < keepUntil(onStage)))
        ? onStage
        : null);
    const created = (card: LiveAdvice) => Date.parse(card.created_at) || 0;
    const pickQueue = () => {
      const base = current ? created(current) : -Infinity;
      const fresh = pool
        .filter((card) => card !== current && !st.seen.has(card.id) && created(card) >= base)
        .sort((a, b) => created(b) - created(a));
      // Only the newest two wait; anything older is out of date and is dropped for good.
      for (const card of fresh.slice(ADVICE_QUEUE_MAX)) st.seen.add(card.id);
      // Urgent first (a question / PK change), otherwise in the order they arrived.
      return fresh
        .slice(0, ADVICE_QUEUE_MAX)
        .sort((a, b) => Number(isUrgent(b)) - Number(isUrgent(a)) || created(a) - created(b));
    };
    queued = pickQueue();
    const protection = () =>
      current
        ? Math.max(
            st.shownAt + ADVICE_PROTECT_MS,
            queued[0] && isUrgent(queued[0]) ? 0 : holdEnd(current),
          )
        : 0;
    protectUntil = protection();
    const force = forceNext.current;
    forceNext.current = false;
    if (
      queued.length &&
      (force ||
        (inSight && (!current || (!holding && switchMode === "auto" && clock >= protectUntil))))
    ) {
      if (current) st.seen.add(current.id);
      current = queued[0];
      st.id = current.id;
      st.shownAt = clock;
      st.hiddenSince = inSight ? null : clock;
      queued = pickQueue();
      protectUntil = protection();
    } else if (!current && inSight) st.id = null;
    if (current) stageEnd = keepUntil(current);
    validCards = current ? [current] : [];
    latest = current;
  } else {
    // K10: an answered card leaves the screen at once (its report waits out the 5-second undo).
    validCards = validCards.filter((card) => !dismissed.has(card.id));
  }
  while (immutable.current.items.size > 64)
    immutable.current.items.delete(
      immutable.current.items.keys().next().value!,
    );
  const raw = validCards[0];
  if (
    input.state?.engine !== "v2" &&
    raw &&
    raw.session_id === input.sessionId &&
    raw.account_id === input.accountId
  ) {
    const candidate = immutable.current.items.get(raw.id) || raw;
    if (
      eligible(candidate, input, now) &&
      !immutable.current.items.has(raw.id)
    ) {
      immutable.current.items.set(raw.id, { ...raw });
      if (immutable.current.items.size > 64)
        immutable.current.items.delete(
          immutable.current.items.keys().next().value!,
        );
    }
    const original = immutable.current.items.get(raw.id);
    if (eligible(original, input, now)) latest = original;
  }
  /** S-2: a card may stay up past its own expiry while protected (the stage card only). */
  const stageId = latest?.id;
  const alive = (card: LiveAdvice | null | undefined): card is LiveAdvice =>
    !!card &&
    ((eligible(card, input, now) as boolean) ||
      (card.id === stageId && stageEnd > now && input.active));
  const reading = !!frozen && frozen.scope === scope && input.active;
  const current = reading
    ? alive(frozen.advice)
      ? frozen.advice
      : null
    : latest;
  const pending =
    reading &&
    [...validCards, ...queued].some((card) => !frozen.visibleIds.includes(card.id));
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    setFrozen(null);
    setHold(null);
  }, [scope, input.active]);
  useEffect(() => {
    if (!reading) return;
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape") setFrozen(null);
    };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [reading]);
  const shownIds = new Set(validCards.map((card) => card.id));
  const recent = (input.state?.recent_cards || [])
    .filter(
      (item): item is LiveAdvice =>
        !!item &&
        !!item.id &&
        !!input.sessionId &&
        item.session_id === input.sessionId &&
        item.account_id === input.accountId &&
        typeof item.say === "string" &&
        !!item.say.trim() &&
        !shownIds.has(item.id),
    )
    .slice(0, 3);
  return {
    cards: reading ? (current ? [current] : []) : validCards,
    recent,
    current,
    reading,
    /** Hovering/pressing the card (C2). */
    holding,
    /** Newer cards waiting until the current one has been read (at most two). */
    queued: reading ? 0 : queued.length,
    /** G1: the waiting cards themselves, shown small and grey under the stage as 「接下来」. */
    queuedCards: reading ? [] : queued,
    /** Milliseconds left of the current card's reading protection (0 when it may be replaced). */
    protectLeft: queued.length && !reading ? Math.max(0, protectUntil - now) : 0,
    /** Length of the current protection (ADVICE_PROTECT_MS, or longer when the pacing hold is longer). */
    protectTotal: Math.max(ADVICE_PROTECT_MS, protectUntil - stage.current.shownAt),
    /** 「点了才换」: protection is over and the next card waits for a click. */
    ready: !reading && queued.length > 0 && switchMode === "manual" && now >= protectUntil,
    /** ⑨: whether 节目桥段 are shown on the card (on by default). The card has its own 「不显示 / 显示」;
     *  a toggle in the live settings panel (LiveRoom, line 2) can use this too. */
    bridgeOn,
    setBridgeOn: (value: boolean) => {
      setBridgeOnState(value);
      try { localStorage.setItem(bridgeKey(input.accountId), value ? "on" : "off"); } catch { /* applies to this page */ }
    },
    /** 「为什么这样说」 open (default) or folded on every card; set by the streamer's last click. */
    whyOpen,
    setWhyOpen: (value: boolean) => {
      setWhyOpenState(value);
      writeWhyOpen(value);
    },
    switchMode,
    setSwitchMode: (mode: AdviceSwitchMode) => {
      setSwitchModeState(mode);
      try { localStorage.setItem(switchKey(input.accountId), mode); } catch { /* applies to this page */ }
    },
    readingAdvice: reading ? frozen.advice : null,
    /** S-2: when the card on stage actually leaves (its expiry, or later while it is protected / held). */
    stageEnd: (card: LiveAdvice) =>
      latest && card.id === latest.id && stageEnd ? stageEnd : Date.parse(card.expires_at),
    /** S-2: AdvicePanel reports whether the stage is on screen; protection pauses while it is not. */
    setStageVisible,
    pending,
    expired: reading && !current,
    now,
    /** `keep` (滚动流): the pinned reply can be read even past its own expiry (it stays pinned until replaced). */
    open: (selected?: LiveAdvice, keep = false) => {
      const card = selected || current;
      if (card && (keep || alive(card)))
        setFrozen({
          scope,
          advice: structuredClone(card),
          visibleIds: validCards.map((item) => item.id),
        });
    },
    close: () => setFrozen(null),
    hold: () => setHold((value) => (value && value.scope === scope ? value : { scope, since: Date.now() })),
    release: () => setHold(null),
    showQueued: () => {
      forceNext.current = true;
      setHold(null);
      bump((value) => value + 1);
    },
    dismiss: (id: string) =>
      setDismissed((previous) => new Set(previous).add(id)),
    answered,
    canReport: !!input.onReport,
    /** K10: take the card off at once; report it after the undo window. */
    answer: (value: FeedbackValue, id: string) => {
      if (pendingAnswer.current) void flushAnswer();
      setDismissed((previous) => new Set(previous).add(id));
      pendingAnswer.current = { id, value };
      setAnswered({ id, value });
      answerTimer.current = window.setTimeout(() => void flushAnswer(), ADVICE_UNDO_MS);
    },
    /** K10 「撤销」: nothing is reported and the card goes back on stage. */
    undo: () => {
      const pending = pendingAnswer.current;
      if (answerTimer.current !== null) window.clearTimeout(answerTimer.current);
      answerTimer.current = null;
      pendingAnswer.current = null;
      setAnswered(null);
      if (!pending) return;
      setDismissed((previous) => {
        const next = new Set(previous);
        next.delete(pending.id);
        return next;
      });
      stage.current = { ...stage.current, id: pending.id, shownAt: Date.now() };
      bump((value) => value + 1);
    },
    /** Report a pending answer now (e.g. right before the session is stopped). */
    flush: flushAnswer,
    bindReporter: (fallback?: DisplayInput["onReport"]) => {
      fallbackReporter.current = fallback;
    },
  };
}
export type AdviceDisplay = ReturnType<typeof useAdviceDisplay>;
/** Click on a 「为什么这样说」 summary: the <details> stays controlled by the shared preference.
 *  Flips what is actually on screen (find-in-page can open a folded one by itself). */
export const whyToggle = (display: Pick<AdviceDisplay, "whyOpen" | "setWhyOpen">) => (event: { preventDefault(): void; currentTarget: Element }) => {
  event.preventDefault();
  const details = event.currentTarget.closest("details");
  const next = !(details ? details.open : display.whyOpen);
  // When the preference already says `next`, React has nothing to re-render, so set this one directly.
  if (details) details.open = next;
  display.setWhyOpen(next);
};

/** K2: the reading-protection countdown as a small ring (no digits racing in front of the streamer). */
function ProtectRing({ left, total }: { left: number; total: number }) {
  const r = 7, c = 2 * Math.PI * r, part = Math.max(0, Math.min(1, left / total));
  return (
    <svg className="protect-ring" width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
      <circle cx="9" cy="9" r={r} className="protect-ring-track" />
      <circle cx="9" cy="9" r={r} className="protect-ring-left" strokeDasharray={c} strokeDashoffset={c * (1 - part)} />
    </svg>
  );
}

/* 手动暂停 / 没开实时建议时，白话说清楚什么停了、什么照常、还消不消耗。
   「建议待恢复」（budget_paused）是程序自己停的，不用这两句。 */
export const ADVICE_PAUSED_NOTE = "建议已暂停：暂停期间不做实时 AI 分析、不消耗这部分用量；陪跑、弹幕、转文字照常。点「继续建议」接着出。";
export const ADVICE_DISABLED_NOTE = "这场没开实时建议：只陪跑、收弹幕、转文字，不做实时 AI 分析。";
/** 正在分析的这一轮做完才停（statusText「本轮完成后暂停」）。 */
export const ADVICE_PAUSING_NOTE = "这一轮做完就暂停：之后不做实时 AI 分析、不消耗这部分用量；陪跑、弹幕、转文字照常。点「继续建议」接着出。";
/** 服务端没配置实时建议（available: false）：不是主播自己关的，用中性说法。 */
export const ADVICE_UNAVAILABLE_NOTE = "实时建议暂不可用；陪跑、弹幕和转文字不受影响。";

function statusText(state: AdviceState | null | undefined, active: boolean, ended = false) {
  if (!active)
    return ended ? "本场已结束" : state?.status === "disabled" ? "实时建议未开启" : "开始陪跑后启用";
  if (state?.status === "paused")
    return state.round?.status === "running" ? "本轮完成后暂停" : "建议已暂停";
  const labels: Record<string, string> = {
    disabled: "实时建议未开启",
    waiting: "等待新的现场内容",
    running: "正在理解现场",
    budget_paused: "建议待恢复",
    error: "建议暂不可用",
    stopped: "本场建议已停止",
  };
  return labels[state?.status || "waiting"] || "等待建议状态";
}

/** B9: after this long without hearing the streamer the line turns amber. */
export const HEARING_QUIET_MS = 20_000;

/** B9: 「在听 · 3 秒前听到你说话」 — whether the system is listening, next to the card title. */
export function hearingLine(lastHeardAt: number | null | undefined, now: number): { text: string; quiet: boolean } {
  if (!lastHeardAt || !Number.isFinite(lastHeardAt)) return { text: "在听 · 还没听到你说话", quiet: false };
  const ago = Math.max(0, now - lastHeardAt);
  if (ago >= HEARING_QUIET_MS) return { text: "有一会儿没听到你说话了", quiet: true };
  return { text: `在听 · ${Math.max(1, Math.round(ago / 1000))} 秒前听到你说话`, quiet: false };
}

export function AdvicePanel({
  state,
  display,
  active,
  busy,
  visible = true,
  onControl,
  onFeedback,
  onRollcallDone,
  sessionControls,
  notice,
  basisTag,
  ended = false,
  onOpenReview,
  pk,
  flow,
  infoDot,
  scale: scaleProp,
  onScaleChange,
  readRequest,
  hearing,
  bigFollow,
  onBigFollow,
  stageAction,
}: {
  /** B3: 「大字跟随」 — the line to say fills the stage and keeps following new cards. */
  bigFollow?: boolean;
  onBigFollow?: (on: boolean) => void;
  /** the one big action in the middle of the stage while nothing runs (开始陪跑 / 继续陪跑). */
  stageAction?: ReactNode;
  /** B9: when the streamer was last heard (local ms) and the page clock; omitted when sound is off. */
  hearing?: { lastHeardAt: number | null; now: number };
  state?: AdviceState | null;
  display: AdviceDisplay;
  active: boolean;
  busy: boolean;
  visible?: boolean;
  onControl: (action: "pause" | "resume") => void;
  onFeedback?: (action: "used" | "unsuitable", adviceId: string) => void;
  onRollcallDone?: (throughSeq: number) => void;
  sessionControls?: ReactNode;
  notice?: string;
  /** K3/F2: while a channel is down, cards carry a small tag saying what they were based on. */
  basisTag?: string;
  /** K10: the session has ended — the empty card points to the review instead of 「开始后」. */
  ended?: boolean;
  /** 新用户引导：区域标题旁的「?」小圆点。 */
  infoDot?: (tip: string) => ReactNode;
  onOpenReview?: () => void;
  /** G1: the PK line (「PK 第 2 局 · 我方 3,200 : 2,800 对方 · 剩 2:15」) at the top of the stage. */
  pk?: ReactNode;
  /** 「当前重点回复＋弹幕回复滚动流」。后端有回复卡列表时启用，否则仍是原来的单卡舞台。 */
  flow?: ReplyFlowState;
  /** mobile-fit：字号由陪跑页统一管（手机上 A−/A+ 在「⋯」菜单里）。不传时卡片自己管。 */
  scale?: number;
  onScaleChange?: (scale: number) => void;
  /** mobile-fit：每变一次（>0）就打开一次「放大阅读」（手机上的入口在「⋯」菜单里）。 */
  readRequest?: number;
}) {
  // K10: the hook holds an answer 5 seconds for 「撤销」; without a hook-level reporter it reports to onFeedback.
  display.bindReporter(onFeedback);
  // S-2: the reading protection only counts while the stage is on screen.
  const setStageVisible = display.setStageVisible;
  useEffect(() => setStageVisible(visible), [setStageVisible, visible]);
  const answered = display.answered;
  const [ownScale, setOwnScale] = useState(1);
  const scale = scaleProp ?? ownScale;
  const setScale = (next: number | ((value: number) => number)) => {
    const value = typeof next === "function" ? next(scale) : next;
    if (onScaleChange) onScaleChange(value);
    else setOwnScale(value);
  };
  // G1: a new line on the stage always starts at its top (the body may have been scrolled for the last one).
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const stageId = display.current?.id;
  useLayoutEffect(() => {
    if (bodyRef.current) bodyRef.current.scrollTop = 0;
  }, [stageId]);
  const readingTrigger = useRef<HTMLElement | null>(null);
  const openReading = (card?: LiveAdvice, keep = false) => {
    readingTrigger.current = document.activeElement as HTMLElement | null;
    display.open(card, keep);
  };
  useEffect(() => {
    if (!visible || !display.reading) return;
    return () => {
      if (readingTrigger.current?.isConnected) readingTrigger.current.focus();
    };
  }, [visible, display.reading]);
  const advice = display.current,
    readingAdvice = display.readingAdvice;
  // S-1: the small 「what this card is based on」 tag is taken when a card comes on stage and only
  // changes with the next card (the channel state behind it can flicker every second or two).
  const basisFor = useRef<{ id: string; tag?: string } | null>(null);
  if (advice && basisFor.current?.id !== advice.id) basisFor.current = { id: advice.id, tag: basisTag };
  if (!advice) basisFor.current = null;
  const cardBasis = (card: LiveAdvice) =>
    basisFor.current?.id === card.id ? basisFor.current.tag : basisTag;
  const canControl =
    active && !!state && !["disabled", "stopped"].includes(state.status);
  const paused =
    state?.status === "paused" || state?.status === "budget_paused";
  const explanation =
    (state?.status === "budget_paused" ? undefined : state?.warning) ||
    (paused
      ? (state?.status === "paused" ? (state.round?.status === "running" ? ADVICE_PAUSING_NOTE : ADVICE_PAUSED_NOTE) : "陪跑继续；恢复建议后再结合新增内容判断。")
      : state?.status === "disabled"
        ? (state.available === false ? ADVICE_UNAVAILABLE_NOTE : ADVICE_DISABLED_NOTE)
        : active
          ? "没有新建议时保留当前内容，到期自动撤下。"
          : "开始后根据主播画像、今晚方案和已收到的现场内容，判断是否需要提醒。");
  const kindNames: Record<string, string> = {
    reply: "接话",
    topic: "话题",
    game: "玩法",
    follow_guide: "引导关注",
    retain: "留人",
    rescue: "冷场救场",
    fallback: "禁区兜底",
    plan_node: "方案提醒",
    smooth: "帮你圆场",
    companion: "陪伴带播",
  };
  const hookNames: Record<string, string> = {
    retain: "留人",
    interact: "带互动",
    follow: "促关注",
    fanclub: "促加团",
    gift: "促礼物",
    share: "促转发",
  };
  const rollcall = active ? state?.rollcall : null;
  const cards = display.cards;
  const [recentOpen, setRecentOpen] = useState(false);
  const recent = display.recent;
  const newestCreated = Math.max(
    ...[...cards, ...recent].map((card) => Date.parse(card.created_at) || 0),
    0,
  );
  const skip = state?.last_skip;
  const skipAt = skip ? Date.parse(skip.at) : NaN;
  const showSkip =
    active &&
    !!skip?.message?.trim() &&
    (!cards.length || display.now - newestCreated > ADVICE_SKIP_AFTER_MS) &&
    // A reason older than the newest card no longer explains the current gap.
    !(Number.isFinite(skipAt) && newestCreated && skipAt < newestCreated);
  const flowOn = !!flow?.enabled;
  // 滚动流里放大阅读的是置顶回复，它在被换掉之前都算当前的，不显示「已过期」。
  const readingExpired = display.expired && !flowOn;
  // mobile-fit：「⋯」菜单里点了「放大阅读」。和卡片上的放大按钮同一个入口，没有可读的内容时不打开。
  const handledRead = useRef(readRequest || 0);
  useEffect(() => {
    if (!readRequest || readRequest === handledRead.current) return;
    handledRead.current = readRequest;
    const pinned = flowOn ? flow?.view?.pinned ?? undefined : undefined;
    if (flowOn && onBigFollow) onBigFollow(true);
    else if (flowOn ? !!pinned && active : !!advice) openReading(pinned, flowOn);
  }, [readRequest]);
  // B3: 大字跟随 has no modal; its 「锁定这一条」 is the same freeze. Leaving the mode lets go of a lock.
  const big = flowOn && !!bigFollow && !!onBigFollow && active;
  useEffect(() => {
    if (!big && flowOn && display.reading) display.close();
  }, [big]);
  const skipText = skip?.message?.trim().startsWith("上一条没出")
    ? skip.message.trim()
    : `上一条没出：${skip?.message?.trim() || ""}`;
  return (
    <>
      <section
        className={`card advice-card advice-stage${flowOn ? " is-flow" : ""}${big ? " is-big" : ""}${stageAction && !active ? " has-stage-action" : ""}`}
        data-scale={scale}
        aria-label="实时陪跑建议"
      >
        {pk && !flowOn && <div className="stage-pk">{pk}</div>}
        <div className="advice-head">
          <div className="advice-title">
            <h3>{active ? "现在可以说" : "实时建议"}{infoDot?.("advice")}</h3>
            {(() => {
              // B9: while listening, say so (and how long ago); 「等待新的现场内容」 only with no card up.
              const status = state?.status || "waiting";
              const listening = active && !!hearing && (status === "waiting" || status === "running");
              if (listening) {
                const line = hearingLine(hearing.lastHeardAt, hearing.now);
                return <p className={`advice-hearing${line.quiet ? " quiet" : ""}`} role="status">{line.text}</p>;
              }
              const hasCard = flowOn ? !!flow?.view?.pinned : !!advice;
              return <p>{active && hasCard && status === "waiting" ? "" : statusText(state, active, ended)}</p>;
            })()}
          </div>
          <div className="advice-tools">
            {canControl && (
              <button
                className="tool-btn advice-pause"
                disabled={busy}
                onClick={() => onControl(paused ? "resume" : "pause")}
              >
                {paused ? "继续建议" : "暂停建议"}
              </button>
            )}
            {flowOn && onBigFollow ? (
              active && <button
                className={`tool-btn advice-big-btn${big ? " on" : ""}`}
                aria-pressed={big}
                onClick={() => onBigFollow(!big)}
              >
                <Icon name="expand" />
                <span>大字跟随</span>
              </button>
            ) : (
            <button
              className="tool-btn advice-read-btn"
              disabled={flowOn ? !flow?.view?.pinned || !active : !advice}
              onClick={() => openReading(flowOn ? flow?.view?.pinned ?? undefined : undefined, flowOn)}
              aria-label="放大阅读当前建议"
            >
              <Icon name="expand" />
              <span>放大阅读</span>
            </button>
            )}
            <button
              className="tool-btn sq"
              disabled={scale === 0}
              onClick={() => setScale((value) => Math.max(0, value - 1))}
              aria-label="缩小建议字号"
            >
              A−
            </button>
            <button
              className="tool-btn sq"
              disabled={scale === 3}
              onClick={() => setScale((value) => Math.min(3, value + 1))}
              aria-label="放大建议字号"
            >
              A+
            </button>
          </div>
        </div>
        {stageAction && !active && <div className="advice-stage-action">{stageAction}</div>}
        {flow && flowOn ? (
          <ReplyFlowStage
            flow={flow}
            display={display}
            scene={state?.scene}
            rollcall={rollcall}
            pk={pk}
            busy={busy}
            canReport={!!(onFeedback || display.canReport)}
            onRollcallDone={onRollcallDone}
            onRead={(card) => (onBigFollow ? !big && onBigFollow(true) : openReading(card, true))}
            scale={scale}
            big={big ? { locked: display.reading, onLock: () => (display.reading ? display.close() : flow.view?.pinned && display.open(flow.view.pinned, true)) } : undefined}
            infoDot={infoDot}
            empty={
            <div
              className={`advice-empty ${readingExpired ? "withdrawn" : ""}`}
            >
              <strong>
                {readingExpired
                  ? "这条建议已过期"
                  : active
                    ? "等待适合此刻的提醒"
                    : ended
                      ? "本场已结束"
                      : "先接入直播现场"}
              </strong>
              <p>
                {active
                  ? basisTag === "只依据画面和转写" || basisTag === "信息有限"
                    ? "按你说的话和画面，有话题可以往下带或要提醒的地方时才出。"
                    : "有值得接的弹幕、冷场或话题可以往下带时才提醒；答谢在下方点名条。"
                  : ended
                    ? "这场的建议和反馈都在复盘里。"
                    : "实时建议会在本场开启后显示。"}
              </p>
              {!active && ended && onOpenReview && (
                <button type="button" className="btn btn-primary advice-review-btn" onClick={onOpenReview}>
                  查看复盘 →
                </button>
              )}
            </div>
            }
          />
        ) : (
        <div
          ref={bodyRef}
          className={`advice-body${display.holding ? " is-holding" : ""}`}
          tabIndex={0}
          aria-label="当前建议正文"
          // C2: while the streamer is reading (mouse over / finger down) the card does not change.
          onPointerEnter={(event) => {
            if (event.pointerType === "mouse") display.hold();
          }}
          onPointerLeave={(event) => {
            if (event.pointerType === "mouse") display.release();
          }}
          onPointerDown={(event) => {
            if (event.pointerType !== "mouse") display.hold();
          }}
          onPointerUp={(event) => {
            if (event.pointerType !== "mouse") display.release();
          }}
          onPointerCancel={() => display.release()}
        >
          {cards.length ? (
            cards.map((card) => (
              <article
                className={`advice-v3-item${isCompanion(card) ? " advice-companion" : ""}`}
                key={card.id}
                data-len={adviceLength(card.say)}
                aria-label={`${isCompanion(card) ? "陪伴带播" : kindNames[card.kind || "reply"] || "建议"}建议`}
              >
                {isCompanion(card) && card.cheer?.trim() && (
                  <p className="advice-cheer">{displayText(card.cheer.trim(), { spoken: true, names: [card.target?.nickname] })}</p>
                )}
                <header className="advice-v3-meta">
                  <span className="a-tag">
                    {isCompanion(card) ? "陪伴带播" : kindNames[card.kind || "reply"]}
                  </span>
                  {isCompanion(card) && card.angle && card.angle !== "带播步骤" && (
                    <span className="a-tag">{card.angle}</span>
                  )}
                  {addresseeLabel(card) ? (
                    // ④D: who the line is said to (replaces the bare name).
                    <b className="advice-addressee">{addresseeLabel(card)}</b>
                  ) : (
                    card.target && <b>{displayNickname(card.target.nickname)}</b>
                  )}
                  {card.target?.layer && targetIsAddressee(card) && <span className="a-tag">{card.target.layer}</span>}
                  {viewerTags(card).map((tag) => (
                    <span className="a-tag viewer-tag" key={tag}>{tag}</span>
                  ))}
                  {card.hook && hookNames[card.hook] && (
                    <span className="a-tag hook">{hookNames[card.hook]}</span>
                  )}
                  {(card.basis === "interactions_only" || card.basis === "speech_and_picture_only" || cardBasis(card)) && (
                    // K3: what the card could see, as a small tag; the one notice at the top explains why.
                    <span className="a-tag basis" title={card.basis_note || undefined}>
                      {card.basis === "interactions_only" ? "只依据弹幕" : cardBasis(card) || "只依据画面和转写"}
                    </span>
                  )}
                </header>
                <button
                  className="advice-text"
                  onClick={() => openReading(card)}
                  aria-label={`放大阅读：${displayText(card.say, { spoken: true, names: [card.target?.nickname] })}`}
                >
                  <span className="a-quote">{displayText(card.say, { spoken: true, names: [card.target?.nickname] })}</span>
                </button>
                {isCompanion(card) && !!card.steps?.some((step) => step.trim()) && (
                  <ol className="advice-steps" aria-label="带播步骤">
                    {card.steps
                      .filter((step) => step.trim())
                      .slice(0, 4)
                      .map((step, index) => (
                        <li key={index}>
                          <b>{["第一步", "第二步", "第三步", "第四步"][index]}</b>
                          <span>{displayText(step.trim(), { spoken: true, names: [card.target?.nickname] })}</span>
                        </li>
                      ))}
                  </ol>
                )}
                {bridgeLines(card).length > 0 &&
                  (display.bridgeOn ? (
                    // ⑨: a short bit to read out after a big gift; 「不显示」 turns them off for this account.
                    <div className="advice-bridge" role="group" aria-label="节目桥段">
                      <div className="advice-bridge-head">
                        <b>节目桥段</b>
                        <button type="button" className="chip-btn advice-bridge-toggle" onClick={() => display.setBridgeOn(false)}>
                          不显示
                        </button>
                      </div>
                      <ol>
                        {bridgeLines(card).map((line, index) => (
                          <li key={index}>{displayText(line, { spoken: true, names: [card.target?.nickname, card.addressee?.nickname] })}</li>
                        ))}
                      </ol>
                    </div>
                  ) : (
                    <button type="button" className="chip-btn advice-bridge-toggle off" onClick={() => display.setBridgeOn(true)}>
                      有节目桥段 · 显示
                    </button>
                  ))}
                {spokenGiftText(card) && (
                  // ④A: the card leans on gifts she thanked out loud (not confirmed by the platform).
                  <p className="advice-spoken-gifts" title="主播口述，未经平台确认">
                    依据主播口述的礼物：{spokenGiftText(card)}
                  </p>
                )}
                {card.plan_ref_label && <p className="advice-plan-ref">来自今晚方案 · {card.plan_ref_label}</p>}
                {card.why && (
                  // open by default and follows the streamer's last 展开 / 收起; folded it is one line with its opening words.
                  <details className="advice-context advice-why" open={display.whyOpen}>
                    <summary onClick={whyToggle(display)}>
                      <span className="advice-why-label">为什么这样说</span>
                      <span className="advice-why-preview" aria-hidden="true">{displayText(card.why, { names: [card.target?.nickname] })}</span>
                    </summary>
                    <p>{displayText(card.why, { names: [card.target?.nickname] })}</p>
                  </details>
                )}
                <div className="life">
                  <i
                    style={{
                      width: `${Math.max(0, Math.min(100, ((display.stageEnd(card) - display.now) / Math.max(1, display.stageEnd(card) - Date.parse(card.created_at))) * 100))}%`,
                    }}
                  />
                </div>
                <div className="advice-foot">
                  {display.stageEnd(card) - display.now <= ADVICE_COUNTDOWN_MS ? (
                    <span className="life-text">
                      约{" "}
                      {Math.max(
                        1,
                        Math.ceil(
                          (display.stageEnd(card) - display.now) / 1000,
                        ),
                      )}{" "}
                      秒后撤下
                    </span>
                  ) : (
                    <span className="life-text">
                      {display.holding ? "你在读，先不换" : ""}
                    </span>
                  )}
                  {display.queued > 0 && (
                    // D4/K2: the next card waits here, in a row that is always present, so nothing moves.
                    <button
                      className={`advice-next${display.ready ? " ready" : ""}`}
                      onClick={() => display.showQueued()}
                      aria-label={display.ready ? "下一条已就绪，点一下换" : display.holding ? "下一条等你读完，点一下现在就换" : "有下一条，点一下现在就换"}
                      title={display.ready ? "点一下换到下一条" : `至少停 ${ADVICE_PROTECT_SECONDS} 秒再换；点一下现在就换`}
                    >
                      {display.ready || !display.protectLeft ? null : (
                        <ProtectRing left={display.protectLeft} total={display.protectTotal} />
                      )}
                      {display.ready ? "下一条已就绪 ›" : display.holding ? "下一条等你读完" : "下一条"}
                    </button>
                  )}
                  <span className="fb">
                    <button
                      className="chip-btn"
                      disabled={!(onFeedback || display.canReport) || busy}
                      onClick={() => {
                        display.answer("used", card.id);
                      }}
                    >
                      <Icon name="check" />
                      用上了
                    </button>
                    <button
                      className="chip-btn"
                      disabled={!(onFeedback || display.canReport) || busy}
                      onClick={() => {
                        display.answer("unsuitable", card.id);
                      }}
                    >
                      <Icon name="x" />
                      不合适
                    </button>
                  </span>
                </div>
              </article>
            ))
          ) : (
            <div
              className={`advice-empty ${readingExpired ? "withdrawn" : ""}`}
            >
              <strong>
                {readingExpired
                  ? "这条建议已过期"
                  : active
                    ? "等待适合此刻的提醒"
                    : ended
                      ? "本场已结束"
                      : "先接入直播现场"}
              </strong>
              <p>
                {active
                  ? basisTag === "只依据画面和转写" || basisTag === "信息有限"
                    ? "按你说的话和画面，有话题可以往下带或要提醒的地方时才出。"
                    : "有值得接的弹幕、冷场或话题可以往下带时才提醒；答谢在下方点名条。"
                  : ended
                    ? "这场的建议和反馈都在复盘里。"
                    : "实时建议会在本场开启后显示。"}
              </p>
              {!active && ended && onOpenReview && (
                <button type="button" className="btn btn-primary advice-review-btn" onClick={onOpenReview}>
                  查看复盘 →
                </button>
              )}
            </div>
          )}
          {showSkip && (
            <p className="advice-skip" data-code={skip?.code || undefined}>
              {skipText}
            </p>
          )}
          {recent.length > 0 && (
            <div className="advice-recent">
              <button
                className="chip-btn advice-recent-toggle"
                aria-expanded={recentOpen}
                onClick={() => setRecentOpen((value) => !value)}
              >
                最近 {recent.length} 条 {recentOpen ? "▴" : "▾"}
              </button>
              {recentOpen && (
                <ol className="advice-recent-list" aria-label="最近建议">
                  {recent.map((card) => (
                    <li className="advice-recent-item" key={card.id}>
                      <div className="advice-v3-meta">
                        <span className="a-tag">
                          {kindNames[card.kind || "reply"] || "建议"}
                        </span>
                        {card.target?.nickname && <b>{displayNickname(card.target.nickname)}</b>}
                        <time dateTime={card.created_at}>
                          {ago(card.created_at, display.now)}
                        </time>
                      </div>
                      <p className="advice-recent-say">{displayText(card.say, { spoken: true, names: [card.target?.nickname] })}</p>
                      {card.basis_note && <p className="advice-basis-note" role="note">{card.basis_note}</p>}
                      {card.why && (
                        <details className="advice-context" open={display.whyOpen}>
                          <summary onClick={whyToggle(display)}>为什么这样说</summary>
                          <p>{displayText(card.why, { names: [card.target?.nickname] })}</p>
                        </details>
                      )}
                    </li>
                  ))}
                </ol>
              )}
            </div>
          )}
        </div>
        )}
        {answered && (
          <p className="advice-answered" role="status">
            已记下「{answered.value === "used" ? "用上了" : "不合适"}」
            <button type="button" className="chip-btn" onClick={display.undo}>
              撤销
            </button>
          </p>
        )}
        {display.pending && (
          <p className="pending-tag">已有一条新建议，结束放大阅读后查看。</p>
        )}
        {notice && (
          <p className="local-notice" role="status">
            {notice}
          </p>
        )}
        {(state?.status === "error" ||
          paused ||
          state?.status === "disabled") && (
          <p
            className="advice-explanation"
            role={state?.status === "error" ? "alert" : "status"}
          >
            {explanation}
          </p>
        )}
      </section>
      {!flowOn && rollcall && rollcall.rows.length > 0 && (
        <div className="rollcall" role="group" aria-label="待点名">
          <div className="rollcall-head">
            <strong>待点名</strong>
            <button
              className="chip-btn"
              disabled={!onRollcallDone || busy}
              onClick={() => onRollcallDone?.(rollcall.through_seq)}
            >
              <Icon name="check" />
              已点名
            </button>
          </div>
          <div className="rollcall-rows">
          {rollcall.rows.map((row) => (
            <div
              className={`rollcall-row ${row.reason === "礼物" ? "gift" : ""} ${row.key_user ? "key-user" : ""}`}
              key={row.reason}
            >
              <span className="a-tag">
                {row.reason === "礼物" && row.tier ? `${row.tier}礼物` : row.reason}
              </span>
              {row.key_user && <span className="a-tag key-user-tag">重点用户</span>}
              <span className="rollcall-names">
                {row.names.length
                  ? row.names.map((name) => displayNickname(name)).join("、") +
                    (row.more > 0 ? ` 等${row.names.length + row.more}人` : "")
                  : `${row.more}位新朋友`}
              </span>
              <span className="rollcall-say">{displayText(row.say, { spoken: true, names: row.names })}</span>
            </div>
          ))}
          </div>
        </div>
      )}
      {!flowOn && display.queuedCards.length > 0 && (
        // G1: what is waiting, small and grey; the stage itself never jumps.
        <div className="stage-queue" role="group" aria-label="接下来">
          {display.queuedCards.map((card) => (
            <div className="stage-queue-card" key={card.id}>
              <small>接下来 · {isCompanion(card) ? "陪伴带播" : kindNames[card.kind || "reply"] || "建议"}</small>
              <p>{displayText(card.say, { spoken: true, names: [card.target?.nickname] })}</p>
            </div>
          ))}
        </div>
      )}
      {visible && display.reading && readingAdvice && !big && (
        <section
          className={`reading ${readingExpired ? "expired" : ""}`}
          data-scale={scale}
          role="dialog"
          aria-modal="true"
          aria-label="建议放大阅读"
          onKeyDown={(event) => {
            if (event.key !== "Tab") return;
            const buttons = event.currentTarget.querySelectorAll<HTMLElement>(
              "button:not(:disabled), [tabindex='0']",
            );
            const first = buttons[0],
              last = buttons[buttons.length - 1];
            if (event.shiftKey && document.activeElement === first) {
              event.preventDefault();
              last?.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
              event.preventDefault();
              first?.focus();
            }
          }}
        >
          <div className="reading-top">
            <span>
              <Icon name="robot" />
              建议放大阅读
            </span>
            <div className="reading-meta">
              {sessionControls}
              <button
                className="tool-btn dark"
                disabled={scale === 0}
                onClick={() => setScale((value) => Math.max(0, value - 1))}
              >
                A−
              </button>
              <button
                className="tool-btn dark"
                disabled={scale === 3}
                onClick={() => setScale((value) => Math.min(3, value + 1))}
              >
                A+
              </button>
              <button
                className="tool-btn dark"
                autoFocus
                onClick={display.close}
                aria-label="关闭 ×"
              >
                <Icon name="shrink" />
                退出阅读 <kbd>ESC</kbd>
              </button>
            </div>
          </div>
          <div className="reading-reply">
            {readingExpired
              ? "已过期 · 仅供继续阅读，退出后撤下"
              : "阅读期间文字保持不变"}
            {readingAdvice.why && <p>{displayText(readingAdvice.why, { names: [readingAdvice.target?.nickname] })}</p>}
          </div>
          <div className="reading-text" tabIndex={0}>
            {displayText(readingAdvice.say, { spoken: true, names: [readingAdvice.target?.nickname] })}
          </div>
          {display.bridgeOn && bridgeLines(readingAdvice).length > 0 && (
            <ol className="reading-bridge" aria-label="节目桥段">
              {bridgeLines(readingAdvice).map((line, index) => (
                <li key={index}>{displayText(line, { spoken: true, names: [readingAdvice.target?.nickname, readingAdvice.addressee?.nickname] })}</li>
              ))}
            </ol>
          )}
          <div className="reading-foot">
            <span className="a-tag">
              {kindNames[readingAdvice.kind || "reply"]}
            </span>
            {display.pending && (
              <span className="pending-chip dark">
                已有一条新建议，关闭后查看。
              </span>
            )}
            {readingExpired && (
              <span className="exp-chip" role="status">
                这条建议已过期，不再作为当前建议
              </span>
            )}
          </div>
        </section>
      )}
    </>
  );
}

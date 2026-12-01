import "./review-v3.css";
import { ErrorNotice } from "./ErrorNotice";
import { noticeFromFailure, stickyNotices, toNotice, validTraceId, type FailureObject, type Notice } from "./notice";
import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Icon } from "./design";
import { badgeInfo, ViewerAvatar, ViewerBadges } from "./viewer-info";
import { api, APIError } from "./client";
import { track } from "./analytics";
import { askConfirm, type ConfirmOptions } from "./ConfirmDialog";
import {
  CopySummaryButton,
  DeltaTag,
  FocusCheckBlock,
  GiftTimelineTable,
  HealthList,
  ISSUE_TYPES,
  IssuesCard,
  RosterList,
  StoryBlock,
  segmentClass,
  kpiDelta,
  summaryText,
  type IssueMoment,
} from "./ReviewRedesign";

/** E6：放弃还没带入播前准备的改法前确认。 */
const DROP_CHANGES = (action: string): ConfirmOptions => ({
  title: "下一场改法还没带入播前准备",
  body: `${action}会放弃这些修改。`,
  confirmLabel: `放弃修改并${action}`,
  cancelLabel: "留在这里",
});

/* 播后复盘 v3：结论先行。程序统计 + 一次模型生成，每条结论都能展开看原话。 */

type Account = { id: string; nickname: string; platform: string; bio?: string; avatar_url?: string; trial?: boolean; mode?: string };
/** 复盘里怎么称呼主播（「你」，系统帮找的账号也一样）。 */
const HostWord = createContext("你");
export type Ref = {
  id: string;
  kind?: string;
  at?: string;
  clock?: string;
  nickname?: string | null;
  text?: string;
  label?: string | null;
  who?: string | null;
  provisional?: boolean;
};
type Kpi = { key: string; label: string; value: string; note?: string | null };
type MomentStats = {
  minutes?: number;
  seconds?: number;
  like?: number;
  /** C3：点赞下数（和陪跑页「点赞 ×N」同一算法）；旧复盘没有这个字段，退回消息条数。 */
  like_taps?: number;
  speech?: number;
  other_voice?: number;
  chat?: number;
  chatters?: number;
  social?: number;
  fanclub?: number;
  gift?: number;
  online_from?: number | null;
  online_to?: number | null;
  online_peak?: number | null;
};
type PkFacts = {
  id?: string;
  opponent?: string | null;
  ours?: number | null;
  theirs?: number | null;
  result?: "win" | "lose" | "draw" | null;
  punished?: boolean;
  multiplier?: number | null;
  joined_late?: boolean;
};
type MomentType = "pk" | "high" | "busy_drop" | "cold" | "likes" | "drop";
type DigestMoment = {
  id: string;
  type: MomentType;
  pk?: PkFacts | null;
  clock: string;
  at?: string;
  from_i?: number;
  to_i?: number;
  stats: MomentStats;
  evidence_ids: string[];
};
type Viewer = {
  nickname: string;
  masked?: boolean;
  chat: number;
  followed?: boolean;
  fanclub?: number;
  /** 财富等级、粉丝团等级、头像（后端 review_digest.note_badges，数据源资料）。 */
  grade?: number;
  fanclub_level?: number;
  avatar_url?: string;
  gift?: number;
  gift_value?: number | null;
  first?: string;
  last?: string;
  samples?: { id: string; text: string }[];
};
type Gifts = {
  priced: boolean;
  unit?: string;
  top: { nickname: string; count: number; diamonds?: number | null }[];
  kinds: { name: string; count: number }[];
  unattributed?: number;
} | null;
/* 复盘改版（方案 A）：后端新增的程序整理部分。旧场次没有的项是 null，页面写「这场没有记录」。 */
type Segment = { id: string; activity: string | null; label: string; from_i: number; to_i: number; at: string; clock: string; minutes: number };
type MoodSpan = { mood: "热" | "冷"; from_i: number; to_i: number; clock: string; minutes: number };
type SceneEnd = { threads: { viewer: string; story: string; waiting_reply: boolean }[]; intent?: string | null } | null;
type RosterPerson = { nickname: string; clock: string; chatted: boolean; gifted: boolean };
type Roster = { follows: RosterPerson[]; follow_total: number; joins: RosterPerson[]; join_total: number; masked?: boolean } | null;
type GiftTimeline = { by: "segment" | "half_hour"; priced: boolean; unit: string; rows: { label: string; clock: string; count: number; value: number | null }[]; untimed: number } | null;
type Health = { key: string; level: "ok" | "warn" | "off"; text: string };
export type Stats = Partial<Record<"duration_s" | "online_avg" | "online_peak" | "chat" | "chatters" | "like_taps" | "follow" | "fanclub" | "gift_count" | "gift_value" | "pk_rounds" | "pk_wins" | "pk_losses" | "advice_shown" | "advice_adopted" | "advice_rate", number | null>>;
type Focus = { id: string; text: string; title?: string | null; source_session_started_at?: string | null };
type FocusCheck = { id: string; done: "yes" | "partly" | "no" | "unclear"; note?: string };
type AdviceGroup = { label: string; shown: number; used: number; unsuitable: number; said?: number; adopted?: number };
/** 可用率：程序按按钮和转写算；旧复盘没有。 */
type AdviceAdoption = { shown: number; heard: boolean; clicked: number; said: number; adopted: number; rate: number | null };
export type Digest = {
  version?: number;
  session?: { start_clock?: string; end_clock?: string };
  kpis: Kpi[];
  curve: CurvePoint[];
  moments: DigestMoment[];
  questions: { id: string; clock: string; who: string; text: string; event: string; askers?: number }[];
  pk?: {
    line: string;
    rounds: (PkFacts & { clock: string; seconds: number; evidence_ids: string[] })[];
    links: { opponent?: string | null; clock: string; seconds: number; evidence_ids: string[] }[];
    wins: number;
    losses: number;
  } | null;
  question_total?: number;
  viewers: Viewer[];
  gifts?: Gifts;
  advice: { shown: number; explicit_feedback: number; used: number; unsuitable: number; groups: AdviceGroup[]; adoption?: AdviceAdoption };
  story?: { summary?: string[]; tail?: string };
  notes?: string[];
  extras_version?: number;
  segments?: Segment[] | null;
  moods?: MoodSpan[] | null;
  scene_end?: SceneEnd;
  roster?: Roster;
  gift_timeline?: GiftTimeline;
  gift_kinds?: { name: string; count: number; value: number | null }[] | null;
  advice_marks?: { i: number; clock: string; used: boolean }[] | null;
  health?: Health[] | null;
  stats?: Stats | null;
  focuses?: Focus[] | null;
  refs: Record<string, Ref>;
};
type CurvePoint = { at: string; clock: string; online: number | null; chat: number; linked?: boolean | null };
type V3Moment = DigestMoment & { title: string; what: string; takeaway?: string };
type V3Question = {
  id: string;
  clock: string;
  at?: string;
  who: string;
  text: string;
  kind?: "ask" | "joke" | "rhetorical";
  importance?: number;
  answered: "yes" | "no" | "partly";
  reply?: string;
  evidence_ids: string[];
};
type Adoption = {
  card: string;
  used: boolean;
  note?: string;
  label: string;
  say: string;
  said_text: string;
  clock: string;
  evidence_ids: string[];
};
export type Improvement = {
  id: string;
  title: string;
  text: string;
  basis?: string;
  evidence_ids: string[];
  moment_ids?: string[];
};
export type V3 = {
  headline: string;
  /** C2：一句话结论拆成两行，各 ≤20 字；旧复盘没有，显示 headline。 */
  good?: string;
  fix?: string;
  evidence_ids?: string[];
  moments: V3Moment[];
  questions: V3Question[];
  adoption: Adoption[];
  advice_note?: string;
  improvements: Improvement[];
  /** 复盘改版：整场故事线、上场重点核对（同一次 AI 整理写的）；旧复盘没有。 */
  story?: string[];
  focus_check?: FocusCheck[];
};
export type ReviewResult = {
  format?: string;
  status: string;
  summary: string;
  improvements: Improvement[];
  v3?: V3;
  [key: string]: unknown;
};
type Review = {
  id: string;
  session_id: string;
  account_id: string;
  version: number;
  status: string;
  created_at?: string;
  result: ReviewResult | null;
  error?: { message?: string; code?: string } | string | null;
};
type SessionSummary = {
  session_id: string;
  started_at?: string;
  stopped_at?: string;
  status: string;
  room?: { title?: string };
  latest_review?: { id: string; version: number; status: string } | null;
  /** 换一个换掉的系统帮找账号的场次：只读，标「已换掉」。 */
  replaced?: boolean;
  account_id?: string;
  account_nickname?: string;
};
export type ReviewDetail = {
  format?: string;
  session: {
    id: string;
    account_id: string;
    status: string;
    started_at?: string;
    stopped_at?: string;
    input_provenance?: { notice?: string };
    /** 这场所属的账号已被「换一个」换掉：复盘只读。 */
    account_replaced?: boolean;
  };
  digest?: Digest;
  review: Review | null;
  versions: { id: string; version: number; status: string; created_at?: string }[];
  applied?: { id: string; applied_at?: string }[];
  regenerate_left?: number;
  available?: boolean;
  /** 和上一场比（同账号、更早开始的最近一场）；没有上一场是 null。 */
  compare?: { session_id: string; started_at?: string; stopped_at?: string; stats: Stats } | null;
};
type Props = {
  account: Account;
  preferredSessionId?: string;
  onOpenLive: () => void;
  /** info：带入条数和给主播看的提示（R-5「已带入 3 条，助理会和你接着聊」），外层可直接显示。 */
  onPlanApplied: (plan: any, info?: { count: number; message: string }) => void;
  onProfileApplied?: (profile: any) => void;
  onBusy?: (busy: boolean) => void;
  onDirty?: (dirty: boolean) => void;
  headerActionsTarget?: HTMLElement | null;
  visible?: boolean;
};

const MAX_APPLY = 3; // /review/apply accepts at most three items per request

/** C2：不到 10 分钟或不到 20 条弹幕算短场次——只给数字加「这场比较短」，
    AI 结论不放大字标题，「下一场怎么改」不默认勾选（样本太少，带进下一场可能带偏）。 */
export const SHORT_SESSION_MINUTES = 10;
export const SHORT_SESSION_CHATS = 20;
export function shortSession(detail: Pick<ReviewDetail, "session" | "digest"> | null | undefined) {
  if (!detail) return null;
  const start = Date.parse(detail.session.started_at || ""), stop = Date.parse(detail.session.stopped_at || "");
  const minutes = Number.isFinite(start) && Number.isFinite(stop) && stop >= start ? Math.round((stop - start) / 60000) : null;
  const chatKpi = detail.digest?.kpis.find((kpi) => kpi.key === "chat");
  const chats = chatKpi ? Number(String(chatKpi.value).replace(/[^\d]/g, "")) : null;
  const short = (minutes !== null && minutes < SHORT_SESSION_MINUTES) || (chats !== null && Number.isFinite(chats) && chats < SHORT_SESSION_CHATS);
  return short ? { minutes, chats } : null;
}

/** C1：列表里已有起止时间，读详情时先把时长写出来。 */
function durationText(startedAt?: string, stoppedAt?: string) {
  const start = Date.parse(startedAt || ""), stop = Date.parse(stoppedAt || "");
  if (!Number.isFinite(start) || !Number.isFinite(stop) || stop < start) return "";
  const minutes = Math.max(1, Math.round((stop - start) / 60000));
  return minutes >= 60 ? `${Math.floor(minutes / 60)} 小时${minutes % 60 ? ` ${minutes % 60} 分钟` : ""}` : `${minutes} 分钟`;
}
const ENDED = new Set(["stopped", "interrupted", "error", "expired", "failed"]);
const TZ = "Asia/Shanghai";
const working = (review?: Review | null) => review?.status === "running" || review?.status === "pending";
const requestId = () =>
  typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
const valid = (value?: string) => !!value && Number.isFinite(Date.parse(value));
const clockOf = (value?: string) =>
  valid(value)
    ? new Date(value!).toLocaleTimeString("zh-CN", { timeZone: TZ, hour: "2-digit", minute: "2-digit", hour12: false })
    : "";
const MOMENT_NAMES: Record<MomentType, string> = {
  pk: "PK",
  high: "高光",
  busy_drop: "热但在掉人",
  cold: "冷场",
  likes: "只点赞没说话",
  drop: "掉人",
};
const RESULT_NAMES = { win: "赢了", lose: "输了", draw: "打平" } as const;
/** 「14 分 20 秒」：时长不向上取整（F2）。 */
export function spanText(seconds?: number) {
  const total = Math.max(0, Math.floor(seconds ?? 0));
  const minutes = Math.floor(total / 60),
    rest = total % 60;
  if (!minutes) return `${rest} 秒`;
  return rest ? `${minutes} 分 ${rest} 秒` : `${minutes} 分钟`;
}
export function pkFacts(pk?: PkFacts | null) {
  if (!pk) return "";
  const parts = [`对手 ${pk.opponent || "未知"}`];
  if (pk.ours != null && pk.theirs != null) parts.push(`比分 ${pk.ours}:${pk.theirs}`);
  if (pk.result) parts.push(RESULT_NAMES[pk.result]);
  if (pk.punished) parts.push("有惩罚环节");
  if (pk.joined_late) parts.push("陪跑开始时已在打");
  return parts.join(" · ");
}
const ANSWER_NAMES = { no: "没接住", partly: "只接了一半", yes: "已回应" } as const;
/** R-2：「没接住」最多列 5 条。 */
export const MISSED_LIMIT = 5;

/* 数字昵称和表情代码的显示。和 display-text.ts 的规则一致。 */
/** A nickname that is the platform's 「用户」 + digits default, or nothing but a long number. */
const DEFAULT_NICK = /^(?:用户)?[\s_-]*\d{7,}$/;
/** The 「用户」 + digits default inside running text (a line of chat, a card that names the viewer).
 * A bare long number in text is left alone: it may be a score, an ID or a phone number, not a name. */
const DEFAULT_NICK_IN_TEXT = /用户\d{7,}/g;

const tail = (digits: string) => `用户…${digits.slice(-3)}`;

/**
 * The nickname as shown on screen. A default/number-only nickname becomes 「用户…759」, or
 * 「这位朋友」 with `{spoken: true}` (for lines the streamer reads out). Other names are kept, with
 * emote codes cleaned.
 */
export function displayNickname(name: string | null | undefined, options: {spoken?: boolean} = {}): string {
  const raw = String(name ?? "").trim();
  if (DEFAULT_NICK.test(raw)) return options.spoken ? "这位朋友" : tail(raw.replace(/\D/g, ""));
  return cleanEmotes(raw).trim() || raw;
}

/** Platform emote names and the emoji shown for them ("" = a known emote with no good emoji: dropped). */
const EMOTE_EMOJI: Readonly<Record<string, string>> = {
  爱心: "❤️", 心: "❤️", 比心: "🫶", 送心: "💗", 心碎: "💔", 玫瑰: "🌹", 鲜花: "🌹", 花: "🌹", 凋谢: "🥀",
  微笑: "🙂", 不失礼貌的微笑: "🙂", 笑: "😄", 大笑: "😄", 憨笑: "😄", 呲牙: "😁", 大金牙: "😁", 尬笑: "😅",
  笑哭: "😂", 偷笑: "🤭", 奸笑: "😏", 坏笑: "😏", 得意: "😏", 捂脸: "🤦", 害羞: "☺️", 红脸: "☺️",
  可爱: "😊", 调皮: "😜", 舔屏: "🤤", 色: "😍", 吻: "😘", kiss: "😘", 亲亲: "😘", 飞吻: "😘",
  抱抱: "🤗", 拥抱: "🤗", 求抱抱: "🤗", 酷: "😎", 酷拽: "😎", 机智: "😏", 灵机一动: "💡", 灵光一闪: "💡",
  流泪: "😢", 快哭了: "🥲", 大哭: "😭", 哭: "😭", 泪奔: "😭", 泣不成声: "😭", 委屈: "🥺", 可怜: "🥺",
  生气: "😠", 发怒: "😡", 抓狂: "😫", 惊讶: "😮", 震惊: "😱", 惊呆: "😱", 惊恐: "😱", 恐惧: "😨",
  擦汗: "😅", 尴尬: "😅", 黑线: "😓", 疑问: "❓", what: "❓", 发呆: "😶", 石化: "😶", 我想静静: "😶",
  白眼: "🙄", 翻白眼: "🙄", 斜眼: "🙄", 鄙视: "😒", 撇嘴: "😒", 皱眉: "😟", 绝望: "😩", 衰: "😩",
  哈欠: "🥱", 困: "😪", 睡: "😴", 晕: "😵", 生病: "😷", 吐: "🤮", 吐血: "🤮", 思考: "🤔", 嘘: "🤫",
  看: "👀", 不看: "🙈", 吃瓜群众: "🍉", 抠鼻: "", 打脸: "", 雾霾: "", 去污粉: "", 绿帽子: "",
  赞: "👍", 点赞: "👍", 给力: "👍", 强: "💪", 强壮: "💪", 加油: "💪", 一起加油: "💪", 鼓掌: "👏",
  小鼓掌: "👏", 握手: "🤝", 抱拳: "🙏", 合十: "🙏", 胜利: "✌️", 耶: "✌️", OK: "👌", ok: "👌",
  拳头: "👊", 碰拳: "👊", 击掌: "🙌", 再见: "👋", 互粉: "🤝", 加好友: "🤝", 钱: "💰", 红包: "🧧",
  礼物: "🎁", 蛋糕: "🎂", 啤酒: "🍺", 干杯: "🍻", 咖啡: "☕", 西瓜: "🍉", 太阳: "☀️", 月亮: "🌙",
  晚安: "🌙", 星星: "⭐", 火: "🔥", 炸弹: "💣", 庆祝: "🎉", 撒花: "🎉", 666: "666", V5: "👍",
  // Missing above.
  圣诞帽: "🎅", 巧克力: "🍫", candy: "🍬", 糖葫芦: "🍡", 鞭炮: "🧨", 打call: "📣", 杀马特: "",
};
/** An emote code: a short word in square brackets, e.g. 「[爱心]」「[666]」. Only known emote names
 * are touched; other bracketed words (a song title like 「[晴天]」) are kept as they were typed. */
const EMOTE = /\[([\u4e00-\u9fa5A-Za-z0-9]{1,8})\]/g;

/** Replaces known emote codes with emoji (or drops them) and tidies the spaces left behind. */
function cleanEmotes(text: string | null | undefined): string {
  const raw = String(text ?? "");
  if (!raw.includes("[")) return raw;
  return raw
    .replace(EMOTE, (code, word: string) => (Object.hasOwn(EMOTE_EMOJI, word) ? EMOTE_EMOJI[word] : code))
    .replace(/[ \t]{2,}/g, " ");
}

/**
 * Viewer text as shown on screen: emote codes cleaned, and default nicknames inside the text
 * shortened the same way as {@link displayNickname}. Pass `names` (the viewers the text is about,
 * e.g. a card's target or the 点名条 names) so a number-only nickname written into the text is
 * replaced too; a bare long number that is not one of those names is left alone.
 */
export function displayText(
  text: string | null | undefined,
  options: {spoken?: boolean; names?: readonly (string | null | undefined)[]} = {},
): string {
  let out = cleanEmotes(text);
  const own = (options.names || [])
    .map((name) => String(name ?? "").trim())
    .filter((name) => DEFAULT_NICK.test(name))
    .sort((a, b) => b.length - a.length);
  for (const name of new Set(own))
    out = out.split(name).join(displayNickname(name, {spoken: options.spoken}));
  return out.replace(DEFAULT_NICK_IN_TEXT, (match) =>
    options.spoken ? "这位朋友" : tail(match.replace(/\D/g, "")),
  );
}

/** R-5 场次名：「11-8 晚 8 点场」（上海时间）。 */
export function sessionName(startedAt?: string) {
  if (!valid(startedAt)) return "时间未记录的场次";
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", { timeZone: TZ, month: "numeric", day: "numeric", hour: "numeric", hourCycle: "h23" })
      .formatToParts(new Date(startedAt!))
      .map((part) => [part.type, part.value]),
  );
  const hour = Number(parts.hour) % 24;
  const period = hour < 5 ? "凌晨" : hour < 9 ? "早" : hour < 12 ? "上午" : hour < 14 ? "中午" : hour < 18 ? "下午" : "晚";
  const shown = hour > 12 ? hour - 12 : hour;
  return `${parts.month}-${parts.day} ${period} ${shown} 点场`;
}

/** R-2 / ⑬：只列真在问的（不含玩笑、反问），没接住在前、再按重要性和时间排。 */
export function missedQuestions(questions: V3Question[]) {
  return questions
    .filter((q) => q.answered !== "yes" && (q.kind ?? "ask") === "ask")
    .map((q, index) => ({ q, index }))
    .sort(
      (a, b) =>
        Number(a.q.answered !== "no") - Number(b.q.answered !== "no") ||
        (b.q.importance ?? 0) - (a.q.importance ?? 0) ||
        a.index - b.index,
    )
    .map((item) => item.q);
}

function ReviewSkeleton({ hero }: { hero: boolean }) {
  return (
    <div className="rv-skeleton" role="status" aria-live="polite" aria-label="正在读取这场的复盘">
      {hero && (
        <section className="card rv-sk-hero">
          {/* C1：骨架上直接写一句，不只给读屏软件。 */}
          <p className="rv-sk-note">正在读取这场的记录，大约半分钟…</p>
          <div className="sk rv-sk-line" style={{ width: "32%" }} />
          <div className="sk rv-sk-title" />
          <div className="rv-sk-kpis">
            {[0, 1, 2, 3].map((n) => (
              <div key={n} className="sk rv-sk-kpi" />
            ))}
          </div>
        </section>
      )}
      <div className="rv-grid">
        <section className="card">
          <div className="sk rv-sk-line" style={{ width: "40%" }} />
          <div className="sk rv-sk-chart" />
          <div className="sk" />
          <div className="sk short" />
        </section>
        <div className="rv-side">
          <section className="card">
            <div className="sk rv-sk-line" style={{ width: "55%" }} />
            <div className="sk" />
            <div className="sk short" />
          </section>
        </div>
      </div>
    </div>
  );
}

function momentFacts(stats: MomentStats, type: MomentType, pk?: PkFacts | null) {
  const parts: string[] = [];
  const span = stats.seconds != null ? spanText(stats.seconds) : `${stats.minutes ?? "?"} 分钟`;
  if (type === "pk") parts.push(...[pkFacts(pk), pk?.joined_late ? "" : span].filter(Boolean));
  const likes = stats.like_taps ?? stats.like;
  const likeText = stats.like_taps != null ? `点赞 ${likes ?? 0} 下` : `${likes ?? 0} 次点赞`;
  if (type === "cold") parts.push(`${span}没人发弹幕`);
  else if (type === "likes") parts.push(`${span}没人发弹幕`, likeText);
  else if (stats.chat) parts.push(`${stats.chat} 条弹幕`);
  if (type !== "likes" && likes) parts.push(likeText);
  if (stats.social) parts.push(`${stats.social} 个新关注`);
  if (stats.fanclub) parts.push(`${stats.fanclub} 人加入粉丝团`);
  if (stats.gift) parts.push(`${stats.gift} 次礼物`);
  if (stats.online_from != null && stats.online_to != null && stats.online_from !== stats.online_to)
    parts.push(`在线 ${Math.round(stats.online_from)} → ${Math.round(stats.online_to)}`);
  return parts.join(" · ");
}

function speaker(ref: Ref, host = "你") {
  if (ref.kind === "advice") return "陪跑建议";
  if (ref.kind === "pk_state") return "PK 记录";
  if (ref.who) return (ref.who.startsWith("你") ? host + ref.who.slice(1) : ref.who) + (ref.provisional ? "·临时识别" : "");
  if (ref.kind === "transcript") {
    if (ref.label === "唱歌歌词") return `${host}（唱歌）`;
    if (ref.label === "念弹幕") return `${host}（念弹幕）`;
    if (ref.label === "答谢点名") return `${host}（答谢）`;
    return host;
  }
  return displayNickname(ref.nickname) || "观众";
}

function quoteKind(ref: Ref) {
  if (ref.kind === "advice") return "advice";
  if (ref.kind === "pk_state") return "pk";
  if (ref.kind !== "transcript") return "viewer";
  return ref.who && !ref.who.startsWith("你") ? "other" : "host";
}

function Quotes({ ids, refs }: { ids: string[]; refs: Record<string, Ref> }) {
  const rows = ids.map((id) => refs[id]).filter((item): item is Ref => !!item);
  const host = useContext(HostWord);
  if (!rows.length) return <p className="rv-quote-empty">这条结论的原话没有保存。</p>;
  return (
    <ul className="rv-quotes">
      {rows.map((ref) => (
        <li key={ref.id} className={`rv-quote rv-quote-${quoteKind(ref)}`}>
          <span className="rv-quote-time">{ref.clock || clockOf(ref.at)}</span>
          <b>{speaker(ref, host)}</b>
          <span>{displayText(ref.text, { names: [ref.nickname] }) || "（没有文字）"}</span>
        </li>
      ))}
    </ul>
  );
}

function Evidence({ ids, refs, label = "看原话" }: { ids: string[]; refs: Record<string, Ref>; label?: string }) {
  const [open, setOpen] = useState(false);
  if (!ids.length) return null;
  return (
    <div className="rv-evidence">
      <button type="button" className="rv-link" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? "收起原话" : `${label}（${ids.length}）`}
      </button>
      {open && <Quotes ids={ids} refs={refs} />}
    </div>
  );
}

/* （mobile-fit 后续）+ 复盘改版（方案 A）：各段按重要程度折叠，标题是一个按钮，点开/收起。
   「下一场怎么改」「该记住的人」默认展开；明细（时间线、观众、礼物、陪跑建议、数据完整度）默认收起。
   电脑和手机一样（改版前电脑上全展开）。 */
/** 少于这么多条建议时只说条数，不报百分比（几条里用上一条，百分比没有意义）。 */
const RATE_MIN_CARDS = 10;
const formatRate = (rate: number) => `${Math.round(rate * 1000) / 10}%`;

type FoldKey = "next" | "people" | "moments" | "viewers" | "gifts" | "advice" | "health";
function FoldTitle({ open, onToggle, className, children }: { open: boolean; onToggle: () => void; className: string; children: ReactNode }) {
  return (
    <h3 className={className}>
      <button type="button" className="rv-fold" aria-expanded={open} onClick={onToggle}>
        <span className="rv-fold-name">{children}</span>
        <span className="rv-fold-hint" aria-hidden="true">{open ? "收起" : "展开"}</span>
      </button>
    </h3>
  );
}

export function ReviewPage({
  account,
  preferredSessionId,
  onOpenLive,
  onPlanApplied,
  onBusy,
  onDirty,
  headerActionsTarget,
  visible = true,
}: Props) {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selected, setSelected] = useState("");
  const [version, setVersion] = useState("");
  const [detail, setDetail] = useState<ReviewDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Notice | null>(null);
  const reviewPoll = useRef(stickyNotices());
  // 场次列表没读到时不显示「还没有已结束的场次」（那是没读到，不是没有）；可重新读取。
  const [listFailed, setListFailed] = useState(false);
  const [listRead, setListRead] = useState(0);
  // 详情第一次就没读到（下面什么都没有）：给「重新读取」，说明写「这场的记录都还在」。
  const [detailFailed, setDetailFailed] = useState(false);
  const [detailRead, setDetailRead] = useState(0);
  // 轮询自己挂上的那条报错（追踪号）：读成功时只清它，不清别的操作的报错。
  const pollOwned = useRef("");
  const [notice, setNotice] = useState("");
  const [choices, setChoices] = useState<Record<string, boolean>>({});
  // 系统帮找的账号的复盘和自己的账号一样称「你」，改进项也能带进播前准备。
  const you = "你";
  // 换一个换掉的账号的场次：只读（不带进画像和播前准备），可以手动移除那位主播的记录。
  const replacedItem = sessions.find((item) => item.session_id === selected && item.replaced);
  const readOnly = !!replacedItem || detail?.session?.account_replaced === true;
  const removedNotice = useRef("");
  async function removeReplaced() {
    const key = replacedItem?.account_id || detail?.session?.account_id;
    if (!key || busy) return;
    const name = replacedItem?.account_nickname || "这位主播";
    if (!(await askConfirm({title: `移除「${name}」的记录？`, body: "它的画像、陪跑和复盘都不再显示。以后可以重新接入，但会从头开始分析。", confirmLabel: "移除这个账号", cancelLabel: "先不移除", danger: true}))) return;
    try {
      await api(`/accounts/${encodeURIComponent(key)}/remove`, "POST", {});
      // 列表重读时会清空提示：读完再显示。
      removedNotice.current = "已移除这位主播的记录。";
      setListRead((value) => value + 1);
    } catch (cause) {
      setError(toNotice(cause, { fallback: "这次没能移除，原来的资料都还在，请稍后再试。" }));
    }
  }
  const [unfolded, setUnfolded] = useState<Partial<Record<FoldKey, boolean>>>({ next: true, people: true });
  const fold = (key: FoldKey) => ({ "data-fold": unfolded[key] ? "open" : "closed" });
  const foldTitle = (key: FoldKey, className: string, children: ReactNode) => (
    <FoldTitle open={!!unfolded[key]} onToggle={() => setUnfolded((value) => ({ ...value, [key]: !value[key] }))} className={className}>
      {children}
    </FoldTitle>
  );
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [dirty, setDirty] = useState(false);
  const [focusMoment, setFocusMoment] = useState<string | null>(null);
  const accountRef = useRef(account.id),
    selectedRef = useRef(""),
    versionRef = useRef(""),
    generation = useRef(0),
    readVersion = useRef(0),
    mutating = useRef(false),
    reviewRef = useRef<string | null>(null),
    autoTried = useRef<Set<string>>(new Set());
  const [autoTick, setAutoTick] = useState(0);
  const onBusyRef = useRef(onBusy),
    onDirtyRef = useRef(onDirty);
  onBusyRef.current = onBusy;
  onDirtyRef.current = onDirty;
  accountRef.current = account.id;
  selectedRef.current = selected;
  versionRef.current = version;
  const detailRef = useRef(detail);
  detailRef.current = detail;

  function markDirty(value: boolean) {
    setDirty(value);
    onDirtyRef.current?.(value);
  }
  const sessionsRef = useRef(sessions);
  sessionsRef.current = sessions;
  const openedRef = useRef("");
  function accept(next: ReviewDetail) {
    // 换一个换掉的账号的场次也列在这里：它属于列表里标明的那个账号。
    const owner = sessionsRef.current.find((item) => item.session_id === next.session.id && item.replaced)?.account_id || accountRef.current;
    if (next.session.account_id !== owner || next.session.id !== selectedRef.current) return;
    if (openedRef.current !== next.session.id) {
      // 运营统计 P1：看了哪一场的复盘只记一次（整理好没有、下播后多久打开）。
      openedRef.current = next.session.id;
      const stopped = Date.parse(next.session.stopped_at || "");
      track("review_open", {
        generated: !!next.review?.result?.v3,
        ...(Number.isFinite(stopped) ? { after_minutes: Math.max(0, Math.round((Date.now() - stopped) / 60000)) } : {}),
      }, "review");
    }
    // A running review gets its improvements later under the same id: reset choices once they arrive.
    const key = next.review ? `${next.review.id}:${next.review.result?.v3 ? "ready" : "pending"}` : null;
    if (reviewRef.current !== key) {
      reviewRef.current = key;
      const applied = new Set((next.applied || []).map((item) => item.id));
      const open = (next.review?.result?.v3?.improvements || []).filter((item) => !applied.has(item.id));
      const short = !!shortSession(next);
      setChoices(Object.fromEntries(open.map((item, index) => [item.id, !short && index < MAX_APPLY])));
      setTexts({});
      markDirty(false);
    }
    setDetail(next);
  }

  useEffect(() => {
    const current = ++generation.current;
    selectedRef.current = "";
    versionRef.current = "";
    reviewRef.current = null;
    setSessions([]);
    setSelected("");
    setVersion("");
    setDetail(null);
    setLoading(true);
    setError(null);
    setListFailed(false);
    setNotice("");
    setChoices({});
    setTexts({});
    markDirty(false);
    api<{ items: SessionSummary[] }>(`/accounts/${encodeURIComponent(account.id)}/reviews`)
      .then((result) => {
        if (generation.current !== current) return;
        // Connection attempts that ended within a minute have nothing to review; keep them only
        // when they were opened explicitly.
        const brief = (item: SessionSummary) =>
          valid(item.started_at) &&
          valid(item.stopped_at) &&
          Date.parse(item.stopped_at!) - Date.parse(item.started_at!) < 60000;
        const items = result.items.filter(
          (item) => ENDED.has(item.status) && (!brief(item) || item.session_id === preferredSessionId),
        );
        setSessions(items);
        if (removedNotice.current) {
          setNotice(removedNotice.current);
          removedNotice.current = "";
        }
        const chosen = items.some((item) => item.session_id === preferredSessionId)
          ? preferredSessionId!
          : items[0]?.session_id || "";
        selectedRef.current = chosen;
        setSelected(chosen);
        if (!chosen) setLoading(false);
      })
      .catch((e) => {
        if (generation.current === current) {
          setError(toNotice(e, { fallback: "暂时无法读取场次。" }));
          setListFailed(true);
          setLoading(false);
        }
      });
    return () => {
      ++generation.current;
      onBusyRef.current?.(false);
      onDirtyRef.current?.(false);
    };
  }, [account.id, preferredSessionId, listRead]);

  useEffect(() => {
    if (!selected) return;
    const current = generation.current;
    ++readVersion.current;
    let cancelled = false,
      inFlight = false;
    setLoading(true);
    setDetail(null);
    setError(null);
    setDetailFailed(false);
    pollOwned.current = "";
    reviewPoll.current.ok(`review:${selected}`); // 切回这场时不沿用上次的追踪号
    setFocusMoment(null);
    async function refresh() {
      if (cancelled || inFlight || mutating.current) return;
      inFlight = true;
      const read = readVersion.current;
      try {
        const next = await api<ReviewDetail>(
          `/live/${encodeURIComponent(selected)}/review${version ? `?review_id=${encodeURIComponent(version)}` : ""}`,
        );
        if (!cancelled && generation.current === current && readVersion.current === read) {
          reviewPoll.current.ok(`review:${selected}`);
          const owned = pollOwned.current;
          pollOwned.current = "";
          setError((cur) => (cur && owned && cur.traceId === owned ? null : cur));
          setDetailFailed(false);
          accept(next);
        }
      } catch (e) {
        // 正在整理时每 1.5 秒读一次：连续失败沿用同一个追踪号，系统会接着读。
        if (!cancelled && generation.current === current && readVersion.current === read) {
          // 整理中系统会接着读：颜色按动作定（重试类琥珀，刷新/联系我们仍红，D9），读到后自动消失。
          const polling = working(detailRef.current?.review);
          const failure = reviewPoll.current.fail(`review:${selected}`, e, {
            fallback: "暂时无法读取复盘。",
            ...(polling ? { autoRetry: true } : {}),
          });
          // 别的操作挂着的报错（重新整理、带入播前失败）不覆盖，主播要看到自己那次操作的结果。
          setError((cur) => {
            if (cur && cur.traceId !== pollOwned.current) return cur;
            pollOwned.current = failure.traceId;
            return failure;
          });
          if (!detailRef.current) setDetailFailed(true);
        }
      } finally {
        inFlight = false;
        if (!cancelled && generation.current === current && readVersion.current === read) setLoading(false);
      }
    }
    void refresh();
    const timer = window.setInterval(() => {
      if (working(detailRef.current?.review)) void refresh();
    }, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [selected, version, detailRead]);

  async function mutate(action: () => Promise<void>) {
    if (mutating.current) return;
    mutating.current = true;
    ++readVersion.current;
    setBusy(true);
    onBusyRef.current?.(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      setError(toNotice(e, { fallback: "操作未完成，请稍后重试。" }));
    } finally {
      mutating.current = false;
      setBusy(false);
      onBusyRef.current?.(false);
    }
  }

  async function generate(id: string) {
    const sid = selectedRef.current,
      key = accountRef.current;
    const next = await api<ReviewDetail>(`/live/${encodeURIComponent(sid)}/review`, "POST", { request_id: id });
    if (sid === selectedRef.current && key === accountRef.current) {
      versionRef.current = "";
      setVersion("");
      accept(next);
      setNotice("");
    }
  }

  // 进页自动整理：本场已结束、还没有新版复盘时自动整理一次。请求号带上当前版本号，服务端按请求号幂等，
  // 同一状态不会重复调用；被取消（如服务重启）后会以新版本号再整理一次；生成失败不自动重试。
  useEffect(() => {
    const value = detail;
    if (!value || value.format !== "v3" || version || busy || !value.available) return;
    if (!ENDED.has(value.session.status)) return;
    const review = value.review;
    const needs = !review || (!working(review) && !review.result?.v3 && review.status !== "error");
    const sid = value.session.id;
    const key = `auto-v3-${sid}-${review?.version ?? 0}`;
    if (!needs || autoTried.current.has(key)) return;
    autoTried.current.add(key);
    void mutate(async () => {
      try {
        await generate(key);
      } catch (e) {
        // Right after stopping, the last records are still being saved: try again shortly.
        if (e instanceof APIError && e.code === "review_cleanup_pending") {
          setNotice("这场还在保存最后的记录，稍后自动整理。");
          window.setTimeout(() => {
            autoTried.current.delete(key);
            setAutoTick((tick) => tick + 1);
          }, 5000);
          return;
        }
        throw e;
      }
    });
  }, [detail, version, busy, autoTick]);

  async function applyImprovements() {
    const review = detail?.review,
      improvements = review?.result?.v3?.improvements || [];
    if (!review) return;
    const sid = selectedRef.current,
      key = accountRef.current;
    const plan = await api<any>(`/accounts/${encodeURIComponent(key)}/plan`);
    if (sid !== selectedRef.current || key !== accountRef.current) return;
    const result = await api<{ plan: any }>(`/live/${encodeURIComponent(sid)}/review/apply`, "POST", {
      review_id: review.id,
      expected_review_version: review.version,
      expected_plan_revision: plan.revision,
      request_id: requestId(),
      items: improvements
        .filter((item) => choices[item.id])
        .map((item) => ({ id: item.id, text: (texts[item.id] ?? item.text).trim() || item.text })),
    });
    if (sid === selectedRef.current && key === accountRef.current) {
      markDirty(false);
      const count = improvements.filter((item) => choices[item.id]).length;
      const message = carryMessage(count);
      setNotice(message);
      onPlanApplied(result.plan, { count, message });
    }
  }

  async function chooseSession(value: string) {
    if (dirty && !(await askConfirm(DROP_CHANGES("切换场次")))) return;
    selectedRef.current = value;
    versionRef.current = "";
    setSelected(value);
    setVersion("");
    markDirty(false);
  }
  async function chooseVersion(value: string) {
    if (dirty && !(await askConfirm(DROP_CHANGES("切换版本")))) return;
    versionRef.current = value;
    setVersion(value);
    markDirty(false);
  }

  const review = detail?.review;
  const digest = detail?.digest;
  const v3 = review?.result?.v3;
  const short = shortSession(detail);
  const listedSession = sessions.find((item) => item.session_id === selected);
  const listedDuration = durationText(listedSession?.started_at, listedSession?.stopped_at);
  const refs = digest?.refs || {};
  const generatingNow = working(review);
  const failed = review?.status === "error" || review?.status === "cancelled";
  // 后台失败对象：有就显示码和追踪号，方便截图定位。
  const failureObject = failed ? (review as { failure?: FailureObject } | null | undefined)?.failure : undefined;
  const failureKey = failureObject ? JSON.stringify(failureObject) : "";
  // 只在后端给了真实追踪号时显示码（不在渲染时编号码）。
  const failureNotice = useMemo(
    () => (failureObject && validTraceId(failureObject.trace_id) ? noticeFromFailure(failureObject) : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [failureKey],
  );
  const oldFormat = !!review?.result && !v3;
  const appliedIds = new Set((detail?.applied || []).map((item) => item.id));
  const picked = (v3?.improvements || []).filter((item) => choices[item.id] && !appliedIds.has(item.id));
  const regenerateLeft = detail?.regenerate_left ?? 1;
  const hasFinished = !!detail?.versions.some((item) => item.status === "succeeded");
  const askers = (id: string) => digest?.questions.find((item) => item.id === id)?.askers ?? 1;
  // Every program-found moment stays listed; the model's wording is added where it wrote one.
  const written = new Map((v3?.moments || []).map((item) => [item.id, item]));
  const moments: (DigestMoment & { title?: string; what?: string; takeaway?: string })[] = (
    digest?.moments || []
  ).map((item) => {
    // 统计数字以每次重算的 digest 为准：r4 之前存下的时刻没有 like_taps，会和 KPI 的「点赞 N 下」对不上。
    const words = written.get(item.id);
    return words ? { ...words, stats: item.stats ?? words.stats } : item;
  });
  const asked = (v3?.questions || []).filter((q) => (q.kind ?? "ask") === "ask");
  const missedAll = missedQuestions(v3?.questions || []);
  const missedShown = missedAll.slice(0, MISSED_LIMIT);
  const answeredCount = asked.filter((q) => q.answered === "yes").length;
  const unjudged = Math.max(0, (digest?.questions.length || 0) - (v3?.questions || []).length);
  const usedAdoption = (v3?.adoption || []).filter((item) => item.used);
  const adoption = digest?.advice.adoption;
  const session = detail?.session;
  // 模型写的结论里可能直接写出纯数字昵称：把本场出现过的观众昵称都交给 displayText（S-3）。
  const viewerNames = useMemo(
    () => [
      ...new Set([
        ...Object.values(digest?.refs || {}).map((ref) => ref.nickname || ""),
        ...(digest?.viewers || []).map((viewer) => viewer.nickname),
        ...(digest?.questions || []).map((q) => q.who),
      ]),
    ],
    [digest],
  );
  const prose = (text?: string | null) => displayText(text, { names: viewerNames });

  // 复盘改版：和上一场比、这场的问题、复制摘要。
  const compare = detail?.compare;
  const deltas = Object.fromEntries((digest?.kpis || []).map((kpi) => [kpi.key, kpiDelta(kpi.key, digest?.stats, compare?.stats)]));
  const issues: IssueMoment[] = moments
    .filter((item) => ISSUE_TYPES.has(item.type))
    .map((item) => ({
      id: item.id,
      type: item.type,
      clock: item.clock,
      title: item.title,
      what: item.what,
      facts: momentFacts(item.stats, item.type, item.pk),
      drop: Math.max(0, (item.stats.online_from ?? 0) - (item.stats.online_to ?? 0)),
      seconds: item.stats.seconds ?? (item.stats.minutes ?? 0) * 60,
    }));
  const buildSummary = () =>
    summaryText({
      name: `${sessionName(session?.started_at)}（${clockOf(session?.started_at) || "--:--"}–${clockOf(session?.stopped_at) || "--:--"}）`,
      good: v3?.good ? prose(v3.good) : undefined,
      fix: v3?.fix ? prose(v3.fix) : undefined,
      headline: v3?.headline ? prose(v3.headline) : undefined,
      kpis: digest?.kpis || [],
      deltas,
      // 和「带入下一场播前准备」同一个口径：改成空白就用原文。
      improvements: (v3?.improvements || []).map((item) => ({ title: item.title, text: (texts[item.id] ?? item.text).trim() || item.text })),
    });
  const people = digest && (v3 || (digest.gifts?.top.length ?? 0) > 0 || digest.roster);

  const regenerate = (
    <button
      className="btn btn-outline"
      disabled={
        busy || generatingNow || !detail?.available || !session || !ENDED.has(session.status) || regenerateLeft <= 0
      }
      title={
        regenerateLeft <= 0
          ? "每场复盘只能重新整理一次"
          : hasFinished
            ? "按最新规则重新整理一次（每场限一次）"
            : undefined
      }
      onClick={async () => {
        if (dirty && !(await askConfirm(DROP_CHANGES("重新整理")))) return;
        if (
          hasFinished &&
          !(await askConfirm({
            title: "现在重新整理这场复盘？",
            body: "每场复盘只能重新整理一次，整理完会替换现在这份。",
            confirmLabel: "重新整理（只有这一次）",
            cancelLabel: "先不整理",
          }))
        )
          return;
        void mutate(() => generate(requestId()));
      }}
    >
      <Icon name="refresh" /> {regenerateLeft <= 0 ? "已重新整理过" : "重新整理复盘"}
    </button>
  );

  return (
    <HostWord.Provider value={you}>
    <div className="page page-review review-page rv">
      {visible && headerActionsTarget
        ? createPortal(regenerate, headerActionsTarget)
        : visible && <div className="review-inline-actions">{regenerate}</div>}

      {error && (
        <ErrorNotice
          notice={error}
          feature="复盘"
          keep={listFailed ? "已结束的场次记录都还在。" : detailFailed ? "这场的记录都还在。" : "下面的数字和时刻不受影响。"}
          actionLabel={listFailed || detailFailed ? "刷新" : undefined}
          onAction={listFailed ? () => setListRead((n) => n + 1) : detailFailed ? () => setDetailRead((n) => n + 1) : undefined}
          onDismiss={listFailed || detailFailed || error.traceId === pollOwned.current ? undefined : () => setError(null)}
        />
      )}
      {notice && (
        <div className="alert" role="status">
          {notice}
        </div>
      )}

      {loading && !detail && !listFailed && !detailFailed && !sessions.length && <ReviewSkeleton hero />}

      {!loading && !sessions.length && !listFailed && (
        <section className="card empty">
          <h2>下播后，这里会出这场的复盘</h2>
          <p>还没有已结束的陪跑场次。先在实时陪跑开始一场，下播后回来看。</p>
          <button className="btn btn-primary" onClick={onOpenLive}>
            去实时陪跑
          </button>
        </section>
      )}

      {sessions.length > 0 && (
        <section className="card rv-hero" aria-label="本场结论">
          <div className="rv-hero-top">
            <label className="rv-session">
              <span>复盘场次</span>
              <select
                aria-label="复盘场次"
                value={selected}
                disabled={busy}
                onChange={(event) => void chooseSession(event.target.value)}
              >
                {sessions.map((item) => (
                  <option key={item.session_id} value={item.session_id}>
                    {item.replaced ? `已换掉 · ${item.account_nickname || "上一位主播"} · ` : ""}{sessionName(item.started_at)}（{clockOf(item.started_at) || "--:--"}–{clockOf(item.stopped_at) || "--:--"}）
                  </option>
                ))}
              </select>
            </label>
            {detail && detail.versions.length > 1 && (
              <label className="rv-session rv-version">
                <span>版本</span>
                <select
                  aria-label="复盘版本"
                  value={version}
                  disabled={busy}
                  onChange={(event) => void chooseVersion(event.target.value)}
                >
                  <option value="">最新</option>
                  {detail.versions.map((item) => (
                    <option key={item.id} value={item.id}>
                      第 {item.version} 版
                    </option>
                  ))}
                </select>
              </label>
            )}
            {digest && <CopySummaryButton build={buildSummary} disabled={busy} />}
          </div>
          {loading && !detail ? (
            <>
              <p className="rv-headline-pending" role="status">
                正在读取这场的记录，大约半分钟…
                {listedDuration && <span className="rv-sk-duration">这场陪跑 {listedDuration}</span>}
              </p>
              <div className="rv-sk-kpis" aria-hidden="true">
                {[0, 1, 2, 3].map((n) => (
                  <div key={n} className="sk rv-sk-kpi" />
                ))}
              </div>
            </>
          ) : v3 ? (
            <>
              {short ? (
                <>
                  <p className="rv-kicker">这场比较短</p>
                  <p className="rv-short" role="note">
                    {[short.minutes !== null ? `${Math.max(1, short.minutes)} 分钟` : "", short.chats !== null ? `${short.chats} 条弹幕` : ""].filter(Boolean).join("、")}
                    ，记录太少，先看下面的数字；下一场怎么改仅供参考，需要的自己勾上。
                  </p>
                </>
              ) : v3.good || v3.fix ? (
                <>
                  <p className="rv-kicker">{v3.good && v3.fix ? "这场最重要的两件事" : "这场最重要的一件事"}</p>
                  <h2 className="rv-headline rv-headline-split">
                    {v3.good && <span className="rv-line rv-line-good"><b>做得好</b>{prose(v3.good)}</span>}
                    {v3.fix && <span className="rv-line rv-line-fix"><b>要改</b>{prose(v3.fix)}</span>}
                  </h2>
                  <Evidence ids={v3.evidence_ids || []} refs={refs} label="依据" />
                </>
              ) : (
                <>
                  <p className="rv-kicker">这场最重要的一件事</p>
                  <h2 className="rv-headline">{prose(v3.headline) || "这场记录不多，先看下面的数字和时刻。"}</h2>
                  {v3.headline && <Evidence ids={v3.evidence_ids || []} refs={refs} label="这句话的依据" />}
                </>
              )}
            </>
          ) : generatingNow || (busy && !review) ? (
            <div className="rv-generating" role="status">
              <span className="rv-spinner" aria-hidden="true" />
              <div>
                <b>正在整理这场复盘…</b>
                <small>根据这场的弹幕、{you}说的话和陪跑记录，通常 10–30 秒。下面的数字已经可以先看。</small>
              </div>
            </div>
          ) : failed ? (
            <div className="rv-failed" role="status">
              <b>这次没整理出来。</b>
              <small>{review?.status === "cancelled" ? "整理被中断了。" : ""}下面的数字和时刻不受影响，可以重新整理一次。</small>
              {failureNotice && <small className="bb-notice-code">（{failureNotice.code} · {failureNotice.traceId.slice(0, 6)}）</small>}
              <button className="btn btn-primary btn-sm" disabled={busy} onClick={() => void mutate(() => generate(requestId()))}>
                重新整理
              </button>
            </div>
          ) : detail && detail.format !== "v3" ? (
            <p className="rv-headline-pending">后台把复盘切回了旧版引擎，这个页面只展示新版复盘。</p>
          ) : oldFormat ? (
            <p className="rv-headline-pending">这是旧版复盘，新版整理后会替换这里的内容。</p>
          ) : detail && !detail.available ? (
            <p className="rv-headline-pending">复盘整理还没开启，下面先列出程序统计的数字和时刻。</p>
          ) : null}
          {digest && (
            <StoryBlock
              story={v3?.story || []}
              storyMissing={!!v3 && !v3.story}
              segments={digest.segments}
              moods={digest.moods}
              intent={digest.scene_end?.intent}
              total={digest.curve.length}
              prose={prose}
            />
          )}
          {digest?.pk && digest.pk.rounds.length > 0 && (
            <div className="rv-pk" aria-label="本场 PK">
              <b>{digest.pk.line}</b>
              <ol className="rv-pk-rounds">
                {digest.pk.rounds.map((round) => (
                  <li key={round.id} className={round.result ? `rv-pk-${round.result}` : undefined}>
                    <span className="rv-moment-time">{round.clock}</span> {pkFacts(round)}
                  </li>
                ))}
              </ol>
            </div>
          )}
        </section>
      )}

      {digest && digest.kpis.length > 0 && (
        <section className="card rv-numbers" aria-label="关键数">
          <div className="card-head">
            <h3 className="card-title">
              <Icon name="chart" /> 关键数
            </h3>
            <small className="rv-muted">
              {!compare
                ? "没有可比的上一场（这是最早的一场，或上一场的数还没算出来）"
                : Object.values(deltas).some(Boolean)
                  ? `箭头是和上一场（${sessionName(compare.started_at)}）比`
                  : "这场没有记下能和上一场比的数字"}
            </small>
          </div>
          <dl className="rv-kpis">
            {digest.kpis.map((kpi) => (
              <div key={kpi.key} className={`rv-kpi rv-kpi-${kpi.key}`}>
                <dt>{kpi.label}</dt>
                <dd>
                  {kpi.value}
                  <DeltaTag delta={deltas[kpi.key] ?? null} />
                </dd>
                {kpi.note && <small>{kpi.note}</small>}
              </div>
            ))}
          </dl>
        </section>
      )}

      {digest && (
        <IssuesCard
          issues={issues}
          missed={v3 ? missedAll.length : 0}
          // 复盘还没整理好、或者有提问没判断完时，不能说「提问都接住了」。
          questionsJudged={!!v3 && unjudged === 0}
          firstMissed={missedAll[0] ? { who: missedAll[0].who, text: missedAll[0].text, clock: missedAll[0].clock } : null}
          prose={prose}
        />
      )}

      {sessions.length > 0 && loading && !detail && !detailFailed && <ReviewSkeleton hero={false} />}

      {v3 && v3.improvements.length === 0 && !!digest?.focuses?.length && (
        <section className="card" aria-label="上场重点核对">
          <h3 className="card-title">
            <Icon name="bulb" /> 上场带进来的重点
          </h3>
          <FocusCheckBlock focuses={digest.focuses} checks={v3.focus_check} reviewed prose={prose} />
        </section>
      )}

      {v3 && v3.improvements.length > 0 && (
        <section className="card rv-next" aria-label="下一场怎么改" {...fold("next")}>
          <div className="card-head">
            {foldTitle("next", "card-title", <><Icon name="bulb" /> 下一场怎么改</>)}
            <small className="rv-muted">{readOnly ? "这位主播已经换掉了，这场复盘只能看，不会带进播前准备" : short ? "这场比较短，默认没勾选；觉得有用的勾上再带进播前准备" : "勾选后一键带进播前准备，文字可以先改"}</small>
          </div>
          <FocusCheckBlock focuses={digest?.focuses} checks={v3.focus_check} reviewed={!!v3} prose={prose} />
          <ol className="rv-next-list">
            {v3.improvements.map((item) => (
              <li key={item.id} className={appliedIds.has(item.id) ? "done" : choices[item.id] ? "on" : ""}>
                <label className="rv-check">
                  {!readOnly && <input
                    type="checkbox"
                    aria-label={`选择改进：${item.title}`}
                    checked={appliedIds.has(item.id) || !!choices[item.id]}
                    disabled={busy || appliedIds.has(item.id)}
                    onChange={(event) => {
                      setChoices({ ...choices, [item.id]: event.target.checked });
                    }}
                  />}
                  <b>{item.title}</b>
                  {appliedIds.has(item.id) && <span className="rv-done">已带入 ✓</span>}
                </label>
                {readOnly ? <p className="rv-next-text">{item.text}</p> : <textarea
                  aria-label={`修改改进：${item.title}`}
                  value={texts[item.id] ?? item.text}
                  rows={3}
                  disabled={busy || appliedIds.has(item.id)}
                  onChange={(event) => {
                    setTexts({ ...texts, [item.id]: event.target.value });
                    markDirty(true);
                  }}
                />}
                {item.basis && <p className="rv-basis">依据：{prose(item.basis)}</p>}
                <Evidence ids={item.evidence_ids} refs={refs} />
              </li>
            ))}
          </ol>
          {appliedIds.size > 0 && (
            <p className="rv-carry" role="status">
              {carryMessage(appliedIds.size)}
            </p>
          )}
          {readOnly ? <div className="rv-next-actions"><button type="button" className="link rv-remove-replaced" disabled={busy} onClick={() => void removeReplaced()}>移除这位主播的记录</button></div> : <div className="rv-next-actions">
            {appliedIds.size > 0 && (
              <button
                className={picked.length ? "btn btn-outline" : "btn btn-primary"}
                onClick={() => {
                  window.location.hash = "#/prep";
                }}
              >
                去播前准备查看
              </button>
            )}
            {(picked.length > 0 || appliedIds.size === 0) && (
              <button
                className="btn btn-primary"
                disabled={busy || !picked.length || picked.length > MAX_APPLY}
                onClick={() => void mutate(applyImprovements)}
              >
                带入下一场播前准备（{picked.length} 项） <Icon name="arrow" />
              </button>
            )}
          </div>}
        </section>
      )}

      {people && (
        <section className="card rv-people" aria-label="该记住的人" {...fold("people")}>
          {foldTitle("people", "card-title", <><Icon name="heart" /> 该记住的人 <small>下次见面叫得出名字、接得上话</small></>)}
          {(!!digest.gifts?.top.length || !!digest.roster) && (
            <div className="rv-people-grid">
              {!!digest.gifts?.top.length && (
                <div>
                  <p className="rv-sub">今晚撑{you}的</p>
                  <ol className="rv-roster-list">
                    {digest.gifts.top.slice(0, 3).map((row) => (
                      <li key={row.nickname}>
                        <b>{displayNickname(row.nickname) || "观众"}</b>
                        <small className="rv-muted">
                          送了 {row.count} 个{row.diamonds ? ` · 约 ${row.diamonds} ${digest.gifts?.unit || "钻"}` : ""}
                        </small>
                      </li>
                    ))}
                  </ol>
                </div>
              )}
              {digest.roster && (
                <div>
                  <RosterList title="新关注" people={digest.roster.follows} total={digest.roster.follow_total} you={you} />
                  <RosterList title="加入粉丝团" people={digest.roster.joins} total={digest.roster.join_total} you={you} />
                  {digest.roster.masked && <p className="rv-muted rv-small">昵称被平台打了码，同一个打码昵称可能是不同的人。</p>}
                </div>
              )}
            </div>
          )}
          {v3 && (
              <section className="rv-questions rv-nested" aria-label="没接住的观众问题">
                <h4 className="rv-sub"><Icon name="chat" /> 没接住的观众问题</h4>
                {missedShown.length ? (
                  <ul className="rv-question-list">
                    {missedShown.map((q) => (
                      <li key={q.id}>
                        <div className="rv-question-head">
                          <span className="rv-moment-time">{q.clock}</span>
                          <b>
                            {displayNickname(q.who) || "观众"}
                            {askers(q.id) > 1 && ` 等 ${askers(q.id)} 人`}
                          </b>
                          <span className={`rv-answer rv-answer-${q.answered}`}>{ANSWER_NAMES[q.answered]}</span>
                        </div>
                        <p className="rv-question-text">「{displayText(q.text, { names: [q.who] }) || "（表情）"}」</p>
                        {q.reply && <p className="rv-reply">下次可以这样接：{displayText(q.reply, { names: [q.who] })}</p>}
                        <Evidence ids={q.evidence_ids} refs={refs} label="看提问前后" />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="rv-muted">
                    {unjudged ? "这次没判断出哪些提问没接住，可以重新整理。" : "观众的提问这场都有回应。"}
                  </p>
                )}
                {missedAll.length > missedShown.length && (
                  <p className="rv-muted rv-small">按重要性列出前 {MISSED_LIMIT} 条，另有 {missedAll.length - missedShown.length} 条次要提问没列出。</p>
                )}
                {answeredCount > 0 && <p className="rv-muted rv-small">另有 {answeredCount} 个提问{you}当场回应了。</p>}
              </section>
            )}

        </section>
      )}

      {digest && (
        <>
          <h2 className="rv-details-title">
            明细 <small>平时收着，需要时点开</small>
          </h2>
          <section className="card rv-moments" aria-label={digest.pk?.rounds.length ? "PK、高光与冷场" : "高光与冷场"} {...fold("moments")}>
            {foldTitle("moments", "card-title sm", <><Icon name="clock" /> 整场时间线 <small>{digest.pk?.rounds.length ? "PK、高光与冷场" : "高光与冷场"}</small></>)}
            {digest.curve.some((point) => point.online != null) && (
              <OnlineChart curve={digest.curve} moments={digest.moments} focus={focusMoment} segments={digest.segments} marks={digest.advice_marks} />
            )}
            {moments.length ? (
              <ol className="rv-moment-list">
                {moments.map((item) => (
                  <li
                    key={item.id}
                    className={`rv-moment rv-${item.type} ${focusMoment === item.id ? "focus" : ""}`}
                    onMouseEnter={() => setFocusMoment(item.id)}
                    onMouseLeave={() => setFocusMoment(null)}
                  >
                    <div className="rv-moment-head">
                      <span className={`rv-badge rv-badge-${item.type}`}>{MOMENT_NAMES[item.type]}</span>
                      <span className="rv-moment-time">{item.clock}</span>
                      {"title" in item && item.title && <b>{item.title}</b>}
                    </div>
                    {"what" in item && item.what ? <p>{prose(item.what)}</p> : null}
                    {"takeaway" in item && item.takeaway ? (
                      <p className="rv-takeaway">→ {prose(item.takeaway)}</p>
                    ) : null}
                    <small className="rv-muted">{momentFacts(item.stats, item.type, item.pk)}</small>
                    <Evidence ids={item.evidence_ids} refs={refs} />
                  </li>
                ))}
              </ol>
            ) : (
              <p className="rv-muted">这场互动比较平稳，没有找到明显的高峰或冷场。</p>
            )}
            {!v3 && moments.length > 0 && (
              <p className="rv-muted rv-small">时刻由程序按弹幕、关注和在线变化找出；整理完成后会写清每段发生了什么。</p>
            )}
          </section>

            {digest.viewers.length > 0 && (
              <section className="card rv-viewers" aria-label="互动最多的观众" {...fold("viewers")}>
                {foldTitle("viewers", "card-title sm", <><Icon name="users" /> 互动最多的观众</>)}
                <ol className="rv-viewer-list">
                  {digest.viewers.map((viewer) => (
                    <li key={viewer.nickname} className="vi-row">
                      <ViewerAvatar name={viewer.nickname} url={viewer.masked ? undefined : viewer.avatar_url} size={32} />
                      <div>
                      <div className="rv-viewer-head">
                        <b title={viewer.masked ? "平台打码昵称，可能不止一人" : undefined}>
                          {displayNickname(viewer.nickname) || "观众"}
                          {viewer.masked && <small className="rv-masked">（打码，可能不止一人）</small>}
                          <ViewerBadges info={badgeInfo({ grade: viewer.grade, fanclub_level: viewer.fanclub_level })} />
                        </b>
                        <span className="rv-muted">
                          {viewer.first}
                          {viewer.last && viewer.last !== viewer.first ? `–${viewer.last}` : ""}
                        </span>
                      </div>
                      <div className="rv-chips">
                        <span>{viewer.chat} 条弹幕</span>
                        {viewer.followed && <span>关注了{you}</span>}
                        {!!viewer.fanclub && <span>加入粉丝团</span>}
                        {!!viewer.gift && <span>送礼 {viewer.gift}</span>}
                      </div>
                      {viewer.samples && viewer.samples.length > 0 && (
                        <p className="rv-sample">「{displayText(viewer.samples[viewer.samples.length - 1].text, { names: [viewer.nickname] }) || "（表情）"}」</p>
                      )}
                      </div>
                    </li>
                  ))}
                </ol>
                {!!digest.scene_end?.threads.length && (
                  <div className="rv-threads">
                    <p className="rv-sub">观众对话线 <small className="rv-muted">陪跑结束时实时总结记下的</small></p>
                    <ul>
                      {digest.scene_end.threads.map((thread) => (
                        <li key={thread.viewer}>
                          <b>{displayNickname(thread.viewer) || "观众"}</b>
                          <span className={`rv-answer rv-answer-${thread.waiting_reply ? "no" : "yes"}`}>{thread.waiting_reply ? "还在等你回" : "已回应"}</span>
                          <p>{prose(thread.story)}</p>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </section>
            )}

            {digest.gifts && digest.gifts.top.length > 0 && (
              <section className="card rv-gifts" aria-label="送礼" {...fold("gifts")}>
                {foldTitle("gifts", "card-title sm", <><Icon name="gift" /> 送礼最多</>)}
                <ol className="rv-viewer-list">
                  {digest.gifts.top.map((row) => (
                    <li key={row.nickname}>
                      <div className="rv-viewer-head">
                        <b>{displayNickname(row.nickname) || "观众"}</b>
                        <span>
                          {row.count} 个{row.diamonds ? ` · 约 ${row.diamonds} ${digest.gifts?.unit || "钻"}` : ""}
                        </span>
                      </div>
                    </li>
                  ))}
                </ol>
                {!!digest.gift_kinds?.length && (
                  <table className="rv-table rv-gift-kinds">
                    <thead>
                      <tr><th scope="col">礼物</th><th scope="col" className="rv-num">个数</th>{digest.gift_kinds.some((k) => k.value != null) && <th scope="col" className="rv-num">约合{digest.gifts.unit === "快币" ? "快币" : "钻"}</th>}</tr>
                    </thead>
                    <tbody>
                      {digest.gift_kinds.map((kind) => (
                        <tr key={kind.name}><th scope="row">{kind.name}</th><td className="rv-num">{kind.count}</td>{kind.value != null && <td className="rv-num">{kind.value}</td>}</tr>
                      ))}
                    </tbody>
                  </table>
                )}
                {digest.gift_timeline && <GiftTimelineTable timeline={digest.gift_timeline} />}
                {digest.gifts.kinds.length > 0 && (
                  <p className="rv-muted rv-small">
                    {digest.gifts.kinds.map((kind) => `${kind.name}×${kind.count}`).join("、")}
                    {digest.gifts.priced ? `；${digest.gifts.unit === "快币" ? "快币" : "钻石"}按礼物标价估算，不是到账收入。` : ""}
                  </p>
                )}
              </section>
            )}
        </>
      )}

      {digest && digest.advice.shown > 0 && (
        <section className="card rv-advice" aria-label="陪跑建议用得怎么样" {...fold("advice")}>
          {foldTitle("advice", "card-title sm", <><Icon name="robot" /> 陪跑建议用得怎么样</>)}
          {adoption ? (
            <>
              <p className="rv-advice-lead">
                这场陪跑给了 {adoption.shown} 条建议，用上了 <b className="rv-advice-rate">{adoption.adopted} 条</b>
                {adoption.rate !== null && adoption.shown >= RATE_MIN_CARDS ? (
                  <>
                    ，占 <b className="rv-advice-rate">{formatRate(adoption.rate)}</b>
                  </>
                ) : null}
                。
              </p>
              <p className="rv-muted rv-advice-how">
                {adoption.heard
                  ? "怎么算「用上了」：你点了「用上了」，或者出卡后两分半内你说出了卡上的话（换成自己的说法算不到，所以实际用上的可能更多）；点了「不合适」的不算。"
                  : "这场没有听到你说话，只按你点的「用上了」算；点了「不合适」的不算。"}
                {digest.advice.explicit_feedback > 0
                  ? `你点了 ${digest.advice.used} 次「用上了」、${digest.advice.unsuitable} 次「不合适」。`
                  : "这场你没有点「用上了 / 不合适」。"}
              </p>
            </>
          ) : (
            <p className="rv-advice-lead">
              这场陪跑给了 {digest.advice.shown} 条建议
              {digest.advice.explicit_feedback > 0
                ? `，你点了 ${digest.advice.used} 次「用上了」、${digest.advice.unsuitable} 次「不合适」`
                : "，你没有点「用上了 / 不合适」"}
              {v3
                ? usedAdoption.length
                  ? `；按你随后说的话看，有 ${usedAdoption.length} 条明显用上了。`
                  : "；按你随后说的话看，还没听出明显照着建议说的。"
                : "。"}
            </p>
          )}
          {v3?.advice_note && (v3.adoption || []).length > 0 && (
            <p className="rv-takeaway">{prose(v3.advice_note)}</p>
          )}
          <div className="rv-advice-groups">
            {digest.advice.groups.map((group) => {
              // 有可用率时小格只写「用上 N」，各格加起来就是上面那句的条数（审阅）。
              const taken = group.adopted ?? 0;
              const spoken = usedAdoption.filter((item) => item.label === group.label).length;
              return (
                <div key={group.label} className="rv-advice-group">
                  <b>{group.label}</b>
                  <span>{group.shown} 条</span>
                  {adoption
                    ? taken > 0 && <small>用上 {taken}</small>
                    : (group.used > 0 || spoken > 0) && (
                        <small>
                          {group.used > 0 ? `点了用上 ${group.used}` : ""}
                          {group.used > 0 && spoken > 0 ? " · " : ""}
                          {spoken > 0 ? `说出来 ${spoken}` : ""}
                        </small>
                      )}
                  {group.unsuitable > 0 && <small>不合适 {group.unsuitable}</small>}
                </div>
              );
            })}
          </div>
          {usedAdoption.length > 0 && (
            <ul className="rv-adoption">
              {usedAdoption.slice(0, 4).map((item) => (
                <li key={item.card}>
                  <span className="rv-moment-time">{item.clock}</span>
                  <div>
                    <p>
                      <b>建议：</b>
                      {item.say}
                    </p>
                    <p>
                      <b>你说：</b>
                      {item.said_text}
                    </p>
                    {item.note && <small className="rv-muted">{item.note}</small>}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {digest && (
        <section className="card rv-health-card" aria-label="数据完整度" {...fold("health")}>
            {foldTitle("health", "card-title sm", <><Icon name="info" /> 数据完整度</>)}
            <HealthList items={digest.health} />
            <p className="rv-muted rv-small">数字来自直播间公开数据和陪跑记录；中断、没收到声音的时段，上面的数字和时刻会偏少。</p>
        </section>
      )}

      {detail && (
        <details className="rv-about">
          <summary>这份复盘怎么来的</summary>
          <p>
            数字、时刻、提问和观众排名由程序从这场保存的弹幕、关注、在线人数、{you}说的话（语音转写）和陪跑记录直接统计；「发生了什么」「下一场怎么改」由
            AI 读这些原话后写出，每条都可以展开看原话。
          </p>
          <p>
            转写是直播混音识别
            {digest?.pk || Object.values(refs).some((ref) => ref.who && ref.kind === "transcript" && !ref.who.startsWith("你"))
              ? `。连麦和 PK 时，原话会标出「对面主播」或「连麦中·没分清是谁」，这些话不会算成${you}说的`
              : `，可能把歌词或背景声音当成${you}说的话`}
            ；平均在线按时间加权、取整，只覆盖陪跑连接的时段；迎宾号、场控的模板消息不计入弹幕和观众排名。
          </p>
          {(digest?.notes || []).map((note) => (
            <p key={note}>{note}</p>
          ))}
          {detail.session.input_provenance?.notice && <p>{detail.session.input_provenance.notice}</p>}
        </details>
      )}
    </div>
    </HostWord.Provider>
  );
}

export const carryMessage = (count: number) => `已带入 ${count} 条，助理会和你接着聊`;

/* 图例（R-5）：每种颜色只代表一样东西，图上出现的颜色都在图例里。 */
const BAND_LEGEND: { types: MomentType[]; className: string; label: string }[] = [
  { types: ["high"], className: "rv-lg-high", label: "高光" },
  { types: ["cold"], className: "rv-lg-cold", label: "冷场" },
  { types: ["likes"], className: "rv-lg-likes", label: "只点赞没说话" },
  { types: ["drop", "busy_drop"], className: "rv-lg-drop", label: "掉人" },
  { types: ["pk"], className: "rv-lg-pk", label: "PK" },
];
const BAR_HEIGHT = 36;

export function OnlineChart({
  curve,
  moments = [],
  focus,
  segments,
  marks,
}: {
  curve: CurvePoint[];
  moments?: DigestMoment[];
  focus?: string | null;
  /** 复盘改版：图下面一条话题段色条；没有记录就不画。 */
  segments?: Segment[] | null;
  /** 复盘改版：建议卡发出的分钟（实心 = 用上了）。 */
  marks?: { i: number; clock: string; used: boolean }[] | null;
}) {
  const left = 34,
    right = 606,
    top = 14,
    bottom = 128;
  const n = Math.max(1, curve.length);
  const peakOnline = Math.max(0, ...curve.map((p) => p.online ?? 0));
  const maxOnline = Math.max(1, peakOnline);
  const maxChat = Math.max(1, ...curve.map((p) => p.chat));
  const hasBars = curve.some((p) => p.chat > 0);
  const x = (i: number) => left + (i / n) * (right - left);
  const yOnline = (v: number) => bottom - (v / maxOnline) * (bottom - top);
  const yChat = (v: number) => bottom - (v / maxChat) * BAR_HEIGHT;
  const path: string[] = [];
  curve.forEach((point, i) => {
    if (point.online == null) return;
    const prev = curve[i - 1];
    path.push(`${prev && prev.online != null ? "L" : "M"}${(x(i) + x(i + 1)) / 2},${yOnline(point.online)}`);
  });
  const ticks = [0, Math.floor(n / 2), n - 1].filter((v, i, all) => all.indexOf(v) === i && curve[v]);
  const chatTicks = [...new Set([maxChat, Math.round(maxChat / 2), 0])].filter((v) => v === 0 || v > 0);
  const present = new Set(moments.map((m) => m.type));
  const bands = BAND_LEGEND.filter((item) => item.types.some((type) => present.has(type)));
  const segRow = segments?.length ? 20 : 0;
  return (
    <figure className="rv-chart">
      <svg viewBox={`0 0 640 ${150 + segRow}`} role="img" aria-label={`在线人数与弹幕变化，共 ${curve.length} 分钟`}>
        {moments.map((m) => (
          <rect
            key={m.id}
            x={x(m.from_i ?? 0)}
            width={Math.max(3, x((m.to_i ?? 0) + 1) - x(m.from_i ?? 0))}
            y={top - 4}
            height={bottom - top + 4}
            className={`rv-band rv-band-${m.type} ${focus === m.id ? "focus" : ""}`}
          />
        ))}
        {hasBars &&
          chatTicks.map((v) => (
            <g key={`c${v}`} className="rv-chat-tick">
              <line x1={right} x2={right + 4} y1={yChat(v)} y2={yChat(v)} />
              <line x1={left} x2={right} y1={yChat(v)} y2={yChat(v)} className="rv-chat-grid" />
              <text x={right + 7} y={yChat(v) + 3.5} textAnchor="start">
                {v}
              </text>
            </g>
          ))}
        {curve.map((point, i) =>
          point.chat ? (
            <rect
              key={point.at}
              x={x(i) + 1}
              width={Math.max(1, x(i + 1) - x(i) - 2)}
              y={yChat(point.chat)}
              height={(point.chat / maxChat) * BAR_HEIGHT}
              className="rv-chat-bar"
            >
              <title>{`${point.clock} · ${point.chat} 条弹幕`}</title>
            </rect>
          ) : null,
        )}
        <path d={path.join(" ")} className="rv-online-line" />
        {(marks || []).map((mark, k) => (
          <circle key={`m${k}`} cx={(x(mark.i) + x(mark.i + 1)) / 2} cy={bottom + 4} r={2.4} className={mark.used ? "rv-mark-used" : "rv-mark"}>
            <title>{`${mark.clock} 出了一张建议卡${mark.used ? "，用上了" : ""}`}</title>
          </circle>
        ))}
        {(segments || []).map((seg) => (
          <g key={seg.id}>
            <rect x={x(seg.from_i)} y={152} width={Math.max(2, x(seg.to_i + 1) - x(seg.from_i) - 1.5)} height={14} rx={3} className={`rv-seg-rect ${segmentClass(seg.activity)}`}>
              <title>{`${seg.clock} · ${seg.label}`}</title>
            </rect>
            {x(seg.to_i + 1) - x(seg.from_i) > 46 && (
              <text x={(x(seg.from_i) + x(seg.to_i + 1)) / 2} y={162.5} textAnchor="middle" className="rv-seg-text">
                {seg.label}
              </text>
            )}
          </g>
        ))}
        <text x={left - 6} y={top + 4} textAnchor="end">
          {Math.round(maxOnline)}
        </text>
        <text x={left - 6} y={bottom} textAnchor="end">
          0
        </text>
        {hasBars && (
          <text x={right + 7} y={yChat(maxChat) - 8} textAnchor="start" className="rv-axis-unit">
            条/分
          </text>
        )}
        <text x={left - 6} y={top - 4} textAnchor="end" className="rv-axis-unit">
          人
        </text>
        {ticks.map((i, k) => (
          <text
            key={i}
            x={(x(i) + x(i + 1)) / 2}
            y={bottom + 16}
            textAnchor={k === 0 && ticks.length > 1 ? "start" : k === ticks.length - 1 && ticks.length > 1 ? "end" : "middle"}
            className={k > 0 && k < ticks.length - 1 ? "rv-tick-mid" : "rv-tick-edge"}
          >
            {curve[i].clock}
          </text>
        ))}
      </svg>
      <figcaption>
        {/* G12 / MOB-27：手机上图里的坐标数字只留起止时间；最高值写在这里（12px 以上）。 */}
        <span className="rv-chart-peak">
          {[
            // 曲线画的是每分钟平均在线，和上方「最高在线」（平台原始峰值）不是一个数，这里写明。
            peakOnline > 0 ? `每分钟平均在线最高 ${Math.round(peakOnline)} 人` : "",
            hasBars ? `弹幕最多 ${maxChat} 条/分` : "",
          ]
            .filter(Boolean)
            .join(" · ")}
        </span>
        <span className="rv-lg">
          <i className="rv-lg-line" />
          在线人数<span className="rv-lg-axis">（左轴）</span>
        </span>
        {hasBars && (
          <span className="rv-lg">
            <i className="rv-lg-bar" />
            每分钟弹幕<span className="rv-lg-axis">（右轴）</span>
          </span>
        )}
        {!!marks?.length && (
          <span className="rv-lg">
            <i className="rv-lg-mark" />
            建议卡（实心是用上了）
          </span>
        )}
        {bands.map((item) => (
          <span key={item.className} className="rv-lg">
            <i className={item.className} />
            {item.label}
          </span>
        ))}
      </figcaption>
    </figure>
  );
}

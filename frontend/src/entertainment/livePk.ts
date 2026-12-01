/** Current PK / 连麦 state of a live session (backend `session.pk`, from P's pk_state). */
export type LivePk = {
  phase?: string;
  opponent?: {uid?: string; nickname?: string | null; count?: number} | null;
  score?: {ours?: number; theirs?: number} | null;
  result?: string | null;
  ends_ms?: number | null;
  seconds_left?: number | null;
  opponent_muted?: boolean;
  at?: string;
};

export type PkStatus = {title: string; detail: string};

const RESULT: Record<string, string> = {win: "我方赢", lose: "我方输", draw: "平局"};
// "ended" (PK over, still linked) is shown for a short while, like the advice engine does.
const ENDED_SHOWN_MS = 150_000;

function countdown(pk: LivePk, nowMs: number, atZero = "结算中"): string {
  let left: number | null = null;
  if (typeof pk.ends_ms === "number") left = Math.max(0, Math.floor((pk.ends_ms - nowMs) / 1000));
  else if (typeof pk.seconds_left === "number" && pk.at) {
    const at = Date.parse(pk.at);
    if (Number.isFinite(at)) left = Math.max(0, pk.seconds_left - Math.floor((nowMs - at) / 1000));
  }
  if (left == null) return "";
  if (left === 0) return atZero;  // battle: waiting for the platform's result frame
  return `剩 ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
}

/**
 * What the live page shows for PK / 连麦, recognised automatically from the platform's
 * signalling; null when not linked with another anchor (the manual 当前节奏 shows instead).
 */
export function pkStatus(pk: LivePk | null | undefined, nowMs: number = Date.now()): PkStatus | null {
  if (!pk?.phase || pk.phase === "idle") return null;
  const name = pk.opponent?.nickname?.trim();
  const who = name ? `对手 ${name}` : "对手未知";
  const score = pk.score && typeof pk.score.ours === "number" && typeof pk.score.theirs === "number" ? `比分 ${pk.score.ours}:${pk.score.theirs}` : "";
  const muted = pk.opponent_muted ? "对面已闭麦" : "";
  const join = (...parts: string[]) => parts.filter(Boolean).join(" · ");
  switch (pk.phase) {
    case "linkmic":
      return {title: name ? `正在和 ${name} 连麦` : "正在和其他主播连麦", detail: muted};
    case "battle":
      return {title: `PK 中 · ${who}`, detail: join(score, countdown(pk, nowMs), muted)};
    case "punish":
      return {title: "PK 结束 · 惩罚时间", detail: join(RESULT[pk.result || ""] || "", score, countdown(pk, nowMs, ""))};
    case "ended": {
      const at = pk.at ? Date.parse(pk.at) : NaN;
      if (Number.isFinite(at) && nowMs - at > ENDED_SHOWN_MS) return null;
      return {title: "PK 刚结束", detail: join(RESULT[pk.result || ""] || "", score)};
    }
    default:
      return null;
  }
}

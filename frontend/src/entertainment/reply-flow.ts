/* 陪跑主区域「当前重点回复＋弹幕回复滚动流」的规则。
   演示页 demo-l0/engine.ts 的规则搬成正式版，输入换成真实卡片：
   - 主播没念时，置顶至少停 10 秒；主播念了，2 秒后自动换下一条（这 2 秒内不被别的规则换走）；
   - 大哥（送礼或说话）来了，当前置顶停满 3 秒就插队；
   - 列表按时间排（新的在上），45 秒后沉下去，最多显示 10 条；
   - 上过置顶的卡不再上置顶（礼物合并成 ×N 只在列表里变）；超过 45 秒（已沉下去）没上过置顶的不再上置顶。
   这里只管「怎么摆」，出什么卡由后端决定。纯函数＋一份可变的记忆，方便测试。 */
import type { LiveAdvice } from "./AdvicePanel";

export const FLOW_HOLD_MS = 10_000;
export const FLOW_READ_GRACE_MS = 2_000;
export const FLOW_CUTIN_MIN_MS = 3_000;
/** 超过这么久没上过置顶的不再上置顶：和「沉下去」同一个时刻，沉下去的卡不会再被顶上来。 */
export const FLOW_STALE_MS = 45_000;
export const FLOW_SINK_MS = 45_000;
export const FLOW_LIST_MAX = 10;
/** 页面最多记这么多张卡（够一场里最近十来分钟用）。 */
export const FLOW_MEMORY_MAX = 80;

export type FlowSource = {
  kind?: "comment" | "gift" | "question" | "pk" | "host_speech" | string;
  event_ids?: string[];
  text?: string | null;
  nickname?: string | null;
  at?: string | null;
};
export type FlowGiftMerge = {
  count?: number;
  total_value?: number;
  gifts?: { name?: string; count?: number }[];
  first_at?: string;
};
export type FlowCard = LiveAdvice & {
  lane?: "reply" | string;
  revision?: number;
  /** 这张卡被「更撩／更逗」改写过几次（每次改好，置顶计时重新开始）。 */
  flavor_count?: number;
  reply_version?: number;
  source?: FlowSource | null;
  gift_merge?: FlowGiftMerge | null;
};

type Entry = { card: FlowCard; arrived: number; pinnedAt?: number; readAt?: number };
export type PinReason = "首条" | "停够了" | "主播已念" | "大哥插队" | "手动";
export type FlowMemory = {
  scope: string;
  entries: Map<string, Entry>;
  pinnedId: string | null;
  /** 页面不在眼前时记下开始时间；回来时置顶计时顺延（同 S-2 读卡保护）。 */
  hiddenSince: number | null;
  log: { at: number; id: string; reason: PinReason }[];
};

export const emptyFlow = (scope: string): FlowMemory => ({
  scope,
  entries: new Map(),
  pinnedId: null,
  hiddenSince: null,
  log: [],
});

const tagsOf = (card: FlowCard): string[] => {
  const list = (value: unknown) => (Array.isArray(value) ? value.filter((tag): tag is string => typeof tag === "string") : []);
  return [...list(card.target?.tags), ...(card.addressee?.type === "viewer" ? list(card.addressee.tags) : [])];
};
export const isGiftCard = (card: FlowCard) =>
  card.source?.kind === "gift" || !!card.gift_merge || (Array.isArray(card.spoken_gifts) && card.spoken_gifts.length > 0);
const isCompanionCard = (card: FlowCard) => card.kind === "companion" || card.pace?.mode === "companion";

/** 送礼多的观众按平台性别标「大哥」「大姐」，性别不知道标「大客户」，三个同级。 */
export const BOSS_TAGS = ["大哥", "大姐", "大客户"] as const;
export const isBossTag = (tag: string) => (BOSS_TAGS as readonly string[]).includes(tag);

/** 选置顶用的优先级（列表不按它排）。决定 ⑪：大哥只认后端给的标签。 */
export function flowPriority(card: FlowCard): number {
  if (card.kind === "plan_node") return 0;
  if (isCompanionCard(card)) return 5;
  const tags = tagsOf(card);
  const boss = tags.some(isBossTag);
  if (isGiftCard(card)) {
    const value = Number(card.gift_merge?.total_value) || 0;
    return (boss ? 100 : 60) + Math.min(9, Math.max(0, Math.floor(value / 1000)));
  }
  if (boss) return 80;
  if (card.urgent === true || card.pace?.urgent === true || card.source?.kind === "pk") return 55;
  if (tags.includes("常送礼")) return 50;
  if (tags.includes("管理员")) return 40;
  // 提问排在常送礼、管理员之后（否则热闹时他们一直轮不到），在普通弹幕之前。
  if (card.source?.kind === "question") return 30;
  return card.lane === "reply" ? 20 : 10;
}
export const isBossCard = (card: FlowCard) => flowPriority(card) >= 80;

export type FlowInput = {
  cards: FlowCard[];
  now: number;
  /** 服务器时间 − 本机时间（毫秒）；卡片的 created_at 按它换成本机时间。 */
  offsetMs?: number;
  /** 主播已念的卡（转写比对或点了「用上了」）及其时间。 */
  read: Map<string, number>;
  /** 点了「不合适」的卡：从置顶和列表里拿掉。 */
  dropped: Set<string>;
  /** 舞台卡在眼前（页面没切走、标签页可见）。 */
  inSight: boolean;
  /** 主播点了「下一条」。 */
  force?: boolean;
  /** 正在「更撩／更逗」改写的卡 id。它在置顶时不因「停够了」被换走（「下一条」、大哥插队照常）。 */
  hold?: string | null;
};

export type FlowItem = { card: FlowCard; arrived: number; state: "new" | "read" | "shown" | "sunk"; boss: boolean; read: boolean };
export type FlowView = {
  pinned: FlowCard | null;
  pinnedSince: number;
  pinnedRead: boolean;
  next: FlowCard | null;
  list: FlowItem[];
  folded: number;
  log: FlowMemory["log"];
};

function arrivalOf(card: FlowCard, now: number, offsetMs: number) {
  const at = Date.parse(card.created_at) - offsetMs;
  return Number.isFinite(at) ? Math.min(at, now) : now;
}

/** 吸收新卡（同一个 id 的新版本覆盖旧的，到达时间不变），并推进一次置顶。会改 `memory`。 */
export function flowStep(memory: FlowMemory, input: FlowInput): FlowView {
  const { now } = input;
  const offset = input.offsetMs || 0;
  for (const card of input.cards) {
    if (!card?.id || typeof card.say !== "string" || !card.say.trim()) continue;
    const entry = memory.entries.get(card.id);
    if (!entry) memory.entries.set(card.id, { card, arrived: arrivalOf(card, now, offset) });
    else if ((card.revision ?? 0) >= (entry.card.revision ?? 0)) {
      // 置顶的这张刚「更撩／更逗」改好，当作刚上来的卡，重新停够 10 秒。
      if ((card.flavor_count ?? 0) > (entry.card.flavor_count ?? 0) && entry.pinnedAt !== undefined && memory.pinnedId === card.id) entry.pinnedAt = now;
      entry.card = card;
    }
  }
  while (memory.entries.size > FLOW_MEMORY_MAX) {
    const oldest = [...memory.entries.entries()].sort((a, b) => a[1].arrived - b[1].arrived)[0];
    if (!oldest || oldest[0] === memory.pinnedId) break;
    memory.entries.delete(oldest[0]);
  }
  // 「已念」每次按输入重算：撤销期内撤回的「用上了」就不算了。
  for (const [id, entry] of memory.entries) entry.readAt = input.read.get(id);
  for (const id of input.dropped) if (memory.pinnedId === id) memory.pinnedId = null;

  // 页面不在眼前：不换；回来时置顶计时顺延。
  if (!input.inSight) {
    if (memory.hiddenSince === null) memory.hiddenSince = now;
  } else if (memory.hiddenSince !== null) {
    const pinned = memory.pinnedId ? memory.entries.get(memory.pinnedId) : undefined;
    if (pinned?.pinnedAt !== undefined) pinned.pinnedAt += now - memory.hiddenSince;
    memory.hiddenSince = null;
  }

  const live = (entry: Entry) => !input.dropped.has(entry.card.id);
  const candidates = () =>
    [...memory.entries.values()]
      .filter((e) => live(e) && e.pinnedAt === undefined && e.readAt === undefined && now - e.arrived < FLOW_STALE_MS)
      .sort((a, b) => flowPriority(b.card) - flowPriority(a.card) || b.arrived - a.arrived);
  const pin = (entry: Entry, reason: PinReason) => {
    entry.pinnedAt = now;
    memory.pinnedId = entry.card.id;
    memory.log = [...memory.log, { at: now, id: entry.card.id, reason }].slice(-20);
  };

  let pinned = memory.pinnedId ? memory.entries.get(memory.pinnedId) : undefined;
  if (pinned && !live(pinned)) pinned = undefined;
  // 原来「陪伴带播、计划提醒不能顶掉没念的非陪伴卡」这条已删除。
  // 安静房间只来陪伴卡时，主卡停够 10 秒照常换，「下一条」也一定能换；有待回的人时，按优先级它排在陪伴卡前面。
  const best: Entry | undefined = candidates()[0];
  if (input.inSight || input.force) {
    if (!pinned) {
      if (best) pin(best, "首条");
    } else if (best) {
      const since = pinned.pinnedAt ?? now;
      const elapsed = now - since;
      if (input.force) pin(best, "手动");
      else if (pinned.readAt !== undefined) {
        // 念了：只等 2 秒宽限，宽限内不被「停够了」「大哥插队」换走。
        if (now - Math.max(pinned.readAt, since) >= FLOW_READ_GRACE_MS) pin(best, "主播已念");
      } else if (elapsed >= FLOW_HOLD_MS && input.hold !== pinned.card.id) pin(best, "停够了");
      else if (isBossCard(best.card) && !isBossCard(pinned.card) && elapsed >= FLOW_CUTIN_MIN_MS) pin(best, "大哥插队");
    }
  }
  pinned = memory.pinnedId ? memory.entries.get(memory.pinnedId) : undefined;

  const visible = [...memory.entries.values()]
    .filter((e) => live(e) && e.card.id !== memory.pinnedId)
    .sort((a, b) => b.arrived - a.arrived);
  // 45 秒后一律沉下去（念过的也沉，只是还带「已念」）。
  const stateOf = (e: Entry): FlowItem["state"] =>
    now - e.arrived >= FLOW_SINK_MS ? "sunk" : e.readAt !== undefined ? "read" : e.pinnedAt !== undefined ? "shown" : "new";
  const nextUp = candidates().find((e) => e.card.id !== memory.pinnedId);
  return {
    pinned: pinned?.card ?? null,
    pinnedSince: pinned?.pinnedAt ?? now,
    pinnedRead: pinned?.readAt !== undefined,
    next: nextUp?.card ?? null,
    list: visible.slice(0, FLOW_LIST_MAX).map((e) => ({ card: e.card, arrived: e.arrived, state: stateOf(e), boss: isBossCard(e.card), read: e.readAt !== undefined })),
    folded: Math.max(0, visible.length - FLOW_LIST_MAX),
    log: memory.log,
  };
}

/** 置顶和列表里那一小行「弹幕原文」：后端给的 source.text，没有就按卡的种类说一句。 */
export function sourceLine(card: FlowCard): string {
  const text = typeof card.source?.text === "string" ? card.source.text.trim() : "";
  if (text) return text;
  const merge = card.gift_merge;
  if (merge && Array.isArray(merge.gifts) && merge.gifts.length) {
    return "送了 " + merge.gifts
      .filter((gift) => gift && typeof gift.name === "string" && gift.name.trim())
      .map((gift) => `「${gift.name!.trim()}」×${Math.max(1, Number(gift.count) || 1)}`)
      .join("、");
  }
  if (isCompanionCard(card)) return "公屏有点安静";
  if (card.kind === "plan_node") return card.plan_ref_label ? `今晚方案 · ${card.plan_ref_label}` : "今晚方案提醒";
  return "";
}

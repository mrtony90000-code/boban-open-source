/* 观众信息字段的校验和整理（纯函数，页面组件在 viewer-info.tsx）。
   字段全部来自后端已核实的解析结果（live_wire），这里只再做一次范围和地址校验。 */

/** 打码观众共用的占位 uid（后端 live_wire.MASKED_IDS）。 */
export const MASKED_UIDS = new Set(["111111", "0"]);
/** A placeholder uid: 111111 or all zeros (the feed's own rule too). */
export const isMaskedUid = (value: unknown) => typeof value === "string" ? MASKED_UIDS.has(value) || /^0+$/.test(value) : typeof value === "number" && (value === 0 || value === 111111);
/** 财富等级只认核对过的字段；之前的旧数据读的是徽章图片类型，一律不显示。 */
const OLD_BADGE = "community_proto_unverified";
const AVATAR_HOSTS = ["douyinpic.com", "douyincdn.com"];
const SEC_UID = /^MS4wLjAB[A-Za-z0-9_-]{20,110}$/;

const int = (value: unknown, min: number, max: number) => typeof value === "number" && Number.isInteger(value) && value >= min && value <= max ? value : undefined;

/** 财富等级（全平台累计），只认已核实的字段。 */
export function wealthLevel(event: {pay_grade?: unknown; badge_validation?: unknown} | null | undefined): number | undefined {
 if (!event || event.badge_validation === OLD_BADGE) return undefined;
 return int(event.pay_grade, 1, 200);
}
export const clubLevel = (value: unknown) => int(value, 1, 100);
export const boardRank = (value: unknown) => int(value, 1, 3) as 1 | 2 | 3 | undefined;
export const followerCount = (value: unknown) => int(value, 0, 9_999_999_999);

/** 头像只收 https 的抖音图片地址（和后端 live_wire.avatar 同一规则），其它一律退回字母头像。 */
export function safeAvatar(value: unknown): string | undefined {
 if (typeof value !== "string" || value.length >= 600) return undefined;
 try {
  const url = new URL(value);
  const host = url.hostname.toLowerCase();
  if (url.protocol !== "https:" || url.username || url.password) return undefined;
  if (!AVATAR_HOSTS.some(item => host === item || host.endsWith(`.${item}`))) return undefined;
  if (/\.(heic|heif)$/i.test(url.pathname)) return undefined;
  return value;
 } catch {
  return undefined;
 }
}
export const safeSecUid = (value: unknown) => typeof value === "string" && SEC_UID.test(value) ? value : undefined;
export const safeDisplayId = (value: unknown) => typeof value === "string" && value.length > 0 && value.length <= 40 && !value.includes("*") && !isMaskedUid(value) ? value : undefined;
const shortText = (value: unknown, max: number) => typeof value === "string" && value.trim() ? value.trim().slice(0, max) : undefined;

/** 等级颜色：越高越深（演示页确认的分档）。 */
export const gradeTier = (grade: number) => grade >= 50 ? "t4" : grade >= 30 ? "t3" : grade >= 15 ? "t2" : "t1";

export type ViewerBadgeInfo = {grade?: number; club?: number; clubName?: string; rank?: 1 | 2 | 3; avatar?: string};

/** 从一条事件或一行数据里取能展示的徽章字段（字段名同后端）。 */
export function badgeInfo(row: {pay_grade?: unknown; badge_validation?: unknown; grade?: unknown; fanclub_level?: unknown; fanclub_name?: unknown; board_rank?: unknown; avatar_url?: unknown; author_id?: unknown} | null | undefined): ViewerBadgeInfo {
 if (!row) return {};
 const out: ViewerBadgeInfo = {};
 const grade = wealthLevel(row) ?? int(row.grade, 1, 200);
 if (grade) out.grade = grade;
 const club = clubLevel(row.fanclub_level);
 if (club) {
  out.club = club;
  const name = shortText(row.fanclub_name, 40);
  if (name) out.clubName = name;
 }
 const rank = boardRank(row.board_rank);
 if (rank) out.rank = rank;
 const masked = row.author_id !== undefined && row.author_id !== null && isMaskedUid(String(row.author_id));
 const avatar = masked ? undefined : safeAvatar(row.avatar_url);
 if (avatar) out.avatar = avatar;
 return out;
}

export const hasBadges = (info: ViewerBadgeInfo) => !!(info.grade || info.club || info.rank);

export type ViewerProfile = ViewerBadgeInfo & {
 nickname?: string;
 masked?: boolean;
 gender?: "male" | "female";
 followers?: number;
 displayId?: string;
 secUid?: string;
 chats?: number;
 /** 页面上保留的礼物按标价估算的钻数。 */
 giftDiamonds?: number;
};

export type BoardRow = {rank: 1 | 2 | 3; nickname: string; author?: string; hidden?: boolean} & ViewerBadgeInfo;

/** 统计消息里的本场贡献榜前三（后端 live_wire.top_viewers），校验后返回；没有就返回 undefined。 */
export function boardOf(value: unknown): BoardRow[] | undefined {
 if (!Array.isArray(value)) return undefined;
 const out: BoardRow[] = [];
 for (const raw of value.slice(0, 10)) {
  if (!raw || typeof raw !== "object") continue;
  const row = raw as Record<string, unknown>;
  const rank = boardRank(row.rank), nickname = shortText(row.nickname, 40);
  if (!rank || !nickname || out.some(item => item.rank === rank)) continue;
  const author = typeof row.author_id === "string" && row.author_id && !isMaskedUid(row.author_id) ? row.author_id : undefined;
  const hidden = row.hidden === true || !author;
  const info = badgeInfo({pay_grade: row.pay_grade, fanclub_level: row.fanclub_level, avatar_url: hidden ? undefined : row.avatar_url});
  out.push({...info, rank, nickname, ...(author ? {author} : {}), ...(hidden ? {hidden: true} : {})});
  if (out.length >= 3) break;
 }
 return out.length ? out.sort((a, b) => a.rank - b.rank) : undefined;
}


/**
 * Display-only aggregation for the live interaction feed. The backend keeps every
 * raw event; this module only decides what the page shows:
 * - entries (进场) are kept apart and summarised, never pushing chat out;
 * - likes merge per viewer, gift combos merge per viewer + gift (same rules as the
 *   backend 送礼账本 live_gifts.py, see the gift branch below);
 * - the visible cap counts merged rows; non-chat rows keep a small reserved share.
 */
import {badgeInfo, boardOf, followerCount, isMaskedUid, safeDisplayId, safeSecUid, type BoardRow, type ViewerBadgeInfo, type ViewerProfile} from "./viewer-data";

export type FeedEvent = {
 id?: string; seq: number; kind: string; nickname?: string | null; text?: string; received_at?: string;
 author_id?: string; action?: number | string; metrics?: {likes_increment?: number | null} | null;
 gift_id?: number | string; gift_name?: string; repeat_count?: number | string; group_count?: number | string; repeat_end?: number | string;
 /** Count carried by this frame, diamonds per gift, name origin (frame / catalog / unknown). */
 gift_count?: number | string; gift_diamonds?: number | null; gift_name_source?: string; group_id?: number | string;
 /** 快手：free_unofficial 免费礼物（0），reference_unofficial 参考价（非官方）。 */
 gift_price_basis?: string | null;
 fanclub_action?: string; fanclub_level?: number;
 /** Batch 4 (C): 自己人 / 迎宾号 / 场控, when the backend recognised the viewer. */
 viewer_role?: string | null;
 /** verified viewer facts (live_wire) and, on stats events, the top-3 board. */
 pay_grade?: number; badge_validation?: string; fanclub_name?: string; avatar_url?: string;
 display_id?: string; sec_uid?: string; gender?: string; follower_count?: number; top_viewers?: unknown;
};

export type FeedItem = {
 key: string; kind: string; seq: number; nickname?: string | null; text: string; received_at?: string;
 /** Chat events keep their seq for “优先回应”. */
 event_seq?: number;
 count?: number; ended?: boolean;
 /** True when the platform masked the viewer and no real uid tells viewers apart. */
 masked?: boolean;
 /** Gift rows: diamonds for the whole row (unit × count), null when the price is unknown. */
 value?: number | null;
 /** Gift rows: how a Kuaishou price is known (free_unofficial / reference_unofficial), else unset. */
 priceBasis?: string;
 /** Gift rows: the platform sent an id that is not in the bundled gift list. */
 unlisted?: boolean;
 /** Gift rows: uid of a sender whose nickname the platform did not send (filled in later). */
 uid?: string;
 /** Gift rows: running-count bookkeeping (see header). */
 run?: {base: number; last: number; group?: string};
 /** Real uid of the viewer (not the masked placeholder), for marking 自己人. */
 author?: string;
 /** Backend role: insider (自己人) / greeter (迎宾) / admin (场控). */
 role?: string | null;
 /** 财富等级 / 粉丝团 / 头像 carried by this row's event. */
 info?: ViewerBadgeInfo;
};

export type FeedState = {
 items: FeedItem[]; enters: FeedItem[]; seen: string[];
 /** Server receive times (ms) of recent entries, for the “最近 1 分钟” summary. */
 enterTimes: number[]; enterTotal: number;
 /** Like totals survive their row being trimmed off the visible list. */
 likeTotals: Record<string, number>;
 /** Server clock minus browser clock, estimated from the newest event. */
 clockOffsetMs: number;
 /** "u:<uid>" → nickname from chat/enter/like…, for gift frames that carry only the uid. */
 names?: Record<string, string>;
 /** the newest 本场贡献榜 (top 3) and the seq it came with. */
 board?: BoardRow[]; boardSeq?: number;
 /** "u:<uid>" → what the profile card shows (real uids only, newest kept). */
 profiles?: Record<string, ViewerProfile>;
};

export const FEED_LIMIT = 250;
/** Non-chat rows (likes, gifts, follows, fan club) always keep up to this many slots. */
export const NON_CHAT_RESERVED = 60;
const PROFILES_LIMIT = 3000;
const ENTER_LIMIT = 250, SEEN_LIMIT = 6000, ENTER_WINDOW_KEEP_MS = 120_000, ENTER_TIMES_HARD_LIMIT = 50_000, LIKE_TOTALS_LIMIT = 3000, NAMES_LIMIT = 3000;
const GIFT_COMBO_GAP_MS = 10_000;
/** member/follow/share are legacy kinds kept for older stored sessions. */
export const feedKinds = new Set(["chat", "member", "enter", "like", "gift", "social", "follow", "share", "fanclub"]);
export const emptyFeed = (): FeedState => ({items: [], enters: [], seen: [], enterTimes: [], enterTotal: 0, likeTotals: {}, clockOffsetMs: 0, names: {}, profiles: {}});

/** Douyin anonymised viewers arrive as “用***” with the placeholder uid 111111. */
const realAuthor = (event: FeedEvent) => event.author_id && !isMaskedUid(event.author_id) ? event.author_id : undefined;
export const isMaskedViewer = (event: FeedEvent) => !realAuthor(event) && typeof event.nickname === "string" && event.nickname.includes("***");
/** Masked viewers share one placeholder uid, so the masked nickname is the only (imperfect) key. */
const personKey = (event: FeedEvent) => realAuthor(event) ? `uid:${realAuthor(event)}` : event.nickname ? `name:${event.nickname}` : undefined;
const time = (value?: string) => { const ms = value ? Date.parse(value) : NaN; return Number.isFinite(ms) ? ms : undefined; };
const positive = (value: unknown) => { const number = typeof value === "string" ? Number(value) : value; return typeof number === "number" && Number.isFinite(number) && number > 0 ? Math.floor(number) : undefined; };

export function eventText(event: FeedEvent): string {
 if (event.kind === "enter" || event.kind === "member") return "进入了直播间";
 if (event.kind === "social" || event.kind === "follow" || event.kind === "share") {
  const action = Number(event.action);
  if (event.kind === "follow" || action === 1) return "关注了主播";
  if (event.kind === "share" || action === 3) return "分享了直播间";
  return "关注或分享（类型未识别）";
 }
 // The fan-club level comes from an unverified badge field, so it is not shown as the new level.
 if (event.kind === "fanclub") return event.fanclub_action === "join" ? "加入了粉丝团" : event.fanclub_action === "upgrade" ? "粉丝团升级" : "粉丝团动态";
 return event.text || "收到互动事件，暂无可展示详情";
}

const giftCount = (event: FeedEvent) => Math.min(positive(event.gift_count) || (positive(event.repeat_count) || 1) * (positive(event.group_count) || 1), 100_000);
const giftUnit = (event: FeedEvent) => typeof event.gift_diamonds === "number" && Number.isFinite(event.gift_diamonds) && event.gift_diamonds >= 0 ? event.gift_diamonds : null;
const giftText = (name: string, count: number) => `送出${name} ×${count}`;

/** Insert keeping seq order, so a late, smaller seq lands where it belongs. */
function insert(items: FeedItem[], item: FeedItem) {
 let index = items.length;
 while (index > 0 && items[index - 1].seq > item.seq) index--;
 items.splice(index, 0, item);
}

function trim(items: FeedItem[]) {
 while (items.length > FEED_LIMIT) {
  const nonChat = items.reduce((sum, item) => sum + (item.kind === "chat" ? 0 : 1), 0);
  const dropChat = nonChat <= NON_CHAT_RESERVED;
  const index = items.findIndex(item => (item.kind === "chat") === dropChat);
  items.splice(index >= 0 ? index : 0, 1);
 }
}

/**
 * Apply one poll of events. With `inPlace` (the reader paused scrolling) merged
 * likes/gifts update where they are instead of moving to the end, so the
 * reading position stays put.
 */
export function reduceFeed(state: FeedState, incoming: FeedEvent[], {inPlace = false, now = Date.now()}: {inPlace?: boolean; now?: number} = {}): FeedState {
 const seenSet = new Set(state.seen);
 // stats events are not feed rows; only their 本场贡献榜 is kept (the newest seq wins).
 let board = state.board, boardSeq = state.boardSeq;
 for (const event of incoming) {
  if (event.top_viewers === undefined || (boardSeq !== undefined && event.seq <= boardSeq)) continue;
  // An empty list clears the board (everyone on it left); a malformed value is ignored.
  const rows = Array.isArray(event.top_viewers) && event.top_viewers.length === 0 ? [] : boardOf(event.top_viewers);
  if (rows) { board = rows; boardSeq = event.seq; }
 }
 const fresh = incoming.filter(event => feedKinds.has(event.kind) && !seenSet.has(event.id || String(event.seq)));
 if (!fresh.length) return board === state.board ? state : {...state, board, boardSeq};
 const items = [...state.items], enters = [...state.enters], seen = [...state.seen];
 const profiles = {...(state.profiles || {})};
 let enterTimes = [...state.enterTimes], enterTotal = state.enterTotal, latestAt: number | undefined;
 const likeTotals = {...state.likeTotals}, names = {...(state.names || {})};
 const place = (index: number, item: FeedItem) => { if (inPlace) items[index] = item; else { items.splice(index, 1); items.push(item); } };
 for (const event of [...fresh].sort((a, b) => a.seq - b.seq)) {
  const id = event.id || String(event.seq);
  if (seenSet.has(id)) continue;
  seenSet.add(id); seen.push(id);
  const at = time(event.received_at);
  if (at !== undefined) latestAt = Math.max(latestAt ?? at, at);
  const uid = realAuthor(event);
  const info = badgeInfo(event);
  const base = {seq: event.seq, nickname: event.nickname, received_at: event.received_at, masked: isMaskedViewer(event), ...(uid ? {author: uid} : {}), ...(event.viewer_role ? {role: event.viewer_role} : {}), ...(Object.keys(info).length ? {info} : {})};
  if (uid) noteProfile(profiles, uid, event, info);
  if (uid && event.kind !== "gift" && event.nickname) {
   // "u:" prefix keeps insertion order (numeric-looking keys would be sorted), so the trim drops the oldest.
   if (names[`u:${uid}`] !== event.nickname) { delete names[`u:${uid}`]; names[`u:${uid}`] = event.nickname; }
   // A light gift arrives with the uid only; name its rows once the viewer shows up.
   for (let i = 0; i < items.length; i++) if (items[i].uid === uid && !items[i].nickname) items[i] = {...items[i], nickname: event.nickname};
  }
  if (event.kind === "enter" || event.kind === "member") {
   enterTotal++;
   if (at !== undefined) enterTimes.push(at);
   insert(enters, {...base, key: id, kind: "enter", text: eventText(event)});
   continue;
  }
  const person = personKey(event);
  if (event.kind === "like" && person) {
   const key = `like:${person}`, increment = positive(event.metrics?.likes_increment) || 1;
   const count = (likeTotals[key] || 0) + increment;
   delete likeTotals[key]; likeTotals[key] = count;
   const index = items.findIndex(item => item.key === key);
   const item = {...base, key, kind: "like", count, text: `点赞 ×${count}`};
   if (index >= 0) place(index, inPlace ? {...item, seq: items[index].seq} : item); else items.push(item);
   continue;
  }
  if (event.kind === "gift") {
   const frame = giftCount(event), unit = giftUnit(event);
   const name = event.gift_name || (event.gift_id != null && event.gift_id !== "" ? `礼物#${event.gift_id}` : "礼物（详情未记录）");
   // WebcastGiftMessage frames carry repeat_count, a running count within one combo (max kept);
   // repeat_count 1 starts a new gift unless it is the end-frame echo or has the row's group_id,
   // and another group_id is always a new combo. Light-gift frames carry no repeat_count: a
   // larger count continues, an equal/smaller one adds. Without a sender only a growing running
   // count may continue a row. Same rules as backend live_gifts.build.
   const cumulative = event.repeat_count !== undefined && event.repeat_count !== null;
   const giftId = event.gift_id ?? event.gift_name ?? "unknown";
   const giftKey = person ? `gift:${person}:${giftId}` : cumulative ? `gift:anon:${giftId}` : undefined;
   let index = -1;
   if (giftKey) for (let i = items.length - 1; i >= 0; i--) if (items[i].key.startsWith(giftKey + ":")) { index = i; break; }
   const last = index >= 0 ? items[index] : undefined, lastAt = time(last?.received_at);
   const ended = Number(event.repeat_end) === 1;
   const group = event.group_id != null && event.group_id !== "" && String(event.group_id) !== "0" ? String(event.group_id) : undefined;
   const run = last?.run || {base: 0, last: last?.count || 1};
   const sameGroup = group !== undefined && group === run.group, otherGroup = group !== undefined && run.group !== undefined && run.group !== group;
   const echo = ended && frame <= run.last && !otherGroup;
   const restarted = cumulative && (otherGroup || ((positive(event.repeat_count) || 1) === 1 && !sameGroup && !echo && frame <= run.last));
   const open = last && !last.ended && !restarted && (person || frame > run.last) && (lastAt === undefined || at === undefined || Math.abs(at - lastAt) <= GIFT_COMBO_GAP_MS);
   const extra = {unlisted: event.gift_name_source === "unknown", priceBasis: event.gift_price_basis || undefined, uid, nickname: event.nickname || (uid ? names[`u:${uid}`] : undefined) || (open ? last?.nickname : undefined)};
   if (open && last) {
    const previous = last.count || 1;
    let count = previous, nextBase = run.base;
    if (cumulative) count = Math.max(previous, frame);
    else if (frame > run.last) count = run.base + frame; // the running count continues
    else { nextBase = previous; count = previous + frame; } // a new run: add it
    place(index, {...last, ...extra, seq: inPlace ? last.seq : event.seq, received_at: event.received_at, count, ended, run: {base: nextBase, last: frame, group: run.group ?? group}, value: unit === null ? null : unit * count, text: giftText(name, count)});
   } else insert(items, {...base, ...extra, key: `${giftKey ?? "gift:anonymous"}:${id}`, kind: "gift", count: frame, ended, run: {base: 0, last: frame, group}, value: unit === null ? null : unit * frame, text: giftText(name, frame)});
   continue;
  }
  insert(items, {...base, key: id, kind: event.kind === "follow" || event.kind === "share" ? "social" : event.kind, text: eventText(event), event_seq: event.kind === "chat" ? event.seq : undefined});
 }
 trim(items);
 const likeKeys = Object.keys(likeTotals);
 for (const key of likeKeys.slice(0, Math.max(0, likeKeys.length - LIKE_TOTALS_LIMIT))) delete likeTotals[key];
 const newest = Math.max(latestAt ?? -Infinity, ...enterTimes.slice(-1));
 if (Number.isFinite(newest)) enterTimes = enterTimes.filter(value => value > newest - ENTER_WINDOW_KEEP_MS);
 return {
  items,
  enters: enters.slice(-ENTER_LIMIT),
  seen: seen.slice(-SEEN_LIMIT),
  enterTimes: enterTimes.slice(-ENTER_TIMES_HARD_LIMIT),
  enterTotal,
  likeTotals,
  names: Object.fromEntries(Object.entries(names).slice(-NAMES_LIMIT)),
  profiles: Object.fromEntries(Object.entries(profiles).slice(-PROFILES_LIMIT)),
  board, boardSeq,
  clockOffsetMs: latestAt !== undefined ? Math.max(0, latestAt - now) : state.clockOffsetMs,
 };
}

/** keep the newest facts per real viewer for the profile card (most recent last). */
function noteProfile(profiles: Record<string, ViewerProfile>, uid: string, event: FeedEvent, info: ViewerBadgeInfo) {
 const key = `u:${uid}`, old = profiles[key] || {};
 const next: ViewerProfile = {...old};
 if (event.nickname) next.nickname = event.nickname;
 if (info.grade) next.grade = info.grade;
 if (info.club) { next.club = info.club; next.clubName = info.clubName ?? old.clubName; }
 if (info.avatar) next.avatar = info.avatar;
 if (event.gender === "male" || event.gender === "female") next.gender = event.gender;
 const followers = followerCount(event.follower_count);
 if (followers !== undefined) next.followers = followers;
 const displayId = safeDisplayId(event.display_id), secUid = safeSecUid(event.sec_uid);
 if (displayId) next.displayId = displayId;
 if (secUid) next.secUid = secUid;
 if (event.kind === "chat") next.chats = (old.chats || 0) + 1;
 delete profiles[key];
 profiles[key] = next;
}

/** What the profile card shows for one feed row: the viewer's collected facts, the row's own
 * badges for a masked viewer (no uid tells them apart), the board rank and gifts on the page. */
export function profileFor(state: FeedState, row: {author?: string; nickname?: string | null; masked?: boolean; info?: ViewerBadgeInfo}): ViewerProfile {
 const known = row.author ? state.profiles?.[`u:${row.author}`] : undefined;
 const out: ViewerProfile = {...(row.info || {}), ...(known || {}), nickname: known?.nickname || row.nickname || undefined, masked: !row.author || !!row.masked};
 if (out.masked) { delete out.displayId; delete out.secUid; delete out.followers; delete out.gender; delete out.avatar; }
 const rank = row.author ? state.board?.find(item => item.author === row.author)?.rank : undefined;
 if (rank) out.rank = rank; else delete out.rank;
 if (row.author) {
  const diamonds = state.items.reduce((sum, item) => sum + (item.kind === "gift" && (item.author === row.author || item.uid === row.author) && typeof item.value === "number" ? item.value : 0), 0);
  if (diamonds > 0) out.giftDiamonds = diamonds;
 }
 return out;
}

/** The board rank of a real viewer, for the badge next to their name. */
export const boardRankOf = (state: FeedState, author?: string) => author ? state.board?.find(item => item.author === author)?.rank : undefined;

/**
 * Entries in the last minute of server time. The browser clock is shifted by the
 * observed server lead (events cannot be received in the future).
 */
export const recentEnters = (state: FeedState, now: number, windowMs = 60_000) => {
 const end = now + state.clockOffsetMs;
 return state.enterTimes.filter(at => at > end - windowMs && at <= end + 5_000).length;
};

/** Merge entries back into the timeline only when the viewer expands them. */
export function visibleItems(state: FeedState, {showEnters, chatOnly}: {showEnters: boolean; chatOnly: boolean}): FeedItem[] {
 if (chatOnly) return state.items.filter(item => item.kind === "chat");
 if (!showEnters) return state.items;
 return [...state.items, ...state.enters].sort((a, b) => a.seq - b.seq);
}

const wan = (value: number) => value >= 10000 ? `${Number((value / 10000).toFixed(1))}万` : String(value);

/** Current online is shown only as a number (“22”, “1.2万”); labels like “18在线观众” are reduced to the number. */
export function onlineNumberText(metric?: {value?: number | null; text?: string | null} | null): string {
 const value = metric?.value;
 if (typeof value === "number") return !Number.isFinite(value) || value < 0 ? "—" : wan(Math.round(value));
 const text = typeof metric?.text === "string" ? metric.text.trim() : "";
 const match = /^(\d+(?:\.\d+)?)\s*(万|w|W)?(\+?)(?:在线观众|在线|人在线)?$/.exec(text);
 if (!match) return "—";
 const number = Number(match[1]);
 if (!Number.isFinite(number) || number < 0) return "—";
 return (match[2] ? `${number}万` : wan(number)) + match[3];
}

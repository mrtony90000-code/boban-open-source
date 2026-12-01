/* 「更新日志」：给主播看的「最近改了什么」。内容在 changelog.json（随前端包发布，发布员每次发布追加一条，
   不用改代码；写法见 docs/entertainment/用户更新日志写作规范.md，npm run check:changelog 会检查）。
   入口：右上角「帮助」菜单、手机「我的」→帮助。有没看过的新内容时「帮助」上有个小红点，打开日志后消失；
   自己在陪跑时不显示红点（直播中不打扰）。是否看过只记在这台设备上。 */
import {useEffect, useState} from "react";

export type ChangeType = "new" | "better" | "fix";
export type ChangeItem = {type: ChangeType; text: string};
export type ChangeDay = {date: string; items: ChangeItem[]};

export const changelogEvent = "boban:open-changelog";
const seenEvent = "boban:changelog-seen";
const seenKey = "boban.changelog.seen";

export const openChangelog = () => window.dispatchEvent(new CustomEvent(changelogEvent));

/** 日志单独成块：首屏不下载，空闲时再取。 */
export const loadChangelog = (): Promise<ChangeDay[]> => import("./changelog.json").then(module => {
 const data = (module as any).default ?? module;
 return Array.isArray(data?.entries) ? data.entries as ChangeDay[] : [];
});

/** 最新一组的日期、条数和文字摘要：同一天追加或改动条目时红点也会再出现。 */
export const latestMark = (days: readonly ChangeDay[]) => {
 if (!days.length) return "";
 let hash = 0;
 for (const char of days[0].items.map(item => item.text).join("\n")) hash = (Math.imul(hash, 31) + char.codePointAt(0)!) | 0;
 return `${days[0].date}#${days[0].items.length}#${(hash >>> 0).toString(36)}`;
};

/** 存不进 localStorage（隐私模式等）时，本次打开页面期间记在内存里，打开过日志红点照样消失。 */
let memorySeen = "";
const readSeen = () => {if (memorySeen) return memorySeen; try {return localStorage.getItem(seenKey) || "";} catch {return "";}};

export function markChangelogSeen(days: readonly ChangeDay[]) {
 const mark = latestMark(days);
 if (!mark) return;
 memorySeen = mark;
 try {localStorage.setItem(seenKey, mark);} catch { /* 只是这台设备上的提醒，存不了就只记到这次关页面。 */ }
 window.dispatchEvent(new CustomEvent(seenEvent));
}

/** 有没有没看过的更新。首屏后约 1.5 秒再去取日志，不和首屏抢网络。 */
export function useChangelogNew(delay = 1500): boolean {
 const [mark, setMark] = useState(""), [seen, setSeen] = useState(readSeen);
 useEffect(() => {
  let alive = true;
  const timer = setTimeout(() => {loadChangelog().then(days => {if (alive) setMark(latestMark(days));}).catch(() => { /* 取不到就不提醒。 */ });}, delay);
  const refresh = () => setSeen(readSeen());
  window.addEventListener(seenEvent, refresh);
  return () => {alive = false; clearTimeout(timer); window.removeEventListener(seenEvent, refresh);};
 }, [delay]);
 return !!mark && mark !== seen;
}

export const TYPE_LABEL: Record<ChangeType, string> = {new: "新功能", better: "优化", fix: "修复"};

/** → 11 月 13 日（跨年时带上年份）。 */
export function dayLabel(date: string, now = new Date()) {
 const [year, month, day] = date.split("-").map(Number);
 if (!year || !month || !day) return date;
 return `${year === now.getFullYear() ? "" : `${year} 年 `}${month} 月 ${day} 日`;
}

/** 测试用：清掉内存里的「看过」。 */
export const resetChangelogSeenForTest = () => {memorySeen = "";};

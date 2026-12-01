/* 观众信息展示（头像、财富等级、粉丝团、本场贡献榜、资料卡）。
   布局按确认的演示页（src/demo-h，dev-only）。字段全部来自后端已核实的解析结果，
   这里只再做一次范围和地址校验；文案里数据来源统一写「数据源资料」，不提服务商。 */
import {useEffect, useRef} from "react";
import {Avatar} from "./design";
import {displayNickname, giftUnit} from "./display-text";
import "./viewer-info.css";
import {gradeTier, hasBadges, safeAvatar, safeDisplayId, safeSecUid, type BoardRow, type ViewerBadgeInfo, type ViewerProfile} from "./viewer-data";
export * from "./viewer-data";

/** 「大哥」「常送礼」标签的依据。
    女观众标「大姐」，平台没给性别标「大客户」。 */
export const GIFT_TAG_HINT = "「大哥」「大姐」「大客户」「常送礼」按抖音财富等级判断，也看本场和之前的送礼；平台没说是男是女时标「大客户」";
/** 等级高的房管是老粉，照常给回复。 */
export const ADMIN_TAG_HINT = "平台房管里粉丝团或财富等级高的老粉，照常给回复";

/** 名字旁边的徽章：「榜1」「◆42」「小鹿团 16」，打码房间加「可能多人」。 */
export function ViewerBadges({info, compact = false, maybe = false}: {info: ViewerBadgeInfo; compact?: boolean; maybe?: boolean}) {
 if (!hasBadges(info) && !maybe) return null;
 return <span className="vi-badges">
  {info.rank && <span className={`vi-rank r${info.rank}`} title={`本场贡献榜第 ${info.rank}（数据源资料）`}>榜{info.rank}</span>}
  {info.grade && <span className={`vi-grade ${gradeTier(info.grade)}`} title={`财富等级 ${info.grade}（全平台累计，数据源资料）`}><i aria-hidden="true">◆</i>{info.grade}</span>}
  {info.club && <span className="vi-club" title={`粉丝团${info.clubName ? `「${info.clubName}」` : ""} ${info.club} 级（数据源资料）`}>{compact || !info.clubName ? "团" : info.clubName}<b>{info.club}</b></span>}
  {maybe && <span className="vi-maybe" title="平台对昵称打码，同一个打码昵称可能是几位观众">可能多人</span>}
 </span>;
}

/** 观众头像：有可用的抖音头像就用，加载失败或没有就退回字母头像。 */
export function ViewerAvatar({name, url, size = 30}: {name?: string | null; url?: string; size?: number}) {
 return <Avatar account={{nickname: name || "观众", avatar_url: safeAvatar(url)}} size={size}/>;
}

const pronoun = (gender?: "male" | "female") => gender === "male" ? "他" : gender === "female" ? "她" : "TA";

/** 点名字弹出的资料卡。打码观众只显示等级和粉丝团，并说明拿不到原名。 */
/** 资料卡上的「当普通观众」——把被当成场控/迎宾/自己人的观众改回普通观众（以后各场都记得）。 */
export type ViewerStaffAction = {label: string; onOrdinary: () => void};

export function ViewerCard({profile, onClose, staff, platform}: {profile: ViewerProfile; onClose: () => void; staff?: ViewerStaffAction; platform?: string}) {
 const ref = useRef<HTMLDivElement>(null);
 useEffect(() => {
  ref.current?.focus();
  // Esc closes only while the card has focus (other panels keep their own Esc); a press
  // anywhere outside closes it, so it never keeps covering the feed during the live.
  const onKey = (event: KeyboardEvent) => { if (event.key === "Escape" && ref.current?.contains(document.activeElement)) onClose(); };
  // A press on another name or board entry is left to its click, which switches the card in place.
  const onDown = (event: PointerEvent) => { const target = event.target as Element | null; if (!ref.current?.contains(target) && !target?.closest?.(".vi-name, .vi-board-item")) onClose(); };
  window.addEventListener("keydown", onKey);
  document.addEventListener("pointerdown", onDown, true);
  return () => { window.removeEventListener("keydown", onKey); document.removeEventListener("pointerdown", onDown, true); };
 }, [onClose]);
 const name = displayNickname(profile.nickname) || "观众";
 const full = !profile.masked;
 const who = pronoun(profile.gender);
 const secUid = full ? safeSecUid(profile.secUid) : undefined;
 const displayId = full ? safeDisplayId(profile.displayId) : undefined;
 return <div className="vi-card" role="dialog" aria-label={`${name} 的资料`} tabIndex={-1} ref={ref}>
  <div className="vi-card-head"><ViewerAvatar name={profile.nickname} url={profile.avatar} size={48}/><div className="vi-card-name"><strong>{name}</strong>{displayId && <small>抖音号 {displayId}</small>}</div><button type="button" className="vi-x" onClick={onClose} aria-label="关闭资料卡">×</button></div>
  <dl>
   {profile.grade && <><dt>财富等级</dt><dd><span className={`vi-grade ${gradeTier(profile.grade)}`}><i aria-hidden="true">◆</i>{profile.grade}</span><small> 全平台累计</small></dd></>}
   {profile.club && <><dt>粉丝团</dt><dd>{profile.clubName ? `${profile.clubName} ` : ""}{profile.club} 级</dd></>}
   {profile.rank && <><dt>本场贡献榜</dt><dd>第 {profile.rank}</dd></>}
   {full && profile.gender && <><dt>性别</dt><dd>{profile.gender === "male" ? "男" : "女"}</dd></>}
   {full && typeof profile.followers === "number" && <><dt>{who}的粉丝</dt><dd>{profile.followers}</dd></>}
   <dt>本场</dt><dd>{profile.chats ? `${profile.chats} 条弹幕` : "还没说话"}{profile.giftDiamonds ? ` · 送礼约 ${profile.giftDiamonds} ${giftUnit(platform)}` : ""}</dd>
  </dl>
  {full ? secUid ? <a className="vi-home" href={`https://www.douyin.com/user/${secUid}`} target="_blank" rel="noopener noreferrer">打开{who}的抖音主页 ↗</a> : null : <p className="vi-note">平台对本场昵称打码，拿不到抖音号和主页；等级、粉丝团照常显示。</p>}
  {staff && <div className="vi-staff" role="group" aria-label="身份标记"><span>现在当作「{staff.label}」，不出回复</span><button type="button" className="btn btn-outline vi-ordinary" onClick={staff.onOrdinary}>当普通观众</button></div>}
  <p className="vi-source">以上来自{platform === "kuaishou" ? "快手" : "抖音"}公开数据；送礼{giftUnit(platform)}数按礼物标价估算。回复卡上的{GIFT_TAG_HINT}。</p>
 </div>;
}

/** 互动栏顶部的「本场贡献榜」前三；点一个人打开资料卡（神秘人不能点）。 */
export function ContributionBoard({rows, onOpen}: {rows: BoardRow[]; onOpen?: (row: BoardRow) => void}) {
 if (!rows.length) return null;
 return <div className="vi-board" role="group" aria-label="本场贡献榜">
  <span className="vi-board-title" title="平台给的本场在线贡献前三（数据源资料），没有分数">本场贡献榜</span>
  {rows.map(row => {
   const name = row.hidden ? "神秘人" : displayNickname(row.nickname) || "观众";
   const body = <><span className={`vi-rank r${row.rank}`}>{row.rank}</span><ViewerAvatar name={name} url={row.hidden ? undefined : row.avatar} size={22}/><span className="vi-board-name">{name}</span></>;
   return row.hidden || !onOpen
    ? <span key={row.rank} className="vi-board-item" aria-label={`第 ${row.rank} ${name}`}>{body}</span>
    : <button key={row.rank} type="button" className="vi-board-item" aria-label={`第 ${row.rank} ${name}，看资料`} onClick={() => onOpen(row)}>{body}</button>;
  })}
 </div>;
}

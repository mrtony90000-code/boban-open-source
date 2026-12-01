/* G5（PM-PROPOSAL-R2 5.2，设计原则「画像先让主播认出自己，再给依据」）：画像页顶部的人设名片 + 四块。
   - 名片：头像、名字、一句话人设、四个标签、三条代表作，主按钮「跟助理说哪里不准」。
   - 四块：我是谁 / 我擅长什么 / 谁在看我 / 播伴还不确定的（虚线框，邀请主播自己说）。
   - 依据：每条右侧「依据 ›」打开抽屉，来源和采集时间只在抽屉里出现，正文不出现。
   - 助理改完：被改的句子和标签高亮 1.2 秒，底部「已更新 · 撤销」。
   - 代表作带封面；「谁在看我」写成一句人话；没内容的块收成一行。
   措辞（D10）：负面体型外貌词由后端剔除；拿不准的地点不进大字，放进「还不确定」。
   完整画像（逐项修改、目标、标签库）仍在下方 PersonaReport，「自己改」直接打开它。 */
import {useEffect, useRef, useState, type MutableRefObject, type ReactNode} from "react";
import {FEW_FANS_TEXT, GROWN_FANS_TEXT, PersonaEvidence, audienceState, likesText} from "./AudiencePanel";
import {DesignAvatar, DesignIcon} from "./design";
import {NO_WORKS_NOTE, TONE_MISSING_LINE, applyPersonaOperations, ipLocation, portraitStage, savedGoal, tagsOf, type Persona, type PersonaEdit, type PersonaEntry} from "./profile-draft";
import {publicDataWording} from "./publicWording";
import {DOSSIER_TITLES, NOTE_UNKNOWN, PLACE_UNKNOWN, PersonaDossierCard, type DossierEvidence} from "./PersonaDossier";
import "./personaCard.css";
import "./personaDossier.css";

type Work = {id: string; text?: string; likes?: number | null; cover_url?: string | null};
/** slot（D2）：「我来说」回答的是画像里哪一栏，助理把答案写进这一栏。 */
type Item = {key: string; text: string; entry?: PersonaEntry; note?: string; ask?: string; slot?: string};
type Props = {
 account: {id?: string; nickname?: string; avatar_url?: string; platform?: string; followers?: number | null};
 persona: Persona;
 edit?: PersonaEdit;
 running?: boolean;
 confirmed?: boolean;
 works?: Work[];
 progress?: ReactNode;
 /** 打开助理并放一句开头（slot：这句在回答哪一栏）；没有助理时不传，页面改用「自己改」。 */
 onAskAssistant?: (draft: string, slot?: string) => void;
 /** D10：一句话人设空着时，名片上直接写一句，回车保存（成功返回 true）。 */
 onSaveTone?: (text: string) => Promise<boolean>;
 onEditSelf: () => void;
 /** 打开作品原文（依据弹窗）。 */
 onOpenWork?: (id: string) => void;
 /** 资料够的账号在标签旁给「选风格标签」；styleTags 是主播已选的。 */
 styleTags?: string[];
 onPickStyle?: () => void;
 /** 本页自己保存前记下当时的版本：紧接着的那次版本变化是自己改的，不提示「画像已更新」。 */
 ownSave?: MutableRefObject<number | null>;
 /** 代表作是否还在读（读完了却没有，就不说「还在读取」）。 */
 worksLoading?: boolean;
 /** 撤销刚才那次改动（参数是现在页面上这一版的版本号）。 */
 onUndo?: (revision: number) => Promise<true | "conflict" | false>;
 /** 粉丝已过 100、存下的画像却没有分布时「重新读取」。 */
 onReread?: () => void;
 /** 人设档案自己改一栏（整栏换成主播写的），成功返回 true；不能保存时不传。 */
 onSaveDossier?: (column: DossierEvidence["column"], values: string[]) => Promise<boolean>;
};

const FLASH_MS = 1200;
/** 「已更新 · 撤销」留多久（验收：5 秒内能撤销，留足 8 秒）。 */
const UNDO_MS = 8000;
/** 主播自己说的 > 直播里的 > AI 整理的（口吻以本人原话为准），同来源再按是否留下、是否有把握。 */
const LIVE_FIRST = (a: PersonaEntry, b: PersonaEntry) => rank(b) - rank(a);
function rank(entry: PersonaEntry) {
 return (entry.origin === "streamer" ? 20 : entry.origin === "live_session" ? 10 : 0) + (entry.status === "confirmed" ? 2 : 0) + (entry.strength === "solid" ? 1 : 0);
}
/** 「仅供参考、未用于陪跑」的弱推测（和完整画像同一条规则）不上名片。 */
export function shownOnCard(entry: PersonaEntry) {
 return entry.status !== "rejected" && !!entry.value?.trim() && !(entry.status === "draft" && entry.strength === "hint" && entry.origin !== "data");
}
/* 后端写进 unknowns 的说明句不是要问主播的问题（NOTE_UNKNOWN，和人设档案共用）；问城市、口音的由固定那一条问。 */
/** 已经在问城市时，再问地点的 unknown 就重复了（只在这时过滤；「会不会用方言唱」这类照常问）。 */

/** 「话题：开场一句」只取话题名；本人原话加引号。 */
function shortText(entry: PersonaEntry) {
 const value = publicDataWording(entry.value.trim());
 if (entry.slot === "topic") return value.split(/[：:]/)[0].trim();
 if (entry.form === "quote") {
  const whole = /^[「“"][^「」“”"]*[」”"]$/.test(value); // term-scan:allow 程序识别 AI 返回的各种引号，不上页面
  return whole ? `常说${value.replace(/^[“"]/, "「").replace(/[”"]$/, "」")}` : /[「“"]/.test(value) ? value : `常说「${value}」`; // term-scan:allow 把“”换成「」的正则，不上页面
 }
 return value;
}
/** 地点有没有把握：主播自己说的、直播里听出来的，或主播手动留下的（自动保存的不算）。 */
export function locationCertain(entries: PersonaEntry[]) {
 return entries.some(entry => entry.slot === "dialect_region" && entry.status !== "rejected" && (entry.origin === "streamer" || entry.origin === "live_session" || (entry.status === "confirmed" && !(entry as {auto?: boolean}).auto)));
}
export const wan = likesText;
function when(at?: string) {
 const date = at ? new Date(at) : null;
 if (!date || Number.isNaN(date.getTime())) return "";
 const now = new Date(), hm = `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
 return date.toDateString() === now.toDateString() ? `今天 ${hm}` : `${date.getMonth() + 1}月${date.getDate()}日 ${hm}`;
}

/** 四块的内容：每块最多几条，先放主播自己说的、直播里看到的、有把握的。 */
export function fourBlocks(persona: Persona, entries: PersonaEntry[], goal = "", tone = "") {
 const live = entries.filter(shownOnCard).sort(LIVE_FIRST);
 const take = (slots: string[], n: number, per: Record<string, number> = {}) => {
  const counts: Record<string, number> = {};
  return live.filter(entry => {
   if (!slots.includes(entry.slot)) return false;
   counts[entry.slot] = (counts[entry.slot] || 0) + 1;
   return counts[entry.slot] <= (per[entry.slot] ?? 1);
  }).sort((a, b) => slots.indexOf(a.slot) - slots.indexOf(b.slot)).slice(0, n)
   .map(entry => ({key: entry.id, text: shortText(entry), entry}) as Item);
 };
 const sure = locationCertain(live);
 const who = take(["real_identity", ...(sure ? ["dialect_region"] : []), "speech_do", "catchphrase", "active_time"], 4, {speech_do: 2});
 const good = take(["talent", "interaction_game", "topic"], 4, {talent: 2, interaction_game: 1, topic: 2});
 const fans = take(["demographics", "comment_keywords", "questions", "gift_capacity"], 3);
 const unsure: Item[] = [];
 const ip = ipLocation(persona);
 if (!sure) {
  const guess = live.find(entry => entry.slot === "dialect_region");
  // 旧画像的一句话人设里已经写了 IP 属地：直接问「这是你所在的地方吗」，不和大字打架。
  const named = ip && tone.includes(ip);
  unsure.push({key: "where", text: named ? `一句话人设里写了「${ip}」，这是你所在的地方吗？` : "你在哪个城市、平时说哪里话？", note: named ? "这是按 IP 属地写的，不一定准" : ip ? `公开资料只看到 IP 属地「${ip}」，它不一定是你所在的地方` : guess ? "公开资料里的说法拿不准" : "公开资料里没看到", ask: "我在", slot: "dialect_region"});
 }
 if (!goal && !savedGoal(persona)) unsure.push({key: "goal", text: "这阵子更想涨粉、把视频粉带进直播间，还是多些收入？", ask: "这阵子我更想", slot: "goal"});
 const seen = new Set<string>();
 for (const text of [...(persona.unknowns || []), ...(persona.live_portrait?.unknowns || [])]) {
  const clean = publicDataWording(String(text).trim());
  if (!clean || seen.has(clean) || NOTE_UNKNOWN.test(clean) || (!sure && PLACE_UNKNOWN.test(clean))) continue;
  seen.add(clean);
  unsure.push({key: `u-${seen.size}`, text: clean, ask: "我来补充一下："});
 }
 return {who, good, fans, unsure: unsure.slice(0, 4)};
}

/** 「谁在看我」一句人话，只用程序统计的粉丝分布和画像里已有的条目，不编。 */
const AGE_WORDS: Record<string, string> = {"<18": "18 岁以下", "18-23": "18–23 岁", "24-30": "24–30 岁", "31-40": "31–40 岁", "41-50": "41–50 岁", "50-": "50 岁以上", "50+": "50 岁以上", ">50": "50 岁以上", "50以上": "50 岁以上"};
const NEED_WORDS: Record<string, string> = {颜值: "看颜值", 才艺: "看才艺", 唠嗑: "找人唠嗑", 学东西: "学点东西"};
function topRows(persona: Persona, dimension: string) {
 const rows = (persona.audience_panel?.distributions?.[dimension]?.rows || []) as Array<{name?: string; share?: number}>;
 return rows.filter(row => row?.name && typeof row.share === "number").sort((a, b) => (b.share || 0) - (a.share || 0));
}
const clipQuote = (text: string, size = 16) => {
 const clean = publicDataWording(text).replace(/^[「“"]+|[」”"]+$/g, "") // term-scan:allow 去掉首尾引号的正则，不上页面
  .split(/[；;。\n]/)[0].trim();
 return clean.length > size ? `${clean.slice(0, size)}…` : clean;
};
export function audienceSentence(persona: Persona, entries: PersonaEntry[]): string {
 const who: string[] = [];
 const gender = topRows(persona, "gender")[0];
 const sex = gender && (gender.share || 0) >= 0.55 ? (/女/.test(gender.name!) ? "女生" : /男/.test(gender.name!) ? "男生" : "") : "";
 const ages = topRows(persona, "age");
 const age = ages[0] && AGE_WORDS[String(ages[0].name).replace(/\s|岁/g, "")];
 if (age && sex) who.push(`多是${age}的${sex}`);
 else if (age) who.push(`${age}的人最多`);
 else if (sex) who.push(`${sex}多一些`);
 else if (gender) who.push("男女都有");
 const places = topRows(persona, "province").slice(0, 2).map(row => String(row.name).replace(/省|市|自治区|壮族|回族|维吾尔/g, ""));
 const live = entries.filter(shownOnCard);
 // 没有平台粉丝分布时，用画像里已有的一句粉丝描述（短的才用，长的统计留在依据里）。
 const demo = live.find(entry => entry.slot === "demographics");
 if (!who.length && demo && publicDataWording(demo.value).trim().length <= 24) who.push(publicDataWording(demo.value).trim().replace(/[。；;]+$/u, ""));
 const parts: string[] = [];
 if (who.length) parts.push(`来看你的人里，${who[0]}`);
 if (places.length) parts.push(`${places.join("、")}的${who.length ? "" : "观众"}多一些`);
 const needs = tagsOf(persona, "fan_needs").map(row => NEED_WORDS[row.tag]).filter(Boolean).slice(0, 2);
 if (needs.length) parts.push(`大多是来${needs.join("、")}的`);
 const asked = live.find(entry => entry.slot === "questions");
 const said = live.find(entry => entry.slot === "comment_keywords");
 if (asked) parts.push(`评论里常问「${clipQuote(asked.value)}」`);
 else if (said) parts.push(`评论里常聊到「${clipQuote(said.value.split(/[：:]/).pop() || said.value, 14)}」`);
 return parts.length ? `${parts.join("，")}。` : "";
}

export function cardTags(persona: Persona) {
 const seen = new Set<string>();
 // 主播自己点的风格标签排最前；有自选时名片多放两个。
 const own = tagsOf(persona, "host_style").length > 0;
 return ["host_style", "core_style", "content_interest", "supplementary", "personality"].flatMap(field => tagsOf(persona, field)).map(row => row.tag).filter(tag => tag && !seen.has(tag) && seen.add(tag)).slice(0, own ? 6 : 4);
}

export function PersonaCard({account, persona, edit, running = false, confirmed = false, works = [], progress, onAskAssistant, onSaveTone, onEditSelf, onOpenWork, ownSave, worksLoading = false, onUndo, onReread, styleTags, onPickStyle, onSaveDossier}: Props) {
 const entries = applyPersonaOperations(persona.entries, edit?.operations || []);
 const tone = entries.filter(entry => entry.slot === "tone" && shownOnCard(entry)).sort(LIVE_FIRST)[0];
 const line = tone ? publicDataWording(tone.value.trim()) : persona.live_portrait?.one_line?.trim() || "";
 const blocks = fourBlocks(persona, entries, edit?.goal || "", line);
 // D9：粉丝太少时不下「谁在看我」的结论。
 // 账号已过 100、存下的画像却没有分布时，说要重新读取。
 const fans = audienceState(persona.audience_panel, account.followers);
 const audience = fans === "few" ? FEW_FANS_TEXT : fans === "grown" ? GROWN_FANS_TEXT : audienceSentence(persona, entries);
 // D11：主页没有作品，这件事只在名片下面说一次。
 const noWorks = persona.material_basis === "no_works" && !persona.live_portrait;
 const tags = cardTags(persona);
 const top = works.filter(work => work.text?.trim() || work.cover_url).slice(0, 3);
 const group = (edit?.account_type || persona.account_type?.kind) === "group";
 const [drawer, setDrawer] = useState<{title: string; entry: PersonaEntry} | null>(null);
 const opener = useRef<HTMLElement | null>(null), drawerHead = useRef<HTMLHeadingElement>(null);
 const [brokenCovers, setBrokenCovers] = useState<ReadonlySet<string>>(() => new Set());
 // D10：名片上直接写一句话人设。
 const [toneDraft, setToneDraft] = useState(""), [toneSaving, setToneSaving] = useState(false), [toneFailed, setToneFailed] = useState(false);
 async function saveTone() {
  const text = toneDraft.trim();
  if (!text || !onSaveTone || toneSaving) return;
  setToneSaving(true); setToneFailed(false);
  let ok = false;
  try {ok = await onSaveTone(text);} catch {ok = false;}
  setToneSaving(false);
  if (ok) setToneDraft(""); else setToneFailed(true);
 }

 // 助理（或重新分析）改了画像：改过的句子和标签高亮 1.2 秒；主播本人（经助理）改的，底部给「已更新 · 撤销」。
 const [flash, setFlash] = useState<ReadonlySet<string>>(() => new Set());
 const [updated, setUpdated] = useState<null | "undo" | "plain" | "undone">(null);
 const [undoing, setUndoing] = useState(false);
 const [undoFailed, setUndoFailed] = useState<false | "conflict" | "error">(false);
 type Seen = {revision: number; values: Map<string, string>; sig: Map<string, string>; picks: string; tags: string[]};
 const previous = useRef<Seen | null>(null);
 const timers = useRef<number[]>([]);
 // 名片上显示的句子（大字 + 四块）；改了看不到的条目不算「标出来」。
 const shownIds = new Set([...(tone ? [tone.id] : []), ...[...blocks.who, ...blocks.good, ...blocks.fans].map(item => item.entry?.id).filter(Boolean) as string[]]);
 const shownRef = useRef(shownIds); shownRef.current = shownIds;
 useEffect(() => () => timers.current.forEach(window.clearTimeout), []);
 useEffect(() => {
  const values = new Map(persona.entries.filter(entry => entry.status !== "rejected").map(entry => [entry.id, entry.value]));
  const sig = new Map(persona.entries.map(entry => [entry.id, `${entry.status}|${entry.origin}|${entry.value}`]));
  // 主播经助理改的人设档案也算主播本人的改动（给「已更新 · 撤销」）。
  const own = Array.isArray(persona.dossier?.streamer_columns) ? persona.dossier!.streamer_columns : [];
  const picks = JSON.stringify([persona.tag_overrides || {}, persona.gender_override || null, own.map(column => [column, persona.dossier?.words?.[column as keyof NonNullable<Persona["dossier"]>["words"]]])]);
  const before = previous.current;
  previous.current = {revision: persona.revision, values, sig, picks, tags};
  if (!before || before.revision === persona.revision) return;
  // 本页自己保存（或刚点了撤销）的那一版不提示。
  if (ownSave?.current != null && ownSave.current === before.revision) {ownSave.current = null; return;}
  const changed = new Set([...values].filter(([id, value]) => before.values.get(id) !== value && shownRef.current.has(id)).map(([id]) => id));
  for (const tag of tags) if (!before.tags.includes(tag)) changed.add(`tag:${tag}`);
  // 主播本人的改动（助理代改的条目、标签、性别）才给撤销；重新分析写进来的只提示更新。
  const byStreamer = picks !== before.picks || persona.entries.some(entry => entry.origin === "streamer" && before.sig.get(entry.id) !== sig.get(entry.id));
  if (!changed.size && !byStreamer) return;
  // 定时器放在 ref 里：紧接着再来一版也不会把清除定时器弄丢。
  timers.current.forEach(window.clearTimeout);
  setFlash(changed); setUndoFailed(false);
  setUpdated(byStreamer && onUndo ? "undo" : "plain");
  timers.current = [window.setTimeout(() => setFlash(new Set()), FLASH_MS), window.setTimeout(() => setUpdated(null), byStreamer && onUndo ? UNDO_MS : 5000)];
 }, [persona.revision]);
 async function undo() {
  if (!onUndo || undoing) return;
  setUndoing(true); setUndoFailed(false);
  if (ownSave) ownSave.current = persona.revision;
  let result: true | "conflict" | false = false;
  try {result = await onUndo(persona.revision);} catch {result = false;}
  setUndoing(false);
  timers.current.forEach(window.clearTimeout);
  if (result !== true) {
   if (ownSave && ownSave.current === persona.revision) ownSave.current = null;
   setUndoFailed(result === "conflict" ? "conflict" : "error");
   // A network failure can be tried again; keep the button for the rest of the window.
   timers.current = [window.setTimeout(() => setUpdated(null), result === "conflict" ? 5000 : UNDO_MS)];
   return;
  }
  setFlash(new Set()); setUpdated("undone");
  timers.current = [window.setTimeout(() => setUpdated(null), 3000)];
 }

 useEffect(() => {
  if (!drawer) return;
  drawerHead.current?.focus();
  // Esc 只关抽屉，不连带关掉助理面板。
  const onKey = (event: KeyboardEvent) => {if (event.key === "Escape") {event.stopPropagation(); close();}};
  window.addEventListener("keydown", onKey, true);
  return () => window.removeEventListener("keydown", onKey, true);
 }, [drawer]);
 function open(entry: PersonaEntry, title: string, trigger: HTMLElement) {opener.current = trigger; setDrawer({title, entry});}
 function close() {setDrawer(null); const target = opener.current; opener.current = null; if (target?.isConnected) target.focus();}
 const ask = (draft: string, slot?: string) => !onAskAssistant ? onEditSelf() : slot ? onAskAssistant(draft, slot) : onAskAssistant(draft);

 const row = (item: Item, label: string, unsure = false) => {
  const entry = item.entry, refs = entry?.evidence_ids?.length || 0;
  return <li key={item.key} className={`pc-item${entry && flash.has(entry.id) ? " pc-flash" : ""}`}>
   <span className="pc-text">{item.text}{item.note && <small>{item.note}</small>}</span>
   {unsure ? <button type="button" className="pc-link" onClick={() => ask(item.ask || "", item.slot)}>我来说</button>
    : refs > 0 ? <button type="button" className="pc-link" aria-haspopup="dialog" aria-label={`${label}「${item.text.slice(0, 16)}」的依据`} onClick={event => open(entry!, item.text, event.currentTarget)}>依据 <DesignIcon name="right"/></button>
    : entry?.origin === "data" ? <small className="pc-src">数据统计</small>
    : entry?.origin === "streamer" ? <small className="pc-src">你说的</small>
    : entry?.origin === "live_session" ? <small className="pc-src">来自直播</small> : null}
  </li>;
 };
 type Block = {title: string; sub: string; items: Item[]; empty: string; extra?: string; sentence?: string; action?: ReactNode};
 const all: Block[] = [
  {title: group ? "这个厅是什么样" : "我是谁", sub: "", items: blocks.who, empty: "开播陪跑后会慢慢补全"},
  {title: "我擅长什么", sub: "", items: blocks.good, empty: "才艺和拿手玩法还在整理"},
  {title: "谁在看我", sub: "", items: audience ? [] : blocks.fans, empty: "开播陪跑后会慢慢看清", sentence: audience,
   action: fans === "grown" && onReread ? <button type="button" className="pc-link" onClick={onReread}>重新分析</button> : undefined},
  {title: "播伴AI还不确定的", sub: "说给助理听就行", items: blocks.unsure, empty: "", extra: " unsure"},
 ];
 // 没内容的块不占半屏，收成最后一行小字。
 const filled = all.filter(item => item.items.length || item.sentence);
 const waiting = all.filter(item => !item.items.length && !item.sentence && item.empty);
 const block = ({title, sub, items, extra = "", sentence, action}: Block) =>
  <section key={title} className={`pc-block${extra}`} aria-label={title}>
   <h3>{title}{sub && <small>{sub}</small>}</h3>
   {sentence ? <p className="pc-sentence">{sentence}{action && <> {action}</>}</p> : <ul>{items.map(item => row(item, title, extra === " unsure"))}</ul>}
  </section>;

 // D11：状态只说三种（基础版 / 第一版（还在补全）/ 已完成），保存时间跟在后面。
 const stage = portraitStage(persona, running);
 const status = running ? `${stage} · 不影响开播使用` : confirmed ? `${stage} · 已保存${persona.updated_at ? ` ${when(persona.updated_at)}` : ""} · 你随时可以改` : stage;
 const toneInput = !line && !running && !!onSaveTone;
 return <div className="persona-card">
  <section className={`pc-hero${noWorks && !top.length ? " pc-hero-solo" : ""}`} aria-label="人设名片">
   <div className="pc-main">
    <div className="pc-id"><DesignAvatar account={account} size={56}/><div><h2>{account.nickname || "我"}</h2><small>{group ? "多人厅 / 公会账号 · " : ""}{status}</small></div></div>
    {toneInput ? <form className="pc-tone-form" onSubmit={event => {event.preventDefault(); void saveTone();}}>
     <label htmlFor="pc-tone-input">{TONE_MISSING_LINE}</label>
     <input id="pc-tone-input" className="pc-tone-input" value={toneDraft} maxLength={100} disabled={toneSaving} placeholder="比如：爱唱老歌的洛阳姑娘" onChange={event => {setToneDraft(event.target.value); setToneFailed(false);}}/>
     <small className={toneFailed ? "pc-tone-error" : undefined} role={toneFailed ? "alert" : undefined}>{toneSaving ? "正在保存…" : toneFailed ? "这句没保存上，再按一次回车试试。" : "写完按回车就保存，随时可以改。"}</small>
    </form>
     : <p className={`pc-line${tone && flash.has(tone.id) ? " pc-flash" : ""}`}>{line || (running ? "一句话人设正在整理，出来后会显示在这里。" : TONE_MISSING_LINE)}</p>}
    {(tags.length > 0 || onPickStyle) && <div className="pc-tags" aria-label="人设标签">{tags.map(tag => <span key={tag} className={`pc-tag${flash.has(`tag:${tag}`) ? " pc-flash" : ""}`}>{tag}</span>)}
     {onPickStyle && <button type="button" className="pg-addtag" onClick={onPickStyle}><DesignIcon name="edit"/>{styleTags?.length ? "改风格标签" : "选风格标签"}</button>}</div>}
    <div className="pc-actions">
     {onAskAssistant && <button type="button" className="btn btn-primary" onClick={() => onAskAssistant("画像里有地方不准：")}>跟助理说哪里不准</button>}
     <button type="button" className={`btn ${onAskAssistant ? "btn-outline" : "btn-primary"}`} onClick={onEditSelf}>自己改</button>
    </div>
   </div>
   {!(noWorks && !top.length) && <section className="pc-works" aria-label="代表作">
    {top.length ? top.map(work => {
     const cover = work.cover_url && !brokenCovers.has(work.id) ? work.cover_url : "";
     return <button type="button" key={work.id} className={`pc-work${cover ? " has-cover" : ""}`} onClick={() => onOpenWork?.(work.id)} disabled={!onOpenWork} title={work.text}>
      {cover ? <img className="pc-work-cover" src={cover} alt="" loading="lazy" referrerPolicy="no-referrer" onError={() => setBrokenCovers(current => new Set([...current, work.id]))}/> : <span className="pc-work-cover pc-work-cover-empty" aria-hidden="true"><DesignIcon name="play"/></span>}
      <span className="pc-work-text">{work.text?.trim() || "（这条作品没有文案）"}</span>{wan(work.likes) && <b>{wan(work.likes)}</b>}
     </button>;
    }) : <p className="pc-empty pc-works-empty">{worksLoading || running ? "代表作还在读取。" : "还没有可以展示的代表作。"}</p>}
    {top.length > 0 && <p className="pc-works-note">代表作 · 播伴AI就是从这些作品认识你的</p>}
   </section>}
  </section>
  {noWorks && <p className="pc-noworks" role="note">{NO_WORKS_NOTE}</p>}
  {/* 一句话人设留在名片上，详细的放在名片下方的「人设档案」。 */}
  <PersonaDossierCard persona={persona} platform={account.platform} running={running}
   entries={entries.filter(shownOnCard)} askedElsewhere={blocks.unsure.map(item => item.text)} placeAsked={blocks.unsure.some(item => item.key === "where")}
   onEntryEvidence={(entry, title, trigger) => open(entry, title, trigger)}
   onAskAssistant={onAskAssistant}
   onSaveColumn={onSaveDossier && (async (column, values) => {
    // 自己改的这一栏不再提示「已更新 · 撤销」（和名片上写一句话人设一样）。
    if (ownSave) ownSave.current = persona.revision;
    const ok = await onSaveDossier(column, values);
    if (!ok && ownSave && ownSave.current === persona.revision) ownSave.current = null;
    return ok;
   })}
   onEvidence={(item, title, trigger) => open({id: item.id, module: 1, slot: "dossier", value: item.value, evidence_ids: item.evidence_ids, origin: item.streamer ? "streamer" : "model", status: "draft", strength: "hint", column: item.column} as PersonaEntry & {column: DossierEvidence["column"]}, title, trigger)}/>
  {progress && <div className="pc-progress">{progress}</div>}
  {updated && <div className="pc-updated" role="status">
   <DesignIcon name="check"/>
   {updated === "undone" ? <span>已撤销，画像回到刚才那一版。</span>
    : undoFailed === "conflict" ? <span>画像刚刚又改过，这一步撤销不了，可以直接改回去。</span>
    : undoFailed === "error" ? <><span>这次没撤销成功</span><span aria-hidden="true">·</span><button type="button" className="pc-undo" disabled={undoing} onClick={() => void undo()}>{undoing ? "正在撤销…" : "再试一次"}</button></>
    : updated === "undo" ? <><span>已更新</span><span aria-hidden="true">·</span><button type="button" className="pc-undo" disabled={undoing} onClick={() => void undo()}>{undoing ? "正在撤销…" : "撤销"}</button></>
    : <span>画像已更新{flash.size ? "，改过的地方已标出来" : ""}。</span>}
  </div>}
  <div className="pc-four">
   {filled.map(block)}
  </div>
  {waiting.length > 0 && !noWorks && <p className="pc-waiting">还在慢慢看清：{waiting.map(item => item.title).join("、")}。开播陪跑后会自动补全。</p>}
  {drawer && <div className="pc-drawer-backdrop" aria-hidden="true" onClick={close}/>}
  {drawer && <aside className="pc-drawer" role="dialog" aria-modal="false" aria-labelledby="pc-drawer-title">
   <h4 id="pc-drawer-title" ref={drawerHead} tabIndex={-1}>依据 · {drawer.title.length > 18 ? `${drawer.title.slice(0, 18)}…` : drawer.title}</h4>
   <small className="pc-drawer-sub">播伴AI从下面这些材料里得出这一条，不对可以直接改。</small>
   {drawer.entry.slot === "dossier" && !drawer.entry.evidence_ids.length ? <p className="pc-drawer-sub">这一栏是你自己说的，播伴AI重新分析时不会改掉。</p>
    : <PersonaEvidence refs={drawer.entry.evidence_ids} citations={persona.citations || {}}/>}
   {persona.updated_at && <small className="pc-drawer-sub">这版画像整理于 {when(persona.updated_at)}</small>}
   <div className="pc-drawer-actions">
    {/* 人设档案也能跟助理改；没有助理时档案改不了，不给按钮。 */}
    {drawer.entry.slot === "dossier" ? onAskAssistant && <button type="button" className="btn btn-primary" onClick={() => {
     const column = (drawer.entry as PersonaEntry & {column: DossierEvidence["column"]}).column;
     close();
     onAskAssistant(`人设档案「${DOSSIER_TITLES[column]}」不准，应该是：`, `dossier:${column}`);
    }}>跟助理说哪里不准</button>
     : <button type="button" className="btn btn-primary" onClick={() => {const text = drawer.title; close(); ask(`「${text}」这条不准，应该是：`);}}>这条不准，改一下</button>}
    <button type="button" className="btn btn-outline" onClick={close}>关闭</button>
   </div>
  </aside>}
 </div>;
}

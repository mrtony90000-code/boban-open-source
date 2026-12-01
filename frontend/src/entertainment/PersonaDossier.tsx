/* 一句话人设留在名片上，
   名片下方的「人设档案」做成一份分析报告——顶部一条「分析一下面前这个主播」的扫描过程，下面一栏一栏：
   账号基础 / 赛道定位 / 核心标签 / 粉丝画像 / 粉丝运营 / 说话方式 / 人设评测 / 还不知道的。
   - 全部来自现有画像：数字由程序统计（数据源资料、数据源资料、授权数据），没读到就如实说没读到。
   - 文字栏由播伴AI根据读过的作品和评论整理，每条带「依据」；没依据的栏进「还不知道的」，不编。
   - 「重放分析」只放动画，不重新分析、不发任何请求。
   - 能跟助理改（每栏依据抽屉里），也能自己改（每栏「改」，整栏存成你说的）。
   - 手机上默认折叠成一行摘要；旧画像没有档案时显示「补全分析后生成」，不报错。 */
import {useEffect, useRef, useState} from "react";
import {audienceState, FEW_FANS_TEXT, GROWN_FANS_TEXT, KS_AUDIENCE_NOTE} from "./AudiencePanel";
import {DesignIcon} from "./design";
import {tagsOf, type DossierClaim, type DossierNumber, type Persona, type PersonaDossier, type PersonaEntry} from "./profile-draft";
import {VENDOR_PATTERN, publicDataWording} from "./publicWording";

const PHONE = "(max-width: 760px)";
const isPhone = () => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(PHONE).matches;
const reducedMotion = () => typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

type Words = PersonaDossier["words"];
type Column = keyof Words;
export type DossierEvidence = {id: string; value: string; evidence_ids: string[]; column: Column; streamer: boolean};
/** 栏名（依据抽屉、助理提示里用）。 */
export const DOSSIER_TITLES: Record<Column, string> = {track: "赛道定位", looks: "外形气质", temperament: "性格调性", content_forms: "内容形式", fan_ops: "私域沉淀", review: "人设评测", pitch: "适配话术", pk_style: "PK 风格"};
/** 后端写进 unknowns 的说明句不是要问主播的问题（名片「还不确定」和档案「还不知道的」同一条规则）。 */
export const NOTE_UNKNOWN = /^这是多人厅|主页只有|主页还没有公开作品|几乎没有口播|没有整理出来|稍后重新分析|分歧雷区|尚缺已核实|运营目标|当前目标|沿用本任务/;
/** 问城市、口音的话：名片已经在问「你在哪个城市」时不再重复（名片同一条规则）。 */
export const PLACE_UNKNOWN = /城市|哪里人|所在地|在哪|口音/;
const said = (rows: DossierClaim[]) => rows.some(row => row.origin === "streamer");
/** 自己改一栏：后端 DossierEdit 的上限（每栏 1–6 条、每条 ≤200 字）。 */
const MAX_LINES = 6, MAX_CHARS = 200;

/** 12000 → 1.2万；1234 → 1,234。 */
export function countText(value: DossierNumber["value"] | undefined) {
 if (typeof value !== "number" || !Number.isFinite(value) || value < 0) return "";
 // 先按要显示的位数取整再选单位：99,999,999 是「1亿」，不是「10000万」。
 const wan = Number((value / 10_000).toFixed(value >= 1_000_000 ? 0 : 1));
 if (wan >= 10_000) return `${(value / 100_000_000).toFixed(1).replace(/\.0$/, "")}亿`;
 if (value >= 10_000) return `${String(wan).replace(/\.0$/, "")}万`;
 return Math.round(value).toLocaleString("zh-CN");
}
const pct = (share: number) => `${Math.round(share * 100)}%`;
const num = (value: unknown) => typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
const clean = (text: unknown) => {
 const value = typeof text === "string" ? publicDataWording(text.trim()) : "";
 return value && !VENDOR_PATTERN.test(value) ? value : "";
};

/** 存下来的文字栏：去空、去重；万一混进服务商名字，这条不显示（前端不露服务商）。 */
function claims(dossier: PersonaDossier | undefined, column: Column): DossierClaim[] {
 const rows = dossier?.words?.[column];
 if (!Array.isArray(rows)) return [];
 const seen = new Set<string>();
 return rows.filter(row => {
  if (!row || typeof row.value !== "string" || !row.value.trim() || VENDOR_PATTERN.test(row.value)) return false;
  const key = row.value.trim();
  return !seen.has(key) && !!seen.add(key);
 });
}

/** 一行摘要（手机折叠时露出来）：赛道 · 粉丝 · 获赞。 */
export function dossierPeek(dossier?: PersonaDossier) {
 if (!dossier) return "补全分析后生成";
 const track = claims(dossier, "track")[0];
 const fans = countText(dossier.basics?.followers?.value);
 const likes = countText(dossier.basics?.total_likes?.value);
 return [track && publicDataWording(track.value), fans && `粉丝 ${fans}`, likes && `获赞 ${likes}`].filter(Boolean).join(" · ") || "展开看分析";
}

type Row = {name: string; share: number};
/** 粉丝分布的前几项（程序统计，按占比排）。 */
function topRows(persona: Persona, dimension: string, n = 3): Row[] {
 const rows = persona.audience_panel?.distributions?.[dimension]?.rows;
 if (!Array.isArray(rows)) return [];
 return rows.filter((row: any) => typeof row?.name === "string" && row.name && typeof row.share === "number" && row.share > 0 && row.share <= 1 && !/未分类/.test(row.name))
  .sort((a: Row, b: Row) => b.share - a.share).slice(0, n).map((row: Row) => ({name: clean(row.name), share: row.share})).filter((row: Row) => row.name);
}
const AGE_WORDS: Record<string, string> = {"<18": "18 岁以下", "18-23": "18–23 岁", "24-30": "24–30 岁", "31-40": "31–40 岁", "41-50": "41–50 岁", "50-": "50 岁以上", "50+": "50 岁以上", ">50": "50 岁以上"};
const ageWord = (name: string) => AGE_WORDS[name.replace(/\s|岁/g, "")] || name;

/** 分析过程：只列真读到的（数字来自画像的读取统计）。 */
export function scanSteps(persona: Persona, platform?: string) {
 const c = persona.coverage || {};
 // 主页作品总数：和「账号基础」同一个数（近 7 天统计里的总数优先，没有再用读取时看到的）。
 const works = num(c.works), declared = num(persona.audience_panel?.growth?.works_total) ?? num(c.declared_works), comments = num(c.comments), replies = num(c.replies), media = num(c.media_done);
 const steps = [platform === "kuaishou" ? "读主页资料和数据源资料" : "读主页资料和数据源资料"];
 if (works) steps.push(`读作品 ${works.toLocaleString("zh-CN")} 条${declared && declared > works ? `（主页共 ${declared.toLocaleString("zh-CN")} 条）` : ""}`);
 if (comments) steps.push(`读评论 ${comments.toLocaleString("zh-CN")} 条${replies ? `、楼中回复 ${replies.toLocaleString("zh-CN")} 条` : ""}`);
 if (media) steps.push(`看代表作 ${media} 条的声音和画面`);
 if (Object.keys(persona.audience_panel?.distributions || {}).length && audienceState(persona.audience_panel, persona.dossier?.basics?.followers?.value) === "ok") steps.push("对照粉丝画像");
 steps.push("整理成人设档案");
 return steps;
}

type Props = {
 persona: Persona;
 platform?: string;
 running?: boolean;
 /** 名片上正在用的条目（已套用未保存的修改、已去掉不上名片的弱推测）；说话方式、粉丝运营从这里取。 */
 entries?: PersonaEntry[];
 /** 名片「播伴AI还不确定的」已经问了的话，这里不再重复。 */
 askedElsewhere?: string[];
 /** 名片已经在问「你在哪个城市、说哪里话」：城市、口音类的拿不准也算在下面问了。 */
 placeAsked?: boolean;
 /** 打开「依据」抽屉（和名片其它条目同一个抽屉）。 */
 onEvidence: (item: DossierEvidence, title: string, trigger: HTMLElement) => void;
 /** 画像条目（说话方式、回复习惯）的依据：走名片同一个条目抽屉（「这条不准，改一下」）。 */
 onEntryEvidence?: (entry: PersonaEntry, title: string, trigger: HTMLElement) => void;
 /** 跟助理说档案哪里不准（没有助理时不传）。 */
 onAskAssistant?: (draft: string, slot?: string) => void;
 /** 自己改一栏：整栏换成主播写的，成功返回 true（没有可保存的入口时不传）。 */
 onSaveColumn?: (column: Column, values: string[]) => Promise<boolean>;
};

export function PersonaDossierCard({persona, platform, running = false, entries, askedElsewhere = [], placeAsked = false, onEvidence, onEntryEvidence, onAskAssistant, onSaveColumn}: Props) {
 const [open, setOpen] = useState(() => !isPhone());
 // 窗口从电脑宽度缩到手机宽度（或反过来）时跟着收起 / 展开；主播自己点过就不再自动改。
 const [touched, setTouched] = useState(false);
 useEffect(() => {
  if (touched || typeof window.matchMedia !== "function") return;
  const list = window.matchMedia(PHONE), changed = () => setOpen(!list.matches);
  list.addEventListener?.("change", changed);
  return () => list.removeEventListener?.("change", changed);
 }, [touched]);
 // 「重放分析」：只放一遍扫描动画，不重新分析、不发请求。
 const [replay, setReplay] = useState<{step: number; section: number; quick: boolean} | null>(null);
 const cardRef = useRef<HTMLDetailsElement>(null);
 // 关掉编辑框后把焦点还给这一栏的「改」（键盘用户不丢位置）。
 const [refocus, setRefocus] = useState<Column | null>(null);
 const timers = useRef<number[]>([]);
 useEffect(() => () => timers.current.forEach(window.clearTimeout), []);
 // 自己改：正在改哪一栏、草稿、保存状态。
 const [editing, setEditing] = useState<Column | null>(null);
 const [draft, setDraft] = useState(""), [saving, setSaving] = useState(false), [saveError, setSaveError] = useState("");
 useEffect(() => {
  if (editing || !refocus) return;
  cardRef.current?.querySelector<HTMLButtonElement>(`[data-edit="${refocus}"]`)?.focus();
  setRefocus(null);
 }, [editing, refocus]);
 const closeEditor = (column: Column) => {setEditing(null); setSaveError(""); setRefocus(column);};

 const dossier = persona.dossier && typeof persona.dossier === "object" ? persona.dossier : undefined;
 const kuaishou = platform === "kuaishou";
 const source = kuaishou ? "数据源资料" : "数据源资料";
 const words = dossier?.ai_status === "complete" || dossier?.ai_status === "inherited" || dossier?.ai_status === "empty";
 const waitingWords = running ? "正在整理，整理完自动显示" : dossier?.ai_status === "skipped" ? "主页发了作品、陪跑几场后补上" : "补全分析后生成";
 const steps = scanSteps(persona, platform);
 const live = Array.isArray(entries) ? entries : [];

 function startReplay() {
  if (replay) return;
  timers.current.forEach(window.clearTimeout);
  const quick = reducedMotion(), stepMs = quick ? 40 : 380, sectionMs = quick ? 20 : 220;
  setReplay({step: 0, section: 0, quick});
  timers.current = [
   ...steps.map((_, i) => window.setTimeout(() => setReplay(now => now && {...now, step: i + 1}), (i + 1) * stepMs)),
   ...Array.from({length: 8}, (_, i) => window.setTimeout(() => setReplay(now => now && {...now, section: i + 1}), steps.length * stepMs + (i + 1) * sectionMs)),
   window.setTimeout(() => setReplay(null), steps.length * stepMs + 9 * sectionMs + 400),
  ];
 }
 // 减少动态效果时只走步骤，不把各栏变暗再扫出来。
 const sectionClass = (index: number) => `ds-row${replay && !replay.quick ? replay.section > index ? " ds-scan" : " ds-wait" : ""}`;

 // 有依据给「依据 ›」；主播自己说的给「你说的 ›」（同一个抽屉里能再找助理改）。
 const evidence = (column: Column, index: number, claim: DossierClaim, label: string) => {
  const refs = Array.isArray(claim.evidence_ids) ? claim.evidence_ids : [];
  const own = claim.origin === "streamer";
  if (!refs.length && !own) return null;
  return <button type="button" className="pc-link ds-ev" aria-haspopup="dialog" aria-label={`${label}「${claim.value.slice(0, 16)}」${own ? "是你说的，可以再改" : "的依据"}`}
   onClick={event => onEvidence({id: `dossier-${column}-${index}`, value: claim.value, evidence_ids: refs, column, streamer: own}, claim.value, event.currentTarget)}>{own ? "你说的" : "依据"} <DesignIcon name="right"/></button>;
 };
 // 自己改：每栏一个「改」，打开一个文本框，一行一条，整栏存成你说的。
 const editButton = (column: Column, label: string) => onSaveColumn && editing !== column &&
  <button type="button" className="pc-link ds-edit" data-edit={column} aria-label={`自己改「${label}」`} onClick={() => {
   setEditing(column); setSaveError("");
   setDraft(claims(dossier, column).map(row => publicDataWording(row.value)).join("\n"));
  }}><DesignIcon name="edit"/>改</button>;
 async function saveColumn(column: Column) {
  const values = [...new Set(draft.split(/\n/).map(line => line.trim()).filter(Boolean))];
  if (!values.length) {setSaveError("至少写一条；不想要这一栏可以跟助理说。"); return;}
  if (values.length > MAX_LINES) {setSaveError(`一栏最多 ${MAX_LINES} 条，请合并几条。`); return;}
  if (values.some(value => value.length > MAX_CHARS)) {setSaveError(`每条最多 ${MAX_CHARS} 个字，请写短一点。`); return;}
  if (saving) return;
  if (!onSaveColumn) {setSaveError("上面还有没保存的修改，先保存或放弃，再来改这一栏。"); return;}
  setSaving(true); setSaveError("");
  let ok = false;
  try {ok = await onSaveColumn(column, values);} catch {ok = false;}
  setSaving(false);
  if (ok) closeEditor(column); else setSaveError("这一栏没保存上，再点一次「保存」试试。");
 }
 const editor = (column: Column, label: string) => editing === column && <form className="ds-editor" onSubmit={event => {event.preventDefault(); void saveColumn(column);}}>
  <label htmlFor={`ds-edit-${column}`}>{label}：一行写一条，保存后这一栏换成你写的</label>
  <textarea id={`ds-edit-${column}`} value={draft} rows={Math.min(6, Math.max(2, draft.split("\n").length))} maxLength={1300} disabled={saving} autoFocus onChange={event => {setDraft(event.target.value); setSaveError("");}}/>
  {saveError && <small className="ds-editor-error" role="alert">{saveError}</small>}
  <span className="ds-editor-actions">
   <button type="submit" className="btn btn-primary btn-sm" disabled={saving}>{saving ? "正在保存…" : "保存"}</button>
   <button type="button" className="btn btn-outline btn-sm" disabled={saving} onClick={() => closeEditor(column)}>取消</button>
  </span>
 </form>;

 // 主播改过的栏，即使这版文字还没整理出来也照常显示。
 const shown = (column: Column) => words || said(claims(dossier, column));
 const unsure = (text = "还不确定") => <span className="ds-unsure">{text}</span>;
 /** 一组短词（外形气质、性格调性、内容形式）：词做成小标签，依据看第一条（其余在同一抽屉里合并）。 */
 const chips = (column: Column, label: string, tone = "") => {
  const rows = claims(dossier, column);
  if (!shown(column)) return <div className="ds-sub"><em>{label}</em>{unsure(waitingWords)}</div>;
  const refs = [...new Set(rows.flatMap(row => Array.isArray(row.evidence_ids) ? row.evidence_ids : []))];
  const merged: DossierClaim = {value: rows.map(row => publicDataWording(row.value)).join("、"), evidence_ids: refs, ...(said(rows) ? {origin: "streamer" as const} : {})};
  return <>
   <div className="ds-sub">
    <em>{label}</em>
    {rows.length ? <span className="ds-chips">{rows.map(row => <span key={row.value} className={`ds-chip${tone}`}>{publicDataWording(row.value)}</span>)}</span> : unsure()}
    <span className="ds-acts">{rows.length > 0 && evidence(column, 0, merged, label)}{editButton(column, label)}</span>
   </div>
   {editor(column, label)}
  </>;
 };
 const lines = (column: Column, label: string, quote = false, empty = "还不确定") => {
  const rows = claims(dossier, column);
  if (!shown(column)) return <div className="ds-sub"><em>{label}</em>{unsure(waitingWords)}</div>;
  if (!rows.length) return <><div className="ds-sub"><em>{label}</em>{unsure(empty)}<span className="ds-acts">{editButton(column, DOSSIER_TITLES[column])}</span></div>{editor(column, DOSSIER_TITLES[column])}</>;
  return <>{rows.map((row, index) => <div key={`${column}-${index}`} className="ds-sub">
   <em>{index === 0 ? label : ""}</em>
   <span className={quote ? "ds-quote" : column === "review" ? "ds-verdict" : undefined}>{quote ? `「${publicDataWording(row.value).replace(/^[「“"]+|[」”"]+$/g, "")}」` /* term-scan:allow 去首尾引号，不上页面 */ : publicDataWording(row.value)}</span>
   <span className="ds-acts">{evidence(column, index, row, label)}{index === 0 && editButton(column, DOSSIER_TITLES[column])}</span>
  </div>)}{editor(column, DOSSIER_TITLES[column])}</>;
 };
 const fact = (label: string, value: string, muted = false, extra = "") =>
  <div className={`ds-fact${muted ? " is-muted" : ""}`}><small>{label}</small><b>{value}</b>{extra && <em>{extra}</em>}</div>;
 const bar = (label: string, share: number, key = label) =>
  <div key={key} className="ds-bar"><span>{label}</span><span className="ds-bar-t" aria-hidden="true"><i style={{width: `${Math.max(2, Math.min(100, share * 100))}%`}}/></span><span className="ds-bar-n">{pct(share)}</span></div>;

 const basics = dossier?.basics;
 const fanclub = dossier?.fan_ops?.fanclub_new;
 const fanclubText = typeof fanclub?.value === "number"
  ? `${fanclub.sessions ? `授权数据里 ${fanclub.sessions} 场直播` : "直播里"}新加 ${countText(fanclub.value)} 人`
  : fanclub?.connected ? "授权数据里没有这一项" : platform === "douyin" ? "连上账号后自动统计" : "还没读到";
 const track = claims(dossier, "track")[0];
 // 赛道的内容方向（程序给的标签和分数）。
 const directions = tagsOf(persona, "content_interest").filter(row => row?.tag && typeof row.score === "number" && !VENDOR_PATTERN.test(row.tag)).slice(0, 5);
 const growth = persona.audience_panel?.growth || {};
 const newFans = num(growth.new_fans), growthDays = num(growth.days) || 7;
 const worksTotal = num(growth.works_total) ?? num(persona.coverage?.declared_works);

 // 粉丝画像：只用程序统计的分布；粉丝太少不下结论。
 const fansState = audienceState(persona.audience_panel, basics?.followers?.value);
 const gender = topRows(persona, "gender", 2), ages = topRows(persona, "age"), crowd = topRows(persona, "crowd");
 const provinces = topRows(persona, "province", 3), city = topRows(persona, "city", 1)[0];
 const needs = tagsOf(persona, "fan_needs").map(row => clean(row?.tag)).filter(Boolean).slice(0, 3);
 const male = gender.find(row => /男/.test(row.name)), female = gender.find(row => /女/.test(row.name));
 const hasAudience = fansState === "ok" && (gender.length + ages.length + crowd.length + provinces.length) > 0;

 // 说话方式、粉丝运营里的回复习惯：画像里已有的条目（名片同一份，已套用未保存的修改）。
 const pick = (slot: string, n: number) => live.filter(entry => entry.slot === slot && entry.status !== "rejected").map(entry => ({entry, text: clean(entry.value)})).filter(item => item.text).slice(0, n);
 const speech = pick("speech_do", 3), phrases = pick("catchphrase", 3), replyRate = pick("reply_rate", 1)[0], replyLikes = pick("reply_preference", 2);
 const entryEv = (entry: PersonaEntry, label: string, text: string) => entry.evidence_ids?.length
  ? <button type="button" className="pc-link ds-ev" aria-haspopup="dialog" aria-label={`${label}「${text.slice(0, 16)}」的依据`} onClick={event => onEntryEvidence?.(entry, text, event.currentTarget)} disabled={!onEntryEvidence}>依据 <DesignIcon name="right"/></button>
  : entry.origin === "data" ? <small className="pc-src">数据统计</small> : entry.origin === "streamer" ? <small className="pc-src">你说的</small> : null;

 // 还不知道的：没依据、没读到的栏，加上画像里记下的「还看不出来」（名片已问的不重复）。
 const gaps: string[] = [];
 if (words) {
  const empty = (["looks", "temperament", "content_forms"] as Column[]).filter(column => !claims(dossier, column).length).map(column => DOSSIER_TITLES[column]);
  if (!track) empty.unshift("赛道定位");
  if (empty.length) gaps.push(`${empty.join("、")}：作品里还看不出来`);
 }
 if (!running && !speech.length && !phrases.length) gaps.push("说话方式：口播和回复还太少，陪跑几场后补上");
 if (fansState === "ok" && !hasAudience) gaps.push(kuaishou ? "粉丝画像：快手没有公开的粉丝统计" : "粉丝画像：这次没读到平台的粉丝统计");
 const asked = new Set(askedElsewhere);
 let below = 0;
 for (const text of persona.unknowns || []) {
  const value = clean(text);
  if (!value || NOTE_UNKNOWN.test(value) || gaps.includes(value)) continue;
  if (asked.has(value) || (placeAsked && PLACE_UNKNOWN.test(value))) below += 1; else gaps.push(value);
 }
 // 名片「播伴AI还不确定的」已经在问的（带「我来说」），这里只说一句在哪，不重复列。
 const belowNote = askedElsewhere.length ? `${below ? `另外 ${below} 件` : "还有几件"}拿不准的在下面「播伴AI还不确定的」里，说给助理听就行。` : "";

 return <details ref={cardRef} className="ds-card" aria-label="人设档案" open={open} onToggle={event => {
  const next = (event.currentTarget as HTMLDetailsElement).open;
  if (next !== open) {setOpen(next); setTouched(true);}
 }}>
  <summary aria-label={`人设档案，${open ? "点一下收起" : "点一下展开"}`}>
   <h3>人设档案</h3><small className="ds-hint">播伴AI的分析报告</small>
   <span className="ds-toggle">{open ? "收起" : "展开"}</span>
   {!open && <span className="ds-peek">{dossierPeek(dossier)}</span>}
  </summary>
  {!dossier ? <div className="ds-pending" role="note">
   <b>{running ? "人设档案正在整理" : "人设档案还没生成"}</b>
   <p>{running ? "画像整理完会自动生成，不影响开播使用。" : "这版画像是之前做的，补全分析后生成，不影响开播使用。"}</p>
  </div> : <div className="ds-body">
   <div className="ds-console" role="group" aria-label="分析过程">
    <div className="ds-cmd"><span aria-hidden="true">›</span><b>分析一下面前这个主播</b>
     <button type="button" className="ds-replay" onClick={startReplay} aria-disabled={!!replay}>{replay ? "分析中…" : "重放分析"}</button>
    </div>
    <ol className="ds-steps">
     {steps.map((step, index) => {
      const state = replay ? replay.step > index ? "done" : replay.step === index ? "run" : "todo" : running && index === steps.length - 1 ? "run" : "done";
      return <li key={step} className={`is-${state}`}>{step}{running && !replay && index === steps.length - 1 ? "（进行中）" : ""}</li>;
     })}
    </ol>
    <div className="ds-meter" aria-hidden="true"><i style={{width: replay ? `${Math.round(replay.step / steps.length * 100)}%` : "100%"}}/></div>
    {(onAskAssistant || onSaveColumn) && <div className="ds-console-acts">
     {onAskAssistant && <button type="button" className="ds-console-btn" aria-label="跟助理说人设档案哪里不准" onClick={() => onAskAssistant("人设档案里有地方不准：")}>跟助理说哪里不准</button>}
     {onSaveColumn && <span className="ds-console-tip">每栏右边的「改」可以自己改</span>}
    </div>}
   </div>

   <section className={sectionClass(0)} aria-label="账号基础">
    <h4>账号基础</h4>
    <div>
     <div className="ds-facts">
      {fact("昵称", typeof basics?.nickname?.value === "string" && basics.nickname.value ? basics.nickname.value : "没读到", !basics?.nickname?.value)}
      {fact("粉丝", countText(basics?.followers?.value) || "没读到", !countText(basics?.followers?.value))}
      {fact("IP 属地", typeof basics?.ip_location?.value === "string" && basics.ip_location.value ? basics.ip_location.value : "没读到", !basics?.ip_location?.value, city && hasAudience && !kuaishou ? `粉丝最多在${city.name}` : "")}
      {fact("总获赞", countText(basics?.total_likes?.value) || "没读到", !countText(basics?.total_likes?.value))}
      {newFans !== null && fact(`近 ${growthDays} 天`, `+${countText(newFans) || 0}`, false, "粉")}
     </div>
     <small className="ds-src">按{source}统计{worksTotal ? ` · 主页 ${worksTotal.toLocaleString("zh-CN")} 条作品` : ""}</small>
    </div>
   </section>
   <section className={sectionClass(1)} aria-label="赛道定位">
    <h4>赛道定位</h4>
    <div>
     {shown("track") && track ? <div className="ds-sub ds-track"><span>{publicDataWording(track.value)}</span><span className="ds-acts">{evidence("track", 0, track, "赛道定位")}{editButton("track", "赛道定位")}</span></div>
      : <div className="ds-sub ds-track">{unsure(shown("track") ? "还不确定" : waitingWords)}<span className="ds-acts">{shown("track") && editButton("track", "赛道定位")}</span></div>}
     {editor("track", "赛道定位")}
     {directions.length > 0 && <div className="ds-bars" role="group" aria-label="内容方向">
      {directions.map(row => <div key={row.tag} className="ds-bar"><span>{publicDataWording(row.tag)}</span><span className="ds-bar-t" aria-hidden="true"><i style={{width: `${Math.max(2, Math.min(100, row.score!))}%`}}/></span><span className="ds-bar-n">{row.score}</span></div>)}
      <small className="ds-src">内容方向的吻合度（0–100），按作品分类、文案和评论统计</small>
     </div>}
    </div>
   </section>
   <section className={sectionClass(2)} aria-label="核心标签">
    <h4>核心标签</h4>
    <div>
     {chips("looks", "外形气质")}
     {chips("temperament", "性格调性", " is-warm")}
     {chips("content_forms", "内容形式")}
    </div>
   </section>
   <section className={sectionClass(3)} aria-label="粉丝画像">
    <h4>粉丝画像</h4>
    <div>
     {fansState === "few" ? <p className="ds-unsure">{FEW_FANS_TEXT}</p>
      : fansState === "grown" ? <p className="ds-unsure">{GROWN_FANS_TEXT}</p>
      : !hasAudience ? unsure(kuaishou ? "快手没有公开的粉丝统计，陪跑几场后按直播间观众补上" : "这次没读到平台的粉丝统计")
      : <>
       {male && female && <div className="ds-gender">
        {/* 两段按男女合计的比例画（有「未知」时不把它算给女粉），文字放在条下面，极端比例也不被截断。 */}
        <div className="ds-split" role="img" aria-label={`粉丝性别：${male.name} ${pct(male.share)}，${female.name} ${pct(female.share)}`}>
         <span className="is-a" style={{flexBasis: `${male.share / (male.share + female.share) * 100}%`}}/><span className="is-b" style={{flexBasis: `${female.share / (male.share + female.share) * 100}%`}}/>
        </div>
        <small className="ds-split-legend" aria-hidden="true"><b className="is-a">{male.name} {pct(male.share)}</b><b className="is-b">{female.name} {pct(female.share)}</b></small>
       </div>}
       {/* 只有一个性别的分布画不成两段条，照实写一行。 */}
       {!(male && female) && gender.length > 0 && <div className="ds-sub"><em>性别</em><span>{gender.map(row => `${row.name} ${pct(row.share)}`).join("、")}</span></div>}
       <div className="ds-cols">
        {ages.length > 0 && <div><small className="ds-cap">年龄</small><div className="ds-bars">{ages.map(row => bar(ageWord(row.name), row.share))}</div></div>}
        {crowd.length > 0 && <div><small className="ds-cap">人群</small><div className="ds-bars">{crowd.map(row => bar(row.name, row.share))}</div></div>}
       </div>
       {provinces.length > 0 && <div className="ds-sub"><em>地区</em><span>{provinces.map(row => `${row.name} ${pct(row.share)}`).join("、")}{city ? `；城市里${city.name}最多（${pct(city.share)}）` : ""}</span></div>}
       {needs.length > 0 && <div className="ds-sub"><em>来看什么</em><span className="ds-chips">{needs.map(need => <span key={need} className="ds-chip is-warm">{need}</span>)}</span></div>}
       <small className="ds-src">{kuaishou ? KS_AUDIENCE_NOTE : `平台汇总的粉丝统计（${source}），不等于直播间观众`}</small>
      </>}
    </div>
   </section>
   <section className={sectionClass(4)} aria-label="粉丝运营">
    <h4>粉丝运营</h4>
    <div>
     <div className="ds-facts">
      {fact("专属会员（粉丝团）", fanclubText, typeof fanclub?.value !== "number")}
      {fact("粉丝群", "公开资料里没有，可以告诉助理", true)}
     </div>
     {typeof fanclub?.value === "number" && <small className="ds-src">粉丝团按你授权的账号数据统计</small>}
     {lines("fan_ops", "私域沉淀")}
     {replyRate && <div className="ds-sub"><em>评论回复</em><span>{replyRate.text}</span><span className="ds-acts">{entryEv(replyRate.entry, "评论回复", replyRate.text)}</span></div>}
     {replyLikes.map((item, index) => <div key={item.entry.id} className="ds-sub"><em>{index === 0 ? "爱回什么" : ""}</em><span>{item.text}</span><span className="ds-acts">{entryEv(item.entry, "爱回什么", item.text)}</span></div>)}
    </div>
   </section>
   <section className={sectionClass(5)} aria-label="说话方式">
    <h4>说话方式</h4>
    <div>
     {!speech.length && !phrases.length ? unsure(running ? "正在整理，整理完自动显示" : "口播和回复还太少，陪跑几场后补上")
      : <>
       {speech.map((item, index) => <div key={item.entry.id} className="ds-sub"><em>{index === 0 ? "说话要点" : ""}</em><span>{item.text}</span><span className="ds-acts">{entryEv(item.entry, "说话要点", item.text)}</span></div>)}
       {phrases.length > 0 && <div className="ds-sub"><em>口头禅</em><span className="ds-chips">{phrases.map(item => <span key={item.entry.id} className="ds-chip">{item.text.replace(/^[「“"]+|[」”"]+$/g, "") /* term-scan:allow 去首尾引号，不上页面 */}</span>)}</span><span className="ds-acts">{entryEv(phrases[0].entry, "口头禅", phrases[0].text)}</span></div>}
      </>}
    </div>
   </section>
   <section className={sectionClass(6)} aria-label="人设评测">
    <h4>人设评测</h4>
    <div>
     {lines("review", "评价")}
     {lines("pitch", "适配话术", true)}
     {lines("pk_style", "PK 风格", false, "作品和评论里没看到 PK，陪跑几场后补上")}
    </div>
   </section>
   <section className={sectionClass(7)} aria-label="还不知道的">
    <h4>还不知道的</h4>
    <div>
     {gaps.length > 0 && <ul className="ds-gaps">{gaps.slice(0, 6).map(text => <li key={text}>{text}</li>)}</ul>}
     {belowNote ? <p className="ds-unsure">{belowNote}</p> : !gaps.length && <p className="ds-unsure">目前读到的材料都用上了，开播陪跑后会继续补全。</p>}
    </div>
   </section>
   <p className="ds-foot">数字按公开数据和你授权的数据统计；标签和评测由播伴AI根据读过的作品和评论整理，点「依据」看原文，没依据的不写，放进「还不知道的」；你改过的标「你说的」。</p>
  </div>}
 </details>;
}

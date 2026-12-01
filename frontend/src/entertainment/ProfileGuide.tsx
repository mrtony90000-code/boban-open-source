/* 资料不足时，画像页上播伴AI主动问几个关键问题。
   第 1 步点风格标签，接着最多 4 道题（只问还空着的），最后给两句人设草稿；每题都能点选、自己写或跳过。
   保存走现有的画像保存（PUT persona：operations + tag_overrides），和「我来说」「自己改」同一条路，
   写进去标「你的补充」；保存后名片下照常出「已更新 · 撤销」。
   题目、阈值和标签库都由后端 profile_guide 下发（persona/guided.py、知识库 _后台/风格标签.json）。 */
import {useMemo, useState} from "react";
import {DesignIcon} from "./design";

export type GuideQuestion = {key: string; title: string; why: string; slot: string; slot_title: string; module: number; prefix: string; options: string[]; multi: number; skip: string; placeholder: string};
export type GuideStyle = {field: string; limit: number; groups: {key: string; title: string; hint: string; tags: string[]}[]};
export type ProfileGuideView = {needed: boolean; reasons: string[]; open_steps: string[]; tone_open: boolean; tone_max: number; questions: GuideQuestion[]; style: GuideStyle};
export type GuidePatch = {operations: {op: "add"; module: number; slot: string; value: string}[]; tags?: string[]};

export function isGuideView(value: any): value is ProfileGuideView {
 return !!value && typeof value === "object" && Array.isArray(value.open_steps) && Array.isArray(value.questions) && !!value.style && Array.isArray(value.style.groups);
}

/** 两句人设草稿：定位＋风格＋招牌内容。只是草稿，主播改完保存才算她自己的话。 */
export function draftTone(view: ProfileGuideView, tags: string[], answers: Record<string, string[]>) {
 // 什么都没答就不拟：不把一句空泛的话记成主播自己说的。
 if (!tags.length && !Object.values(answers).some(list => list.length)) return "";
 const contentTags = new Set(view.style.groups.find(group => group.key === "content")?.tags || []);
 const style = tags.filter(tag => !contentTags.has(tag)).slice(0, 2).join("又") || "真实";
 const content = (answers.content || []).join("、") || tags.filter(tag => contentTags.has(tag)).slice(0, 2).join("、") || "聊天";
 const audience = (answers.audience || [])[0];
 const signature = (answers.signature || [])[0];
 const first = `${style}的${content}主播${audience ? `，陪${audience.replace("居多", "")}放松` : ""}。`;
 const second = signature ? `招牌节目是${signature}，来了就能点、能聊。` : "来了就能点、能聊，越聊越熟。";
 return (first + second).slice(0, view.tone_max || 100);
}

/** 主播的回答 → 画像保存用的条目和标签。没答（跳过）的题什么都不写。 */
export function guidePatch(view: ProfileGuideView, steps: string[], tags: string[], answers: Record<string, string[]>, tone: string, currentTags: string[] = []): GuidePatch {
 const operations: GuidePatch["operations"] = [];
 for (const question of view.questions) {
  const picked = (answers[question.key] || []).map(item => item.trim()).filter(Boolean);
  if (!steps.includes(question.key) || !picked.length) continue;
  operations.push({op: "add", module: question.module, slot: question.slot, value: `${question.prefix}${picked.join("、")}`.slice(0, 600)});
 }
 const line = tone.trim();
 if (line && view.tone_open) operations.push({op: "add", module: 1, slot: "tone", value: line.slice(0, view.tone_max || 100)});
 // 标签有变化才写；只点标签时可以全部取消（清空风格标签）。
 const changed = tags.length !== currentTags.length || tags.some((tag, i) => tag !== currentTags[i]);
 return {operations, ...(steps.includes("style") && changed && (tags.length || currentTags.length) ? {tags} : {})};
}

export function ProfileGuide({view, mode, currentTags = [], connectable, onSave, onLater, onConnect}: {
 view: ProfileGuideView;
 /** full：资料不足时的完整引导；tags：资料够时只点风格标签。 */
 mode: "full" | "tags";
 currentTags?: string[];
 connectable: boolean;
 onSave: (patch: GuidePatch) => Promise<boolean>;
 onLater: () => void;
 onConnect?: () => void;
}) {
 // 步骤在打开时定下来：保存前画像被别处补上一栏，也不会让题目在答题中途消失。
 const steps = useMemo(() => {
  if (mode === "tags") return ["style"];
  const open = view.open_steps.filter(step => step === "style" || view.questions.some(q => q.key === step));
  return [...open, "tone"];  // the last page: 两句人设 draft, or 「看一眼就保存」 when one exists
 }, []); // eslint-disable-line react-hooks/exhaustive-deps
 const total = steps.length;
 const [index, setIndex] = useState(0);
 const [tags, setTags] = useState<string[]>(currentTags);
 const [answers, setAnswers] = useState<Record<string, string[]>>({});
 const [own, setOwn] = useState<Record<string, string>>({});
 const [tone, setTone] = useState("");
 const [toneTouched, setToneTouched] = useState(false);
 const [saving, setSaving] = useState(false);
 const [failed, setFailed] = useState(false);
 const step = steps[index];
 const question = view.questions.find(q => q.key === step) || null;
 const last = index === total - 1;
 const limit = view.style.limit || 5;

 function merged(key: string) {
  const typed = (own[key] || "").trim();
  return [...(answers[key] || []), ...(typed ? [typed] : [])];
 }
 const all = () => Object.fromEntries(view.questions.map(q => [q.key, merged(q.key)]));
 function toggleTag(tag: string) {
  setTags(cur => cur.includes(tag) ? cur.filter(t => t !== tag) : cur.length >= limit ? cur : [...cur, tag]);
 }
 function toggle(q: GuideQuestion, option: string) {
  setAnswers(cur => {
   const list = cur[q.key] || [];
   const next = list.includes(option) ? list.filter(o => o !== option) : q.multi === 1 ? [option] : list.length >= q.multi ? list : [...list, option];
   return {...cur, [q.key]: next};
  });
  if (q.multi === 1) setOwn(cur => ({...cur, [q.key]: ""}));
 }
 function go(to: number, nextTags = tags, nextAnswers = all()) {
  // 进到最后一步时按回答拼草稿；主播已经改过草稿就不覆盖。
  if (steps[to] === "tone" && !toneTouched) setTone(draftTone(view, nextTags, nextAnswers));
  setIndex(to); setFailed(false);
 }
 function skip() {
  // 跳过的题按「清空后」的回答往下走，草稿里不能再出现刚跳过的内容。
  const nextAnswers = question ? {...all(), [question.key]: []} : all();
  const nextTags = step === "style" ? currentTags : tags;
  if (question) {setAnswers(cur => ({...cur, [question.key]: []})); setOwn(cur => ({...cur, [question.key]: ""}));}
  if (step === "style") setTags(currentTags);
  go(index + 1, nextTags, nextAnswers);
 }
 const patch = () => guidePatch(view, steps, tags, all(), mode === "full" && view.tone_open ? tone : "", currentTags);
 const empty = () => {const p = patch(); return !p.operations.length && !p.tags;};
 /** Something picked or typed: skipping now drops it, so the button says so. */
 const touched = () => Object.values(answers).some(list => list.length > 0) || Object.values(own).some(text => text.trim()) || (tone.trim() !== "" && toneTouched) || (steps.includes("style") && tags.join("|") !== currentTags.join("|"));
 async function save() {
  if (saving || empty()) return;
  setSaving(true); setFailed(false);
  const ok = await onSave(patch()).catch(() => false);
  setSaving(false);
  if (!ok) setFailed(true);
 }
 const progress = mode === "full" ? `第 ${index + 1} 步 / 共 ${total} 步` : "";
 // 「去连接抖音」只在第 1 步和最后一步出现。
 const showConnect = connectable && mode === "full" && !!onConnect && (index === 0 || last);
 const filledRows = view.questions.filter(q => steps.includes(q.key) && merged(q.key).length);

 return <section className="pg-panel" aria-labelledby="pg-title">
  <header className="pg-head">
   <span className="pg-bot" aria-hidden="true"><DesignIcon name="robot"/></span>
   <div>
    <h3 id="pg-title">{mode === "tags" ? "选几个最像你的风格标签" : "播伴AI想先认识你一下"}<small>{mode === "tags" ? "建议卡会照这个口吻写" : `大约 1 分钟 · 点选就行`}</small></h3>
    {mode === "full" && index === 0 && <p className="pg-why">有几项公开资料里读不到。答一下，建议卡马上就能按你的风格说话；不想答直接跳过，开播以后播伴AI还会从直播里继续补。</p>}
   </div>
   <button type="button" className="pg-later" onClick={onLater}>{mode === "tags" ? "收起" : touched() ? "不保存，跳过" : "跳过，不再问"}</button>
  </header>

  {mode === "full" && <div className="pg-progress">
   <ol className="pg-steps" aria-hidden="true">{steps.map((s, i) => <li key={s} className={i < index ? "done" : i === index ? "on" : ""}/>)}</ol>
   <span className="pg-stepno" aria-live="polite">{progress}</span>
  </div>}

  {step === "style" && <div className="pg-body">
   <p className="pg-q">你是哪种风格的主播？<small>可以多选，最多 {limit} 个 · 已选 {tags.length}</small></p>
   {view.style.groups.map(group => <div key={group.key} className="pg-taggroup">
    <h4>{group.title}{group.hint && <small>{group.hint}</small>}</h4>
    <div className="pg-chips" role="group" aria-label={group.title}>
     {group.tags.map(tag => {
      const on = tags.includes(tag);
      return <button key={tag} type="button" aria-pressed={on} className={`pg-chip${on ? " on" : ""}`} disabled={!on && tags.length >= limit} onClick={() => toggleTag(tag)}>{on && <DesignIcon name="check"/>}{tag}</button>;
     })}
    </div>
   </div>)}
   <p className="pg-dest">会写进画像的「风格标签」，以后随时能改。</p>
  </div>}

  {question && <div className="pg-body">
   <p className="pg-q">{question.title}<small>{question.why}{question.multi > 1 ? ` · 最多选 ${question.multi} 个` : ""}</small></p>
   <div className="pg-chips" role="group" aria-label={question.title}>
    {question.options.map(option => {
     const on = (answers[question.key] || []).includes(option);
     return <button key={option} type="button" aria-pressed={on} className={`pg-chip${on ? " on" : ""}`} onClick={() => toggle(question, option)}>{on && <DesignIcon name="check"/>}{option}</button>;
    })}
   </div>
   <label className="pg-own"><span>都不像？自己写一句</span><input value={own[question.key] || ""} maxLength={40} placeholder={question.placeholder}
    onChange={event => {const value = event.target.value; setOwn(cur => ({...cur, [question.key]: value})); if (question.multi === 1 && value.trim()) setAnswers(cur => ({...cur, [question.key]: []}));}}/></label>
   <p className="pg-dest">会写进画像「{question.slot_title}」，以后随时能改。</p>
  </div>}

  {step === "tone" && <div className="pg-body">
   {view.tone_open ? <>
    <p className="pg-q">按你的回答，播伴AI拟了两句人设<small>定位 + 风格 + 招牌内容 · 不像就直接改</small></p>
    <label className="sr-only" htmlFor="pg-tone">两句人设</label>
    <textarea id="pg-tone" className="pg-tone" value={tone} maxLength={view.tone_max || 100} rows={3} onChange={event => {setTone(event.target.value); setToneTouched(true);}}/>
   </> : <p className="pg-q">看一眼，没问题就保存<small>你的一句话人设已经写过了，这里不改它</small></p>}
   {(tags.length > 0 || filledRows.length > 0) && <div className="pg-summary">
    {steps.includes("style") && tags.length > 0 && <p><b>风格标签</b>{tags.map(tag => <span key={tag} className="pc-tag">{tag}</span>)}</p>}
    {filledRows.map(q => <p key={q.key}><b>{q.slot_title}</b><span>{merged(q.key).join("、")}</span></p>)}
   </div>}
   <p className="pg-dest">保存后写进画像，标「你的补充」。陪跑和播前准备马上用新的画像。</p>
  </div>}

  <footer className="pg-foot">
   {showConnect && <p className="pg-connect"><DesignIcon name="link"/><span>资料还是太少？连接抖音账号，播伴AI能读到更多数据。</span><button type="button" className="link" onClick={onConnect}>去连接抖音</button></p>}
   {failed && <p className="pg-error" role="alert">这次没保存上，再点一次「保存到画像」试试。</p>}
   <div className="pg-actions">
    {index > 0 && <button type="button" className="btn btn-ghost" disabled={saving} onClick={() => go(index - 1)}>上一步</button>}
    {question && <button type="button" className="btn btn-ghost" disabled={saving} onClick={skip}>{question.skip || "跳过这题"}</button>}
    {step === "style" && mode === "full" && <button type="button" className="btn btn-ghost" onClick={skip}>跳过这步</button>}
    {last ? <button type="button" className="btn btn-primary" disabled={saving || empty()} onClick={() => void save()}>{saving ? "正在保存…" : "保存到画像"}</button>
     : <button type="button" className="btn btn-primary" onClick={() => go(index + 1)}>下一步 <DesignIcon name="arrow"/></button>}
   </div>
  </footer>
 </section>;
}

/** 答过一部分但还有没答的：收成一条，不再自动展开（点「跳过，不再问」的不显示这条）。 */
export function ProfileGuideLater({left, onResume}: {left: number; onResume: () => void}) {
 return <div className="pg-later-bar" role="note">
  <DesignIcon name="robot"/><span>还有 {left} 个小问题没答，答完建议卡更像你。</span>
  <button type="button" className="btn btn-sm btn-outline" onClick={onResume}>继续回答</button>
 </div>;
}

const LATER_KEY = "boban.profileGuide.later.";
/* 点了「跳过，不再问」，这个账号不再自动弹，也不留「继续回答」那条。
   记在这台设备上；换设备会再问一次（只问真正缺的，最多 3 步）。 */
const SKIP_KEY = "boban.profileGuide.skipped.";
export function guideSkipped(accountId: string) {
 try {return window.localStorage.getItem(SKIP_KEY + accountId) === "1";} catch {return false;}
}
export function setGuideSkipped(accountId: string) {
 try {window.localStorage.setItem(SKIP_KEY + accountId, "1");} catch { /* 存不住就只在这次打开里不再问 */ }
}
export function guideLater(accountId: string) {
 try {return window.localStorage.getItem(LATER_KEY + accountId) === "1";} catch {return false;}
}
export function setGuideLater(accountId: string, value: boolean) {
 try {if (value) window.localStorage.setItem(LATER_KEY + accountId, "1"); else window.localStorage.removeItem(LATER_KEY + accountId);} catch { /* 存不住就只在这次打开里收起 */ }
}

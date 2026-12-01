export type PersonaEntry = {
  id: string;
  module: number;
  slot: string;
  value: string;
  evidence_ids: string[];
  strength: "solid" | "hint";
  origin: "data" | "model" | "streamer" | "live_session";
  status: "draft" | "confirmed" | "rejected";
  form?: "observed" | "quote" | "drafted";
};
export type ControversyCandidate = {
  id: string; topic: string; boundary: string; status: "draft" | "accepted";
  supports: Array<{evidence_id: string; quote: string}>;
  assessment: {verdict: "supported"; reason: string};
};
/** 人设档案（后端 persona/dossier.py）。数字 value 为 null 表示没读到。 */
export type DossierNumber = {value: number | string | null; source?: string | null; sessions?: number | null; connected?: boolean};
/** origin "streamer"：主播经助理改的说法（没有依据，重新分析不覆盖）。 */
export type DossierClaim = {value: string; evidence_ids: string[]; origin?: "streamer"};
export type PersonaDossier = {
  version: number;
  basics: {nickname: DossierNumber; followers: DossierNumber; ip_location: DossierNumber; total_likes: DossierNumber};
  fan_ops: {fanclub_new: DossierNumber; fan_groups: DossierNumber};
  words: Record<"track" | "looks" | "temperament" | "content_forms" | "fan_ops" | "review" | "pitch" | "pk_style", DossierClaim[]>;
  /** complete：本次第三步写出；inherited：本次没写出，沿用上一版；empty：写了但都没依据；missing：还没有；skipped：主页没有作品。 */
  ai_status: "complete" | "inherited" | "empty" | "missing" | "skipped";
  /** 主播改过的栏（重新分析时保留）。 */
  streamer_columns?: string[];
};
export type Persona = {
  schema_version: 3;
  account_id: string;
  revision: number;
  persona_revision: number | null;
  stage?: string;
  model_coverage?: {status: "complete" | "partial" | "failed" | "skipped"; reason?: string; passes?: Array<{name: string; status: string; modules: number[]}>};
  /** "no_works": the homepage has no public works; the base portrait is program facts only. */
  material_basis?: "works" | "no_works" | "few_works";
  /** 直播画像: written from the last companion session; drafts until the streamer confirms. */
  live_portrait?: LivePortraitMeta;
  source_gaps?: Record<string, unknown>;
  entries: PersonaEntry[];
  controversy_candidates?: ControversyCandidate[];
  slot_titles?: Record<string, string>;
  citations?: Record<string, any>;
  audience_panel?: any;
  unknowns?: string[];
  coverage?: Record<string, any>;
  updated_at?: string;
  tags?: TagSides;
  effective_tags?: TagSides;
  tag_overrides?: Record<string, string[]>;
  account_stage?: AccountStage;
  richness?: Richness;
  peers?: Peers;
  /** a guild / multi-host room is described as the room, not one streamer. */
  account_type?: { kind: "group" | "personal"; label?: string; signals?: string[] };
  /** the streamer's gender, decided before type labels (主播本人说的优先). */
  gender?: { value: "male" | "female" | null; source?: string | null; label?: string };
  gender_override?: "male" | "female";
  /** 人设档案：画像卡下方五栏。旧画像没有这一项。 */
  dossier?: PersonaDossier;
};
export type LivePortraitMeta = {
  status: "draft" | "confirmed";
  generated_at: string;
  session_id: string;
  session_ids?: string[];
  room_title?: string | null;
  minutes?: number;
  one_line?: string | null;
  entry_ids?: string[];
  unknowns?: string[];
};
export type TagRow = {
  tag: string;
  score: number | null;
  sources?: string[];
  source_labels?: string[];
  evidence_ids?: string[];
  program?: boolean;
  streamer?: boolean;
};
export type TagSides = Partial<Record<"content" | "fans" | "traits", Record<string, TagRow[]>>>;
export type AccountStage = {
  stage: string;
  provisional: boolean;
  basis: string;
  focus: string;
  fan_structure: { video_share: number | null; live_share: number | null; note: string; source?: string };
};
export type Richness = {
  score: number;
  text: string;
  confidence: Record<string, number>;
  note: string;
};
export type Peers = {
  title: string;
  visible: boolean;
  message?: string;
  note: string;
  fan_directions?: Array<{ tag: string; relevance: string; basis?: string }>;
  same_type_directions?: Array<{ tag: string }>;
};
export type DataAccess = {
  /** 账号平台（快手不能连接本人账号，C 线）。 */
  platform?: string | null;
  authorized: boolean;
  can_connect?: boolean;
  connection_state?: string | null;
  live_sessions: number;
  creator_sessions?: number;
  unlocks: string[];
  note: string;
};
export type PersonaOperation = {
  op: "add" | "update" | "delete" | "confirm";
  id?: string;
  module?: number;
  slot?: string;
  value?: string;
};
export type PersonaEdit = {
  revision: number;
  operations: PersonaOperation[];
  goal: string;
  boundaries: string;
  accepted_controversy_ids?: string[];
  tag_overrides?: Record<string, string[]>;
  /** the streamer corrects the detected account type. */
  account_type?: "group" | "personal";
};
export const moduleTitles = [
  "基本身份与人设定位",
  "说话风格和常用语",
  "能聊和不能聊的话题",
  "粉丝群体与分层回复",
  "和粉丝的互动习惯",
  "账号阶段与运营目标",
];
/** All labels of one field after the streamer's overrides, any side. */
export function tagsOf(persona: Persona | undefined, field: string): TagRow[] {
  const sides = persona?.effective_tags || persona?.tags || {};
  for (const side of Object.values(sides)) if (side?.[field]) return side[field];
  return [];
}
export function isPersona(value: any): value is Persona {
  return value?.schema_version === 3 && Array.isArray(value.entries);
}
export function personaOf(profile: any): Persona | undefined {
  return isPersona(profile?.persona)
    ? profile.persona
    : isPersona(profile?.confirmation)
      ? profile.confirmation
      : undefined;
}
/** The portrait is saved and in effect (no separate confirmation step any more). */
export function profileConfirmed(profile: any): boolean {
  const p = personaOf(profile);
  return (
    !!p &&
    Number.isInteger(p.persona_revision) &&
    Number(p.persona_revision) > 0
  );
}
export const goalOptions = ["涨粉", "直播引流", "变现"];
export const goalHints: Record<string, string> = {
  涨粉: "回复里自然引导关注",
  直播引流: "回复里自然提开播时间和内容，优先引导视频粉进入直播间",
  变现: "配合商单、打赏调整回复重点",
};
/** The goal saved on the persona, if any (not the recommendation). */
export function savedGoal(persona: Persona | undefined): string {
  return (
    persona?.entries.find((e) => e.module === 6 && e.slot === "goal" && e.status !== "rejected")
      ?.value || ""
  );
}
/** Default goal by account stage, so confirming never waits on a hidden select.
 * the stage is the program's (粉丝数和直播统计); every stage name maps explicitly, so
 *  「待判断」(10 万粉以上、还没有直播数据) is never read as 起步. Only 冷启动期 says 起步. */
export function recommendedGoal(persona: Persona | undefined): { goal: string; reason: string } {
  const stage = persona?.account_stage?.stage || "";
  if (stage === "成熟期")
    return { goal: "变现", reason: "账号已在成熟期，适合配合打赏和商单" };
  if (stage === "成长期")
    return { goal: "直播引流", reason: "账号在成长期，适合把视频粉带进直播间" };
  if (stage === "待判断")
    return { goal: "直播引流", reason: "粉丝基础不小，先把视频粉带进直播间；陪跑几场后再按直播数据定阶段" };
  if (stage === "冷启动期")
    return { goal: "涨粉", reason: "账号还在起步阶段，先把粉丝攒起来" };
  return { goal: "涨粉", reason: "账号阶段还没算出来，先按涨粉推荐" };
}
export function personaEdit(profile: any): PersonaEdit {
  const p = personaOf(profile);
  return {
    revision: p?.revision || 0,
    operations: [],
    accepted_controversy_ids: [],
    // the goal is optional; it is only written when the streamer picks one.
    goal: savedGoal(p),
    boundaries:
      p?.entries
        .filter(
          (e) =>
            e.module === 3 &&
            e.slot === "persona_boundary" &&
            e.status !== "rejected",
        )
        .map((e) => e.value)
        .join("\n") || "",
  };
}
export function applyPersonaOperations(
  entries: PersonaEntry[],
  operations: PersonaOperation[],
): PersonaEntry[] {
  const result = entries.map((e) => ({ ...e }));
  for (const [i, op] of operations.entries()) {
    const item = result.find((e) => e.id === op.id);
    if (op.op === "add")
      result.push({
        id: op.id || `new-${i}`,
        module: op.module || 1,
        slot: op.slot || "custom",
        value: op.value || "",
        evidence_ids: [],
        origin: "streamer",
        strength: "solid",
        status: "draft",
      });
    else if (item) {
      if (op.op === "delete") item.status = "rejected";
      if (op.op === "confirm") item.status = "confirmed";
      if (op.op === "update") {
        item.value = op.value ?? item.value;
        item.origin = "streamer";
        item.status = "draft";
      }
    }
  }
  return result;
}

export const personaSlots: Record<number, string[]> = {
  "1": ["basic_info", "real_identity", "dialect_region", "tone"],
  "2": [
    "speech_do",
    "speech_dont",
    "dialect_words",
    "particles",
    "catchphrase",
    "sentence_pattern",
    "memes",
    "punctuation",
    "emoji",
    "multilingual",
  ],
  "3": [
    "talent",
    "topic",
    "interaction_game",
    "persona_boundary",
    "privacy_boundary",
    "compliance_boundary",
    "controversy_boundary",
    "taboo_fallback",
  ],
  "4": [
    "demographics",
    "gift_capacity",
    "fanclub_share",
    "active_time",
    "comment_keywords",
    "questions",
    "stranger_strategy",
    "follower_strategy",
    "fanclub_strategy",
    "gift_small",
    "gift_medium",
    "gift_large",
    "praise_template",
    "question_template",
    "song_template",
    "negative_template",
  ],
  "5": [
    "reply_rate",
    "reply_length",
    "reply_question",
    "reply_preference",
    "live_opening",
    "live_closing",
    "gift_thanks",
    "follow_thanks",
    "welcome",
    "retention",
    "follow_guide",
    "fanclub_guide",
    "rescue",
  ],
  "6": ["growth_stage", "growth_trend", "goal", "interaction_baseline"],
};

export const personaSlotTitles: Record<string, string> = {
  basic_info: "基础信息",
  real_identity: "身份",
  dialect_region: "地域特征",
  tone: "一句话人设",
  speech_do: "说话要点",
  speech_dont: "说话忌讳",
  dialect_words: "方言常用词",
  particles: "常说的语气词",
  catchphrase: "口头禅、标志性短句",
  sentence_pattern: "喜欢用的句式",
  memes: "常说的梗",
  punctuation: "偏爱的标点",
  emoji: "常用表情",
  multilingual: "穿插外语",
  talent: "核心才艺",
  topic: "可延伸话题",
  interaction_game: "固定互动玩法",
  persona_boundary: "和人设冲突的话题",
  privacy_boundary: "个人隐私",
  compliance_boundary: "低俗、敏感、引战",
  controversy_boundary: "引发过争议的话题",
  taboo_fallback: "碰到禁区时的兜底话术",
  demographics: "粉丝基础属性",
  gift_capacity: "打赏能力",
  fanclub_share: "粉丝团占比",
  active_time: "活跃时间",
  comment_keywords: "评论里常说的词",
  questions: "常问的问题",
  stranger_strategy: "路人观众",
  follower_strategy: "普通粉丝",
  fanclub_strategy: "核心铁粉/高等级粉丝团",
  gift_small: "打赏用户·小礼物",
  gift_medium: "打赏用户·中档礼物",
  gift_large: "打赏用户·大礼物",
  praise_template: "被夸时",
  question_template: "被提问时",
  song_template: "点歌、玩玩法时",
  negative_template: "遇到抬杠、负面时",
  reply_rate: "评论回复率",
  reply_length: "回复长短",
  reply_question: "回复里的反问",
  reply_preference: "喜欢回复什么评论",
  live_opening: "开场",
  live_closing: "结束语",
  gift_thanks: "感谢礼物",
  follow_thanks: "谢关注",
  welcome: "欢迎进场",
  retention: "留人",
  follow_guide: "引导关注",
  fanclub_guide: "引导加粉丝团",
  rescue: "冷场救场",
  growth_stage: "账号阶段",
  growth_trend: "增长趋势",
  goal: "当前运营目标",
  interaction_baseline: "互动基线",
};

/** Platform-shown IP location from the program basic-info entry. */
export function ipLocation(persona: Persona | undefined): string {
  return (
    persona?.entries.find((e) => e.id === "account-ip_location" && e.status !== "rejected")?.value || ""
  )
    .trim()
    .replace(/^IP属地[：:]\s*/u, "");
}

const clip = (text: string, size = 46) => {
  const clean = text.replace(/[。；;！!\s]+$/u, "").trim();
  return clean.length > size ? clean.slice(0, size) + "…" : clean;
};
/** A short paragraph a streamer can read in ten seconds; only says what the persona has. */
export function personaSummaryText(persona: Persona | undefined, goal = ""): string {
  if (!persona) return "";
  const live = persona.entries
    .filter((e) => e.status !== "rejected")
    .sort((a, b) => Number(b.origin === "live_session") - Number(a.origin === "live_session"));
  const first = (slot: string) => live.find((e) => e.slot === slot)?.value || "";
  const labels = (field: string, n = 3) => tagsOf(persona, field).slice(0, n).map((r) => r.tag);
  const parts: string[] = [];
  const style = labels("core_style");
  if (style.length) parts.push(`整体风格偏${style.join("、")}`);
  const identity = first("real_identity");
  if (identity) parts.push(clip(identity));
  const region = first("dialect_region");
  const ip = ipLocation(persona);
  if (region) parts.push(clip(region));
  else if (ip) parts.push(`IP属地在${ip}`);
  const content = labels("content_interest");
  if (content.length) parts.push(`内容以${content.join("、")}为主`);
  else if (first("topic")) parts.push(`常聊${clip(first("topic"), 30)}`);
  if (first("talent")) parts.push(`直播里${clip(first("talent"), 30)}`);
  const fans = labels("fan_needs", 2);
  if (fans.length) parts.push(`观众多半是冲着${fans.join("、")}来的`);
  const stage = persona.account_stage;
  const tail: string[] = [];
  if (stage?.stage === "待判断") tail.push("账号阶段要等看过几场直播数据再判断");
  else if (stage?.stage)
    tail.push(
      `账号处在${stage.stage}${stage.provisional ? "（暂定）" : ""}` +
        (stage.focus ? `，眼下重点是${clip(stage.focus, 40)}` : ""),
    );
  if (goal) tail.push(`这一阶段的目标是${goal}`);
  // at most four short sentences, not one long semicolon chain; the stage and the
  // goal the streamer just picked are never the ones cut.
  // Model-written values may carry their own full stops: keep one sentence per part.
  const one = (text: string) => text.replace(/[。！？!?]+/gu, "，").replace(/，+$/u, "");
  const all = [...parts.slice(0, 4 - tail.length), ...tail].map(one);
  return all.length ? all.join("。") + "。" : "";
}

export type Gate = { key: string; text: string; action?: string; target?: string };
/** What still blocks saving an edit, in the streamer's words. The goal is optional. */
export function confirmGates(o: {
  persona?: Persona;
  running?: boolean;
  draftConflict?: boolean;
  goal?: string;
  entryPending?: boolean;
  idPrefix?: string;
}): Gate[] {
  const gates: Gate[] = [];
  const at = (id: string) => `${o.idPrefix || ""}${id}`;
  if (!o.persona)
    return [{ key: "missing", text: "画像还没生成：先完成账号分析", action: "去继续分析", target: "profile-analysis" }];
  if (o.draftConflict)
    gates.push({ key: "conflict", text: "画像有新版本：先刷新（你的修改会保留）", action: "去刷新", target: "profile-conflict" });
  if (o.entryPending)
    gates.push({ key: "pending", text: "有一条修改还没点「保留」或「取消」", action: "去处理", target: at("persona-pending") });
  return gates;
}

/** Entries the latest live portrait wrote (saved automatically since). */
export function liveDrafts(persona: Persona | undefined): PersonaEntry[] {
  const ids = new Set(persona?.live_portrait?.entry_ids || []);
  return (persona?.entries || []).filter(
    (e) =>
      e.origin === "live_session" &&
      e.status !== "rejected" &&
      e.id.startsWith("live-") &&
      (e.status === "draft" || ids.has(e.id)),
  );
}

/** Program facts for a homepage without works, each line already naming its source. */
export function presenceFacts(persona: Persona | undefined): PersonaEntry[] {
  return (persona?.entries || []).filter((e) => e.id.startsWith("presence-"));
}

/** D11：画像状态只说三种。没作品、AI 整理没做全的是「基础版」；还在补的是「第一版（还在补全）」。 */
export type PortraitStage = "基础版" | "第一版（还在补全）" | "已完成";
export function portraitStage(persona: Persona | undefined, running = false): PortraitStage {
  if (running) return "第一版（还在补全）";
  if (!persona || persona.material_basis === "no_works" || persona.model_coverage?.status === "failed" || persona.model_coverage?.status === "partial") return "基础版";
  // 只读完第一版就停了（没在跑）、或者还没有一句话人设：都还不算完成。
  if (persona.stage === "first" || !hasOneLine(persona)) return "基础版";
  return "已完成";
}
/** 画像里有没有一句话人设（条目或直播画像里的那句）。 */
function hasOneLine(persona: Persona): boolean {
  return (
    (persona.entries || []).some((e) => e.slot === "tone" && e.status !== "rejected" && String(e.value || "").trim()) ||
    !!persona.live_portrait?.one_line?.trim()
  );
}
/** D10：还没有一句话人设时，首页和画像页用同一句开头。 */
export const TONE_MISSING = "还缺一句话介绍";
/** 首页和画像页名片在缺一句话人设时说的同一句（文案对照表 32）。 */
export const TONE_MISSING_LINE = `${TONE_MISSING}，写一句就能补上。`;
/** D11：主页没有公开作品时，整页只在人设名片下面说这一次。 */
export const NO_WORKS_NOTE = "你的主页还没有作品，画像先按主页资料做了个基础版。开播陪跑一场后会自动补全。";

/** D1：一次「自己改」里改了哪几处（key 用来给改过的行做标记，title 写进底部保存条）。
    按改完的内容和已保存的逐栏比：改了又改回原样的不算；0 处就是没有要保存的（页面不算「有修改」）。 */
export type EditChange = { key: string; title: string };
export function editChanges(
  persona: Persona | undefined,
  edit: PersonaEdit | undefined,
  fieldTitle: (field: string) => string = () => "标签",
): EditChange[] {
  if (!persona || !edit) return [];
  const out = new Map<string, string>();
  // 用完整画像里那一行的叫法（如「一句话人设」），主播在页面上看到的就是它。
  const slotTitle = (slot: string) => personaSlotTitles[slot] || persona.slot_titles?.[slot] || "画像";
  // 按改完的内容和已保存的比：改了又改回原样的那一栏不算。
  const after = applyPersonaOperations(persona.entries, edit.operations || []);
  // 改写会把条目标成草稿，但内容没变就不算改；只有明确点了「确认」的那一栏才比状态。
  const confirmedSlots = new Set(
    (edit.operations || [])
      .filter((op) => op.op === "confirm")
      .map((op) => op.slot || persona.entries.find((e) => e.id === op.id)?.slot),
  );
  const shape = (entries: PersonaEntry[], slot: string) =>
    JSON.stringify(
      entries
        .filter((e) => e.slot === slot && e.status !== "rejected")
        .map((e) => (confirmedSlots.has(slot) ? [e.id, String(e.value || "").trim(), e.status] : [e.id, String(e.value || "").trim()]))
        .sort(),
    );
  for (const op of edit.operations || []) {
    const slot = op.slot || persona.entries.find((e) => e.id === op.id)?.slot;
    if (slot && !out.has(`slot:${slot}`) && shape(after, slot) !== shape(persona.entries, slot))
      out.set(`slot:${slot}`, slotTitle(slot));
  }
  const before = persona.tag_overrides || {};
  for (const [field, tags] of Object.entries(edit.tag_overrides || {}))
    if (JSON.stringify(tags || []) !== JSON.stringify(before[field] || []))
      out.set(`field:${field}`, fieldTitle(field));
  if ((edit.goal || "") !== savedGoal(persona)) out.set("slot:goal", "运营目标");
  const boundaries = persona.entries
    .filter((e) => e.module === 3 && e.slot === "persona_boundary" && e.status !== "rejected")
    .map((e) => e.value)
    .join("\n");
  if ((edit.boundaries || "") !== boundaries) out.set("slot:persona_boundary", slotTitle("persona_boundary"));
  if (edit.account_type && edit.account_type !== (persona.account_type?.kind || "personal")) out.set("account_type", "账号类型");
  if (edit.accepted_controversy_ids?.length) out.set("slot:controversy_boundary", slotTitle("controversy_boundary"));
  return [...out].map(([key, title]) => ({ key, title }));
}

/** 保存前丢掉「改写」后内容和原文一样的操作（A→B→A、原文不改直接保留改写）：这类条目没变，
    不该被标成主播自己写的、也不该去掉「自动」标记。同一条目还有采纳/删除时照常保留。 */
export function dropNoopRewrites(persona: Persona | undefined, operations: PersonaOperation[]): PersonaOperation[] {
  if (!persona) return operations;
  const finalValue = new Map<string, string>(), touched = new Set<string>();
  for (const op of operations) {
    if (op.op === "update" && op.id) finalValue.set(op.id, String(op.value || "").trim());
    else if (op.id && op.op !== "update") touched.add(op.id);
  }
  const unchanged = new Set(
    [...finalValue].filter(([id, value]) => {
      const entry = persona.entries.find((e) => e.id === id);
      return !touched.has(id) && !!entry && String(entry.value || "").trim() === value;
    }).map(([id]) => id),
  );
  return operations.filter((op) => !(op.op === "update" && op.id && unchanged.has(op.id)));
}

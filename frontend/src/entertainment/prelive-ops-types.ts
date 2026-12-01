export type OpsMessage = {
 id: string;
 role: "assistant" | "user";
 text: string;
 options?: string[];
 asking_slot?: string | null;
 via?: "option" | "text" | "voice";
 /** several quick answers can be picked; they are sent joined with "、" */
 multi?: boolean;
 /** answers that stand alone ("没有才艺", "不发", "都没有"): picking one clears the others */
 exclusive?: string[];
 /** "generate": the plan did not come; the chat offers 「重新出方案」 under this message */
 action?: "generate" | null;
 /** 今晚卡: the slots this "说一句" reply filled */
 heard?: string[];
};

/** An item still open before the plan, named for the streamer ("PK 几点"); tapping it asks it. */
export type OpsMissingItem = {slot: string; label: string; category: string};

/** What the streamer said "no" to tonight; the confirmed plan carries it as session_plan.constraints. */
export type OpsConstraints = {
 version: number;
 no_performance: boolean;
 no_giveaway: boolean;
 no_pk: boolean;
 no_guest: boolean;
 avoid_topics: string[];
 blocked_terms: string[];
 notes: string[];
};

export type RhythmItem = {start_min: number; end_min: number; role: string; title: string; goal: string; actions: string[]; pinned?: boolean};
export type SessionPlan = {
 summary: string;
 goal: string;
 rhythm: RhythmItem[];
 scripts: {opening: string[]; hooks: string[]; guide_follow_gift: string[]; pk_vote: string[]; closing: string[]};
 reminders: {
  key_users: {nickname: string; how: string}[];
  taboos: string[];
  nodes: {at_min: number; clock?: string | null; kind: "pk" | "guest" | "giveaway" | "other"; text: string}[];
 };
 mindset: {mode: "soothe" | "steady" | "push"; advice: string[]; relief_lines: string[]};
 evidence_ids: string[];
 duration_minutes?: number;
};

export type OpsSession = {
 /** F16: items brought from the last review after this chat began (said right away, picked up next turn). */
 carryover_new?: string[];
 id: string;
 status: "chatting" | "plan_ready" | "confirmed";
 round: number;
 version: number;
 messages: OpsMessage[];
 slots: Record<string, string | null>;
 plan: SessionPlan | null;
 plan_issues: {kind: string; where?: string}[];
 progress: {categories_done: string[]; categories_total: number; missing: string[]; missing_items?: OpsMissingItem[]; remaining: number};
 limits: {max_calls: number; max_voice: number; max_voice_seconds: number; target_rounds: number[]};
 calls_used: number;
 voice_used: number;
 finish_ready: boolean;
 can_generate: boolean;
 /** why 「先出方案」 cannot be pressed (plan budget used up) */
 generate_blocked?: string | null;
 /** the last plan attempt failed; everything said is kept */
 plan_error?: {code: string; message: string; at?: string} | null;
 /** items still open when the plan was written; the plan marks them 待定 */
 plan_missing?: OpsMissingItem[];
 plan_calls?: number;
 degraded?: boolean;
 confirmed_at?: string | null;
 /** confirmed = synced to live, not used yet (still editable); withdrawn = 「不用这份」 */
 plan_status?: "confirmed" | "used" | "stale" | "withdrawn" | "expired" | null;
 /** 方案出完直接同步到陪跑；最近一次同步的时间（改完会重新同步）。 */
 synced_at?: string | null;
 /** 点「不用这份」的时间（撤销后为空）；前端按北京日期判断「今天」。 */
 withdrawn_at?: string | null;
 can_revise?: boolean;
 plan_meta?: Record<string, {origin: "ai" | "manual" | "chat"; at?: string}>;
 plan_change?: {changed: string[]; kept_manual: string[]; summary?: string} | null;
 slot_edits?: Record<string, string>;
 asking_slot?: string | null;
 start_clock_minutes?: number | null;
 /** P-1：程序按时长算出的一个数（分钟），格子、摘要、节奏表共用。 */
 planned_minutes?: number;
 constraints?: OpsConstraints;
 /** "card": made on the 今晚卡; "chat": the old question-by-question chat */
 mode?: "card" | "chat";
 card_sources?: Record<string, CardSource>;
 /** last show's opponent / stakes / names, offered but not chosen */
 card_hints?: Record<string, string[]>;
 /** items the plan took from the defaults */
 card_defaulted?: string[];
 /** what the button note says right now */
 card_defaults?: string[];
 /** slots the last "说一句" filled */
 last_heard?: string[];
};

/** 今晚卡: one row = one question with its own options; follow-up rows open with their parent. */
export type CardRow = {
 slot: string;
 label: string;
 options: string[];
 multi: boolean;
 optional: boolean;
 /** asked again every night (状态, PK, 连麦, 福袋): never carried over, flagged until tapped */
 changes: boolean;
 /** placeholder of the "type your own" chip, or null */
 custom: string | null;
 /** the row it hangs off: "pk", "guests", "giveaway", "talents" or "pk_not_random" */
 show_if: string | null;
 group: "main" | "more";
 /** a row that stands for several slots (「PK 或连麦」): what each option writes */
 writes?: Record<string, Record<string, string>> | null;
};
export type CardSource = "上一场" | "画像" | "刚听到" | "默认";

export type OpsView = {
 enabled: boolean;
 profile_confirmed?: boolean;
 /** 画像这次没整理出来（失败/暂停），不再挡着：可以直接跟助理说说自己。 */
 profile_unavailable?: boolean;
 live_running?: boolean;
 /** 正在陪跑的这一场有没有带方案：带了的按开播时的方案，没带的同步后约 20 秒用上。 */
 live_has_plan?: boolean;
 /** 没带方案、今天开播：新同步的方案约 20 秒后会被这场用上。 */
 live_takes_new_plan?: boolean;
 /** 今晚卡 (default) or the old chat (settings prelive_ops_mode) */
 mode?: "card" | "chat";
 card_rows?: CardRow[];
 /** what 「就这样，出方案」 says for each default it would use */
 card_default_notes?: Record<string, string>;
 session: OpsSession | null;
};

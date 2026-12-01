import { useEffect, useState, type ReactNode } from "react";
import { AudiencePanel, PersonaEvidence } from "./AudiencePanel";
import { publicDataWording, publicSourceLabels, publicText } from "./publicWording";
import { KS_CONNECT_NOTE } from "./display";
import {
  applyPersonaOperations,
  editChanges as draftEditChanges,
  goalHints,
  goalOptions,
  ipLocation,
  isPersona,
  liveDrafts,
  personaSummaryText,
  presenceFacts,
  recommendedGoal,
  savedGoal,
  moduleTitles,
  personaSlotTitles,
  portraitStage,
  tagsOf,
  type DataAccess,
  type Persona,
  type PersonaEdit,
  type PersonaEntry,
  type PersonaOperation,
  type TagRow,
} from "./profile-draft";
import "./personaReport.css";
export { isPersona };

export type TagLibrary = Record<string, { title: string; options: string[]; limit: number }>;

const LOCKED = ["privacy_boundary", "compliance_boundary"];
const ROW_LIMIT = 4;
const MISSING: Record<string, string> = {
  gift_capacity: "连接抖音账号后自动统计，或开播陪跑后统计",
  fanclub_share: "连接抖音账号后自动统计，或开播陪跑后统计",
  active_time: "平台未提供；连接抖音账号后可得，或开播陪跑后按弹幕统计",
};
/** 快手不能连接本人账号，不引导去连接。 */
const MISSING_KS: Record<string, string> = {
  gift_capacity: "开播陪跑后统计",
  fanclub_share: "开播陪跑后统计",
  active_time: "开播陪跑后统计",
};

function badge(item: PersonaEntry) {
  if (LOCKED.includes(item.slot)) return "固定边界";
  if (item.origin === "streamer") return "你的补充";
  if (item.origin === "live_session") return item.form === "quote" ? "直播原话" : "直播整理";
  if (item.origin === "data") return "数据统计";
  if (item.form === "quote") return "本人原话";
  if (item.form === "drafted") return "AI 拟写";
  return item.strength === "hint" ? "AI 推测" : "AI 归纳";
}
/** Label strength in words, not a bare score. */
export function strengthWord(score: number | null | undefined): string {
  if (score === null || score === undefined) return "";
  return score >= 70 ? "很明显" : score >= 50 ? "比较明显" : "有一点";
}
/** Account stage for people: 10万+ fans without live data is not judged yet. */
export function stageText(stage?: { stage?: string; provisional?: boolean }): string {
  if (!stage?.stage) return "—";
  if (stage.stage === "待判断") return "阶段待看直播数据后判断";
  return `${stage.stage}${stage.provisional ? "（暂定）" : ""}`;
}
// Field names for label rows when the page did not pass the tag library (never show keys).
const FIELD_TITLES: Record<string, string> = {
  core_style: "核心人设",
  supplementary: "补充标签",
  personality: "性格",
  emotion: "情绪",
  distance: "距离感",
  pace: "语速",
  sentence_length: "句子长短",
  voice_texture: "声音",
  sentence_type: "句式",
  copy_style: "文案风格",
  content_interest: "内容",
  fan_needs: "粉丝需求",
  fan_interest: "粉丝兴趣",
  crowd: "人群",
  reply_style: "回复风格",
  reply_length: "回复长短",
  proactive: "主动程度",
  joke_scale: "玩笑尺度",
  negative_handling: "被抬杠时",
  dialect: "方言",
};
// Program basic-info entries carry a bare value ("重庆"); say what it is.
const ACCOUNT_LABEL: Record<string, string> = {
  "account-nickname": "昵称",
  "account-bio": "简介",
  "account-signature": "签名",
  "account-ip_location": "IP属地",
  "account-public_age": "公开年龄",
};
// Shown in the streamer's own day (a session ending 00:00–08:00 Beijing is not "yesterday").
const localDay = (iso?: string) => {
  const d = iso ? new Date(iso) : null;
  return d && !Number.isNaN(d.getTime()) ? `${d.getMonth() + 1}月${d.getDate()}日` : "最近一次";
};
const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`);
/** D11：资料很少时「自己改」先问这三件事，其余折叠成「更多可填项」。 */
const THREE_THINGS: { slot: string; module: number; label: string; placeholder: string }[] = [
  { slot: "tone", module: 1, label: "你是什么样的主播", placeholder: "比如：爱唱老歌的洛阳姑娘" },
  { slot: "talent", module: 3, label: "擅长什么", placeholder: "比如：唱老歌、讲段子" },
  { slot: "dialect_region", module: 1, label: "在哪个城市", placeholder: "比如：河南洛阳，平时说河南话" },
];
/** 程序从主页资料抄来的、固定边界：不算「播伴已经了解到的」。 */
const learnedEntry = (e: PersonaEntry) =>
  e.origin !== "data" && !e.id.startsWith("system-") && !e.id.startsWith("presence-") && !e.id.startsWith("account-");

/** D1：一次「自己改」里改了哪几处（见 profile-draft.editChanges）；标签栏用标签库里的叫法。 */
export type { EditChange } from "./profile-draft";
export function editChanges(persona: Persona | undefined, edit: PersonaEdit | undefined, tagLibrary?: TagLibrary) {
  return draftEditChanges(persona, edit, (field) => tagLibrary?.[field]?.title || FIELD_TITLES[field] || "标签");
}

export function PersonaReport({
  persona,
  running = false,
  edit,
  onEdit,
  disabled = false,
  compact = false,
  onPendingChange,
  dataAccess,
  tagLibrary,
  onConnect,
  defaultEditing = false,
  idPrefix = "",
  summaryAbove = false,
  editToken = 0,
  resetToken = 0,
  followers,
  onReread,
  onUnsavedInput,
}: {
  persona: Persona | undefined;
  running?: boolean;
  edit?: PersonaEdit;
  onEdit?: (patch: Partial<PersonaEdit>) => void;
  disabled?: boolean;
  compact?: boolean;
  onPendingChange?: (pending: boolean) => void;
  dataAccess?: DataAccess;
  tagLibrary?: TagLibrary;
  onConnect?: () => void;
  /** Start with per-item editing open (default: collapsed behind “修改画像细节”). */
  defaultEditing?: boolean;
  /** Keeps jump-target ids unique when a modal shows a second report over the page. */
  idPrefix?: string;
  /** G5: the 人设名片 above already shows the one-liner and summary; don't repeat them here. */
  summaryAbove?: boolean;
  /** G5: each new value opens per-item editing (「自己改」 on the 名片). */
  editToken?: number;
  /** D1：每次「放弃修改」加一，关掉正在改的那一项、清空「3 件事」里没记下的字。 */
  resetToken?: number;
  /** 账号当前粉丝数（知道时传），判断「粉丝还少」与页面名片一致。 */
  followers?: unknown;
  /** 粉丝已过 100、存下的画像却没有分布时「重新读取」。 */
  onReread?: () => void;
  /** 「3 件事」里有没记下的字（只算看得见的那几项）：页面据此拦离开，不挡保存。 */
  onUnsavedInput?: (typed: boolean) => void;
}) {
  const kuaishou = dataAccess?.platform === "kuaishou";
  const [editing, setEditing] = useState<string | null>(null),
    [value, setValue] = useState(""),
    [adding, setAdding] = useState<string | null>(null),
    [tagField, setTagField] = useState<string | null>(null),
    [tagPick, setTagPick] = useState<string[]>([]),
    [tagFilter, setTagFilter] = useState(""),
    [editMode, setEditMode] = useState(defaultEditing),
    [three, setThree] = useState<Record<string, string>>({});
  useEffect(() => {
    onPendingChange?.(!!editing || adding !== null || tagField !== null);
  }, [editing, adding, tagField, onPendingChange]);
  // 「3 件事」现在看得见的几项（收起修改、资料够了、那一栏在别处补上了，就不算）。
  const threeShown = (() => {
    if (!isPersona(persona) || !onEdit || !editMode) return [];
    const known = applyPersonaOperations(persona.entries, edit?.operations || []).filter((e) => e.status !== "rejected");
    if (known.filter(learnedEntry).length >= 3) return [];
    return THREE_THINGS.filter((thing) => !known.some((e) => e.slot === thing.slot)).map((thing) => thing.slot);
  })();
  const threeShownKey = threeShown.join(",");
  useEffect(() => {
    // 看不见的那几项里没记下的字一并清掉，不残留在「没保存」里。
    setThree((current) => {
      const kept = Object.fromEntries(Object.entries(current).filter(([slot]) => threeShown.includes(slot)));
      return Object.keys(kept).length === Object.keys(current).length ? current : kept;
    });
  }, [threeShownKey]);
  // 「3 件事」里打了字还没点「记下」：只用来拦离开（不挡保存）。
  const threeTyped = threeShown.some((slot) => (three[slot] || "").trim());
  useEffect(() => {
    onUnsavedInput?.(threeTyped);
  }, [threeTyped, onUnsavedInput]);
  useEffect(() => {
    if (editToken) setEditMode(true);
  }, [editToken]);
  useEffect(() => {
    if (!resetToken) return;
    setEditing(null);
    setValue("");
    setAdding(null);
    setTagField(null);
    setTagPick([]);
    setTagFilter("");
    setThree({});
  }, [resetToken]);
  if (!isPersona(persona))
    return (
      <section className="persona-empty">
        <p>主播画像还没生成。可以继续分析，或直接跟播伴AI助理介绍你自己。</p>
      </section>
    );
  const entries = applyPersonaOperations(persona.entries, edit?.operations || [])
    .filter((e) => e.status !== "rejected")
    // Live-portrait entries first in each slot, as on air (stable sort keeps the rest).
    .sort((a, b) => Number(b.origin === "live_session") - Number(a.origin === "live_session"));
  // Editing and the goal stay open while the portrait is still deepening.
  const writable = !!onEdit && !disabled;
  // Per-item confirm/rewrite/delete stays out of sight until the streamer asks to edit.
  const editing_ = !!onEdit && editMode;
  const stored = savedGoal(persona),
    recommendation = recommendedGoal(persona),
    goal = onEdit ? edit?.goal || "" : stored,
    ip = ipLocation(persona);
  const title = (slot: string) => persona.slot_titles?.[slot] || personaSlotTitles[slot] || "补充内容";
  const bySlot = (...slots: string[]) => entries.filter((e) => slots.includes(e.slot));
  const overrides = { ...(persona.tag_overrides || {}), ...(edit?.tag_overrides || {}) };
  const tags = (field: string): TagRow[] =>
    field in (edit?.tag_overrides || {})
      ? (edit?.tag_overrides?.[field] || []).map((tag) => ({ tag, score: null, streamer: true }))
      : tagsOf(persona, field);

  function operation(op: PersonaOperation) {
    let operations = [...(edit?.operations || [])];
    if (op.id?.startsWith("new-")) {
      const at = Number(op.id.slice(4));
      if (op.op === "delete") operations = operations.filter((_, i) => i !== at);
      else if (op.op === "update") operations[at] = { ...operations[at], value: op.value };
    } else operations.push(op);
    if (writable) onEdit?.({ operations });
    setEditing(null);
    setAdding(null);
    setValue("");
  }

  const renderEntry = (item: PersonaEntry, labelled = false) => (
    <div className="pr-entry" key={item.id} aria-label={`${title(item.slot)}条目`}>
      {labelled && <b className="pr-entry-slot">{title(item.slot)}</b>}
      {editing === item.id ? (
        <div className="persona-editor" id={`${idPrefix}persona-pending`}>
          <label>
            改写条目
            <textarea value={value} onChange={(e) => setValue(e.target.value)} maxLength={600} />
          </label>
          <button
            type="button"
            disabled={!value.trim() || !writable}
            onClick={() => operation({ op: "update", id: item.id, value: value.trim() })}
          >
            保留改写
          </button>
          <button type="button" onClick={() => setEditing(null)}>
            取消
          </button>
        </div>
      ) : (
        <p>
          {ACCOUNT_LABEL[item.id] && <span className="pr-entry-key">{ACCOUNT_LABEL[item.id]}：</span>}
          {publicDataWording(item.value)}
        </p>
      )}
      <div className="pr-entry-meta">
        <small className={item.form === "drafted" && item.origin === "model" ? "drafted" : undefined}>
          {badge(item)}
          {/* A weak guess stays a draft: shown, but not used on air until kept. */}
          {item.status === "draft" && item.strength === "hint" && item.origin !== "data" && " · 仅供参考，未用于陪跑"}
        </small>
        {item.evidence_ids?.length > 0 && (
          <details className="persona-evidence">
            <summary>依据 {item.evidence_ids.length}</summary>
            <PersonaEvidence refs={item.evidence_ids} citations={persona.citations || {}} />
          </details>
        )}
        {editing_ && !LOCKED.includes(item.slot) && item.origin !== "data" && (
          <span className="persona-entry-actions">
            {item.status === "draft" && (
              <button type="button" disabled={!writable} onClick={() => operation({ op: "confirm", id: item.id })}>
                采纳
              </button>
            )}
            <button
              type="button"
              disabled={!writable}
              onClick={() => {
                onEdit?.({});
                setEditing(item.id);
                setValue(publicDataWording(item.value));
                setAdding(null);
              }}
            >
              改写
            </button>
            <button type="button" disabled={!writable} onClick={() => operation({ op: "delete", id: item.id })}>
              删除
            </button>
          </span>
        )}
      </div>
    </div>
  );

  const pendingRows: string[] = [];
  const chips = (field: string, empty: ReactNode = "数据不足", editable = true) => {
    const rows = tags(field);
    const library = editable ? tagLibrary?.[field] : undefined;
    return (
      <div className="pr-chips">
        {rows.length ? (
          rows.map((row) => (
            <span
              className={`pr-chip ${row.streamer ? "mine" : ""}`}
              key={row.tag}
              title={
                row.streamer
                  ? "你自己选的标签"
                  : row.program
                    ? "数据统计"
                    : `根据作品和评论推测${row.source_labels?.length ? `（${publicSourceLabels(row.source_labels).join("、")}）` : ""}`
              }
            >
              {row.tag}
              {strengthWord(row.score) && <em>{strengthWord(row.score)}</em>}
            </span>
          ))
        ) : typeof empty === "string" ? (
          <span className="pr-muted">{empty}</span>
        ) : (
          empty
        )}
        {editing_ && library && (
          <button
            type="button"
            className="pr-chip-edit"
            disabled={!writable}
            onClick={() => {
              onEdit?.({});
              setTagField(field);
              setTagPick(rows.map((r) => r.tag));
              setTagFilter("");
            }}
          >
            改
          </button>
        )}
        {tagField === field && library && (
          <div className="pr-tag-editor" id={`${idPrefix}persona-pending`} role="dialog" aria-label={`选择${library.title}`}>
            <p>
              从标签库选，最多 {library.limit} 个{field in overrides ? "（当前为你自己选的）" : ""}
            </p>
            {library.options.length > 20 && (
              <input
                aria-label="筛选标签"
                placeholder="输入关键词筛选"
                value={tagFilter}
                onChange={(e) => setTagFilter(e.target.value)}
              />
            )}
            <div className="pr-tag-options">
              {library.options
                .filter((o) => !tagFilter || o.includes(tagFilter) || tagPick.includes(o))
                .slice(0, 60)
                .map((option) => (
                  <label key={option}>
                    <input
                      type="checkbox"
                      checked={tagPick.includes(option)}
                      disabled={!tagPick.includes(option) && tagPick.length >= library.limit}
                      onChange={(e) =>
                        setTagPick(
                          e.target.checked ? [...tagPick, option] : tagPick.filter((t) => t !== option),
                        )
                      }
                    />
                    {option}
                  </label>
                ))}
            </div>
            <button
              type="button"
              disabled={!writable}
              onClick={() => {
                onEdit?.({ tag_overrides: { ...(edit?.tag_overrides || {}), [field]: tagPick } });
                setTagField(null);
              }}
            >
              保留选择
            </button>
            <button
              type="button"
              disabled={!writable}
              onClick={() => {
                onEdit?.({ tag_overrides: { ...(edit?.tag_overrides || {}), [field]: [] } });
                setTagField(null);
              }}
            >
              恢复自动识别
            </button>
            <button type="button" onClick={() => setTagField(null)}>
              取消
            </button>
          </div>
        )}
      </div>
    );
  };

  const adder = (module: number, slot: string) =>
    editing_ &&
    (adding === slot ? (
      <div className="persona-editor" id={`${idPrefix}persona-pending`}>
        <label>
          新增{title(slot)}
          <textarea value={value} onChange={(e) => setValue(e.target.value)} maxLength={600} />
        </label>
        <button
          type="button"
          disabled={!value.trim() || !writable}
          onClick={() => operation({ op: "add", module, slot, value: value.trim() })}
        >
          保留新增
        </button>
        <button type="button" onClick={() => setAdding(null)}>
          取消
        </button>
      </div>
    ) : (
      <button
        type="button"
        className="persona-add"
        disabled={!writable}
        onClick={() => {
          onEdit?.({});
          setAdding(slot);
          setEditing(null);
          setValue("");
        }}
      >
        ＋ 补充
      </button>
    ));

  const changedKeys = new Set(editChanges(persona, edit, tagLibrary).map((c) => c.key));
  /** One line of the report: label, then labels and/or text items. */
  const row = (
    label: string,
    opts: {
      fields?: string[];
      slots?: string[];
      module?: number;
      addSlot?: string;
      empty?: string;
      extra?: ReactNode;
      fieldEmpty?: ReactNode;
    },
  ) => {
    // Keep slot order so layered rows read 路人 → 普通粉丝 → 铁粉 → 打赏.
    const items = (opts.slots || []).flatMap((slot) => bySlot(slot));
    const labelled = (opts.slots?.length || 0) > 1;
    const missing = opts.slots?.map((s) => (kuaishou ? MISSING_KS : MISSING)[s]).find(Boolean);
    // A6：整行都还没有内容、又没有专门说明的行，不再逐行写「数据不足」（新账号一屏重复 8 次以上），
    // 收进本部分末尾的一句「这几项开播后自动补全：…」。正在修改时照常逐行显示，方便就地补充。
    const blank =
      !editing_ &&
      !items.length &&
      !missing &&
      !opts.empty &&
      !opts.extra &&
      opts.fieldEmpty === undefined &&
      (opts.fields || []).every((f) => !tags(f).length);
    if (blank) {
      pendingRows.push(label);
      return null;
    }
    // D1：这一行有还没保存的修改：左侧琥珀竖条，标「已改」。
    const changed =
      opts.slots?.some((slot) => changedKeys.has(`slot:${slot}`)) || opts.fields?.some((f) => changedKeys.has(`field:${f}`));
    return (
      <div className={`pr-row${changed ? " pr-row-changed" : ""}`} key={label}>
        <div className="pr-label">
          {label}
          {changed && <i className="pr-changed">已改</i>}
        </div>
        <div className="pr-value">
          {opts.fields?.map((f) => (
            <div className="pr-field" key={f}>
              {opts.fields!.length > 1 && <small>{tagLibrary?.[f]?.title || FIELD_TITLES[f] || ""}</small>}
              {chips(f, opts.fieldEmpty)}
            </div>
          ))}
          {items.slice(0, ROW_LIMIT).map((item) => renderEntry(item, labelled))}
          {items.length > ROW_LIMIT && (
            <details className="pr-more">
              <summary>展开其余 {items.length - ROW_LIMIT} 条</summary>
              {items.slice(ROW_LIMIT).map((item) => renderEntry(item, labelled))}
            </details>
          )}
          {opts.slots && !items.length && !opts.fields && (
            <span className="pr-muted">{missing || opts.empty || "数据不足，开播后会继续补充"}</span>
          )}
          {opts.extra}
          {opts.module && opts.addSlot && adder(opts.module, opts.addSlot)}
        </div>
      </div>
    );
  };

  const stage = persona.account_stage,
    rich = persona.richness,
    peers = persona.peers,
    fans = stage?.fan_structure,
    // Live speech describes a live-first streamer better than one or two works (same order as
    // the on-air card: live_session entries rank first).
    tone = bySlot("tone").find((e) => e.origin === "live_session") || bySlot("tone")[0],
    live = persona.live_portrait,
    drafts = liveDrafts(persona),
    noWorks = persona.material_basis === "no_works",
    fewWorks = persona.material_basis === "few_works",
    presence = presenceFacts(persona).filter((e) => e.status !== "rejected"),
    // D11：资料很少（播伴自己还没了解到几条）时，先问三件事。
    sparse = entries.filter(learnedEntry).length < 3;
  // 已经知道的那几件不再问（它们在下面的完整画像里）。
  const threeTodo = THREE_THINGS.filter((thing) => !entries.some((e) => e.slot === thing.slot && e.status !== "rejected"));
  // 子节点（各行）先于 section() 求值：行把空着的标签记进 pendingRows，section() 取走后清空。
  const section = (n: number, children: ReactNode, label = moduleTitles[n - 1]) => {
    const pending = pendingRows.splice(0);
    return (
      <details className="pr-section" key={label} open={editing_ || undefined} data-part={n}>
        <summary>
          <h4>{label}</h4>
        </summary>
        <div className="pr-body">
          {children}
          {pending.length > 0 && (
            <p className="pr-muted pr-pending">
              {pending.length === 1 ? "这一项" : `这 ${pending.length} 项`}开播后自动补全：{pending.join("、")}
            </p>
          )}
        </div>
      </details>
    );
  };

  return (
    <article className={`persona-report ${compact ? "compact" : ""}`} aria-label="主播画像">
      <header className="pr-summary" aria-label="画像概览">
        {(edit?.account_type || persona.account_type?.kind) === "group" && (
          <span className="pill pr-group-pill" title={(persona.account_type?.signals || []).join("；")}>
            多人厅 / 公会账号
          </span>
        )}
        {/* D11：状态标签只有三种。 */}
        <span className="pill">{portraitStage(persona, running)}</span>
        {!summaryAbove && (
          <>
            <h3>
              {tone
                ? `「${tone.value}」`
                : live?.one_line
                  ? `「${live.one_line}」`
                  : "一句话人设还在整理"}
            </h3>
            <p className="pr-story">
              {personaSummaryText(persona, goal) || "资料还不多，画像会随分析和开播陪跑慢慢补全。"}
            </p>
          </>
        )}
        {(edit?.account_type || persona.account_type?.kind) === "group" && (
          <p className="pr-muted pr-group-note">
            这是多人厅 / 公会账号：下面描述的是这个厅，不是某一位主播。具体是谁在播，以直播里为准。
          </p>
        )}
        {live && drafts.length > 0 && (
          <section className="pr-live" aria-label="从直播里补充的画像">
            <b>从直播里补充的画像</b>
            <p>
              来自 {localDay(live.generated_at)} 的陪跑
              {live.room_title ? `「${live.room_title}」` : ""}
              {live.minutes ? `（约 ${live.minutes} 分钟）` : ""}：用你的直播原话、弹幕和现场理解补充了{" "}
              {drafts.length} 条，已经保存，下次开播直接用。不准的点「修改」删掉或改写。
            </p>
            {!!live.unknowns?.length && (
              <p className="pr-muted">这场还看不出来：{live.unknowns.join("；")}</p>
            )}
          </section>
        )}
        {/* D11：名片下面已经说过「主页还没有作品」，这里不再重复。 */}
        {(noWorks || fewWorks) && !live && !(noWorks && summaryAbove) && (
          <section className="pr-noworks" aria-label={noWorks ? "主页暂无作品" : "主页作品很少"}>
            <b>
              {noWorks
                ? "主页还没有公开作品，先用能拿到的资料做出基础版画像"
                : `主页只有 ${persona.coverage?.works ?? "少量"} 条作品，下面的人设主要来自这些作品，可能和你直播时不一样`}
            </b>
            <ul>
              {presence.map((e) => (
                <li key={e.id}>{e.value}</li>
              ))}
              {!presence.length && <li>主页资料较少，只读到了昵称和简介。</li>}
            </ul>
            {noWorks ? (
              <p>
                <b>还不知道：</b>说话风格、才艺、常聊话题、
                {Object.keys(persona.audience_panel?.distributions || {}).length
                  ? "直播间里具体是哪些观众（粉丝整体分布见「看看数据概况」）。"
                  : "观众构成。"}
                {live ? "" : "首次陪跑结束后会用直播内容自动补全。"}
              </p>
            ) : (
              <p>首次陪跑结束后会用你的直播原话自动补全说话风格、才艺和常聊话题。</p>
            )}
          </section>
        )}
        <div className="pr-goal" id={`${idPrefix}persona-goal-row`}>
          <label htmlFor={`${idPrefix}persona-goal`}>本阶段运营目标</label>
          {onEdit ? (
            <select
              id={`${idPrefix}persona-goal`}
              aria-label="当前运营目标"
              value={goal}
              disabled={!writable}
              onChange={(e) => onEdit({ goal: e.target.value })}
            >
              {!stored && <option value="">暂不选</option>}
              {goalOptions.map((v) => (
                <option key={v} value={v}>
                  {v}
                  {!stored && v === recommendation.goal ? "（推荐）" : ""}
                </option>
              ))}
            </select>
          ) : (
            <b>{goal || "未选择"}</b>
          )}
          <small>
            {goal
              ? goalHints[goal] || ""
              : `可以不选；选了建议会更贴近。推荐「${recommendation.goal}」：${recommendation.reason}。`}
          </small>
        </div>
        {editing_ && (
          <div className="pr-goal pr-account-type">
            <label htmlFor={`${idPrefix}persona-account-type`}>账号类型</label>
            <select
              id={`${idPrefix}persona-account-type`}
              value={edit?.account_type || persona.account_type?.kind || "personal"}
              disabled={!writable}
              onChange={(e) => onEdit?.({ account_type: e.target.value as "group" | "personal" })}
            >
              <option value="personal">个人主播</option>
              <option value="group">多人厅 / 公会账号（几位主播轮流播）</option>
            </select>
            <small>认错了可以在这里改，之后重新分析也按你选的来。</small>
          </div>
        )}
        {onEdit && (
          <div className="pr-edit-toggle">
            <button
              type="button"
              className={editMode ? "on" : ""}
              aria-expanded={editMode}
              onClick={() => {
                if (editMode) {
                  setEditing(null);
                  setAdding(null);
                  setTagField(null);
                }
                setEditMode((v) => !v);
              }}
            >
              {editMode ? "收起修改" : "修改"}
            </button>
            <small>
              {editMode
                ? "下面每一项都可以改写、删除或补充；改完点「保存修改」。"
                : "画像已保存，陪跑和播前准备都会用它。哪里不像你，点「修改」，或直接跟播伴AI助理说。"}
            </small>
          </div>
        )}
        <details className="pr-facts">
          <summary>看看数据概况</summary>
          <div className="pr-summary-grid">
            <div>
              <small>核心人设</small>
              {chips("core_style", "数据不足", false)}
            </div>
            <div>
              <small>账号阶段</small>
              <b>{stageText(stage)}</b>
            </div>
            <div>
              <small>视频粉 / 直播粉</small>
              <b>
                {fans?.live_share === null || fans?.live_share === undefined
                  ? "开播后统计"
                  : `${pct(fans.video_share)} / ${pct(fans.live_share)}`}
              </b>
            </div>
            <div>
              <small>资料够不够</small>
              <b>{rich ? (rich.score >= 60 ? "够用" : "还差直播数据") : "—"}</b>
            </div>
          </div>
          {rich && <p className="pr-rich-text">{rich.text}</p>}
        </details>
      </header>

      {dataAccess && kuaishou && (
        <section className="pr-access" aria-label="数据完整度">
          <p>{KS_CONNECT_NOTE}</p>
          <p className="pr-muted">直播粉结构、打赏和活跃时段会在开播陪跑后逐步统计。</p>
          {dataAccess.live_sessions > 0 && <small>已陪跑统计 {dataAccess.live_sessions} 场直播</small>}
        </section>
      )}
      {dataAccess && !kuaishou && (
        <section className={`pr-access ${dataAccess.authorized ? "on" : ""}`} aria-label="数据完整度">
          {dataAccess.authorized ? (
            <p>
              已连接抖音账号：直播粉结构、打赏、粉丝团和活跃时段在更新画像时按你本人账号的数据统计。
            </p>
          ) : (
            <>
              <p>
                连接抖音账号后，这几项会自动用你本人账号的数据补全：{dataAccess.unlocks.join("、")}。
              </p>
              <p className="pr-muted">{publicDataWording(dataAccess.note)}</p>
              {onConnect && dataAccess.can_connect !== false && (
                <button type="button" onClick={onConnect}>
                  去连接抖音账号
                </button>
              )}
            </>
          )}
          {dataAccess.live_sessions > 0 && <small>已陪跑统计 {dataAccess.live_sessions} 场直播</small>}
        </section>
      )}

      {editing_ && sparse && threeTodo.length > 0 && (
        <section className="pr-three" aria-label={`先告诉播伴AI ${threeTodo.length} 件事`}>
          <h4>先告诉播伴AI {threeTodo.length} 件事</h4>
          {threeTodo.map((thing) => {
            const id = `${idPrefix}pr-three-${thing.slot}`;
            const value = (three[thing.slot] || "").trim();
            const keep = () => {
              operation({ op: "add", module: thing.module, slot: thing.slot, value });
              setThree((v) => ({ ...v, [thing.slot]: "" }));
            };
            return (
              <div className="pr-three-item" key={thing.slot}>
                <label htmlFor={id}>{thing.label}</label>
                <div className="pr-three-input">
                  <input
                    id={id}
                    value={three[thing.slot] || ""}
                    maxLength={120}
                    placeholder={thing.placeholder}
                    disabled={!writable}
                    onChange={(e) => setThree((v) => ({ ...v, [thing.slot]: e.target.value }))}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && value) {
                        e.preventDefault();
                        keep();
                      }
                    }}
                  />
                  <button type="button" className="btn btn-outline btn-sm" disabled={!writable || !value} onClick={keep}>
                    记下
                  </button>
                </div>
              </div>
            );
          })}
          <small>记下后点「保存修改」就生效；其余的可以在下面「更多可填项」里补，也可以开播陪跑后自动补全。</small>
        </section>
      )}
      <MoreFields folded={editing_ && sparse}>
      <h4 className="pr-detail-title">
        主播画像 · {6 + (rich ? 1 : 0) + (peers ? 1 : 0)} 个部分
        <small>{editing_ ? "正在逐项修改" : "点开任意一部分查看细节"}</small>
      </h4>
      {section(
        1,
        <>
          {row("基础信息", { slots: ["basic_info"] })}
          {row("身份", { slots: ["real_identity"], module: 1, addSlot: "real_identity" })}
          {row("地域特征", {
            fields: ["dialect"],
            slots: ["dialect_region"],
            fieldEmpty: ip ? (
              <span className="pr-chip program" title="数据统计：平台显示的IP属地，不代表口音">
                IP属地：{ip}
                <em>数据统计</em>
              </span>
            ) : undefined,
          })}
          {row("人设标签", { fields: ["core_style", "supplementary"] })}
          {row("一句话人设", { slots: ["tone"], module: 1, addSlot: "tone" })}
          {row("性格标签", { fields: ["personality", "emotion", "distance"] })}
        </>,
      )}
      {section(
        2,
        <>
          {row("说话特征", { fields: ["pace", "sentence_length", "voice_texture"], slots: ["dialect_words"] })}
          {row("说话要点", { slots: ["speech_do"], module: 2, addSlot: "speech_do" })}
          {row("说话忌讳", { slots: ["speech_dont"], module: 2, addSlot: "speech_dont" })}
          {row("常说的语气词", { slots: ["particles"], empty: "待直播沉淀" })}
          {row("口头禅、标志性短句", { slots: ["catchphrase"], module: 2, addSlot: "catchphrase", empty: "待直播沉淀" })}
          {row("喜欢用的句式", { fields: ["sentence_type"], slots: ["sentence_pattern"] })}
          {row("常说的梗", { slots: ["memes"], module: 2, addSlot: "memes", empty: "待直播沉淀" })}
          {row("文案习惯", { fields: ["copy_style"], slots: ["punctuation", "emoji", "multilingual"] })}
        </>,
      )}
      {section(
        3,
        <>
          {row("主营内容标签", { fields: ["content_interest"], slots: ["talent"] })}
          {row("可延伸话题池", { slots: ["topic"], module: 3, addSlot: "topic" })}
          {row("固定互动玩法", { slots: ["interaction_game"], module: 3, addSlot: "interaction_game" })}
          {row("话题禁区", {
            slots: ["persona_boundary", "privacy_boundary", "compliance_boundary", "controversy_boundary"],
            extra: editing_ && (
              <label className="pr-inline">
                和人设冲突、你不想聊的话题
                <textarea
                  aria-label="人设禁区"
                  placeholder="可留空"
                  value={edit?.boundaries || ""}
                  disabled={!writable}
                  maxLength={600}
                  onChange={(e) => onEdit({ boundaries: e.target.value })}
                />
              </label>
            ),
          })}
          {!!persona.controversy_candidates?.length && (
            <div className="pr-row">
              <div className="pr-label">可能的争议话题</div>
              <div className="pr-value">
                {persona.controversy_candidates.map((candidate) => {
                  const selected = edit?.accepted_controversy_ids?.includes(candidate.id);
                  return (
                    <div className="pr-entry" key={candidate.id}>
                      <p>
                        <b>{candidate.topic}</b>：{candidate.boundary}
                      </p>
                      <details className="persona-evidence">
                        <summary>核对评论原文</summary>
                        {candidate.supports.map((s) => (
                          <blockquote key={s.evidence_id}>{s.quote}</blockquote>
                        ))}
                      </details>
                      {candidate.status === "accepted" ? (
                        <small>已采纳为禁区</small>
                      ) : (
                        <small>{selected ? "已选，保存后生效" : "未采纳，不作为禁区"}</small>
                      )}
                      {candidate.status !== "accepted" &&
                        editing_ && (
                          <button
                            type="button"
                            disabled={!writable}
                            onClick={() =>
                              onEdit({
                                accepted_controversy_ids: selected
                                  ? (edit?.accepted_controversy_ids || []).filter((id) => id !== candidate.id)
                                  : [...(edit?.accepted_controversy_ids || []), candidate.id],
                              })
                            }
                          >
                            {selected ? "撤销本次采纳" : "采纳为禁区"}
                          </button>
                        )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}
          {row("碰到禁区时的兜底话术", { slots: ["taboo_fallback"], module: 3, addSlot: "taboo_fallback" })}
        </>,
      )}
      {section(
        4,
        <>
          {row("粉丝基础属性", { slots: ["demographics"] })}
          {row("打赏能力", { slots: ["gift_capacity"] })}
          {row("粉丝团占比", { slots: ["fanclub_share"] })}
          {row("活跃时间", { slots: ["active_time"] })}
          {!compact && persona.audience_panel && (
            <details className="pr-panel">
              <summary>查看粉丝分布明细</summary>
              <AudiencePanel panel={persona.audience_panel} followers={followers} onReread={onReread} />
            </details>
          )}
          {row("粉丝来看什么", { fields: ["fan_needs"], slots: ["comment_keywords", "questions"] })}
          {row("粉丝圈层标签", { fields: ["fan_interest", "crowd"] })}
          {row("分层互动", {
            slots: ["stranger_strategy", "follower_strategy", "fanclub_strategy", "gift_small", "gift_medium", "gift_large"],
          })}
          {row("常见场景回复", {
            slots: ["praise_template", "question_template", "song_template", "negative_template"],
          })}
        </>,
      )}
      {section(
        5,
        <>
          {row("评论区互动习惯", {
            fields: ["reply_style", "reply_length", "proactive"],
            slots: ["reply_rate", "reply_preference", "reply_question"],
          })}
          {row("直播间互动习惯", {
            slots: [
              "live_opening",
              "live_closing",
              "gift_thanks",
              "follow_thanks",
              "welcome",
              "follow_guide",
              "fanclub_guide",
              "rescue",
              "retention",
            ],
          })}
          {row("互动分寸", { fields: ["joke_scale", "negative_handling"] })}
        </>,
      )}
      {section(
        6,
        <>
          <div className="pr-row">
            <div className="pr-label">粉丝结构</div>
            <div className="pr-value">
              <p>
                视频粉占比 <b>{pct(fans?.video_share)}</b> · 直播粉占比 <b>{pct(fans?.live_share)}</b>
              </p>
              {fans?.note && <small className="pr-muted">{publicDataWording(fans.note)}</small>}
            </div>
          </div>
          <div className="pr-row">
            <div className="pr-label">账号阶段</div>
            <div className="pr-value">
              <p>
                <b>{stageText(stage)}</b>
                {stage?.focus && <> · 回复侧重：{stage.focus}</>}
              </p>
              {stage?.basis && <small className="pr-muted">{publicDataWording(stage.basis)}</small>}
            </div>
          </div>
          <div className="pr-row">
            <div className="pr-label">当前运营目标</div>
            <div className="pr-value">
              <p>
                <b>{goal || "未选择"}</b>
                {onEdit && <small className="pr-muted"> · 在最上面的总结框里修改</small>}
              </p>
              {goalHints[goal] && <small className="pr-muted">{goalHints[goal]}</small>}
            </div>
          </div>
          {row("增长与互动", { slots: ["growth_trend", "interaction_baseline"] })}
        </>,
      )}
      {rich &&
        section(
          7,
          <>
            <p className="pr-score">
              <b>{rich.score >= 60 ? "资料够用" : "还差直播数据"}</b> · {rich.text}
            </p>
            <ul className="pr-confidence">
              {Object.entries(rich.confidence).map(([k, v]) => (
                <li key={k}>
                  <span>{k}</span>
                  <i style={{ width: `${v}%` }} />
                  <b>{v >= 70 ? "足" : v >= 40 ? "一般" : "少"}</b>
                </li>
              ))}
            </ul>
            <small className="pr-muted">{publicDataWording(rich.note)}</small>
          </>,
          "资料够不够",
        )}
      {peers &&
        section(
          8,
          peers.visible ? (
            <>
              <div className="pr-row">
                <div className="pr-label">同类粉丝关注</div>
                <div className="pr-value pr-chips">
                  {peers.fan_directions?.map((d) => (
                    <span className={`pr-chip ${d.relevance === "高关联" ? "high" : ""}`} key={d.tag} title={publicDataWording(d.basis)}>
                      {d.tag}
                      <em>{d.relevance}</em>
                    </span>
                  ))}
                </div>
              </div>
              <div className="pr-row">
                <div className="pr-label">同类型账号内容</div>
                <div className="pr-value pr-chips">
                  {peers.same_type_directions?.map((d) => (
                    <span className="pr-chip" key={d.tag}>
                      {d.tag}
                    </span>
                  ))}
                </div>
              </div>
              <small className="pr-muted">{publicDataWording(peers.note)}</small>
            </>
          ) : (
            <p className="pr-muted">{publicText(peers.message, "同类主播的数据暂时没有取到。")}</p>
          ),
          peers.title,
        )}
      </MoreFields>
      {running && (
        <p role="status">
          画像还没全部完成，整理完会自动更新；你改过的内容会保留，不会被覆盖。
        </p>
      )}
    </article>
  );
}

/** D11：资料很少时，完整画像的其余各项折叠成「更多可填项」。 */
function MoreFields({ folded, children }: { folded: boolean; children: ReactNode }) {
  if (!folded) return <>{children}</>;
  return (
    <details className="pr-more-fields">
      <summary>更多可填项</summary>
      {children}
    </details>
  );
}

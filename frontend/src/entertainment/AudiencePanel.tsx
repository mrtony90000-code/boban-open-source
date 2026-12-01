import { DesignIcon } from "./design";
import "./portraitReport.css";
import { publicDataWording } from "./publicWording";
const DIMENSION_LABELS: Record<string, string> = {
  gender: "性别",
  age: "年龄",
  province: "省份",
  city: "城市",
  city_tier: "城市等级",
  interest: "兴趣",
  device_brand: "手机品牌",
  crowd: "人群",
  active_time: "活跃时段",
};
const PANEL_DIMENSIONS = [
  "gender",
  "age",
  "province",
  "interest",
  "city_tier",
  "active_time",
];

const pct = (value: number) => `${Math.round(value * 100)}%`;

/** D9：粉丝少于这个数时不下人群结论（后端同名常量 persona/audience_gate.py）。 */
export const MIN_FANS_FOR_AUDIENCE = 100;
export const FEW_FANS_TEXT = "粉丝还少，暂时看不出规律，开播几场后再看";
/** 账号现在已过 100，但存下的画像当时粉丝太少、没留分布。 */
export const GROWN_FANS_TEXT = "粉丝已经过 100，重新分析后能看到规律";
/** 快手画像的观众情况只按公开评论推断（后端 service.KS_AUDIENCE_SOURCE 同义）。 */
export const KS_AUDIENCE_NOTE = "快手没有公开的粉丝统计，这里的观众情况只根据公开评论推断，不代表全部粉丝。";
/** 粉丝数：非负整数（56、56.0），或有的来源原样透传的纯数字字符串（如 "56"）；
    其它（布尔、"56.0"、「1.2万」）当不知道。后端 persona/audience_gate._count 同一规则。 */
export function fanCount(value: unknown): number | null {
  if (typeof value === "number") return Number.isInteger(value) && value >= 0 ? value : null;
  if (typeof value === "string" && /^\s*\d+\s*$/.test(value)) return Number(value.trim());
  return null;
}
/** few：粉丝太少，不下结论；grown：账号已过门槛但存下的画像没有分布（要重新读取）；ok：照常。
    知道账号粉丝数时以它为准；不知道时看后端打的小样本标记（small_sample）。 */
export function audienceState(panel: any, followers?: unknown): "few" | "grown" | "ok" {
  const count = fanCount(followers);
  if (count === null) return panel?.small_sample ? "few" : "ok";
  if (count < MIN_FANS_FOR_AUDIENCE) return "few";
  return panel?.small_sample ? "grown" : "ok";
}
export function fewFans(panel: any, followers?: unknown): boolean {
  return audienceState(panel, followers) === "few";
}

// program references read as a source name, never as an internal key.
const ACCOUNT_REFS: Record<string, string> = {
  nickname: "昵称",
  bio: "简介",
  signature: "签名",
  ip_location: "IP 属地",
  public_age: "公开年龄",
  followers: "粉丝数",
};
function accountCitation(ref: string) {
  const field = ref.startsWith("account:") ? ref.slice(8) : "";
  return field ? { kind: "account", text: `账号资料 · ${ACCOUNT_REFS[field] || "主页资料"}` } : null;
}

/** 点赞数：一万以上写「2.1 万赞」，和画像名片一致。 */
export function likesText(likes?: number | null) {
  if (typeof likes !== "number" || !Number.isFinite(likes) || likes < 0) return "";
  return likes >= 10_000
    ? `${(likes / 10_000).toFixed(likes >= 100_000 ? 0 : 1).replace(/\.0$/, "")} 万赞`
    : `${likes.toLocaleString("zh-CN")} 赞`;
}

function Citation({ item }: { id: string; item: any }) {
  if (!item) return null;
  if (item.kind === "account")
    return (
      <li className="pr-cite pr-cite-fact">
        <span className="pr-cite-tag">账号资料</span>
        <p>{item.text}</p>
      </li>
    );
  if (item.kind === "fact")
    return (
      <li className="pr-cite pr-cite-fact">
        <span className="pr-cite-tag">数据统计</span>
        <p>{publicDataWording(item.text)}</p>
      </li>
    );
  const tag =
    item.kind === "work"
      ? "作品"
      : item.by_author
        ? "主播回复"
        : item.kind === "reply"
          ? "观众回复"
          : ["transcript", "audio", "asr"].includes(item.kind)
            ? "口播转写"
            : item.kind === "comment"
              ? "观众评论"
              : "来源材料";
  return (
    <li className="pr-cite">
      <span className="pr-cite-tag">{tag}</span>
      <p>
        {item.kind === "work" ? item.text || "（无文案）" : `「${item.text}」`}
      </p>
      <small>
        {likesText(item.likes)}
        {item.kind !== "work" &&
          item.work_title &&
          ` · 在《${item.work_title}》下`}
        {typeof item.url === "string" && /^https?:\/\//.test(item.url) && (
          <>
            {" "}
            ·{" "}
            <a href={item.url} target="_blank" rel="noreferrer noopener">
              打开作品
            </a>
          </>
        )}
      </small>
    </li>
  );
}

export function PersonaEvidence({
  refs,
  citations,
}: {
  refs: string[];
  citations: Record<string, any>;
}) {
  const shown = refs.filter((ref) => citations?.[ref] || accountCitation(ref));
  if (!shown.length)
    return <p className="pr-cite-empty">这条依据暂未能展示。</p>;
  return (
    <ul className="pr-cites">
      {shown.map((ref) => (
        <Citation key={ref} id={ref} item={citations?.[ref] || accountCitation(ref)} />
      ))}
    </ul>
  );
}

function Bars({ rows }: { rows: any[] }) {
  // D9：0% 的行不画条。
  return (
    <ul className="pr-bars">
      {rows.filter((row) => typeof row?.share === "number" && Math.round(row.share * 100) > 0).slice(0, 5).map((row) => (
        <li key={row.name}>
          <span className="pr-bar-name">{row.name}</span>
          <span className="pr-bar-track">
            <span
              style={{ width: `${Math.max(3, Math.round(row.share * 100))}%` }}
            />
          </span>
          <b>{pct(row.share)}</b>
        </li>
      ))}
    </ul>
  );
}

export function AudiencePanel({
  panel,
  compact = false,
  followers,
  onReread,
}: {
  panel: any;
  compact?: boolean;
  /** 主页粉丝数（知道时传）：不到门槛就不画分布。 */
  followers?: unknown;
  /** 粉丝已过 100、存下的画像却没有分布时，给一个重新读取的入口。 */
  onReread?: () => void;
}) {
  const state = panel ? audienceState(panel, followers) : "ok";
  if (state !== "ok")
    return (
      <section className={`pr-audience pr-audience-few ${compact ? "pr-audience-compact" : ""}`} aria-label="粉丝画像">
        <p className="pr-note">{state === "grown" ? GROWN_FANS_TEXT : FEW_FANS_TEXT}</p>
        {state === "grown" && onReread && (
          <button type="button" className="btn btn-outline btn-sm" onClick={onReread}>
            重新分析
          </button>
        )}
      </section>
    );
  const distributions = panel?.distributions || {};
  const dims = PANEL_DIMENSIONS.filter(
    (name) => distributions[name]?.rows?.some((row: any) => typeof row?.share === "number" && Math.round(row.share * 100) > 0),
  ).slice(0, compact ? 3 : 6);
  const topics = panel?.interest_topics || [];
  const words = panel?.search_words || [];
  const authors = panel?.interest_authors || [];
  const growth = panel?.growth;
  if (
    !dims.length &&
    !topics.length &&
    !words.length &&
    !authors.length &&
    !growth
  )
    // 快手没有平台粉丝统计，说清楚观众情况从哪来，而不是留一块空白。
    return panel?.comments_only ? (
      <section className={`pr-audience pr-audience-few ${compact ? "pr-audience-compact" : ""}`} aria-label="粉丝画像">
        <p className="pr-note">{KS_AUDIENCE_NOTE}</p>
      </section>
    ) : null;
  return (
    <section
      className={`pr-audience ${compact ? "pr-audience-compact" : ""}`}
      aria-label="粉丝画像"
    >
      {growth?.new_fans != null && (
        <div className="pr-growth">
          <DesignIcon name="chart" />
          <span>
            近7天粉丝{" "}
            <b>
              {growth.new_fans >= 0 ? "+" : ""}
              {growth.new_fans}
            </b>
            {growth.new_likes != null && (
              <>
                {" "}
                · 新增获赞 <b>{growth.new_likes}</b>
              </>
            )}
            {growth.new_works != null && (
              <>
                {" "}
                · 新作品 <b>{growth.new_works}</b>
              </>
            )}
          </span>
        </div>
      )}
      {!!dims.length && (
        <div className="pr-dist-grid">
          {dims.map((name) => (
            <div key={name} className="pr-dist">
              <h5>粉丝{DIMENSION_LABELS[name] || name}</h5>
              <Bars rows={distributions[name].rows} />
              <small>{publicDataWording(distributions[name].source_label)}</small>
            </div>
          ))}
        </div>
      )}
      {!compact && !!topics.length && (
        <div className="pr-chips">
          <h5>粉丝近3天在关注</h5>
          <div>
            {topics.slice(0, 10).map((t: any) => (
              <span key={t.name}>#{t.name}</span>
            ))}
          </div>
        </div>
      )}
      {!compact && !!words.length && (
        <div className="pr-chips">
          <h5>粉丝近3天在搜</h5>
          <div>
            {words.slice(0, 12).map((w: any) => (
              <span key={w.word}>{w.word}</span>
            ))}
          </div>
        </div>
      )}
      {!compact && !!authors.length && (
        <div className="pr-chips">
          <h5>粉丝也在看的作者</h5>
          <div>
            {authors.slice(0, 10).map((a: any) => (
              <span key={a.nickname}>{a.nickname}</span>
            ))}
          </div>
        </div>
      )}
      <p className="pr-note">
        {panel?.notice ||
          "平台汇总的粉丝统计，不是逐个粉丝，也不等于直播间观众。"}
      </p>
    </section>
  );
}

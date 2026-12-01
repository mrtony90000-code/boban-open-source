import "./gateHint.css";

/** “抖音号一致/快手号一致/昵称一致”: why a search summary is listed first; identity is checked later. */
export function LookupMatchBadge({ item }: { item: any }) {
  const match = item?.summary_handle_match;
  const handleName = item?.platform === "kuaishou" ? "快手号" : "抖音号";
  if (item?.lookup_match === "handle_exact" || item?.lookup_match === "profile_link")
    return <span className="match-badge">已核对主页</span>;
  // 快手主页链接查到的账号，链接本身核对不了，请本人认一认。
  if (item?.lookup_match === "link_candidate") return <span className="match-badge">按链接查到 · 请认一认</span>;
  // 链接的主页一时读不到，先给链接本身，点开主页认一认，确认时再读一次。
  if (item?.lookup_match === "link_unread") return <span className="match-badge weak">主页暂时没读到 · 打开核对</span>;
  if (item?.lookup_match === "user_id_summary") return <span className="match-badge">ID 一致 · 待核对</span>;
  if (match === "exact")
    return <span className="match-badge">{handleName}一致 · {item?.lookup_verification?.status === "summary" ? "待核对" : "已核对主页"}</span>;
  if (match === "nickname") return <span className="match-badge">昵称一致 · 待核对</span>;
  if (match === "partial") return <span className="match-badge weak">部分相同</span>;
  return null;
}

/** The handle line for a Douyin candidate: summaries show the searched handle as unconfirmed. */
export function candidateHandle(item: any): string {
  if (item?.lookup_verification?.status !== "summary") return item?.handle || "未返回";
  return item?.summary_unique_hint ? `${item.summary_unique_hint}（搜索摘要，待主页核对）` : "待主页核对";
}

/** F14: the three taps that copy a profile share, drawn as steps (我 → ⋯ → 分享主页).
    快手也给（我 → 右上角菜单 → 分享主页），写通用说法。 */
export function ShareSteps({ platform = "douyin" }: { platform?: string } = {}) {
  const steps =
    platform === "kuaishou"
      ? [
          ["我", "打开快手 App，进入「我」的主页"],
          ["≡", "点右上角的菜单或分享按钮"],
          ["分享主页", "选「分享主页」→「复制链接」，回到这里粘贴"],
        ]
      : [
          ["我", "打开抖音 App，点右下角「我」"],
          ["⋯", "点右上角「⋯」"],
          ["分享主页", "点「分享主页」→「复制链接」，回到这里粘贴"],
        ];
  return (
    <>
    <p className="share-steps-lead">照这三步复制主页分享，粘贴回来最准：</p>
    <ol className="share-steps" aria-label="复制主页分享的三步">
      {steps.map(([key, text], index) => (
        <li key={key}>
          <span className="share-steps-key" aria-hidden="true">
            {key}
          </span>
          <small>
            <b>{index + 1}</b>
            {text}
          </small>
        </li>
      ))}
    </ol>
    </>
  );
}

/** when the three steps are drawn, the same steps are not repeated as text. */
export function withoutShareTip(notice: string): string {
  return notice.replace(PROFILE_LINK_TIP, "").replace(KS_PROFILE_LINK_TIP, "").replace(/填主页链接最准[^。]*。?/u, "").trim();
}

export const PROFILE_LINK_TIP =
  "填主页链接最准：抖音App点「我」→右上角「…」→分享主页→复制链接，把整段分享文字直接粘贴到这里。";
export const KS_PROFILE_LINK_TIP =
  "填主页链接最准：快手App点「我」→右上角菜单→分享主页→复制链接，把整段文字直接粘贴到这里。";
/** The copy-a-link tip for the chosen platform. */
export function profileLinkTip(platform: string): string {
  return platform === "kuaishou" ? KS_PROFILE_LINK_TIP : PROFILE_LINK_TIP;
}

/** Why a query is not sent at all: empty, or nothing a name or link is made of. */
export function queryProblem(query: string, platform = "douyin"): string {
  const text = query.trim();
  if (!text) return platform === "kuaishou" ? "先填快手号、昵称，或主页链接" : "先填抖音号、昵称，或粘贴主页分享";
  if (!/[\p{L}\p{N}]/u.test(text)) return "看起来不像账号或昵称，试试粘贴主页分享";
  // W-4：快手和抖音一样在本地拦乱码，不等查询超时才报错。
  const link = linkHost(text);
  if (link !== null) {
    const own = platform === "kuaishou" ? /(^|\.)(kuaishou\.com|chenzhongtech\.com|gifshow\.com|kwai\.com)$/i : /(^|\.)(douyin\.com|iesdouyin\.com|amemv\.com)$/i;
    if (!link || !own.test(link))
      return platform === "kuaishou" ? "这不像快手主页链接，请填快手号、昵称，或粘贴快手主页链接" : "这不像抖音主页链接，试试粘贴抖音主页分享";
  } else if (garbled(text)) {
    return platform === "kuaishou" ? "看起来不像账号或昵称，请检查输入，或粘贴快手主页链接" : "看起来不像账号或昵称，试试粘贴主页分享";
  }
  return "";
}

/** The host of a link in the input ("" for a link-looking text without a readable host), or null for no link.
    A real http(s) link wins over a bare domain-looking piece (share codes like "g@O.Cn" come before the link). */
function linkHost(text: string): string | null {
  const found = /(?:https?:\/\/|www\.)\S+/iu.exec(text) || /(?<![\w@.-])[\w-]+(?:\.[\w-]+)*\.(?:com|cn|net)\b\S*/iu.exec(text);
  if (!found) return null;
  const raw = found[0].replace(/^(?!https?:\/\/)/i, "https://");
  try {return new URL(raw).hostname.toLowerCase();} catch {return "";}
}

/** Keyboard-mash input: more punctuation/symbol marks than letters and digits, and either three kinds of
    marks with twice as many marks, or three times as many marks. Paired brackets don't count as a kind and
    emoji/skin-tone modifiers aren't marks: "小美~~~", "【小美】~" and "美👋🏻👋🏻" are nicknames,
    "%%%a%%%" is not. Same rule as the server's garbled_query. */
function garbled(text: string): boolean {
  const letters = (text.match(/[\p{L}\p{N}]/gu) || []).length;
  const marks = (text.match(/[\p{P}\p{Sm}\p{Sc}]/gu) || []).filter((c) => !"_.-@·・".includes(c));
  const kinds = new Set(marks.filter((c) => !/[\p{Ps}\p{Pe}]/u.test(c))).size;
  return text.length >= 4 && marks.length > letters && ((kinds >= 3 && marks.length >= 2 * letters) || marks.length >= 3 * letters);
}

/** What a candidate card may show: only checked facts, no “暂无数据”. */
/** K12: a compact count for a 56 px row (1.2万). */
export function shortCount(value: number): string {
  return value >= 10000 ? `${(value / 10000).toFixed(value >= 100000 ? 0 : 1).replace(/\.0$/, "")}万` : value.toLocaleString("zh-CN");
}

/** K12: one line for a compact candidate row: 抖音号 · 粉丝 · 作品 (summary numbers marked 约). */
/** 候选行都带抖音号；没核对过的标「待核对」（灰色小字），选中后照旧核验主页。
    `badged`: the row's match badge already says 待核对 (抖音号一致), so no second mark. */
export function candidateHandleParts(item: any): {handle: string; unverified: boolean; badged: boolean} {
  const facts = candidateFacts(item);
  if (facts.handle) return {handle: facts.handle, unverified: false, badged: false};
  const hint = item?.lookup_verification?.status === "summary" && typeof item?.summary_unique_hint === "string" ? item.summary_unique_hint.trim() : "";
  return {handle: hint, unverified: !!hint, badged: !!hint && item?.summary_handle_match === "exact"};
}

/** The rest of a compact row after the 抖音号: 粉丝 · 作品 · 简介 (summary numbers marked 约). */
export function candidateLine(item: any, platformName: string, withHandle = true): string {
  const facts = candidateFacts(item);
  const number = (value: unknown) => (typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : null);
  const summary = item?.lookup_verification?.status === "summary";
  const parts = candidateHandleParts(item);
  const handle = withHandle && parts.handle ? `${platformName}号 ${parts.handle}${parts.unverified && !parts.badged ? "（待核对）" : ""}` : "";
  const followers = facts.followers ?? (summary ? number(item?.summary_followers) : null);
  const works = facts.works ?? (summary ? number(item?.summary_works) : null);
  return [
    handle,
    followers !== null && `粉丝${summary && facts.followers === null ? "约" : ""} ${shortCount(followers)}`,
    works !== null && `${summary && facts.works === null ? "约 " : ""}${shortCount(works)} 个作品`,
    facts.bio,
  ].filter(Boolean).join(" · ");
}

export function candidateFacts(item: any): {
  handle: string;
  followers: number | null;
  works: number | null;
  bio: string;
} {
  const verified = item?.lookup_verification?.status !== "summary";
  const number = (value: unknown) =>
    typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : null;
  const bio = String(item?.bio || "").trim();
  const first = bio.split(/(?<=[。！？!?\n])/u)[0]?.trim() || "";
  return {
    handle: verified ? String(item?.handle || "") : "",
    followers: verified ? number(item?.followers) : null,
    works: number(item?.declared_works ?? item?.aweme_count),
    bio: first.length > 40 ? first.slice(0, 40) + "…" : first,
  };
}

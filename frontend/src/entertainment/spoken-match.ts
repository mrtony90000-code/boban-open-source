/* 「主播已念」——用转写和回复比对。
   和后端技能统计的 review_digest.spoken_match 是同一个办法（两个字一组，看回复里的字组有多少出现在
   主播的话里），只是门槛更严：这里判错会把还没念的卡换走，宁可漏判（多停几秒）也不错判。 */

/** 至少剩这么多个字组才比（太短的回复不判）。 */
export const MATCH_MIN_PAIRS = 4;
/** 命中比例门槛。技能统计用 15%，这里 35%。 */
export const MATCH_RATIO = 0.35;
/** 命中字组数门槛。 */
export const MATCH_SHARED = 4;

/** 两个字一组（去掉标点、空白和表情符号，字母数字和汉字保留），和后端 bigrams 一致。 */
export function bigrams(text: string | null | undefined): Set<string> {
  const clean = String(text || "").replace(/[^\p{L}\p{N}_]/gu, "");
  const chars = [...clean];
  const out = new Set<string>();
  for (let i = 0; i + 1 < chars.length; i++) out.add(chars[i] + chars[i + 1]);
  return out;
}

export type SpokenVerdict = { matched: boolean; ratio: number; shared: number; pairs: number };

/**
 * `say` 是回复，`heard` 是主播说的话，`source` 是观众弹幕原文：主播把弹幕念出来不算念了回复，
 * 所以先从回复的字组里去掉弹幕原文里也有的。
 */
export function spokenMatch(say: string, heard: string, source?: string | null): SpokenVerdict {
  const want = bigrams(say);
  for (const pair of bigrams(source)) want.delete(pair);
  if (want.size < MATCH_MIN_PAIRS) return { matched: false, ratio: 0, shared: 0, pairs: want.size };
  const got = bigrams(heard);
  let shared = 0;
  for (const pair of want) if (got.has(pair)) shared++;
  const ratio = shared / want.size;
  return { matched: shared >= MATCH_SHARED && ratio >= MATCH_RATIO, ratio, shared, pairs: want.size };
}

export type HeardPiece = {
  id?: string;
  piece_id: string;
  text: string;
  received_at?: string;
  speaker?: string;
};

/**
 * 主播在 `since` 之后（往前放 2 秒）说的话：排除对面主播、歌词；按收到时间排好，
 * 每段单独比，也把相邻两段连起来比（一句话可能被切成两段）。
 */
export function heardSince(
  pieces: HeardPiece[],
  since: number,
  labels: Record<string, string> | null | undefined,
  offsetMs = 0,
): string[] {
  const usable = pieces
    .filter((piece) => {
      if (!piece.text?.trim()) return false;
      if (piece.speaker === "opponent") return false;
      const label = labels?.[piece.id || ""] || labels?.[piece.piece_id];
      if (label === "唱歌歌词") return false;
      const at = Date.parse(piece.received_at || "") - offsetMs;
      return Number.isFinite(at) && at >= since - 2000;
    })
    .sort((a, b) => Date.parse(a.received_at || "") - Date.parse(b.received_at || ""));
  const out = usable.map((piece) => piece.text);
  for (let i = 0; i + 1 < usable.length; i++) out.push(usable[i].text + usable[i + 1].text);
  return out;
}

/** 回复在这些话里是否被念了。 */
export function saidAny(say: string, heard: string[], source?: string | null): boolean {
  return heard.some((text) => spokenMatch(say, text, source).matched);
}

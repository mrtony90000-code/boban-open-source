/* S-3: how viewer names and viewer text are shown on screen. Shared by the live page
   (stage card, 点名条, 接下来) and the review page: import from "./display-text".

   - A platform default nickname (「用户1000000000159」, or a nickname that is only a long number) is
     not something anyone can read out or recognise: it becomes 「用户…759」 (its last three digits,
     so two such viewers are still told apart), or 「这位朋友」 where a line is meant to be read aloud.
   - Platform emote codes like 「[爱心]」 become the emoji, or are dropped when there is no good match;
     other bracketed words (a song title 「[晴天]」) are left alone.
   Only what is shown changes; stored data and what is sent back to the server stay as they were. */

/** A nickname that is the platform's 「用户」 + digits default, or nothing but a long number. */
const DEFAULT_NICK = /^(?:用户)?[\s_-]*\d{7,}$/;
/** The 「用户」 + digits default inside running text (a line of chat, a card that names the viewer).
 * A bare long number in text is left alone: it may be a score, an ID or a phone number, not a name. */
const DEFAULT_NICK_IN_TEXT = /用户\d{7,}/g;

/** True for 「用户1000000000159」 / 「1000000000159」 style nicknames. */
export function isDefaultNickname(name: string | null | undefined): boolean {
  return DEFAULT_NICK.test(String(name ?? "").trim());
}

const tail = (digits: string) => `用户…${digits.slice(-3)}`;

/**
 * The nickname as shown on screen. A default/number-only nickname becomes 「用户…759」, or
 * 「这位朋友」 with `{spoken: true}` (for lines the streamer reads out). Other names are kept, with
 * emote codes cleaned.
 */
export function displayNickname(name: string | null | undefined, options: {spoken?: boolean} = {}): string {
  const raw = String(name ?? "").trim();
  if (DEFAULT_NICK.test(raw)) return options.spoken ? "这位朋友" : tail(raw.replace(/\D/g, ""));
  return cleanEmotes(raw).trim() || raw;
}

/** Platform emote names and the emoji shown for them ("" = a known emote with no good emoji: dropped). */
export const EMOTE_EMOJI: Readonly<Record<string, string>> = {
  爱心: "❤️", 心: "❤️", 比心: "🫶", 送心: "💗", 心碎: "💔", 玫瑰: "🌹", 鲜花: "🌹", 花: "🌹", 凋谢: "🥀",
  微笑: "🙂", 不失礼貌的微笑: "🙂", 笑: "😄", 大笑: "😄", 憨笑: "😄", 呲牙: "😁", 大金牙: "😁", 尬笑: "😅",
  笑哭: "😂", 偷笑: "🤭", 奸笑: "😏", 坏笑: "😏", 得意: "😏", 捂脸: "🤦", 害羞: "☺️", 红脸: "☺️",
  可爱: "😊", 调皮: "😜", 舔屏: "🤤", 色: "😍", 吻: "😘", kiss: "😘", 亲亲: "😘", 飞吻: "😘",
  抱抱: "🤗", 拥抱: "🤗", 求抱抱: "🤗", 酷: "😎", 酷拽: "😎", 机智: "😏", 灵机一动: "💡", 灵光一闪: "💡",
  流泪: "😢", 快哭了: "🥲", 大哭: "😭", 哭: "😭", 泪奔: "😭", 泣不成声: "😭", 委屈: "🥺", 可怜: "🥺",
  生气: "😠", 发怒: "😡", 抓狂: "😫", 惊讶: "😮", 震惊: "😱", 惊呆: "😱", 惊恐: "😱", 恐惧: "😨",
  擦汗: "😅", 尴尬: "😅", 黑线: "😓", 疑问: "❓", what: "❓", 发呆: "😶", 石化: "😶", 我想静静: "😶",
  白眼: "🙄", 翻白眼: "🙄", 斜眼: "🙄", 鄙视: "😒", 撇嘴: "😒", 皱眉: "😟", 绝望: "😩", 衰: "😩",
  哈欠: "🥱", 困: "😪", 睡: "😴", 晕: "😵", 生病: "😷", 吐: "🤮", 吐血: "🤮", 思考: "🤔", 嘘: "🤫",
  看: "👀", 不看: "🙈", 吃瓜群众: "🍉", 抠鼻: "", 打脸: "", 雾霾: "", 去污粉: "", 绿帽子: "",
  赞: "👍", 点赞: "👍", 给力: "👍", 强: "💪", 强壮: "💪", 加油: "💪", 一起加油: "💪", 鼓掌: "👏",
  小鼓掌: "👏", 握手: "🤝", 抱拳: "🙏", 合十: "🙏", 胜利: "✌️", 耶: "✌️", OK: "👌", ok: "👌",
  拳头: "👊", 碰拳: "👊", 击掌: "🙌", 再见: "👋", 互粉: "🤝", 加好友: "🤝", 钱: "💰", 红包: "🧧",
  礼物: "🎁", 蛋糕: "🎂", 啤酒: "🍺", 干杯: "🍻", 咖啡: "☕", 西瓜: "🍉", 太阳: "☀️", 月亮: "🌙",
  晚安: "🌙", 星星: "⭐", 火: "🔥", 炸弹: "💣", 庆祝: "🎉", 撒花: "🎉", 666: "666", V5: "👍",
  // Missing above.
  圣诞帽: "🎅", 巧克力: "🍫", candy: "🍬", 糖葫芦: "🍡", 鞭炮: "🧨", 打call: "📣", 杀马特: "",
  // More platform emote names: faces, gestures, food, festive and gift-like ones.
  做鬼脸: "😜", 吐舌: "😛", 摸头: "🤗", 抱一抱: "🤗", 嘿哈: "😄", 流鼻血: "🤤", 呆无辜: "😶", 无辜: "🥺",
  摊手: "🤷", 无语: "😑", 汗: "😓", 惊喜: "🤩", 爱你: "🥰", 闭嘴: "🤐", 难过: "😞", 哼: "😤", 傲慢: "😤",
  鼾睡: "😴", 敲打: "", 骷髅: "💀", 便便: "💩", 猪头: "🐷", 狗头: "🐶", 二哈: "🐶", 猫: "🐱", 熊猫: "🐼",
  拍手: "👏", 拜托: "🙏", 鞠躬: "🙇", 加一: "+1", 奶茶: "🧋", 喝奶茶: "🧋", 柠檬: "🍋", 草莓: "🍓",
  棒棒糖: "🍭", 冰淇淋: "🍦", 汉堡: "🍔", 薯条: "🍟", 饺子: "🥟", 月饼: "🥮", 灯笼: "🏮", 福: "🧧",
  烟花: "🎆", 气球: "🎈", 彩虹: "🌈", 雪花: "❄️", 闪电: "⚡", 音乐: "🎵", 麦克风: "🎤", 皇冠: "👑",
  钻石: "💎", 戒指: "💍", 口红: "💄", 火箭: "🚀", 飞机: "✈️", 嘴唇: "👄", 吃瓜: "🍉", 小心心: "💗",
};
/** An emote code: a short word in square brackets, e.g. 「[爱心]」「[666]」. Only known emote names
 * are touched; other bracketed words (a song title like 「[晴天]」) are kept as they were typed. */
const EMOTE = /\[([\u4e00-\u9fa5A-Za-z0-9]{1,8})\]/g;

/** Replaces known emote codes with emoji (or drops them) and tidies the spaces left behind. */
export function cleanEmotes(text: string | null | undefined): string {
  const raw = String(text ?? "");
  if (!raw.includes("[")) return raw;
  return raw
    .replace(EMOTE, (code, word: string) => (Object.hasOwn(EMOTE_EMOJI, word) ? EMOTE_EMOJI[word] : code))
    .replace(/[ \t]{2,}/g, " ");
}

/**
 * Viewer text as shown on screen: emote codes cleaned, and default nicknames inside the text
 * shortened the same way as {@link displayNickname}. Pass `names` (the viewers the text is about,
 * e.g. a card's target or the 点名条 names) so a number-only nickname written into the text is
 * replaced too; a bare long number that is not one of those names is left alone.
 */
export function displayText(
  text: string | null | undefined,
  options: {spoken?: boolean; names?: readonly (string | null | undefined)[]} = {},
): string {
  let out = cleanEmotes(text);
  const own = (options.names || [])
    .map((name) => String(name ?? "").trim())
    .filter((name) => DEFAULT_NICK.test(name))
    .sort((a, b) => b.length - a.length);
  for (const name of new Set(own))
    out = out.split(name).join(displayNickname(name, {spoken: options.spoken}));
  return out.replace(DEFAULT_NICK_IN_TEXT, (match) =>
    options.spoken ? "这位朋友" : tail(match.replace(/\D/g, "")),
  );
}

/** 礼物标价的单位。抖音是「钻」（抖币），快手是「快币」，两者都是 1 元 = 10。 */
export function giftUnit(platform: string | null | undefined): string {
 return platform === "kuaishou" ? "快币" : "钻";
}

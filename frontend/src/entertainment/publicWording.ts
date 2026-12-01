/**
 * 前端不露服务商。
 * 第二道防线：后端返回、在页面上显示的文字，过一遍这里再显示。
 * - 抖音自家数据产品名（巨量榜单、星图粉丝画像、抖音指数等）统一写「数据源资料」（D2）。
 *   只认完整的产品名，不碰「巨量粉丝」「像星图一样」这类正常中文。
 *   画像条目正文（含模型和主播写的）也按 D2 有意改写，所以主播写的「星图达人」会显示为「数据源资料」。
 * - 含外部服务商名称、模型名或技术原文的整句报错不直接显示，换成中性说明。
 */

/** 外部服务商、模型和技术原文。命中即视为不可展示的原文。 */
export const VENDOR_PATTERN = /deepseek|tikhub|doubao|豆包|腾讯云|tencent|火山引擎|火山方舟|字节跳动|第三方(?!面)|volcengine|volces|\bvolc\b|ark\.cn|\bep-\d{4,}|bytedance|douyincdn|\bflash\b(?!\s*light)|\basr\b|traceback|failed to fetch|\bhttp\s?\d{3}\b|\bupstream\b|\bquota\b|\brate.?limit|\btimed?\s?out\b|bad gateway|internal server error|connection refused|errno/i;
/** 程序码（小写下划线，如 provider_rate_limited、media_http_403）和驼峰异常名（如 QuotaExceeded）。
    区分大小写：首字母大写的昵称（如 Ada_Lee）、字母加数字的抖音号（如 ting_117766）不算。 */
const PROGRAM_CODE = /(?<![A-Za-z0-9])[a-z]+_[a-z]+(?:_[a-z0-9]+)*(?![A-Za-z0-9])|\b[A-Z]{2,}[A-Za-z]*Error\b|\b[A-Z][a-z]+(?:[A-Z][a-z]+)*(?:Error|Exception|Exceeded|Denied|Timeout|Forbidden|NotFound)\b|\bInvalid[A-Z][A-Za-z]+\b/;

/** 文中出现的完整产品名（后端程序标签和依据句里的写法）。 */
const DOUYIN_PRODUCT = /巨量星图(?:粉丝画像)?|巨量(?:榜单|算数|引擎)|星图(?:粉丝画像|公开城市|内容分类|逐日观测|达人|分类)|抖音指数(?:达人粉丝分析)?(?!级)|抖音热榜粉丝画像/g;
/** 单独作为来源名出现的程序标签（整段就是这个词时才改写）。 */
const DOUYIN_LABEL = /^(?:巨量|星图|抖音指数|抖音热榜)$/;
const PUBLIC_DATA = "数据源资料";
const REPEAT = new RegExp(`${PUBLIC_DATA}(?:\\s*(?:[、，,/]|和|及|与)?\\s*${PUBLIC_DATA})+`, "g");

/** 把抖音自家数据产品名改写为「数据源资料」，并合并相邻的重复。 */
export function publicDataWording<T>(text: T): T {
  if (typeof text !== "string" || !text) return text;
  if (DOUYIN_LABEL.test(text.trim())) return PUBLIC_DATA as T;
  return text.replace(DOUYIN_PRODUCT, PUBLIC_DATA).replace(REPEAT, PUBLIC_DATA) as T;
}

/** 来源名列表：改写后去重。 */
export function publicSourceLabels(labels?: readonly string[] | null): string[] {
  return [...new Set((labels || []).filter((label): label is string => typeof label === "string" && !!label).map(label => publicDataWording(label)))];
}

/** 是否含有不能给用户看的服务商或技术原文。 */
export function hasVendorText(text: unknown): boolean {
  return typeof text === "string" && (VENDOR_PATTERN.test(text) || PROGRAM_CODE.test(text));
}

/** 后端给的、要在页面上显示的一句话：含服务商或技术原文就换成 fallback，否则做 D2 改写。 */
export function publicText(text: unknown, fallback: string): string {
  if (typeof text !== "string" || !text.trim() || hasVendorText(text)) return fallback;
  return publicDataWording(text);
}

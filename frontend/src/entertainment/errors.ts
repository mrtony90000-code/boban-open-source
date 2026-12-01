/* 报错一律显示中文（第四批 F 线，Safari 兼容）。
   Safari 把很多浏览器内部错误报成英文，例如 Response.json() 读到非 JSON 时的
   "The string did not match the expected pattern."（DOMException SyntaxError），
   这类原文不能直接给主播看。服务端返回的中文说明原样保留。 */
const CJK = /[㐀-鿿]/;

const byName: Record<string, string> = {
 AbortError: "操作已取消，可以再试一次。",
 TimeoutError: "等待太久没有回应，请稍后重试。",
 NetworkError: "网络连接不稳定，请稍后重试。",
 NotAllowedError: "浏览器没有允许这项操作，请检查权限设置后重试。",
 NotFoundError: "没有找到需要的设备或内容。",
 NotReadableError: "设备正被其他程序占用，请关闭其他程序后重试。",
 NotSupportedError: "当前浏览器不支持这项功能，建议换用最新版 Chrome 或 Safari。",
 QuotaExceededError: "浏览器存储空间不足，请清理网站数据后重试。",
 SecurityError: "浏览器出于安全设置拒绝了这项操作，请检查网站权限。",
 SyntaxError: "服务返回的内容暂时无法读取，请稍后重试。",
 InvalidStateError: "页面状态已变化，请刷新后重试。",
};

/** A Chinese, user-facing message for any thrown value. */
export function chineseError(cause: unknown, fallback = "操作未完成，请稍后重试。"): string {
 if (typeof cause === "string") return CJK.test(cause) ? cause : fallback;
 if (!cause || typeof cause !== "object") return fallback;
 const value = cause as {name?: string; message?: string};
 if (value.message && CJK.test(value.message)) return value.message;
 if (value.name && byName[value.name]) return byName[value.name];
 if (cause instanceof TypeError) return "暂时连不上服务，请检查网络后重试。";
 return fallback;
}

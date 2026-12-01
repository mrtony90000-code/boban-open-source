/** Display mappings apply only to program-owned labels, never user or model prose. */
import { hasVendorText, publicDataWording, publicText } from "./publicWording";
export function evidenceKind(value?: string): string {
 return ({work: "作品", comment: "评论", reply: "回复", asr_final: "语音文字", asr_partial: "临时语音文字", asr_incomplete: "未完成语音文字", chat: "观众发言", gift: "礼物事件", like: "点赞事件", member: "进入直播间", social: "关注分享", connection: "连接状态", unknown: "未识别互动"} as Record<string,string>)[value || ""] || "资料";
}
export function evidenceSource(value?: string): string {
 return ({douyin: "抖音公开资料", kuaishou: "数据源资料", public: "公开资料", public_profile: "公开资料", public_search_summary: "搜索摘要", public_work: "公开作品", public_work_text: "公开作品", public_comment: "公开评论", public_comment_sample: "公开评论", public_comment_reply: "公开评论回复", user_confirmed: "用户确认", user: "用户填写", speech_file: "语音文字", speech_stream: "临时语音文字", public_trial_confirmed: "历史模拟资料", self_confirmed: "历史用户确认", platform: "平台返回"} as Record<string,string>)[value || ""] || "来源待核对";
}
export function mediaStatus(value?: string, audio = false): string {
 const labels: Record<string,string> = {success: audio ? "已转为文字" : "已读取", failed: "本次未能取得", error: "本次未能取得", pending: "待处理", running: "处理中", processing: "处理中", partial: "已取得部分", unavailable: "暂不可用", disabled: "暂未开启", not_connected: "暂未连接", no_speech: "未检测到语音", not_applicable: "无需处理", image_post_no_audio: "图文作品无音轨", skipped: "本次未处理", missing: "尚未取得", not_read: "尚未读取", not_requested: "本次未读取"};
 return labels[value || ""] || (value ? "状态待核对" : "尚未读取");
}
export function analysisPhase(value?: string): string {
 return ({"作品音画理解": "整理作品内容", "AI 归纳画像": "整理主播画像", "部分档案已保留": "画像已保存，还有几项没整理好"} as Record<string,string>)[value || ""] || value || "等待任务状态"; // term-scan:allow 左边是后端阶段名（对照表的键），页面只显示右边
}
export function analysisMessage(job: any): string {
 if (!job) return "确认账号后，开始读取公开作品和评论。";
 if (job.phase === "作品音画理解") return "正在整理可获取的作品语音和画面片段；未取得的内容会标为缺项。";
 if (job.status === "failed") {
  const code = String(job.error || job.stage_errors?.deep_portrait || job.stage_errors?.quick_portrait || "");
  if (code === "model_output_invalid") return "AI 整理未通过校验，已采资料保留。可稍后继续整理，无需重新连接账号。";
  if (code.startsWith("model_") || code === "ai_disabled") return "AI 整理暂未完成，已采资料保留。可稍后继续整理。";
  if (code.startsWith("public_")) return "公开资料读取未完成，已取得资料保留。可稍后继续读取。";
  return "本次分析未完成，已取得资料保留。可稍后继续整理。";
 }
 // 旧版快手流程要把作品列表读完才出画像，停下时存的是「列表仍未读完」；现在读到多少就按多少出画像。
 if (job.status === "paused" && (job.pause_reason === "index_incomplete" || job.pause_reason === "index_failed")) return "上次只读了一部分作品就停下了。再分析一次会接着读，并直接按读到的作品整理画像。";
 // 旧任务里存下的工程说法（「部分档案已保留」「缺失的AI条目」）换成大白话。
 if (/档案|AI\s*条目|缺失条目|资料来源已标明/.test(String(job.message || ""))) return job.status === "running" ? "第一版先保存了一部分，继续深读，把还没整理好的部分补上。" : "画像已保存，还有几项没整理好，可以点「继续补全分析」补上。";
 if (job.message && hasVendorText(job.message)) return job.status === "paused" ? "本次分析已暂停，已取得资料保留。" : "正在整理已取得的资料，尚未取得的内容保留为未知。";
 return publicDataWording(job.message) || "正在读取任务状态。";
}
/** 快手没有本人账号连接入口，画像页、账号页同一句。 */
export const KS_CONNECT_NOTE = "快手暂不支持连接本人账号，不影响画像、陪跑和复盘。";
export const speechUnavailable = "语音转文字暂不可用；仍可查看实际接收到的画面和互动。";

export function systemError(value: unknown, fallback = "本次操作未完成，请稍后重试。"): string {
 const message = typeof value === "string" ? value : (value as {message?: string})?.message;
 return publicText(message, fallback);
}

/** 评论去掉空的、只有表情的（「[捂脸]」、😂），剩下的才算「说了话」。 */
export function saysSomething(text?: string | null): boolean {
  const clean = String(text || "")
    .replace(/\[[^\[\]]{1,8}\]/gu, "")
    .replace(/[\p{Extended_Pictographic}\p{Emoji_Modifier}\u200d\ufe0f\s\p{P}\p{S}]/gu, "");
  return clean.length > 0;
}

/** 给主播看的时间只到分钟（不显示秒），今年的不写年份。 */
export function plainTime(value?: string | null): string {
 const date = value ? new Date(value) : null;
 if (!date || Number.isNaN(date.getTime())) return "";
 const hm = `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
 const day = `${date.getMonth() + 1}月${date.getDate()}日`;
 return date.getFullYear() === new Date().getFullYear() ? `${day} ${hm}` : `${date.getFullYear()}年${day}`;
}

/* 前端失败上报。
   服务器自己看不到的失败——分包没加载出来、页面渲染崩溃、开机页「页面没有加载出来」——
   报给 POST /client-errors，和后端报错记在同一份错误日志里，能按错误码查。
   只发错误码、追踪号、页面名、失败的资源名和截短的原文，不发主播填写的内容。
   每次打开页面最多报 10 条，同样的失败只报一次；上报本身失败就算了，不重试、不提示。 */
import {api} from "./client";

export type ClientReport = {code: string; trace_id: string; legacy?: string; page?: string; asset?: string; message?: string; at?: string};

const BOOT_FAILURE = "boban.boot.failure";
const LIMIT = 10;
let sent = 0;
let queue: ClientReport[] = [];
let timer: ReturnType<typeof setTimeout> | undefined;
const seen = new Set<string>();

function clip(value: unknown, limit: number): string | undefined {
 return typeof value === "string" && value ? value.slice(0, limit) : undefined;
}

function flush() {
 timer = undefined;
 const reports = queue; queue = [];
 if (!reports.length) return;
 void api("/client-errors", "POST", {reports}).catch(() => { /* 上报失败不再上报 */ });
}

/** 记一条失败，稍后（1 秒内攒一批）发出去。 */
export function reportClientError(report: ClientReport) {
 if (!/^BB-[A-Z]{3}-\d{4}$/.test(report.code) || !/^[A-Fa-f0-9]{6,32}$/.test(report.trace_id)) return;
 const key = `${report.code}|${report.legacy || ""}|${report.asset || ""}|${report.page || ""}`;
 if (seen.has(key) || sent >= LIMIT) return;
 seen.add(key); sent++;
 queue.push({code: report.code, trace_id: report.trace_id, legacy: clip(report.legacy, 64), page: clip(report.page, 40), asset: clip(report.asset, 160), message: clip(report.message, 300), at: report.at || new Date().toISOString()});
 if (!timer) timer = setTimeout(flush, 1000);
}

/** 开机页记下的「上次没加载出来」（entertainment.html 里写进 sessionStorage），工作区读到后补报一次。 */
export function reportBootFailure() {
 let raw: string | null = null;
 try {raw = sessionStorage.getItem(BOOT_FAILURE); sessionStorage.removeItem(BOOT_FAILURE);} catch {return;}
 if (!raw) return;
 try {
  const value = JSON.parse(raw);
  reportClientError({code: value.code || "BB-SYS-8003", trace_id: value.trace_id, legacy: "page_load_failed", page: "开机", asset: value.asset, at: value.at});
 } catch { /* 记录坏了就不报 */ }
}

/** 测试用：清空计数。 */
export function resetClientErrorsForTest() {sent = 0; queue = []; seen.clear(); if (timer) clearTimeout(timer); timer = undefined;}

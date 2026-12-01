/* 陪跑页「门铃」。
 *
 * 服务器在建议状态变化（新回复卡、卡片改版、主卡换了、暂停/恢复……）时按一下门铃，页面收到后
 * 马上拉一次原来的轮询接口，不用等下一个 1.5 秒。门铃只是「快一点」：内容仍然只走轮询，
 * 轮询一直照常进行，所以门铃连不上、被关掉、断了，页面都和以前一样，主播什么都不用做。
 *
 * - 用 fetch 读 text/event-stream（不用 EventSource）：直连工作进程要带请求头 X-Live-View-Token，
 *   签名不进地址栏和日志；重连节奏也由这里自己控制。
 * - 服务器每条连接最多约 20 秒就正常结束（bye/rotate，为了发布排空），这时立刻重连。
 * - 失败（连不上、非 200、不是事件流、30 秒没有任何字节）按 2、4、8…最多 60 秒退避；
 *   服务器说已关闭（live_doorbell_off）时 5 分钟后再试；本场结束（end）时 5 秒后再看。
 */

export type DoorbellInfo = {v?: number; rv?: number};
export type DoorbellKind = "ready" | "ring";
export type DoorbellTarget = {url: string; headers?: Record<string, string>};

export const DOORBELL_IDLE_MS = 30_000; // 心跳 8 秒一次；这么久一个字节都没有就当断了
export const DOORBELL_BACKOFF_MS = [2_000, 4_000, 8_000, 16_000, 32_000, 60_000];
export const DOORBELL_OFF_MS = 5 * 60_000;
export const DOORBELL_END_MS = 5_000;
export const DOORBELL_ROTATE_MS = 50;
/** 服务进程要重启（bye restart）：错开 1–3 秒再连，免得同一进程上的页面同时扑过去。 */
export const DOORBELL_RESTART_MS = [1_000, 3_000] as const;

export interface DoorbellOptions {
 /** 现在该连哪里；null = 现在不连（本场没在进行），稍后再问。 */
 target: () => DoorbellTarget | null;
 onRing: (info: DoorbellInfo, kind: DoorbellKind) => void;
 /** 测试用 */
 fetchImpl?: typeof fetch;
 /** 测试用：每次连接的结果（"ok" 表示收到了 ready） */
 onAttempt?: (outcome: string) => void;
}

type Outcome = {healthy: boolean; reason: string};

function sleep(ms: number, signal: AbortSignal): Promise<void> {
 return new Promise(resolve => {
  if (signal.aborted) return resolve();
  const timer = setTimeout(done, ms);
  function done() {clearTimeout(timer); signal.removeEventListener("abort", done); resolve();}
  signal.addEventListener("abort", done, {once: true});
 });
}

/** 把一段事件流文本拆成 [事件名, data 文本]；注释行（心跳）跳过。 */
export function parseEvents(block: string): Array<[string, string]> {
 const out: Array<[string, string]> = [];
 for (const chunk of block.split(/\r?\n\r?\n/)) {
  let name = "message"; const data: string[] = [];
  for (const line of chunk.split(/\r?\n/)) {
   if (!line || line.startsWith(":")) continue;
   const at = line.indexOf(":");
   const field = at < 0 ? line : line.slice(0, at);
   const value = at < 0 ? "" : line.slice(at + 1).replace(/^ /, "");
   if (field === "event") name = value;
   else if (field === "data") data.push(value);
  }
  if (data.length) out.push([name, data.join("\n")]);
 }
 return out;
}

function info(text: string): DoorbellInfo {
 try {
  const value = JSON.parse(text);
  const pick = (n: unknown) => (typeof n === "number" && Number.isFinite(n) ? n : undefined);
  return value && typeof value === "object" ? {v: pick(value.v), rv: pick(value.rv)} : {};
 } catch {return {};}
}

function reasonOf(text: string): string {
 try {const value = JSON.parse(text); return typeof value?.reason === "string" ? value.reason : "";} catch {return "";}
}

/** 开始听门铃；返回停止函数。 */
export function startDoorbell(options: DoorbellOptions): () => void {
 const life = new AbortController();
 const doFetch = options.fetchImpl ?? ((...args: Parameters<typeof fetch>) => fetch(...args));
 let failures = 0;

 async function once(target: DoorbellTarget): Promise<Outcome> {
  const request = new AbortController();
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined, stale = false;
  // Abort the request and the body (a stream that ignores the signal still ends).
  const stop = () => {request.abort(); void reader?.cancel().catch(() => {});};
  life.signal.addEventListener("abort", stop, {once: true});
  let idle: ReturnType<typeof setTimeout> | undefined;
  const watch = () => {clearTimeout(idle); idle = setTimeout(() => {stale = true; stop();}, DOORBELL_IDLE_MS);};
  let healthy = false;
  try {
   watch();
   const response = await doFetch(target.url, {
    method: "GET", credentials: "same-origin", cache: "no-store", signal: request.signal,
    headers: {...target.headers, Accept: "text/event-stream"},
   });
   // Stopped while connecting (a fetch that ignored the abort): do not read what came late.
   if (life.signal.aborted) {void response.body?.cancel().catch(() => {}); return {healthy, reason: "stopped"};}
   if (!response.ok) {
    let code = "";
    try {code = String((await response.json())?.error?.code || "");} catch {/* 不是 JSON */}
    return {healthy, reason: code === "live_doorbell_off" ? "off" : `status_${response.status}`};
   }
   if (!(response.headers.get("content-type") || "").startsWith("text/event-stream") || !response.body) return {healthy, reason: "not_stream"};
   reader = response.body.getReader();
   const decoder = new TextDecoder();
   let buffer = "";
   for (;;) {
    const {done, value} = await reader.read();
    if (done) return {healthy, reason: stale ? "idle" : life.signal.aborted ? "stopped" : "closed"};
    watch();
    buffer += decoder.decode(value, {stream: true});
    const cut = Math.max(buffer.lastIndexOf("\n\n"), buffer.lastIndexOf("\r\n\r\n"));
    if (cut < 0) continue;
    const complete = buffer.slice(0, cut); buffer = buffer.slice(cut).replace(/^(\r?\n)+/, "");
    for (const [name, data] of parseEvents(complete)) {
     if (name === "ready") {healthy = true; failures = 0; options.onRing(info(data), "ready");}
     else if (name === "ring") options.onRing(info(data), "ring");
     else if (name === "bye") {void reader.cancel().catch(() => {}); return {healthy, reason: reasonOf(data) === "restart" ? "restart" : "rotate"};}
     else if (name === "end") {void reader.cancel().catch(() => {}); return {healthy, reason: "end"};}
    }
   }
  } catch {
   return {healthy, reason: stale ? "idle" : life.signal.aborted ? "stopped" : "error"};
  } finally {
   clearTimeout(idle);
   life.signal.removeEventListener("abort", stop);
   request.abort();
  }
 }

 void (async () => {
  while (!life.signal.aborted) {
   const target = options.target();
   if (!target) {await sleep(DOORBELL_END_MS, life.signal); continue;}
   const outcome = await once(target);
   if (life.signal.aborted) break;
   options.onAttempt?.(outcome.healthy ? `ok:${outcome.reason}` : outcome.reason);
   let wait: number;
   if (outcome.reason === "rotate" && outcome.healthy) wait = DOORBELL_ROTATE_MS;
   else if (outcome.reason === "restart") wait = Math.round(DOORBELL_RESTART_MS[0] + Math.random() * (DOORBELL_RESTART_MS[1] - DOORBELL_RESTART_MS[0]));
   else if (outcome.reason === "end") wait = DOORBELL_END_MS;
   else if (outcome.reason === "off") wait = DOORBELL_OFF_MS;
   else {
    // 收到过 ready 的连接中途断了：从头退避；一直连不上：越等越久。
    failures = outcome.healthy ? 1 : failures + 1;
    wait = DOORBELL_BACKOFF_MS[Math.min(failures, DOORBELL_BACKOFF_MS.length) - 1];
    // 服务重启后约 100 个页面不要同一刻一起重连。
    wait = Math.round(wait * (0.75 + Math.random() * 0.5));
   }
   await sleep(wait, life.signal);
  }
 })();
 return () => life.abort();
}

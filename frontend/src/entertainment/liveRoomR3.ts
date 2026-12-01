/* R3 线 2（陪跑页）的小工具：场次名（L-2）、超限时列出正在陪跑的场次（L-8 / B-3）。
   */
import {api} from "./client";

/** 礼物标签按登录状态说，不再一律叫「部分礼物」（已登录、还没收到第一条礼物时最容易误读）。 */
export function giftCoverageLabel(coverage?: {status?: string; reason?: string} | null): string {
 if (coverage?.status === "unavailable") return "礼物看不到";
 const reason = coverage?.reason || "";
 if (reason === "kuaishou_web_gifts") return "公开礼物·部分可估价";
 if (reason === "owner_authorized_unconfirmed" || reason === "owner_authorized_pending") return "已登录·等待礼物";
 if (reason === "login_expired") return "登录失效·收不到单条礼物";
 return "礼物以数据源为准";
}

/** L-2：场次名用「11-8 晚 8 点场」，不用直播间标题。 */
export function sessionName(startedAt?: string | null): string | null {
 if (!startedAt) return null;
 const at = new Date(startedAt);
 if (Number.isNaN(at.getTime())) return null;
 const hour = at.getHours();
 const period = hour < 6 ? "凌晨" : hour < 9 ? "早上" : hour < 12 ? "上午" : hour < 13 ? "中午" : hour < 18 ? "下午" : "晚";
 const clock = hour % 12 === 0 ? 12 : hour % 12;
 return `${at.getMonth() + 1}-${at.getDate()} ${period} ${clock} 点场`;
}

/** L-8 / B-3：本工作区正在陪跑的场次。 */
export type RunningSession = {id: string; account_id: string; nickname?: string; started_at?: string; status?: string};
export type RunningSessions = {sessions: RunningSession[]; workspace_limit?: number; global_full?: boolean};
type RawRunning = {session_id?: unknown; account_id?: unknown; account_nickname?: unknown; room_owner_nickname?: unknown; started_at?: unknown; status?: unknown};
type RawRunningList = {running?: RawRunning[]; workspace_limit?: number; server_limit?: number; server_running?: number};

/** 线 3a 的 GET /live/running：`{running: [{session_id, account_id, account_nickname, room_owner_nickname, started_at, status}], workspace_limit, server_limit, server_running}`。 */
export async function loadRunningSessions(): Promise<RunningSessions> {
 const value = await api<RawRunningList>("/live/running");
 const text = (item: unknown) => typeof item === "string" && item.trim() ? item : undefined;
 const sessions = (Array.isArray(value?.running) ? value.running : []).filter(item => item && typeof item.session_id === "string" && typeof item.account_id === "string").map(item => ({id: item.session_id as string, account_id: item.account_id as string, nickname: text(item.account_nickname) ?? text(item.room_owner_nickname), started_at: text(item.started_at), status: text(item.status)}));
 const full = typeof value?.server_limit === "number" && typeof value?.server_running === "number" && value.server_running >= value.server_limit;
 return {sessions, workspace_limit: value?.workspace_limit, global_full: full};
}

/** 「陪跑了 12 分钟」：用服务器时间（加上本页测得的时钟偏差）。 */
export function runningFor(startedAt: string | undefined, serverNow: number): string {
 const start = Date.parse(startedAt || "");
 if (!Number.isFinite(start)) return "正在陪跑";
 const minutes = Math.max(0, Math.floor((serverNow - start) / 60_000));
 return minutes < 1 ? "刚开始" : `已陪跑 ${minutes} 分钟`;
}

/** L-3 / B-4：最近这么久收到过转写，收音就算正常（和提示同源）。 */
export const SPEECH_FRESH_MS = 20_000;
/** L-3：页面自己的读取连续失败这么久，三盏灯转琥珀并提示「暂时连不上服务」。 */
export const SERVICE_DOWN_MS = 6_000;
/** L-7：从「今晚 / 向导」一键进来自动开始后，「先不开始」留这么久。 */
export const UNDO_AUTO_START_MS = 30_000;

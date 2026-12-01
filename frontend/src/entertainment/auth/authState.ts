/* /session 的 auth 字段、
   开机去向判断，以及一个很小的模块级 auth store。

   硬性规则：auth_mode=off（或旧后端的 /session 没有 auth 字段）时，store 什么都不记、什么都不通知，
   页面和请求与没有这套代码时完全一样。只有已知 mode≠off 时，client.ts 报来的 401/403/409 才会记成「问题」。 */

export type AuthMode = "off" | "optional" | "required";
export type AuthStateName = "anonymous" | "device" | "user";
export type AuthUser = {user_id: string; phone_masked: string; wechat_bound: boolean};
export type ConsentVersions = {terms: string; privacy: string};
/** 账号在注销冷静期 / 删除中（只在这时出现）。 */
export type SessionDeletion = {state: string; cooling_until: number | null; can_cancel: boolean};
export type SessionAuth = {
 mode: Exclude<AuthMode, "off">;
 state: AuthStateName;
 login_available: boolean;
 user: AuthUser | null;
 workspace: "ready" | "none" | "unavailable" | null;
 claim_hint: boolean;
 banner: "save_workspace" | null;
 consent: ConsentVersions | null;
 deletion?: SessionDeletion | null;
 /** 站外联系方式，接在「请联系我们」后面。 */
 support?: string | null;
};

const text = (value: unknown) => typeof value === "string" ? value : "";

/** 只认 optional / required；off、缺字段、写错的值一律当作 off（返回 undefined）。 */
export function parseSessionAuth(raw: unknown): SessionAuth | undefined {
 if (!raw || typeof raw !== "object") return undefined;
 const value = raw as Record<string, unknown>;
 if (value.mode !== "optional" && value.mode !== "required") return undefined;
 const state = (["anonymous", "device", "user"] as const).find(item => item === value.state);
 const userRaw = value.user && typeof value.user === "object" ? value.user as Record<string, unknown> : undefined;
 const consentRaw = value.consent && typeof value.consent === "object" ? value.consent as Record<string, unknown> : undefined;
 const deletionRaw = value.deletion && typeof value.deletion === "object" ? value.deletion as Record<string, unknown> : undefined;
 return {
  mode: value.mode,
  // 认不出的状态按「未登录」处理：只给介绍和登录入口，不调业务接口。
  state: state ?? "anonymous",
  login_available: value.login_available === true,
  user: userRaw && text(userRaw.user_id) ? {user_id: text(userRaw.user_id), phone_masked: text(userRaw.phone_masked), wechat_bound: userRaw.wechat_bound === true} : null,
  workspace: (["ready", "none", "unavailable"] as const).find(item => item === value.workspace) ?? null,
  claim_hint: value.claim_hint === true,
  banner: value.banner === "save_workspace" ? "save_workspace" : null,
  consent: consentRaw && text(consentRaw.terms) && text(consentRaw.privacy) ? {terms: text(consentRaw.terms), privacy: text(consentRaw.privacy)} : null,
  ...(text(value.support).trim() ? {support: text(value.support).trim().slice(0, 80)} : {}),
  // 只在注销中出现（和后端一样），其它情况的解析结果与以前完全相同。
  ...(deletionRaw ? {deletion: {
   state: text(deletionRaw.state) || "deleting",
   cooling_until: typeof deletionRaw.cooling_until === "number" && Number.isFinite(deletionRaw.cooling_until) ? deletionRaw.cooling_until : null,
   can_cancel: deletionRaw.can_cancel === true,
  }} : {}),
 };
}

export type Gate = "workspace" | "intro" | "claim" | "unavailable" | "deletion";

/** 没有 auth（off / 旧后端）→ 照旧进工作区。 */
export function decideGate(auth: SessionAuth | undefined): Gate {
 if (!auth) return "workspace";
 if (auth.state === "device") return "workspace";
 if (auth.state === "user") {
  // 注销冷静期 / 删除中：只给撤销注销（或说明）页，不进工作区。
  if (auth.deletion) return "deletion";
  if (auth.workspace === "ready") return "workspace";
  if (auth.workspace === "unavailable") return "unavailable";
  return "claim"; // none（或缺）：去认领 / 新建
 }
 return "intro";
}

/** 业务接口答复里需要账号层处理的几种。 */
export type AuthProblem = "login" | "disabled" | "unavailable" | "workspace_required";
export function problemFor(status: number | undefined, code: string | undefined): AuthProblem | undefined {
 if (status === 401 && (code === "login_required" || code === "session_required")) return "login";
 if (status === 403 && code === "account_disabled") return "disabled";
 if (status === 403 && code === "workspace_unavailable") return "unavailable";
 if (status === 409 && code === "workspace_required") return "workspace_required";
 return undefined;
}

export type AuthSnapshot = {
 /** undefined = off 或旧后端：什么都不显示。 */
 auth?: SessionAuth;
 problem?: AuthProblem;
 liveActive: boolean;
 /** 每记一次 /session 加一，用来「每次进入工作区只查一次认领」。 */
 serial: number;
};

let snapshot: AuthSnapshot = {liveActive: false, serial: 0};
let live = false;
/** 登录身份每变一次（登录、认领、新建、退出成功）加一。请求开始时记下它，回来时身份已经变了的失败不算数。 */
let identitySeq = 0;
const listeners = new Set<() => void>();
function publish(next: AuthSnapshot) {snapshot = next; for (const listener of [...listeners]) listener();}

export const authStore = {
 get: (): AuthSnapshot => snapshot,
 subscribe(listener: () => void) {listeners.add(listener); return () => {listeners.delete(listener);};},
 /** 已知 mode≠off。 */
 active: () => !!snapshot.auth,
 /** client.ts 处理 /session 成功响应时调用。off / 缺字段且之前也是 off：不改、不通知。 */
 recordSession(raw: unknown): SessionAuth | undefined {
  const auth = parseSessionAuth(raw);
  if (!auth && !snapshot.auth) return undefined;
  publish({auth, liveActive: live, serial: snapshot.serial + 1});
  return auth;
 },
 /** 业务接口的 401/403/409：只在 mode≠off 时记下，返回是否记了。 */
 identitySeq: () => identitySeq,
 /** 本页刚换了登录身份：之前用旧身份发出的请求，回来的 401/403/409 都不再记。 */
 identityChanged() {identitySeq += 1;},
 reportFailure(status: number | undefined, code: string | undefined, seq?: number): boolean {
  if (!snapshot.auth) return false;
  if (seq !== undefined && seq !== identitySeq) return false;
  const problem = problemFor(status, code);
  if (!problem) return false;
  // 已停用、工作区不可用比「要登录」更确定，不被后来的 401 盖掉。
  const rank = (value?: AuthProblem) => value === "disabled" ? 3 : value === "unavailable" ? 2 : value ? 1 : 0;
  if (snapshot.problem === problem || rank(snapshot.problem) > rank(problem)) return true;
  publish({...snapshot, problem});
  return true;
 },
 clearProblem() {if (snapshot.problem) publish({...snapshot, problem: undefined});},
 setLiveActive(value: boolean) {
  if (live === value) return;
  live = value;
  if (snapshot.auth) publish({...snapshot, liveActive: value});
 },
 /** 只给测试用。 */
 reset() {live = false; identitySeq = 0; snapshot = {liveActive: false, serial: 0}; for (const listener of [...listeners]) listener();},
};

/* 登录前那几页（账号停用、工作区不能用、注销已结束、认领冲突）没有「问题反馈」入口，
   「请联系我们」后面接上站外联系方式（settings support_contact，经 /session 下发）。没配置时保持原话。 */
let supportContact = "";
export function setSupportContact(value: string | null | undefined) {supportContact = (value || "").trim();}
export const contactUs = () => supportContact ? `请联系我们（${supportContact}）` : "请联系我们";

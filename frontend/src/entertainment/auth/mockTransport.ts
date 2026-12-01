/* 模拟的登录接口：演示页和测试用，不发任何网络请求。
   规则（演示用）：验证码 123456 正确；图形验证答案 ABCD；其它码按「验证码不对」处理。 */
import {AuthError, type AuthTransport, type ClaimCheckResult, type MeResult, type SmsVerifyResult} from "./authClient";

export type MockOptions = {
 /** 第一次发码就要求图形验证。 */
 captchaFirst?: boolean;
 /** 登录成功后的去向。 */
 next?: SmsVerifyResult["next"];
 claimCheck?: ClaimCheckResult;
 me?: MeResult;
 delayMs?: number;
};

const CAPTCHA_SVG = "data:image/svg+xml;base64," + btoa('<svg xmlns="http://www.w3.org/2000/svg" width="120" height="44"><path d="M10 30 Q20 5 30 30 T50 30 M60 12 L70 34 L80 12 M90 30 Q100 8 110 30" stroke="#142a3b" stroke-width="3" fill="none"/></svg>');

export const SAMPLE_CLAIM: ClaimCheckResult = {
 claimable: true, reason: null, user_workspace: "none",
 candidate: {workspace_id: "demo-workspace", accounts: [{nickname: "小鱼爱唱歌", platform: "douyin", current: true}, {nickname: "小鱼的日常", platform: "douyin"}], account_count: 3, last_used_at: Math.floor(new Date(2026, 10, 8, 21, 30).getTime() / 1000)},
};
export const SAMPLE_ME: MeResult = {
 user: {user_id: "demo-user", phone_masked: "138****5678", wechat_bound: false, created_at: Math.floor(new Date(2026, 10, 9, 10, 0).getTime() / 1000), status: "active"},
 sessions: {count: 2, current_created_at: Math.floor(new Date(2026, 10, 9, 10, 0).getTime() / 1000)},
 workspace: {workspace_id: "demo-workspace", role: "owner", origin: "beta", claimed_at: Math.floor(new Date(2026, 10, 9, 10, 2).getTime() / 1000)},
};

function fail(status: number, code: string, message: string, publicCode: string, details: Record<string, unknown> = {}): never {
 const error = new AuthError(message, code, status, "rejected");
 error.publicCode = publicCode; error.details = details;
 throw error;
}

export function createMockAuthTransport(options: MockOptions = {}): AuthTransport & {calls: string[]} {
 const calls: string[] = [];
 let captchaNeeded = !!options.captchaFirst, attempts = 5, captchaSerial = 0;
 const wait = () => new Promise(resolve => setTimeout(resolve, options.delayMs ?? 300));
 return {
  calls,
  async captcha() {calls.push("captcha"); await wait(); return {captcha_id: `captcha-${++captchaSerial}`, image: CAPTCHA_SVG, expires_in: 120};},
  async sendSms(body) {
   calls.push("sms/send"); await wait();
   if (captchaNeeded && !body.captcha_id) fail(428, "captcha_required", "请先完成图形验证。", "BB-USR-1002");
   if (body.captcha_id && body.captcha_answer?.toUpperCase() !== "ABCD") fail(422, "captcha_invalid", "图形验证没通过，请换一张再试。", "BB-USR-1003");
   captchaNeeded = false;
   return {challenge_id: "demo-challenge", expires_in: 300, resend_after: 60};
  },
  async verifySms(body) {
   calls.push("sms/verify"); await wait();
   if (body.code !== "123456") {attempts = Math.max(0, attempts - 1); fail(422, "code_invalid", "验证码不对，请检查后再输入。", "BB-USR-1004", {attempts_left: attempts});}
   return {user: {user_id: "demo-user", phone_masked: "138****5678", wechat_bound: false}, new_user: false, workspace: options.next === "ready" ? "ready" : "none", next: options.next ?? "claim_check"};
  },
  async logout() {calls.push("logout"); await wait(); return {ok: true, revoked: 1};},
  async logoutAll() {calls.push("logout-all"); await wait(); return {ok: true, revoked: 2};},
  async me() {calls.push("me"); await wait(); return options.me ?? SAMPLE_ME;},
  async claimCheck() {calls.push("claim-check"); await wait(); return options.claimCheck ?? SAMPLE_CLAIM;},
  async claim(body) {calls.push("claim"); await wait(); return {workspace_id: body.workspace_id, workspace_epoch: 3, workspace_status: "ready"};},
  async createWorkspace() {calls.push("create"); await wait(); return {workspace_id: "demo-new", workspace_epoch: 0, workspace_status: "ready", created: true};},
 };
}

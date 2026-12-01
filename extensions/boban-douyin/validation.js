import { CONFIG, CREATOR_ORIGIN, LIMITS, WEB_ORIGINS } from './constants.js';

export class ConnectionError extends Error {
  constructor(code, reason = null) { super(code); this.code = code; this.reason = reason; }
}
export const fail = (code) => { throw new ConnectionError(code); };
export const bytes = (value) => new TextEncoder().encode(value).length;
const control = /[\u0000-\u001f\u007f-\u009f]/;
const id = /^[A-Za-z0-9_.:-]{1,128}$/;
export const token = (value) => typeof value === 'string' && /^[A-Za-z0-9_-]{43}$/.test(value);
export function record(value, keys) {
  if (!value || typeof value !== 'object' || Array.isArray(value)) fail('invalid_message');
  if (Object.keys(value).length !== keys.length || keys.some((key) => !Object.hasOwn(value, key))) fail('invalid_message');
  return value;
}
export function bounded(value, max, nullable = false) {
  if (nullable && value === null) return value;
  if (typeof value !== 'string' || value.length > max || control.test(value)) fail('invalid_message');
  return value;
}
export function originOf(value) {
  try { const url = new URL(value); return !url.username && !url.password ? url.origin : null; } catch { return null; }
}
export function webSender(sender) {
  if (!sender || sender.id != null || !WEB_ORIGINS.includes(sender.origin) || originOf(sender.url) !== sender.origin || sender.frameId !== 0 || !sender.documentId || !Number.isInteger(sender.tab?.id) || sender.tab.incognito !== false) fail('untrusted_sender');
  return `${sender.tab.id}:${sender.documentId}`;
}
export function creatorSender(sender, extensionId) {
  if (!sender || sender.id !== extensionId || sender.origin !== CREATOR_ORIGIN || originOf(sender.url) !== CREATOR_ORIGIN || sender.frameId !== 0 || !sender.documentId || !Number.isInteger(sender.tab?.id) || sender.tab.incognito !== false) fail('untrusted_sender');
}
export function validatePreview(value) {
  record(value, ['nickname', 'handle', 'profile_url']);
  bounded(value.nickname, 128, true); bounded(value.handle, 128, true); bounded(value.profile_url, 512, true);
  if (value.profile_url !== null) {
    let url; try { url = new URL(value.profile_url); } catch { fail('invalid_message'); }
    if (url.username || url.password || url.search || url.hash || (url.href !== CONFIG.capture_url && !(url.origin === 'https://www.douyin.com' && /^\/user\/[A-Za-z0-9_-]+\/?$/.test(url.pathname)))) fail('invalid_message');
  }
  if (bytes(JSON.stringify(value)) > LIMITS.preview) fail('invalid_message');
  return { nickname: value.nickname || null, handle: value.handle || null, profile_url: value.profile_url || null };
}
export const hasPreview = (value) => Boolean(value && (value.nickname || value.handle || value.profile_url));
export function validateScope(scope) {
  record(scope, ['purpose', 'version', 'consent_version', 'capture_url', 'cookie_policy', 'operation']);
  if (scope.purpose !== 'connect_verified' || scope.version !== CONFIG.scope_version || scope.consent_version !== CONFIG.consent_version || scope.capture_url !== CONFIG.capture_url || scope.cookie_policy !== CONFIG.cookie_policy || scope.operation !== 'creator_identity_v1') fail('unsupported_scope');
}
export function validateTarget(target) {
  record(target, ['id', 'revision', 'platform', 'nickname', 'handle', 'url']);
  if (typeof target.id !== 'string' || !id.test(target.id) || !Number.isSafeInteger(target.revision) || target.revision < 1 || target.platform !== 'douyin') fail('invalid_message');
  bounded(target.nickname, 128); bounded(target.handle, 128, true); bounded(target.url, 2048, true);
}
export function validateSubmission(submission, now) {
  record(submission, ['capability', 'attempt_id', 'expires_at', 'protocol', 'extension_id', 'extension_version', 'scope']);
  if (!token(submission.capability) || typeof submission.attempt_id !== 'string' || !id.test(submission.attempt_id) || submission.protocol !== CONFIG.protocol || submission.extension_id !== CONFIG.extension_id || submission.extension_version !== CONFIG.extension_version) fail('invalid_message');
  bounded(submission.expires_at, 64); const expiry = Date.parse(submission.expires_at);
  if (!Number.isFinite(expiry) || expiry <= now || expiry > now + LIMITS.attemptMs + 5000) fail('attempt_expired');
  validateScope(submission.scope); return expiry;
}
export function validateExternal(message) {
  let size; try { size = bytes(JSON.stringify(message)); } catch { fail('invalid_message'); }
  if (size > LIMITS.message || !message || !token(message.challenge) || message.protocol !== CONFIG.protocol) fail('invalid_message');
  const keys = message.type === 'HELLO' ? ['type', 'protocol', 'challenge'] : message.type === 'OPEN' ? ['type', 'protocol', 'challenge', 'submission', 'target'] : ['type', 'protocol', 'challenge', 'attempt_id'];
  if (!['HELLO', 'OPEN', 'GET_PREVIEW', 'GET_STATUS', 'CANCEL'].includes(message.type)) fail('unsupported_message');
  record(message, keys);
  if (message.type === 'GET_PREVIEW' || message.type === 'GET_STATUS' || message.type === 'CANCEL') {
    if (typeof message.attempt_id !== 'string' || !id.test(message.attempt_id)) fail('invalid_message');
  }
}
export function serializeCookies(cookies, storeId, now) {
  const reject = (reason) => { throw new ConnectionError('cookie_scope_unsupported', reason); };
  if (!Array.isArray(cookies) || cookies.length === 0) fail('no_session');
  if (cookies.length > LIMITS.cookies) reject('cookie_count');
  const url = new URL(CONFIG.capture_url); const identities = new Set(); const output = [];
  for (const cookie of cookies) {
    if (!cookie || cookie.storeId !== storeId || cookie.partitionKey != null || typeof cookie.secure !== 'boolean' || typeof cookie.hostOnly !== 'boolean') reject('cookie_metadata');
    const domain = typeof cookie.domain === 'string' ? cookie.domain.replace(/^\./, '').toLowerCase() : '';
    if (!['douyin.com', 'creator.douyin.com'].includes(domain)) reject('cookie_domain');
    if (!domain || (cookie.hostOnly ? domain !== url.hostname : !(domain === url.hostname || url.hostname.endsWith(`.${domain}`)))) reject('cookie_host');
    if (typeof cookie.path !== 'string' || !cookie.path.startsWith('/') || !(url.pathname === cookie.path || (url.pathname.startsWith(cookie.path) && (cookie.path.endsWith('/') || url.pathname[cookie.path.length] === '/')))) reject('cookie_path');
    if (cookie.expirationDate != null && (!Number.isFinite(cookie.expirationDate) || cookie.expirationDate * 1000 <= now)) reject('cookie_expired');
    if (typeof cookie.name !== 'string' || !/^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$/.test(cookie.name) || typeof cookie.value !== 'string' || /[\u0000-\u0020\u007f-\u009f;]/.test(cookie.value)) reject('cookie_format');
    if (bytes(cookie.name + cookie.value) > LIMITS.cookieItemBytes) reject('cookie_item_size');
    const identity = JSON.stringify([storeId, cookie.domain, cookie.hostOnly, cookie.path, cookie.name]);
    if (identities.has(identity)) reject('cookie_duplicate'); identities.add(identity);
    output.push(`${cookie.name}=${cookie.value}`);
  }
  const result = output.join('; '); if (bytes(result) > LIMITS.cookieBytes) reject('cookie_total_size'); return result;
}

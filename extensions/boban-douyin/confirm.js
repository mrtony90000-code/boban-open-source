const $ = (id) => document.getElementById(id);
let armed = null;
let busy = false;
const messages = {
  handle_conflict: '页面抖音号与当前记录不一致，请切换官网账号或更新播伴账号资料。',
  stale_attempt: '本次连接请求已失效。请回到播伴重新开始。',
  attempt_expired: '本次连接请求已过期。请回到播伴重新开始。',
  stale_confirmation: '确认已过期。请重新读取官网账号，再点击确认。',
  preview_changed: '官网账号或页面已变化。请重新核对更新后的账号，再点击确认。',
  official_page_unavailable: '请在刚打开的抖音创作者平台完成登录，再重新读取账号。',
  preview_unavailable: '暂时未能读取官网账号。请确认已经登录，再重新读取；本次尚未读取登录凭据。',
  cookie_scope_unsupported: '本次登录信息未能通过连接助手的格式检查，尚未提交。这不表示账号不一致。请回播伴重新开始连接。',
  no_session: '未取得可用登录信息。请检查创作者平台登录状态，再回播伴重新开始。',
  submission_unknown: '本次提交结果暂未确认。请回到播伴查看服务器状态；不会自动重复提交。',
  verification_unavailable: '暂未完成验证，请回到播伴查看详情。本次不会自动重试。',
  untrusted_sender: '无法确认此连接窗口，请回到播伴重新打开。',
};
const cookieReasons = { store_selection: '浏览器会话位置无法确认', cookie_count: '登录信息条目数超过处理上限', cookie_metadata: '登录信息属性不支持', cookie_domain: '登录信息域范围不支持', cookie_host: '登录信息与官网地址不匹配', cookie_path: '登录信息路径不匹配', cookie_expired: '登录信息已过期', cookie_format: '登录信息包含不支持的格式', cookie_item_size: '单条登录信息超过处理上限', cookie_duplicate: '登录信息存在重复条目', cookie_total_size: '登录信息总长度超过处理上限', payload_size: '验证请求超过处理上限' };
function errorMessage(response) {
  const message = messages[response?.error_code] || '未完成本次验证，请回到播伴查看状态。不会自动重复提交。';
  const reason = response?.error_code === 'cookie_scope_unsupported' && Object.hasOwn(cookieReasons, response.reason) ? cookieReasons[response.reason] : null;
  return reason ? `${message}原因：${reason}。` : message;
}
function status(text, error = false) { $('status').textContent = text; $('status').classList.toggle('error', error); }
function setBusy(value) { busy = value; $('refresh').disabled = value; $('cancel').disabled = value; $('submit').disabled = value || !armed; }
async function request(message) {
  try { return await chrome.runtime.sendMessage(message); } catch { return { ok: false, error_code: 'stale_attempt' }; }
}
async function load(type = 'CONFIRM_CONTEXT') {
  armed = null; setBusy(true);
  const response = await request({ type });
  if (!response?.ok) { status(messages[response?.error_code] || '连接助手暂不可用。请回到播伴重新开始。', true); setBusy(false); return; }
  $('target-name').textContent = response.target?.nickname || '待核对';
  $('target-handle').textContent = response.target?.handle ? `抖音号：${response.target.handle}` : '';
  $('preview-name').textContent = response.preview?.nickname || (response.preview_state === 'ready' ? '已读取页面账号线索，请核对抖音号或主页' : '尚未取得官网账号线索');
  $('preview-handle').textContent = response.preview?.handle ? `抖音号：${response.preview.handle}` : (response.preview?.profile_url || '');
  armed = response.armed_token || null;
  if (response.state === 'submitted') status('已发送本次验证。请回到播伴查看结果；发送成功仍不表示账号已连接。');
  else if (response.error_code === 'handle_conflict') status(messages.handle_conflict, true);
  else if (armed) status('请核对两侧账号，并看清 Cookie 会发送到哪里、用来做什么。确认后才会读取 Cookie。');
  else status('尚未取得可供核对的官网账号信息。若已登录，请点击“重新读取官网账号”；本次尚未读取登录凭据。');
  setBusy(false);
}
$('refresh').addEventListener('click', (event) => { if (event.isTrusted && !busy) load('CONFIRM_REFRESH'); });
$('cancel').addEventListener('click', async (event) => {
  if (!event.isTrusted || busy) return;
  armed = null; setBusy(true); await request({ type: 'CONFIRM_CANCEL' });
  status('已取消。本窗口不会读取或提交登录凭据，请回到播伴。');
});
$('submit').addEventListener('click', async (event) => {
  if (!event.isTrusted || busy || !armed) return;
  const value = armed; armed = null; setBusy(true); status('正在验证本次连接，请稍候。请不要重复提交。');
  const response = await request({ type: 'CONFIRM_SUBMIT', armed_token: value });
  if (response?.ok) { status('已发送本次验证。请回到播伴查看结果；发送成功仍不表示账号已连接。'); setBusy(false); return; }
  if (response?.error_code === 'preview_changed' || response?.error_code === 'stale_confirmation' || response?.error_code === 'handle_conflict') { await load('CONFIRM_REFRESH'); status(messages[response.error_code], true); return; }
  status(errorMessage(response), true); setBusy(false);
});
load();

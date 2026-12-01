import test from 'node:test';
import assert from 'node:assert/strict';
import { CONFIG } from '../constants.js';
import { ConnectionController } from '../controller.js';
import { serializeCookies, validatePreview, validateSubmission, webSender } from '../validation.js';

const word = 'a'.repeat(43);
const web = { origin: 'https://your-domain.example', url: 'https://your-domain.example/#/account', frameId: 0, documentId: 'web-doc', tab: { id: 1, incognito: false } };
const base = { protocol: CONFIG.protocol, challenge: word };
const target = { id: 'synthetic-account', revision: 1, platform: 'douyin', nickname: '播伴记载的不同昵称', handle: 'fixture123', url: null };
const preview = { nickname: '合成主播', handle: 'fixture123', profile_url: null };
const cookies = [{ name: 'synthetic', value: 'FIXTURE_NOT_CREDENTIAL', domain: '.douyin.com', path: '/', hostOnly: false, secure: true, storeId: '0' }];
function setup(options = {}) {
  let current = 1000000; let next = 2; const tabs = new Map(); const calls = { cookies: 0, stores: 0, fetch: 0, platform: 0 }; const holder = { preview, document: 'creator-doc', cookies };
  let controller;
  const api = { runtime: { getURL: (name) => `chrome-extension://${CONFIG.extension_id}/${name}`, async getPlatformInfo() { calls.platform++; if (holder.platformError) throw Error('unavailable'); return { os: 'mac' }; } }, tabs: {
    async create(options) { const tab = { id: next++, url: options.url, incognito: false }; tabs.set(tab.id, tab); return tab; },
    async get(id) { if (!tabs.has(id)) throw Error('missing'); return tabs.get(id); },
    async sendMessage(id, message) { return controller.internal({ type: 'CONTENT_PREVIEW', nonce: message.nonce, preview: holder.preview }, { id: CONFIG.extension_id, origin: 'https://creator.douyin.com', url: 'https://creator.douyin.com/', documentId: holder.document, frameId: 0, tab: tabs.get(id) }); },
  }, cookies: { async getAllCookieStores() { calls.stores++; return [{ id: '0', tabIds: [...tabs.keys()] }]; }, async getAll(filter) { calls.cookies++; assert.deepEqual(filter, { url: CONFIG.capture_url, storeId: '0' }); return holder.cookies; } } };
  controller = new ConnectionController(api, { now: options.now || (() => current), timers: options.timers, fetch: async (_url, opts) => { calls.fetch++; assert.equal(opts.credentials, 'omit'); assert.equal(opts.redirect, 'error'); assert.equal(opts.referrerPolicy, 'no-referrer'); calls.body = JSON.parse(opts.body); return { status: 202 }; } });
  const submission = { capability: 'b'.repeat(43), attempt_id: 'attempt-1', expires_at: new Date(current + 600000).toISOString(), protocol: CONFIG.protocol, extension_id: CONFIG.extension_id, extension_version: CONFIG.extension_version, scope: { purpose: 'connect_verified', version: CONFIG.scope_version, consent_version: CONFIG.consent_version, capture_url: CONFIG.capture_url, cookie_policy: CONFIG.cookie_policy, operation: 'creator_identity_v1' } };
  return { controller, calls, holder, tabs, submission, tick(ms) { current += ms; }, async open() { assert.equal((await controller.external({ ...base, type: 'HELLO' }, web)).ok, true); assert.equal((await controller.external({ ...base, type: 'OPEN', submission, target }, web)).ok, true); return [...controller.flows.values()][0]; }, sender(flow) { return { id: CONFIG.extension_id, url: api.runtime.getURL('confirm.html'), frameId: 0, documentId: 'confirm-doc', tab: tabs.get(flow.confirmTab) }; } };
}
test('Chrome-compatible web sender requires all source fields and rejects extension/iframe', () => {
  assert.equal(webSender(web), '1:web-doc');
  for (const changed of [{ id: 'other' }, { origin: 'null' }, { frameId: 1 }, { documentId: undefined }, { tab: { id: 1, incognito: true } }, { url: 'https://evil.invalid/' }]) assert.throws(() => webSender({ ...web, ...changed }));
});
test('submission is verify-only, strict, bounded and current', () => {
  const t = setup(); validateSubmission(t.submission, 1000000);
  for (const changed of [{ scope: { ...t.submission.scope, purpose: 'verify_only' } }, { capability: 'bad' }, { expires_at: new Date(1).toISOString() }, { extra: true }]) assert.throws(() => validateSubmission({ ...t.submission, ...changed }, 1000000));
});
test('preview rejects arbitrary URL and controls; empty remains a nonidentity', () => {
  assert.deepEqual(validatePreview({ nickname: null, handle: null, profile_url: null }), { nickname: null, handle: null, profile_url: null });
  for (const profile_url of ['javascript:alert(1)', 'https://www.douyin.com/user/test?secret=1', 'https://evil.invalid/']) assert.throws(() => validatePreview({ ...preview, profile_url }));
  assert.throws(() => validatePreview({ ...preview, nickname: 'line\nvalue' }));
  assert.throws(() => validatePreview({ ...preview, nickname: 'line\u0085value' }));
  assert.equal(validatePreview({ ...preview, nickname: '正常中文😀' }).nickname, '正常中文😀');
});
test('cookie serialization keeps API order and same-name domain/path identity', () => {
  const records = [...cookies, { ...cookies[0], domain: 'creator.douyin.com', hostOnly: true, value: 'SECOND' }];
  assert.equal(serializeCookies(records, '0', 0), 'synthetic=FIXTURE_NOT_CREDENTIAL; synthetic=SECOND');
});
test('cookie serialization rejects wrong store/domain/path/partition/control/duplicate and size', () => {
  for (const delta of [{ storeId: '1' }, { domain: 'www.douyin.com', hostOnly: true }, { path: '/nested' }, { partitionKey: { topLevelSite: 'https://douyin.com' } }, { value: 'a;b' }, { value: 'a\u0085b' }, { name: 'bad=' }, { value: 'x'.repeat(4097) }, { expirationDate: -1 }, { domain: '.com' }]) assert.throws(() => serializeCookies([{ ...cookies[0], ...delta }], '0', 0));
  assert.throws(() => serializeCookies([...cookies, ...cookies], '0', 0));
  assert.throws(() => serializeCookies([], '0', 0));
  assert.throws(() => serializeCookies(Array(65).fill(cookies[0]), '0', 0));
});
test('HELLO/open/preview/context never reads cookies; direct external confirm rejected', async () => {
  const t = setup(); const flow = await t.open();
  assert.equal((await t.controller.external({ ...base, type: 'GET_PREVIEW', attempt_id: flow.attempt }, web)).preview_state, 'ready');
  assert.ok((await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, t.sender(flow))).armed_token);
  assert.equal(t.calls.cookies, 0); assert.equal(t.calls.fetch, 0);
  assert.equal((await t.controller.external({ ...base, type: 'CONFIRM_SUBMIT', armed_token: word }, web)).ok, false);
});
test('visible account missing disables arm and does not read cookies', async () => {
  const t = setup(); const flow = await t.open(); t.holder.preview = { nickname: null, handle: null, profile_url: null };
  const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, t.sender(flow)); assert.equal(ctx.armed_token, null); assert.equal(ctx.preview_state, 'unavailable'); assert.equal(t.calls.cookies, 0);
});
test('trusted confirmation reads once, uploads once, clears capability and cannot replay', async () => {
  const t = setup(); const flow = await t.open(); const sender = t.sender(flow);
  const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender);
  assert.deepEqual(await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender), { ok: true, state: 'submitted' });
  assert.equal(t.calls.cookies, 1); assert.equal(t.calls.fetch, 1); assert.equal(t.calls.body.cookie, 'synthetic=FIXTURE_NOT_CREDENTIAL'); assert.equal(flow.submission, null);
  assert.equal((await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender)).ok, false); assert.equal(t.calls.fetch, 1);
});
test('cancel before confirmation reads zero; web can observe terminal state', async () => {
  const t = setup(); const flow = await t.open(); await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, t.sender(flow));
  assert.deepEqual(await t.controller.internal({ type: 'CONFIRM_CANCEL' }, t.sender(flow)), { ok: true, state: 'cancelled' });
  assert.equal((await t.controller.external({ ...base, type: 'GET_STATUS', attempt_id: flow.attempt }, web)).state, 'cancelled'); assert.equal(t.calls.cookies, 0);
});
test('account or document changes before submit require new confirmation without cookie reads', async () => {
  for (const change of ['preview', 'document']) {
    const t = setup(); const flow = await t.open(); const sender = t.sender(flow); const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender);
    if (change === 'preview') t.holder.preview = { ...preview, nickname: '另一个合成主播' }; else t.holder.document = 'new-document';
    assert.equal((await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender)).error_code, 'preview_changed'); assert.equal(t.calls.cookies, 0);
  }
});
test('wrong confirm page, frame and document cannot submit', async () => {
  const t = setup(); const flow = await t.open(); const sender = t.sender(flow); const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender);
  for (const changed of [{ url: sender.url + '?x=1' }, { frameId: 1 }, { documentId: 'wrong' }, { tab: { ...sender.tab, id: 777 } }]) assert.equal((await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, { ...sender, ...changed })).ok, false);
  assert.equal(t.calls.cookies, 0);
});
test('closing any owned workflow tab fences pending confirmation and frees capability', async () => {
  const t = setup(); const flow = await t.open(); const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, t.sender(flow));
  t.controller.tabRemoved(flow.webTab); assert.equal(flow.submission, null);
  assert.equal((await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, t.sender(flow))).ok, false); assert.equal(t.calls.cookies, 0);
});
test('expiry, worker replacement and stale challenge reject without reads', async () => {
  const t = setup(); const flow = await t.open(); const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, t.sender(flow));
  t.tick(600001); assert.equal((await t.controller.external({ ...base, type: 'GET_STATUS', attempt_id: flow.attempt }, web)).state, 'expired');
  assert.equal((await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, t.sender(flow))).ok, false);
  assert.equal((await t.controller.external({ ...base, challenge: 'z'.repeat(43), type: 'GET_STATUS', attempt_id: flow.attempt }, web)).ok, false); assert.equal(t.calls.cookies, 0);
});
test('unknown message and oversized payload do not open tabs or read secrets', async () => {
  const t = setup();
  for (const message of [{ ...base, type: 'HELLO', extra: true }, { ...base, type: 'READ_COOKIE' }, { ...base, type: 'OPEN', extra: 'x'.repeat(9000) }]) assert.equal((await t.controller.external(message, web)).ok, false);
  assert.equal(t.tabs.size, 0); assert.equal(t.calls.cookies, 0);
});
test('fresh worker cannot recover a previous capability or confirmation', async () => {
  const old = setup(); const flow = await old.open(); const ctx = await old.controller.internal({ type: 'CONFIRM_CONTEXT' }, old.sender(flow));
  const fresh = setup();
  assert.equal((await fresh.controller.external({ ...base, type: 'GET_STATUS', attempt_id: flow.attempt }, web)).ok, false);
  assert.equal((await fresh.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, old.sender(flow))).ok, false);
  assert.equal(fresh.calls.cookies, 0);
});
test('upload in flight cannot be rearmed and cancellation remains cancelled', async () => {
  const t = setup(); const flow = await t.open(); const sender = t.sender(flow); const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender);
  let release; const underway = new Promise(resolve => { release = resolve; }); let entered;
  const started = new Promise(resolve => { entered = resolve; });
  t.controller.fetch = async () => { entered(); await underway; return { status: 202 }; };
  const submitting = t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender); await started;
  assert.equal((await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender)).error_code, 'busy');
  await t.controller.internal({ type: 'CONFIRM_CANCEL' }, sender); release();
  assert.equal((await submitting).ok, false); assert.equal(flow.state, 'cancelled'); assert.equal(t.calls.cookies, 1);
});

function virtualClock() {
  let now = 1000000; const pending = new Set();
  const create = (fn, delay, repeat) => { const id = { fn, due: now + delay, repeat, active: true, unref() {} }; pending.add(id); return id; };
  const clear = (id) => { if (id) { id.active = false; pending.delete(id); } };
  return { now: () => now, timers: { setTimeout: (fn, delay) => create(fn, delay, 0), clearTimeout: clear, setInterval: (fn, delay) => create(fn, delay, delay), clearInterval: clear }, advance(ms) { const end = now + ms; while (true) { const next = [...pending].filter(x => x.active && x.due <= end).sort((a,b) => a.due-b.due)[0]; if (!next) break; now = next.due; if (!next.repeat) clear(next); next.fn(); if (next.repeat && next.active) next.due += next.repeat; } now = end; }, intervalCount: () => [...pending].filter(x => x.repeat).length };
}
test('HELLO never starts keepalive; OPEN ticks every 20s without reads or expiry renewal', async () => {
  const clock = virtualClock(); const t = setup(clock);
  await t.controller.external({ ...base, type: 'HELLO' }, web); clock.advance(60000);
  assert.equal(t.calls.platform, 0); assert.equal(clock.intervalCount(), 0);
  const flow = await t.open(); const deadline = flow.expires;
  clock.advance(19999); assert.equal(t.calls.platform, 0);
  clock.advance(1); assert.equal(t.calls.platform, 1);
  await t.controller.external({ ...base, type: 'HELLO' }, web);
  clock.advance(40000); assert.equal(t.calls.platform, 3); assert.equal(flow.expires, deadline);
  assert.equal(t.calls.cookies, 0); assert.equal(t.calls.fetch, 0);
  clock.advance(deadline - clock.now()); assert.equal(flow.state, 'expired'); assert.equal(clock.intervalCount(), 0);
  const ticks = t.calls.platform; clock.advance(60000); assert.equal(t.calls.platform, ticks);
});
test('cancel, close, navigation, submission and validation failure stop every keepalive', async () => {
  for (const finish of ['cancel', 'close', 'navigate', 'submit', 'failure']) {
    const clock = virtualClock(); const t = setup(clock); const flow = await t.open(); const sender = t.sender(flow);
    clock.advance(20000); assert.equal(t.calls.platform, 1);
    const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender);
    if (finish === 'cancel') await t.controller.internal({ type: 'CONFIRM_CANCEL' }, sender);
    if (finish === 'close') t.controller.tabRemoved(flow.confirmTab);
    if (finish === 'navigate') t.controller.tabUpdated(flow.confirmTab, { url: 'https://untrusted.invalid/' });
    if (finish === 'failure') t.holder.cookies = [];
    if (finish === 'submit' || finish === 'failure') await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender);
    assert.equal(clock.intervalCount(), 0, finish); const ticks = t.calls.platform; clock.advance(600000); assert.equal(t.calls.platform, ticks, finish);
  }
});
test('keepalive API failure clears the capability without fallback or retry', async () => {
  const clock = virtualClock(); const t = setup(clock); const flow = await t.open(); t.holder.platformError = true;
  clock.advance(20000); await Promise.resolve(); await Promise.resolve();
  assert.equal(flow.state, 'unavailable'); assert.equal(flow.submission, null); assert.equal(clock.intervalCount(), 0);
  clock.advance(60000); assert.equal(t.calls.platform, 1); assert.equal(t.calls.cookies, 0); assert.equal(t.calls.fetch, 0);
});
test('external CANCEL stops keepalive, is idempotent, and fences old confirmation without reading', async () => {
  const clock = virtualClock(); const t = setup(clock); const flow = await t.open(); const sender = t.sender(flow);
  const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender);
  clock.advance(20000); assert.equal(t.calls.platform, 1);
  const cancel = { ...base, type: 'CANCEL', attempt_id: flow.attempt };
  assert.deepEqual(await t.controller.external(cancel, web), { ok: true, attempt_id: flow.attempt });
  assert.deepEqual(await t.controller.external(cancel, web), { ok: true, attempt_id: flow.attempt });
  assert.equal(clock.intervalCount(), 0); assert.equal(flow.submission, null);
  assert.equal((await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender)).ok, false);
  clock.advance(60000); assert.equal(t.calls.platform, 1); assert.equal(t.calls.cookies, 0); assert.equal(t.calls.fetch, 0);
});
test('late external CANCEL cannot cancel a later challenge or attempt', async () => {
  const clock = virtualClock(); const t = setup(clock); const old = await t.open();
  const later = { ...base, challenge: 'z'.repeat(43) };
  await t.controller.external({ ...later, type: 'HELLO' }, web);
  assert.equal((await t.controller.external({ ...later, type: 'OPEN', submission: { ...t.submission, attempt_id: 'attempt-2', capability: 'c'.repeat(43) }, target }, web)).ok, true);
  for (const cancel of [{ ...base, type: 'CANCEL', attempt_id: old.attempt }, { ...later, type: 'CANCEL', attempt_id: old.attempt }]) assert.equal((await t.controller.external(cancel, web)).error_code, 'stale_attempt');
  const current = [...t.controller.flows.values()][0]; assert.equal(current.attempt, 'attempt-2'); assert.ok(current.submission); assert.equal(clock.intervalCount(), 1);
  clock.advance(20000); assert.equal(t.calls.platform, 1); assert.equal(t.calls.cookies, 0);
  assert.equal((await t.controller.external({ ...later, type: 'CANCEL', attempt_id: current.attempt }, web)).ok, true); assert.equal(clock.intervalCount(), 0);
});


test('single Cookie limit counts UTF8 name plus value and excludes equals', () => {
  for (const size of [4095, 4096, 4097]) {
    const item = { ...cookies[0], name: 'n', value: 'v'.repeat(size - 1) };
    if (size <= 4096) assert.equal(serializeCookies([item], '0', 0), `n=${item.value}`);
    else assert.throws(() => serializeCookies([item], '0', 0));
  }
  assert.equal(serializeCookies([{...cookies[0], name:'n', value:'界'.repeat(1365)}], '0', 0), `n=${'界'.repeat(1365)}`);
  assert.throws(() => serializeCookies([{...cookies[0], name:'n', value:'界'.repeat(1365)+'v'}], '0', 0));
});

test('secure and hostOnly require booleans while secure false remains valid', () => {
  for (const field of ['secure', 'hostOnly']) {
    for (const value of ['true', 'false', 0, 1, null, undefined, {}, []]) {
      assert.throws(() => serializeCookies([{...cookies[0], [field]: value}], '0', 0));
    }
  }
  for (const secure of [true, false]) for (const hostOnly of [true, false]) {
    assert.equal(serializeCookies([{...cookies[0], domain:'creator.douyin.com', secure, hostOnly}], '0', 0), 'synthetic=FIXTURE_NOT_CREDENTIAL');
  }
});


test('visible handle conflict prevents arming and cookie reads; nickname is not compared', async () => {
  const t = setup(); const flow = await t.open(); const sender=t.sender(flow);
  t.holder.preview = {...preview, handle:'other-visible-handle'};
  const conflict=await t.controller.internal({type:'CONFIRM_CONTEXT'},sender);
  assert.equal(conflict.armed_token,null); assert.equal(conflict.error_code,'handle_conflict');
  assert.equal(t.calls.cookies,0); assert.equal(t.calls.fetch,0);
  t.holder.preview = {...preview, nickname:'官网不同昵称', handle:' fixture123 '};
  const matched=await t.controller.internal({type:'CONFIRM_REFRESH'},sender);
  assert.ok(matched.armed_token); assert.equal(matched.error_code,null);
  assert.equal((await t.controller.internal({type:'CONFIRM_SUBMIT',armed_token:matched.armed_token},sender)).ok,true);
  assert.equal(t.calls.cookies,1); assert.equal(t.calls.fetch,1);
});

test('handle change after arming is rejected before reading cookies', async () => {
  const t=setup(); const flow=await t.open(); const sender=t.sender(flow);
  const armed=await t.controller.internal({type:'CONFIRM_CONTEXT'},sender);
  t.holder.preview={...preview,handle:'new-visible-handle'};
  const result=await t.controller.internal({type:'CONFIRM_SUBMIT',armed_token:armed.armed_token},sender);
  assert.equal(result.error_code,'handle_conflict'); assert.equal(t.calls.cookies,0); assert.equal(t.calls.fetch,0);
});
test('scope failures expose only fixed reasons and terminate without upload or replay', async () => {
  const cases = [
    [{ ...cookies[0], value: 'PRIVATE SENTINEL' }, 'cookie_format'],
    [{ ...cookies[0], storeId: 'wrong' }, 'cookie_metadata'],
    [{ ...cookies[0], domain: 'evil.invalid' }, 'cookie_domain'],
    [{ ...cookies[0], domain: 'douyin.com', hostOnly: true }, 'cookie_host'],
    [{ ...cookies[0], path: '/nested' }, 'cookie_path'],
    [{ ...cookies[0], expirationDate: -1 }, 'cookie_expired'],
    [{ ...cookies[0], value: 'X'.repeat(4097) }, 'cookie_item_size'],
  ];
  for (const [item, reason] of cases) {
    const t = setup(); const flow = await t.open(); const sender = t.sender(flow);
    const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender);
    t.holder.cookies = [item];
    const response = await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender);
    assert.deepEqual(response, { ok: false, error_code: 'cookie_scope_unsupported', reason });
    assert.equal(t.calls.fetch, 0); assert.equal(t.calls.cookies, 1);
    assert.equal(flow.state, 'unavailable'); assert.equal(flow.submission, null); assert.equal(flow.armed, null);
    await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender);
    assert.equal(t.calls.cookies, 1); assert.equal(t.calls.fetch, 0);
  }
});
test('count, duplicate and total size failure diagnostics are bounded reason strings', () => {
  for (const [items, reason] of [
    [Array(65).fill(cookies[0]), 'cookie_count'],
    [[...cookies, ...cookies], 'cookie_duplicate'],
    [Array.from({length:5}, (_,i) => ({...cookies[0], name:`n${i}`, value:'x'.repeat(4090)})), 'cookie_total_size'],
  ]) assert.throws(() => serializeCookies(items, '0', 0), e => e.code === 'cookie_scope_unsupported' && e.reason === reason);
});
test('trusted same-account verification preserves comma-bearing browser cookie bytes exactly', async () => {
  const t = setup(); const flow = await t.open(); const sender = t.sender(flow);
  const ctx = await t.controller.internal({ type: 'CONFIRM_CONTEXT' }, sender);
  t.holder.cookies = [{...cookies[0], value:'FIXTURE_A,FIXTURE_B=='}];
  const response = await t.controller.internal({ type: 'CONFIRM_SUBMIT', armed_token: ctx.armed_token }, sender);
  assert.deepEqual(response,{ok:true,state:'submitted'});
  assert.equal(t.calls.cookies,1); assert.equal(t.calls.fetch,1);
  assert.equal(t.calls.body.cookie,'synthetic=FIXTURE_A,FIXTURE_B==');
  assert.equal(t.calls.body.extension_version,CONFIG.extension_version);
  assert.equal(t.calls.body.attempt_id,t.submission.attempt_id);
  assert.equal(t.calls.body.capability,t.submission.capability);
});
test('comma compatibility does not permit delimiters, spaces or controls', () => {
  for(const value of ['a;b','a b','a\tb','a\r\nb','a\0b','a\u007fb','a\u0085b']) {
    assert.throws(()=>serializeCookies([{...cookies[0],value}], '0',0),e=>e.reason==='cookie_format');
  }
  assert.equal(serializeCookies([{...cookies[0],value:'a,b'}],'0',0),'synthetic=a,b');
});

import { CONFIG, CREATOR_ORIGIN, LIMITS } from './constants.js';
import { ConnectionError, bytes, creatorSender, fail, hasPreview, originOf, record, serializeCookies, token, validateExternal, validatePreview, validateSubmission, validateTarget, webSender } from './validation.js';

const COOKIE_REASONS = new Set(['store_selection', 'cookie_count', 'cookie_metadata', 'cookie_domain', 'cookie_host', 'cookie_path', 'cookie_expired', 'cookie_format', 'cookie_item_size', 'cookie_duplicate', 'cookie_total_size', 'payload_size']);
const publicError = (error) => ({ ok: false, error_code: error instanceof ConnectionError ? error.code : 'unavailable', ...(error instanceof ConnectionError && error.code === 'cookie_scope_unsupported' && COOKIE_REASONS.has(error.reason) ? { reason: error.reason } : {}) });
const handleConflict = (target, preview) => typeof target?.handle === 'string' && typeof preview?.handle === 'string' && Boolean(target.handle.trim()) && Boolean(preview.handle.trim()) && target.handle.trim() !== preview.handle.trim();
const unavailable = () => ({ nickname: null, handle: null, profile_url: null });

/** Owns short-lived secrets in service-worker memory only. No storage API is used. */
export class ConnectionController {
  constructor(chromeApi, options = {}) {
    this.chrome = chromeApi;
    this.fetch = options.fetch || globalThis.fetch.bind(globalThis);
    this.crypto = options.crypto || globalThis.crypto;
    this.now = options.now || Date.now;
    this.timers = options.timers || {
      setTimeout: globalThis.setTimeout.bind(globalThis), clearTimeout: globalThis.clearTimeout.bind(globalThis),
      setInterval: globalThis.setInterval.bind(globalThis), clearInterval: globalThis.clearInterval.bind(globalThis),
    };
    this.flows = new Map();
    this.pendingPreviews = new Map();
    this.confirmUrl = chromeApi.runtime.getURL('confirm.html');
  }
  random() {
    const value = new Uint8Array(32); this.crypto.getRandomValues(value);
    return btoa(String.fromCharCode(...value)).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
  }
  release(flow, state, error = null) {
    this.stopKeepAlive(flow);
    flow.submission = null; flow.armed = null; flow.abort?.abort(); flow.abort = null;
    flow.state = state; flow.error = error;
    this.timers.clearTimeout(flow.expiryTimer);
  }
  stopKeepAlive(flow) {
    if (flow.keepAliveTimer != null) this.timers.clearInterval(flow.keepAliveTimer);
    flow.keepAliveTimer = null;
  }
  startKeepAlive(flow) {
    this.stopKeepAlive(flow);
    // A bounded personal-login operation, not a permanently resident worker.
    flow.keepAliveTimer = this.timers.setInterval(() => {
      if (this.flows.get(flow.key) !== flow || !flow.submission || ['cancelled', 'expired', 'unavailable', 'submitted'].includes(flow.state)) {
        this.stopKeepAlive(flow); return;
      }
      if (this.now() >= flow.expires) { this.release(flow, 'expired', 'attempt_expired'); return; }
      const attempt = flow.attempt;
      try {
        Promise.resolve(this.chrome.runtime.getPlatformInfo()).catch(() => {
          if (flow.attempt === attempt && flow.submission) this.release(flow, 'unavailable', 'worker_unavailable');
        });
      } catch {
        if (flow.attempt === attempt && flow.submission) this.release(flow, 'unavailable', 'worker_unavailable');
      }
    }, 20000);
    flow.keepAliveTimer.unref?.();
  }
  live(flow) {
    if (!flow || this.flows.get(flow.key) !== flow) fail('stale_attempt');
    if (this.now() >= flow.expires) { this.release(flow, 'expired', 'attempt_expired'); fail('attempt_expired'); }
    if (['cancelled', 'expired', 'unavailable'].includes(flow.state)) fail(flow.error || 'stale_attempt');
    return flow;
  }
  async external(message, sender) {
    try {
      const key = webSender(sender); validateExternal(message);
      if (message.type === 'HELLO') {
        const previous = this.flows.get(key);
        if (previous?.challenge !== message.challenge) {
          if (previous) this.release(previous, 'cancelled', 'stale_attempt');
          if (!previous && this.flows.size >= LIMITS.flows) {
            for (const [otherKey, flow] of this.flows) if (flow.expires <= this.now() || ['cancelled', 'expired', 'submitted', 'unavailable'].includes(flow.state)) this.flows.delete(otherKey);
            if (this.flows.size >= LIMITS.flows) fail('busy');
          }
          this.flows.set(key, { key, webTab: sender.tab.id, webDocument: sender.documentId, challenge: message.challenge, expires: this.now() + LIMITS.attemptMs, state: 'opened', submission: null, preview: null, armed: null });
        }
        return { ok: true, protocol: CONFIG.protocol, extension_id: CONFIG.extension_id, extension_version: CONFIG.extension_version };
      }
      const found = this.flows.get(key);
      if (message.type === 'CANCEL') {
        if (!found || found.challenge !== message.challenge || found.attempt !== message.attempt_id) fail('stale_attempt');
        if (!['cancelled', 'expired', 'submitted', 'unavailable'].includes(found.state)) this.release(found, this.now() >= found.expires ? 'expired' : 'cancelled');
        return { ok: true, attempt_id: found.attempt };
      }
      if (message.type === 'GET_STATUS' && found?.challenge === message.challenge && found.attempt === message.attempt_id) {
        if (this.now() >= found.expires && !['submitted', 'cancelled', 'unavailable'].includes(found.state)) this.release(found, 'expired', 'attempt_expired');
        return { ok: true, attempt_id: found.attempt, state: found.state, error_code: found.error || null };
      }
      const flow = this.live(found);
      if (flow.challenge !== message.challenge) fail('stale_attempt');
      if (message.type === 'OPEN') {
        try { return await this.open(flow, message); }
        catch (error) { this.release(flow, 'unavailable', error instanceof ConnectionError ? error.code : 'unavailable'); throw error; }
      }
      if (flow.attempt !== message.attempt_id) fail('stale_attempt');
      if (message.type === 'GET_PREVIEW') {
        try { await this.readPreview(flow); } catch { flow.preview = null; }
        return { ok: true, attempt_id: flow.attempt, preview: flow.preview?.value || null, preview_state: hasPreview(flow.preview?.value) ? 'ready' : 'unavailable' };
      }
      return { ok: true, attempt_id: flow.attempt, state: flow.state, error_code: flow.error || null };
    } catch (error) { return publicError(error); }
  }
  async open(flow, message) {
    const expires = validateSubmission(message.submission, this.now()); validateTarget(message.target);
    if (flow.attempt === message.submission.attempt_id) {
      if (!flow.submission || flow.submission.capability !== message.submission.capability) fail('stale_attempt');
      return { ok: true, attempt_id: flow.attempt };
    }
    flow.abort?.abort(); this.timers.clearTimeout(flow.expiryTimer); this.stopKeepAlive(flow);
    flow.submission = structuredClone(message.submission); flow.target = structuredClone(message.target);
    flow.attempt = message.submission.attempt_id; flow.expires = expires; flow.state = 'opened'; flow.error = null; flow.preview = null; flow.armed = null;
    flow.expiryTimer = this.timers.setTimeout(() => this.release(flow, 'expired', 'attempt_expired'), Math.max(1, expires - this.now()));
    flow.expiryTimer.unref?.();
    this.startKeepAlive(flow);
    const official = await this.chrome.tabs.create({ url: CONFIG.capture_url, active: true });
    this.live(flow);
    if (!Number.isInteger(official.id) || official.incognito) fail('unavailable');
    flow.officialTab = official.id;
    const confirmation = await this.chrome.tabs.create({ url: this.confirmUrl, active: true });
    this.live(flow);
    if (!Number.isInteger(confirmation.id) || confirmation.incognito) fail('unavailable');
    flow.confirmTab = confirmation.id; flow.confirmDocument = null;
    return { ok: true, attempt_id: flow.attempt };
  }
  async officialTab(flow) {
    this.live(flow);
    const tab = await this.chrome.tabs.get(flow.officialTab);
    this.live(flow);
    if (tab.incognito || originOf(tab.url) !== CREATOR_ORIGIN) fail('official_page_unavailable');
    return tab;
  }
  async readPreview(flow) {
    await this.officialTab(flow);
    const nonce = this.random();
    let timeout;
    const promise = new Promise((resolve, reject) => {
      timeout = setTimeout(() => { this.pendingPreviews.delete(nonce); reject(new ConnectionError('preview_unavailable')); }, 2000);
      this.pendingPreviews.set(nonce, { flow, resolve, reject });
    });
    try {
      // Content responds in a separate runtime message so Chrome supplies its documentId.
      const sending = this.chrome.tabs.sendMessage(flow.officialTab, { type: 'READ_PREVIEW', nonce }, { frameId: 0 });
      Promise.resolve(sending).catch(() => { this.pendingPreviews.get(nonce)?.reject(new ConnectionError('preview_unavailable')); });
      const preview = await promise; this.live(flow); await this.officialTab(flow);
      flow.preview = preview;
      if (!['submitted', 'confirming'].includes(flow.state)) flow.state = hasPreview(preview.value) ? 'preview_ready' : 'opened';
      return preview;
    } finally { clearTimeout(timeout); this.pendingPreviews.delete(nonce); }
  }
  async content(message, sender) {
    record(message, ['type', 'nonce', 'preview']);
    if (message.type !== 'CONTENT_PREVIEW' || !token(message.nonce)) fail('invalid_message');
    creatorSender(sender, CONFIG.extension_id);
    const pending = this.pendingPreviews.get(message.nonce);
    if (!pending || pending.flow.officialTab !== sender.tab.id) fail('stale_attempt');
    this.live(pending.flow);
    const value = validatePreview(message.preview);
    pending.resolve({ value, document: sender.documentId, at: this.now(), fingerprint: JSON.stringify(value) });
    return { ok: true };
  }
  confirmFlow(sender) {
    if (!sender || sender.id !== CONFIG.extension_id || sender.url !== this.confirmUrl || sender.frameId !== 0 || !sender.documentId || !Number.isInteger(sender.tab?.id) || sender.tab.incognito !== false) fail('untrusted_sender');
    const flow = [...this.flows.values()].find((item) => item.confirmTab === sender.tab.id);
    this.live(flow);
    return flow;
  }
  async internal(message, sender) {
    try {
      if (message?.type === 'CONTENT_PREVIEW') return await this.content(message, sender);
      const flow = this.confirmFlow(sender);
      if (message?.type === 'CONFIRM_CONTEXT' || message?.type === 'CONFIRM_REFRESH') {
        record(message, ['type']);
        if (flow.confirmDocument !== sender.documentId) { flow.armed = null; flow.confirmDocument = sender.documentId; }
        return await this.context(flow);
      }
      if (flow.confirmDocument !== sender.documentId) fail('stale_confirmation');
      if (message?.type === 'CONFIRM_CANCEL') {
        record(message, ['type']); this.release(flow, 'cancelled'); return { ok: true, state: 'cancelled' };
      }
      if (message?.type === 'CONFIRM_SUBMIT') {
        record(message, ['type', 'armed_token']);
        try { return await this.submit(flow, message.armed_token); }
        catch (error) {
          const code = error instanceof ConnectionError ? error.code : 'unavailable';
          if (!['preview_changed', 'stale_confirmation', 'handle_conflict'].includes(code) && !['cancelled', 'expired', 'unavailable', 'submitted'].includes(flow.state)) this.release(flow, 'unavailable', code);
          throw error;
        }
      }
      fail('unsupported_message');
    } catch (error) { return publicError(error); }
  }
  async context(flow) {
    if (flow.state === 'confirming') fail('busy');
    if (flow.state === 'submitted') return { ok: true, state: 'submitted', target: flow.target, scope: null, preview: null, preview_state: 'unavailable', armed_token: null };
    flow.armed = null;
    try { await this.readPreview(flow); } catch { flow.preview = null; }
    this.live(flow);
    const conflict = handleConflict(flow.target, flow.preview?.value);
    flow.error = conflict ? 'handle_conflict' : null;
    const ready = hasPreview(flow.preview?.value) && Boolean(flow.submission) && !conflict;
    if (ready) flow.armed = { value: this.random(), expires: this.now() + LIMITS.armedMs, fingerprint: flow.preview.fingerprint, document: flow.preview.document };
    return { ok: true, state: flow.state, target: flow.target, scope: flow.submission?.scope || null, preview: flow.preview?.value || unavailable(), preview_state: hasPreview(flow.preview?.value) ? 'ready' : 'unavailable', error_code: flow.error, armed_token: flow.armed?.value || null };
  }
  async submit(flow, armedToken) {
    this.live(flow);
    const armed = flow.armed; flow.armed = null;
    if (!armed || !token(armedToken) || armed.value !== armedToken || armed.expires <= this.now() || !flow.submission) fail('stale_confirmation');
    const submission = flow.submission;
    const before = await this.readPreview(flow);
    if (handleConflict(flow.target, before.value)) { flow.error = 'handle_conflict'; fail('handle_conflict'); }
    if (!hasPreview(before.value) || before.document !== armed.document || before.fingerprint !== armed.fingerprint) fail('preview_changed');
    flow.state = 'confirming';
    const stores = await this.chrome.cookies.getAllCookieStores(); this.live(flow);
    const candidates = stores.filter((item) => item.tabIds?.includes(flow.officialTab));
    if (candidates.length !== 1 || typeof candidates[0].id !== 'string') throw new ConnectionError('cookie_scope_unsupported', 'store_selection');
    await this.officialTab(flow);
    let cookie = '';
    let payload = '';
    try {
      const records = await this.chrome.cookies.getAll({ url: CONFIG.capture_url, storeId: candidates[0].id });
      this.live(flow); cookie = serializeCookies(records, candidates[0].id, this.now());
      const after = await this.readPreview(flow);
      if (after.document !== before.document || after.fingerprint !== before.fingerprint || !hasPreview(after.value)) fail('preview_changed');
      this.live(flow);
      payload = JSON.stringify({ protocol: CONFIG.protocol, extension_version: CONFIG.extension_version, scope_version: CONFIG.scope_version, consent_version: CONFIG.consent_version, attempt_id: flow.attempt, capability: submission.capability, preview: after.value, cookie });
      if (bytes(payload) > 32768) throw new ConnectionError('cookie_scope_unsupported', 'payload_size');
      // A started upload is never automatically retried; the website polls the server receipt.
      flow.submission = null;
      this.stopKeepAlive(flow);
      const abort = new AbortController(); flow.abort = abort;
      const timer = setTimeout(() => abort.abort(), Math.min(LIMITS.networkMs, flow.expires - this.now()));
      let response;
      try { response = await this.fetch(CONFIG.ingest_url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: payload, credentials: 'omit', redirect: 'error', cache: 'no-store', referrerPolicy: 'no-referrer', signal: abort.signal }); }
      finally { clearTimeout(timer); }
      this.live(flow);
      // Never echo an upstream body or a sensitive request into this page.
      if (response.status !== 202) { this.release(flow, 'unavailable', response.status === 409 || response.status === 410 ? 'stale_attempt' : 'verification_unavailable'); return { ok: false, error_code: flow.error }; }
      this.release(flow, 'submitted'); return { ok: true, state: 'submitted' };
    } catch (error) {
      if (cookie && !['cancelled', 'expired', 'unavailable'].includes(flow.state)) { this.release(flow, 'unavailable', error instanceof ConnectionError ? error.code : 'submission_unknown'); }
      throw error;
    } finally { cookie = ''; payload = ''; flow.abort = null; }
  }
  tabRemoved(tabId) {
    for (const flow of this.flows.values()) if ([flow.webTab, flow.confirmTab, flow.officialTab].includes(tabId)) this.release(flow, 'cancelled');
  }
  tabUpdated(tabId, change) {
    for (const flow of this.flows.values()) {
      if (tabId === flow.webTab && change.status === 'loading') this.release(flow, 'cancelled', 'stale_attempt');
      if (tabId === flow.confirmTab && change.status === 'loading') { flow.armed = null; flow.confirmDocument = null; }
      if (tabId === flow.confirmTab && change.url && change.url !== this.confirmUrl) this.release(flow, 'cancelled');
      if (tabId === flow.officialTab && change.status === 'loading') { flow.armed = null; flow.preview = null; }
    }
  }
}

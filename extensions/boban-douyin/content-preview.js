/* Pure DOM reader: no listeners, Chrome API, storage, Cookie or network access. */
function readCreatorAccountPreview(doc, getStyle) {
  'use strict';
  getStyle = getStyle || ((element) => doc.defaultView.getComputedStyle(element));
  const empty = () => ({ nickname: null, handle: null, profile_url: null });
  if (doc?.location?.origin !== 'https://creator.douyin.com') return empty();
  const safeText = (value, max = 128) => {
    if (typeof value !== 'string' || /[\u0000-\u001f\u007f-\u009f]/.test(value)) return null;
    const text = value.trim();
    return text && text.length <= max && !/[\u0000-\u001f\u007f-\u009f]/.test(text) ? text : null;
  };
  const prefix = (element, value) => element?.classList && [...element.classList].some((name) => name.startsWith(value) && name.length > value.length);
  const visible = (element) => {
    if (!element) return false;
    const rect = element.getBoundingClientRect();
    if (!(rect.width > 0 && rect.height > 0)) return false;
    let current = element;
    for (let depth = 0; current && depth < 64; depth += 1, current = current.parentElement) {
      if (current.hasAttribute('hidden') || current.getAttribute('aria-hidden') === 'true') return false;
      if (prefix(current, 'recommend-') || prefix(current, 'signature-')) return false;
      const style = getStyle(current);
      if (style.display === 'none' || ['hidden', 'collapse'].includes(style.visibility) || (style.opacity !== '' && Number(style.opacity) === 0)) return false;
    }
    return current === null;
  };
  const parseHandle = (element) => {
    const text = safeText(element?.innerText, 256);
    const match = text?.match(/^抖音号\s*[:：]\s*([^\s]{1,128})$/);
    return match ? safeText(match[1]) : null;
  };
  const newMarkers = [...doc.querySelectorAll('main div[class*="unique_id-"]')].filter((element) => prefix(element, 'unique_id-'));
  if (newMarkers.length) {
    const accountMarkers = newMarkers.filter(visible);
    // The observed creator account card is content-* > header-* > unique_id-*.
    // A present but invalid/ambiguous new card must never be filled from legacy content.
    if (accountMarkers.length !== 1) return empty();
    const marker = accountMarkers[0], header = marker.parentElement, content = header?.parentElement, main = marker.closest('main');
    if (header?.tagName !== 'DIV' || content?.tagName !== 'DIV' || !prefix(header, 'header-') || !prefix(content, 'content-') || !main?.contains(content) || !visible(header) || !visible(content)) return empty();
    const handle = parseHandle(marker); if (!handle) return empty();
    const names = [...header.children].filter((element) => element.tagName === 'DIV' && prefix(element, 'left-') && visible(element));
    const nickname = names.length === 1 ? safeText(names[0].innerText) : null;
    return { nickname, handle, profile_url: null };
  }

  // Compatibility is anchored to one explicit account label, never body/main text.
  const names = [...doc.querySelectorAll('[data-e2e="user-name"], [data-e2e="user-nickname"], [data-testid="user-name"]')].filter(visible);
  if (names.length !== 1) return empty();
  const name = names[0], container = name.parentElement;
  if (!container || !['DIV', 'HEADER', 'SECTION'].includes(container.tagName) || container.getAttribute('role') === 'main' || container.children.length > 12 || container.querySelectorAll('*').length > 64 || !visible(container)) return empty();
  if ([container, ...container.querySelectorAll('[class]')].some((element) => prefix(element, 'recommend-') || prefix(element, 'signature-'))) return empty();
  const nickname = safeText(name.innerText); if (!nickname) return empty();
  const handles = new Set();
  for (const element of [...container.children]) {
    if (!['SPAN', 'P', 'LABEL', 'DD'].includes(element.tagName) || !visible(element)) continue;
    const handle = parseHandle(element); if (handle) handles.add(handle);
  }
  if (handles.size > 1) return empty();
  const links = new Set();
  for (const element of [...container.children]) {
    if (element.tagName !== 'A' || !visible(element)) continue;
    try {
      const url = new URL(element.href);
      if (url.origin === 'https://www.douyin.com' && !url.username && !url.password && !url.search && !url.hash && /^\/user\/[A-Za-z0-9_-]{1,200}\/?$/.test(url.pathname)) links.add(url.origin + url.pathname);
    } catch { /* Not a supported account link. */ }
  }
  if (links.size > 1) return empty();
  return { nickname, handle: handles.size ? [...handles][0] : null, profile_url: links.size ? [...links][0] : null };
}

/* Extension message adapter: keep separate from the pure reader above. */
(() => {
  'use strict';
  if (location.origin !== 'https://creator.douyin.com' || window.top !== window) return;
  chrome.runtime.onMessage.addListener((message, sender, reply) => {
    if (sender.id !== chrome.runtime.id || message?.type !== 'READ_PREVIEW' || typeof message.nonce !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(message.nonce) || Object.keys(message).length !== 2) return false;
    chrome.runtime.sendMessage({ type: 'CONTENT_PREVIEW', nonce: message.nonce, preview: readCreatorAccountPreview(document) }).catch(() => {});
    reply({ ok: true }); return false;
  });
})();

// FontLens extension service worker: context menus, keyboard shortcuts, screenshots and talking
// to the FontLens server.
import { getServer } from './config.js';

// ---------- server ----------
async function call(path, { method = 'GET', form } = {}) {
  const server = await getServer();
  let res;
  try {
    res = await fetch(server + path, { method, body: form, headers: { 'X-FontLens': '1' }, credentials: 'include' });
  } catch {
    throw Object.assign(new Error(`Can't reach FontLens at ${server}. Is the server running? You can change the address in the extension's settings.`), { offline: true });
  }
  const data = res.headers.get('content-type')?.includes('json') ? await res.json() : null;
  if (!res.ok) throw Object.assign(new Error(data?.detail || `FontLens returned an error (HTTP ${res.status}).`), { status: res.status });
  return data;
}

const toDataUrl = blob => new Promise(r => { const fr = new FileReader(); fr.onload = () => r(fr.result); fr.readAsDataURL(blob); });

async function specimen(path) {
  if (!path) return null;
  try {
    const res = await fetch((await getServer()) + path, { credentials: 'include' });
    return res.ok ? await toDataUrl(await res.blob()) : null;
  } catch { return null; }
}

export async function identify({ blob, imageUrl, text }) {
  const form = new FormData();
  if (blob) form.append('file', blob, 'selection.png');
  if (imageUrl) form.append('image_url', imageUrl);
  if (text) form.append('text', text);
  form.append('regions', 'single');
  const det = await call('/api/detect', { method: 'POST', form });
  const region = det.regions[0];
  const server = await getServer();
  const top = region.matches.slice(0, 3);
  const line = (region.text || '').split('\n')[0].slice(0, 60);
  const specs = await Promise.all(top.map(m => (m.specimen?.startsWith('data:') ? m.specimen
    : specimen(`/api/fonts/${encodeURIComponent(m.family)}/specimen.png?weight=${m.weight}&text=${encodeURIComponent(line || m.family)}`))));
  const me = await call('/api/auth/me').catch(() => ({}));
  return {
    state: 'results', title: 'Font matches', text: region.text,
    lowConfidence: (top[0]?.confidence ?? 0) < 0.3,
    matches: top.map((m, i) => ({
      family: m.family, style: m.style, pct: Math.round(m.confidence * 100), licence: m.licence,
      sourceLabel: m.source_label, url: m.source_url, css: m.css, specimen: specs[i],
    })),
    openUrl: `${server}/#/${me.user ? 'history' : 'detect'}`,
    createUrl: `${server}/#/create?det=${encodeURIComponent(det.id)}&text=${encodeURIComponent(region.text || '')}`,
  };
}

// ---------- page helpers ----------
export async function ensureContent(tabId) {
  const [{ result }] = await chrome.scripting.executeScript({ target: { tabId }, func: () => !!window.__fontlens });
  if (!result) await chrome.scripting.executeScript({ target: { tabId }, files: ['content/content.js'] });
}

export async function inTab(tabId, fn, ...args) {
  await ensureContent(tabId);
  const [{ result }] = await chrome.scripting.executeScript({ target: { tabId }, func: fn, args });
  return result;
}

const panel = (tabId, data) => inTab(tabId, d => window.__fontlens.showPanel(d), data);

/** Screenshot of the visible tab, cropped to a CSS-pixel rectangle. */
export async function capture(windowId, rect) {
  const url = await chrome.tabs.captureVisibleTab(windowId, { format: 'png' });
  const bmp = await createImageBitmap(await (await fetch(url)).blob());
  // screenshot pixels per CSS pixel: measured, since zoom and OS scaling don't always show in devicePixelRatio
  const k = rect.vw ? bmp.width / rect.vw : rect.dpr || 1;
  const pad = 0;
  const x = Math.max(0, Math.round((rect.x - pad) * k)), y = Math.max(0, Math.round((rect.y - pad) * k));
  const w = Math.min(bmp.width - x, Math.round((rect.w + 2 * pad) * k)), h = Math.min(bmp.height - y, Math.round((rect.h + 2 * pad) * k));
  const c = new OffscreenCanvas(w, h);
  c.getContext('2d').drawImage(bmp, x, y, w, h, 0, 0, w, h);
  return c.convertToBlob({ type: 'image/png' });
}

async function run(tab, job) {
  try {
    await panel(tab.id, { state: 'loading', title: 'FontLens', message: 'Identifying the font…' });
    await panel(tab.id, await job());
  } catch (e) {
    const server = await getServer();
    const link = e.status === 429 || e.status === 428 ? { href: `${server}/#/account`, label: 'Log in to FontLens for more' }
      : e.offline ? { href: chrome.runtime.getURL('options.html'), label: 'Extension settings' } : null;
    await panel(tab.id, { state: 'error', title: 'FontLens', message: e.message, link }).catch(() => {});
  }
}

// ---------- actions ----------
export async function pickAndIdentify(tab) {
  const rect = await inTab(tab.id, () => window.__fontlens.pickRegion());
  if (!rect) return;
  await run(tab, async () => identify({ blob: await capture(tab.windowId, rect) }));
}

export async function identifySelection(tab) {
  const sel = await inTab(tab.id, () => window.__fontlens.selectionInfo());
  if (!sel?.rect?.w) return panel(tab.id, { state: 'error', title: 'FontLens', message: 'Select some text first.' });
  await run(tab, async () => identify({ blob: await capture(tab.windowId, sel.rect), text: sel.text.split('\n')[0].slice(0, 200) }));
}

async function identifyImage(tab, srcUrl) {
  const rect = await inTab(tab.id, src => window.__fontlens.imageRect(src), srcUrl);
  await run(tab, async () => (rect ? identify({ blob: await capture(tab.windowId, rect) })
    : /^https?:/.test(srcUrl) ? identify({ imageUrl: srcUrl })
      : Promise.reject(new Error('Scroll the image into view and try again.'))));
}

async function showSelectionCss(tab) {
  const sel = await inTab(tab.id, () => window.__fontlens.selectionInfo());
  if (!sel) return panel(tab.id, { state: 'error', title: 'FontLens', message: 'Select some text first.' });
  await panel(tab.id, { state: 'info', title: 'Font of the selected text', info: sel.info, text: sel.text });
}

export const startInspect = tab => inTab(tab.id, () => window.__fontlens.startInspect());

// ---------- wiring ----------
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: 'fl-selection', title: 'FontLens: what font is this?', contexts: ['selection'] });
    chrome.contextMenus.create({ id: 'fl-image', title: 'FontLens: identify the font in this image', contexts: ['image'] });
    chrome.contextMenus.create({ id: 'fl-region', title: 'FontLens: select an area to identify', contexts: ['page', 'image', 'link', 'selection'] });
    chrome.contextMenus.create({ id: 'fl-inspect', title: 'FontLens: inspect fonts on hover', contexts: ['page', 'link'] });
  });
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (!tab?.id) return;
  if (info.menuItemId === 'fl-selection') showSelectionCss(tab);
  if (info.menuItemId === 'fl-image') identifyImage(tab, info.srcUrl);
  if (info.menuItemId === 'fl-region') pickAndIdentify(tab);
  if (info.menuItemId === 'fl-inspect') startInspect(tab);
});

chrome.commands.onCommand.addListener(async (cmd, tab) => {
  tab = tab || (await chrome.tabs.query({ active: true, currentWindow: true }))[0];
  if (!tab?.id) return;
  if (cmd === 'pick-region') pickAndIdentify(tab);
  if (cmd === 'inspect') startInspect(tab);
});

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (msg.type === 'identify-selection' && sender.tab) identifySelection(sender.tab);
  if (msg.type === 'pick-region' || msg.type === 'inspect') {
    chrome.tabs.get(msg.tabId).then(tab => (msg.type === 'inspect' ? startInspect(tab) : pickAndIdentify(tab)));
  }
  if (msg.type === 'status') {
    Promise.all([getServer(), call('/api/auth/me').then(me => ({ online: true, user: me.user }), e => ({ online: false, error: e.message }))])
      .then(([server, s]) => reply({ server, ...s }));
    return true;
  }
  return false;
});

// for automated tests (and the console): the actions above
globalThis.fontlens = { identify, capture, ensureContent, inTab, pickAndIdentify, identifySelection, startInspect, getServer };

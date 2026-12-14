// Talks to the FontLens backend (backend/). When the site is served without it (static
// hosting), `server.online` stays false and the app falls back to in-browser matching.

export const server = { online: false, user: null, google: false, plans: null, listeners: new Set() };

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

export async function api(path, { method = 'GET', json, form, raw = false, headers: extra } = {}) {
  const headers = { 'X-FontLens': '1', ...extra };
  let body;
  if (json !== undefined) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(json); }
  if (form) body = form;
  let res;
  try {
    res = await fetch(path, { method, headers, body, credentials: 'same-origin' });
  } catch {
    throw new ApiError(0, "Couldn't reach FontLens. Check your connection and try again.");
  }
  if (raw) return res;
  const data = res.headers.get('content-type')?.includes('json') ? await res.json() : null;
  if (!res.ok) throw new ApiError(res.status, data?.detail || `Request failed (HTTP ${res.status}).`);
  return data;
}

export function onAuthChange(fn) { server.listeners.add(fn); }
export function setUser(user) {
  server.user = user;
  server.listeners.forEach(fn => fn(user));
}

export async function connect() {
  try {
    const me = await api('/api/auth/me');
    server.online = true;
    server.google = me.google;
    setUser(me.user);
  } catch (e) {
    server.online = false;
    server.waking = [0, 502, 503, 504].includes(e.status); // free hosting sleeps when idle
    setUser(null);
  }
  return server.online;
}

// While the backend wakes up (up to about a minute on free hosting), keeps checking in the
// background; the site works in the browser meanwhile. Calls onOnline once it answers.
export function keepConnecting(onOnline, waits = [5, 10, 15, 20, 30, 40]) {
  if (server.online || !server.waking || !waits.length) return;
  setTimeout(async () => {
    if (await connect()) onOnline();
    else keepConnecting(onOnline, waits.slice(1));
  }, waits[0] * 1000);
}

export const has = feature => !!server.user?.plan?.features?.[feature];

// Converts a server result into the shape the results view renders.
export function adaptResult(det, crop) {
  const region = det.regions[0];
  const matches = region.matches.map(m => ({
    font: {
      family: m.family, cat: m.category, weights: m.weights, licence: m.licence, licenceText: m.licence_text,
      free: m.is_free, system: m.source === 'system', foundry: m.foundry, src: m.source_url, source: m.source,
      sourceLabel: m.source_label, web: m.web_font, variants: m.variants, css: m.css, specimen: m.specimen,
    },
    weight: m.weight, style: m.style, confidence: m.confidence, score: m.score,
    shape: m.score, aspect: m.score, density: m.score, alternatives: m.free_alternatives,
  }));
  return {
    id: det.id, server: true, regionId: region.id, matches, text: region.text,
    angle: region.line?.angle || 0, line: region.line || { index: 0, of: 1 },
    processingMs: det.processing_ms, crop, imageUrl: det.image_url, quota: det.quota, shareToken: det.share_token,
  };
}

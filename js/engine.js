// FontLens matching engine. Runs entirely in the browser.
// Pipeline (PRD §10.1): pre-process (grayscale, Otsu binarise, deskew) -> crop to ink
// -> stage 1: pre-rank every style in the Google Fonts dataset from precomputed glyph metrics
// -> stage 2: load tiny text-only subsets of the best candidates, render and compare pixels
// -> rank -> enrich with free alternatives.

import { SYSTEM_FONTS, googleFont, googleCssUrl, fontsourceUrl } from './fonts.js';

const CMP_H = 40;          // comparison height in px
const RENDER_SIZE = 64;    // candidate render size (comparison happens at CMP_H)
const STAGE2_FAMILIES = 40;
const PROFILE_BINS = 48;

export function makeCanvas(w, h) {
  const c = document.createElement('canvas');
  c.width = Math.max(1, Math.round(w));
  c.height = Math.max(1, Math.round(h));
  return c;
}
const ctx2d = c => c.getContext('2d', { willReadFrequently: true });

// ---------- system font availability ----------

function hasLocalFont(family) {
  const c = ctx2d(makeCanvas(10, 10));
  const probe = 'mmmmmmmmmmlliiWQ@#&gy0123';
  for (const base of ['monospace', 'serif', 'sans-serif']) {
    c.font = `72px ${base}`;
    const a = c.measureText(probe).width;
    c.font = `72px "${family}", ${base}`;
    if (c.measureText(probe).width !== a) return true;
  }
  return false;
}

function fontSignature(family) {
  const c = ctx2d(makeCanvas(10, 10));
  return ['400', '700'].map(w => {
    c.font = `${w} 72px "${family}", monospace`;
    return ['Hamburgefonstiv', 'RQ@&%', 'agy0123'].map(t => c.measureText(t).width.toFixed(2)).join(',');
  }).join('|');
}

// ---------- dataset ----------

let readyPromise = null;
export let dataset = null;        // { chars, fields, families, metrics, charIndex, byName }
let systemCandidates = [];

export function initEngine() {
  if (readyPromise) return readyPromise;
  readyPromise = (async () => {
    const get = (file, as) => fetch(`data/${file}`).then(r => { if (!r.ok) throw new Error(file); return r[as](); });
    const [index, bin, prof] = await Promise.all([
      get('fonts-index.json', 'json'), get('fonts-metrics.bin', 'arrayBuffer'), get('fonts-profiles.bin', 'arrayBuffer'),
    ]);
    dataset = {
      ...index,
      metrics: new Int16Array(bin),
      profiles: new Uint8Array(prof),
      pIndex: [...index.chars].map(ch => index.pchars.indexOf(ch)),
      charIndex: new Map([...index.chars].map((ch, i) => [ch, i])),
      byName: new Map(index.families.map(f => [f.f.toLowerCase(), f])),
      groups: groupMembers(index.families),
    };
    const seen = new Set();
    systemCandidates = [];
    for (const f of SYSTEM_FONTS) {
      if (!hasLocalFont(f.family)) continue;
      // Skip OS aliases (e.g. Windows maps "Helvetica" to Arial) so one face isn't listed twice.
      const sig = fontSignature(f.family);
      if (seen.has(sig)) continue;
      seen.add(sig);
      f.weights.forEach(w => systemCandidates.push({ font: f, weight: w, render: f.family }));
    }
    return datasetInfo();
  })();
  readyPromise.catch(() => { readyPromise = null; });
  return readyPromise;
}

export const datasetInfo = () => dataset && {
  families: dataset.families.length + new Set(systemCandidates.map(c => c.font.family)).size,
  styles: dataset.styles + systemCandidates.length,
  version: dataset.version,
};

// Font object for any family we know about: dataset first, then system fonts.
export function getFont(name) {
  const key = String(name).toLowerCase();
  const d = dataset?.byName.get(key);
  if (d) return googleFont(d);
  return SYSTEM_FONTS.find(f => f.family.toLowerCase() === key) || null;
}

export function popularFamilies(n = 300) {
  return dataset ? [...dataset.families].sort((a, b) => a.p - b.p).slice(0, n) : [];
}

// Families sharing one Latin design (built by tools/group-families.mjs): leader index -> members,
// most popular first. Ungrouped families are absent.
function groupMembers(families) {
  const groups = new Map();
  families.forEach((f, i) => {
    f.i = i;
    if (f.g === undefined) return;
    if (!groups.has(f.g)) groups.set(f.g, []);
    groups.get(f.g).push(f);
  });
  for (const [k, m] of groups) {
    m.sort((a, b) => a.p - b.p);
    groups.set(k, m);
  }
  return groups;
}
const groupKey = fam => fam.g ?? fam.i;
const groupOf = fam => (fam.g === undefined ? [fam] : dataset.groups.get(fam.g));

// Small groups can hold sibling designs that share widths but differ in detail (Nunito and
// Nunito Sans, Varela and Varela Round), so render a few of their members. Large groups are
// per-script editions of one design, so their most popular member stands in for all.
const SMALL_GROUP = 6, RENDER_PER_GROUP = 3;
function shortlistGroups(ranked, n) {
  const out = [], seen = new Set();
  for (const fam of ranked) {
    const k = groupKey(fam);
    if (seen.has(k)) continue;
    seen.add(k);
    const members = groupOf(fam);
    const render = members.length <= SMALL_GROUP ? members.slice(0, RENDER_PER_GROUP) : [members[0]];
    if (!render.includes(fam) && members.length <= SMALL_GROUP) render.push(fam);
    out.push(...render);
    if (seen.size >= n) break;
  }
  return out;
}

// ---------- stage 1: metric pre-ranking ----------

function normalise(a) { let s = 0; for (const v of a) s += v; if (s) for (let i = 0; i < a.length; i++) a[i] /= s; return a; }

const TARGET_ROWS = 64;

// Spreads `mass` uniformly over [a, b) of a histogram with `n` bins spanning [lo, hi).
function spread(hist, n, lo, hi, a, b, mass) {
  const b0 = (a - lo) / (hi - lo) * n, b1 = Math.max(b0 + 1e-3, (b - lo) / (hi - lo) * n);
  const per = mass / (b1 - b0);
  for (let i = Math.max(0, Math.floor(b0)); i < Math.min(n, Math.ceil(b1)); i++) {
    hist[i] += per * Math.max(0, Math.min(i + 1, b1) - Math.max(i, b0));
  }
}

// Predicts how `codes` would look set in one style: ink box aspect, ink density,
// column profile across the ink box, and row profile in em space.
export function predictStyle(styleIdx, codes) {
  const { metrics: M, fields: F, profiles: P, rowBins: R, colBins: C, yRange: [Y0, Y1] } = dataset;
  const PS = R + C, base = styleIdx * dataset.chars.length * F, pbase = styleIdx * dataset.pchars.length * PS;
  let x = 0, minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, area = 0, missing = 0;
  const glyphs = [];
  for (const c of codes) {
    if (c < 0) { x += 550; missing++; continue; }
    const o = base + c * F;
    const adv = M[o];
    if (adv < 0) { x += 550; missing++; continue; }
    if (M[o + 5] > 0) {
      const x0 = x + M[o + 1], x1 = x + M[o + 2];
      if (x0 < minX) minX = x0;
      if (x1 > maxX) maxX = x1;
      if (M[o + 3] < minY) minY = M[o + 3];
      if (M[o + 4] > maxY) maxY = M[o + 4];
      area += M[o + 5];
      glyphs.push({ x0, x1, y0: M[o + 3], y1: M[o + 4], a: M[o + 5], p: dataset.pIndex[c] });
    }
    x += adv;
  }
  const w = maxX - minX, h = maxY - minY;
  if (!(w > 0 && h > 0)) return null;
  const cols = new Float32Array(PROFILE_BINS), rows = new Float32Array(R);
  for (const g of glyphs) {
    if (g.p >= 0) {
      const o = pbase + g.p * PS;
      for (let r = 0; r < R; r++) rows[r] += g.a * P[o + r];
      const sw = (g.x1 - g.x0) / C;
      for (let k = 0; k < C; k++) spread(cols, PROFILE_BINS, minX, maxX, g.x0 + k * sw, g.x0 + (k + 1) * sw, g.a * P[o + R + k]);
    } else {
      spread(rows, R, Y0, Y1, g.y0, g.y1, g.a * 255);
      spread(cols, PROFILE_BINS, minX, maxX, g.x0, g.x1, g.a * 255);
    }
  }
  return { aspect: w / h, density: (area * 100) / (w * h), cols: normalise(cols), rows: normalise(rows), minY, maxY, missing };
}

export function targetFeatures(ink) {
  const { w, h, g } = toGray(ink);
  const cols = new Float32Array(PROFILE_BINS), rows = new Float32Array(TARGET_ROWS);
  let n = 0;
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    if (g[y * w + x] < 128) {
      n++;
      cols[Math.min(PROFILE_BINS - 1, Math.floor(x / w * PROFILE_BINS))]++;
      rows[Math.min(TARGET_ROWS - 1, Math.floor(y / h * TARGET_ROWS))]++;
    }
  }
  return { aspect: w / h, density: n / (w * h), cols: normalise(cols), rows: normalise(rows) };
}

// Weights tuned by coordinate search on 320 synthetic samples (40 popular families x 12/16/24/48 px
// x light and dark backgrounds), maximising how often the true design reaches the stage-2 shortlist.
export const STAGE1_WEIGHTS = {
  aspect: 2.2, density: 1.4, cols: 2.0, rows: 1.0, missing: 0.6, densityBias: 1.05,
  // small text (line ink height under MIN_LINE_H source pixels)
  aspectTolPx: 0.75, thickenDark: 5.5, thickenLight: 4, densityMinW: 0.25,
};

// Returns dataset families ordered from most to least likely.
export function stage1(target, text) {
  const W = STAGE1_WEIGHTS;
  // Stroke weight is unreliable for small text, where blur and thresholding thicken strokes.
  // Small text: the ink box is only accurate to about a pixel, and blur + thresholding thickens
  // strokes (more so for light text on dark), so allow for both and trust stroke weight less.
  const srcH = target.srcH ?? 99;
  const aspectTol = srcH < MIN_LINE_H ? W.aspectTolPx / srcH : 0;
  const thicken = srcH < MIN_LINE_H ? Math.max(0.4, 1 - (target.dark ? W.thickenDark : W.thickenLight) / srcH) : 1;
  const densityW = W.density * Math.max(W.densityMinW, Math.min(1, (srcH - 8) / 40));
  const { rowBins: R, yRange: [Y0, Y1] } = dataset;
  const codes = [...text].map(ch => dataset.charIndex.get(ch) ?? -1);
  const tRows = new Float32Array(R);
  const best = new Map();
  dataset.families.forEach((fam, fi) => {
    fam.w.forEach((weight, k) => {
      const p = predictStyle(fam.s + k, codes);
      if (!p) return;
      let cols = 0;
      for (let i = 0; i < PROFILE_BINS; i++) cols += Math.abs(p.cols[i] - target.cols[i]);
      // Map the target's rows (top to bottom of its ink box) into this style's em bins.
      tRows.fill(0);
      for (let t = 0; t < TARGET_ROWS; t++) {
        const y = p.maxY - (t + 0.5) / TARGET_ROWS * (p.maxY - p.minY);
        tRows[Math.min(R - 1, Math.max(0, Math.floor((y - Y0) / (Y1 - Y0) * R)))] += target.rows[t];
      }
      let rows = 0;
      for (let r = 0; r < R; r++) rows += Math.abs(p.rows[r] - tRows[r]);
      const d = W.aspect * Math.max(0, Math.abs(Math.log(p.aspect / target.aspect)) - aspectTol)
        + densityW * Math.abs(Math.log(p.density * W.densityBias / (target.density * thicken)))
        + W.cols * cols + W.rows * rows
        + W.missing * p.missing / codes.length;
      if (!best.has(fi) || d < best.get(fi)) best.set(fi, d);
    });
  });
  return [...best.entries()].sort((a, b) => a[1] - b[1]).map(([fi]) => dataset.families[fi]);
}

// ---------- stage 2 font loading: text-only subsets via the FontFace API ----------

const faceCache = new Map(); // `${family}|${weight}|${chars}` -> alias | null
let aliasSeq = 0;

async function fetchFaces(fams, chars) {
  const r = await fetch(googleCssUrl(fams.map(f => ({ family: f.f, weights: f.w })), chars));
  if (!r.ok) throw new Error(String(r.status));
  const css = await r.text();
  const faces = [];
  for (const block of css.match(/@font-face\s*{[^}]*}/g) || []) {
    const family = block.match(/font-family:\s*'([^']+)'/)?.[1];
    const weight = +block.match(/font-weight:\s*(\d+)/)?.[1];
    const url = block.match(/src:\s*url\(([^)]+)\)/)?.[1];
    if (family && weight && url) faces.push({ family, weight, url });
  }
  return faces;
}

// Loads every style of the dataset families `fams` for exactly the characters in `text`.
// Returns a Map of `${family}|${weight}` -> a unique font-family alias to render with.
export async function loadSubsetFaces(fams, text) {
  const chars = [...new Set(text)].sort().join('');
  const key = (f, w) => `${f}|${w}|${chars}`;
  // Fontsource families: one Latin file per weight from the jsDelivr CDN.
  await Promise.all(fams.filter(f => f.src === 'fontsource').flatMap(f => f.w.map(async w => {
    if (faceCache.has(key(f.f, w))) return;
    const alias = `flx${++aliasSeq}`;
    try {
      const face = new FontFace(alias, `url(${fontsourceUrl(f.id, w)})`, { weight: '400' });
      await Promise.race([face.load(), new Promise((_, no) => setTimeout(() => no(new Error('timeout')), 6000))]);
      document.fonts.add(face);
      faceCache.set(key(f.f, w), alias);
    } catch { faceCache.set(key(f.f, w), null); }
  })));
  const need = fams.filter(f => !f.src || f.src === 'google').filter(f => f.w.some(w => !faceCache.has(key(f.f, w))));
  const batches = [];
  for (let i = 0; i < need.length; i += 20) batches.push(need.slice(i, i + 20));
  await Promise.all(batches.map(async batch => {
    let faces;
    try { faces = await fetchFaces(batch, chars); }
    catch { // one bad family fails the whole request: retry one by one
      faces = (await Promise.all(batch.map(f => fetchFaces([f], chars).catch(() => [])))).flat();
    }
    await Promise.all(faces.map(async ({ family, weight, url }) => {
      const alias = `flx${++aliasSeq}`;
      try {
        const face = new FontFace(alias, `url(${url})`, { weight: '400' });
        await Promise.race([face.load(), new Promise((_, no) => setTimeout(() => no(new Error('timeout')), 6000))]);
        document.fonts.add(face);
        faceCache.set(key(family, weight), alias);
      } catch { faceCache.set(key(family, weight), null); }
    }));
    for (const f of batch) for (const w of f.w) if (!faceCache.has(key(f.f, w))) faceCache.set(key(f.f, w), null);
  }));
  const out = new Map();
  for (const f of fams) for (const w of f.w) {
    const a = faceCache.get(key(f.f, w));
    if (a) out.set(`${f.f}|${w}`, a);
  }
  return out;
}

// Full Latin fonts, so results can be previewed with any text.
const displayLoaded = new Set();
export function ensureDisplayFonts(families) {
  const all = families.map(getFont).filter(f => f && f.web && !displayLoaded.has(f.family));
  all.forEach(f => displayLoaded.add(f.family));
  for (const f of all.filter(x => x.web.kind === 'fontsource')) {
    for (const w of f.weights) {
      const face = new FontFace(f.family, `url(${fontsourceUrl(f.web.id, w)})`, { weight: String(w), display: 'swap' });
      face.load().then(x => document.fonts.add(x)).catch(() => {});
    }
  }
  const fams = all.filter(f => f.web.kind === 'google');
  if (!fams.length) return;
  for (let i = 0; i < fams.length; i += 25) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = googleCssUrl(fams.slice(i, i + 25));
    document.head.appendChild(link);
  }
}

// ---------- image primitives ----------

function toGray(canvas) {
  const { width: w, height: h } = canvas;
  const d = ctx2d(canvas).getImageData(0, 0, w, h).data;
  const g = new Uint8ClampedArray(w * h);
  for (let i = 0; i < w * h; i++) {
    const a = d[i * 4 + 3] / 255;
    const lum = 0.299 * d[i * 4] + 0.587 * d[i * 4 + 1] + 0.114 * d[i * 4 + 2];
    g[i] = lum * a + 255 * (1 - a);
  }
  return { w, h, g };
}

function otsu(g) {
  const hist = new Array(256).fill(0);
  for (const v of g) hist[v]++;
  const total = g.length;
  let sum = 0;
  for (let i = 0; i < 256; i++) sum += i * hist[i];
  let sumB = 0, wB = 0, best = 0, thr = 127;
  for (let t = 0; t < 256; t++) {
    wB += hist[t];
    if (!wB) continue;
    const wF = total - wB;
    if (!wF) break;
    sumB += t * hist[t];
    const mB = sumB / wB, mF = (sum - sumB) / wF;
    const between = wB * wF * (mB - mF) ** 2;
    if (between > best) { best = between; thr = t; }
  }
  return thr;
}

// Returns a mask where 1 = ink. Polarity is decided from the border: the border is background.
function binarize(canvas) {
  const { w, h, g } = toGray(canvas);
  const t = otsu(g);
  const m = new Uint8Array(w * h);
  for (let i = 0; i < m.length; i++) m[i] = g[i] <= t ? 1 : 0;
  let dark = 0, n = 0;
  const edge = (x, y) => { dark += m[y * w + x]; n++; };
  for (let x = 0; x < w; x++) { edge(x, 0); edge(x, h - 1); }
  for (let y = 0; y < h; y++) { edge(0, y); edge(w - 1, y); }
  const inverted = dark / n > 0.5; // light text on a dark background
  if (inverted) for (let i = 0; i < m.length; i++) m[i] ^= 1;
  return { w, h, m, inverted };
}

function inkBox({ w, h, m }) {
  const rows = new Uint32Array(h), cols = new Uint32Array(w);
  let total = 0;
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (m[y * w + x]) { rows[y]++; cols[x]++; total++; }
  if (!total) return null;
  // Trim stray specks at the edges, but keep thin real strokes (tops of round letters).
  const minR = Math.max(1, Math.min(3, total * 0.002)), minC = minR;
  let y0 = 0, y1 = h - 1, x0 = 0, x1 = w - 1;
  while (y0 < y1 && rows[y0] < minR) y0++;
  while (y1 > y0 && rows[y1] < minR) y1--;
  while (x0 < x1 && cols[x0] < minC) x0++;
  while (x1 > x0 && cols[x1] < minC) x1--;
  return { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 };
}

function maskCanvas({ w, m }, box) {
  const c = makeCanvas(box.w, box.h);
  const cx = ctx2d(c);
  const img = cx.createImageData(box.w, box.h);
  for (let y = 0; y < box.h; y++) for (let x = 0; x < box.w; x++) {
    const v = m[(y + box.y) * w + (x + box.x)] ? 0 : 255;
    const o = (y * box.w + x) * 4;
    img.data[o] = img.data[o + 1] = img.data[o + 2] = v; img.data[o + 3] = 255;
  }
  cx.putImageData(img, 0, 0);
  return c;
}

// Downsample to W x H, returning ink coverage in [0,1] per pixel, lightly blurred.
function sampleField(canvas, W, H) {
  const c = makeCanvas(W, H);
  const cx = ctx2d(c);
  cx.fillStyle = '#fff'; cx.fillRect(0, 0, W, H);
  cx.imageSmoothingEnabled = true; cx.imageSmoothingQuality = 'high';
  cx.drawImage(canvas, 0, 0, W, H);
  const { g } = toGray(c);
  const f = new Float32Array(W * H);
  for (let i = 0; i < f.length; i++) f[i] = 1 - g[i] / 255;
  // 3x3 box blur for tolerance to small misalignment
  const out = new Float32Array(W * H);
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    let s = 0, n = 0;
    for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
      const xx = x + dx, yy = y + dy;
      if (xx >= 0 && yy >= 0 && xx < W && yy < H) { s += f[yy * W + xx]; n++; }
    }
    out[y * W + x] = s / n;
  }
  return out;
}

function quickMask(canvas) {
  const { w, h, g } = toGray(canvas);
  const m = new Uint8Array(w * h);
  for (let i = 0; i < m.length; i++) m[i] = g[i] < 128 ? 1 : 0;
  return { w, h, m, inverted: false };
}

// ---------- deskew (FR-PP-1, up to ±30°) ----------

function estimateSkew(canvas) {
  const scale = Math.min(1, 320 / Math.max(canvas.width, canvas.height));
  const small = makeCanvas(canvas.width * scale, canvas.height * scale);
  ctx2d(small).drawImage(canvas, 0, 0, small.width, small.height);
  const { w, h, m } = binarize(small);
  const pts = [];
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) if (m[y * w + x]) pts.push(x, y);
  if (pts.length < 40) return 0;
  const diag = Math.ceil(Math.hypot(w, h));
  const score = deg => {
    const a = deg * Math.PI / 180, s = Math.sin(a), c = Math.cos(a);
    const hist = new Float32Array(diag * 2 + 2);
    for (let i = 0; i < pts.length; i += 2) hist[Math.round(pts[i + 1] * c - pts[i] * s) + diag]++;
    let ss = 0; for (const v of hist) ss += v * v;
    return ss;
  };
  let best = 0, bestS = -1;
  for (let d = -30; d <= 30; d += 1) { const s = score(d); if (s > bestS) { bestS = s; best = d; } }
  let fine = best;
  for (let d = best - 1; d <= best + 1; d += 0.25) { const s = score(d); if (s > bestS) { bestS = s; fine = d; } }
  return fine;
}

function borderColor(canvas) {
  const { width: w, height: h } = canvas;
  const d = ctx2d(canvas).getImageData(0, 0, w, h).data;
  let r = 0, g = 0, b = 0, n = 0;
  const add = (x, y) => { const o = (y * w + x) * 4; r += d[o]; g += d[o + 1]; b += d[o + 2]; n++; };
  for (let x = 0; x < w; x++) { add(x, 0); add(x, h - 1); }
  for (let y = 0; y < h; y++) { add(0, y); add(w - 1, y); }
  return `rgb(${r / n | 0},${g / n | 0},${b / n | 0})`;
}

function rotate(canvas, deg) {
  const a = deg * Math.PI / 180;
  const w = canvas.width, h = canvas.height;
  const nw = Math.abs(w * Math.cos(a)) + Math.abs(h * Math.sin(a));
  const nh = Math.abs(w * Math.sin(a)) + Math.abs(h * Math.cos(a));
  const c = makeCanvas(nw, nh);
  const cx = ctx2d(c);
  cx.fillStyle = borderColor(canvas); cx.fillRect(0, 0, c.width, c.height);
  cx.translate(c.width / 2, c.height / 2); cx.rotate(a);
  cx.drawImage(canvas, -w / 2, -h / 2);
  return c;
}

// ---------- target preparation ----------

// Upscale tiny crops so binarisation has something to work with.
function upscale(canvas) {
  const k = canvas.height < 60 ? Math.min(4, 60 / canvas.height) : 1;
  if (k === 1) return { canvas, k };
  const c = makeCanvas(canvas.width * k, canvas.height * k);
  const cx = ctx2d(c);
  cx.imageSmoothingQuality = 'high';
  cx.drawImage(canvas, 0, 0, c.width, c.height);
  return { canvas: c, k };
}

export function prepareTarget(cropCanvas, { deskew = true } = {}) {
  const { canvas: up, k: k0 } = upscale(cropCanvas);
  let c = up;
  let angle = 0;
  if (deskew) {
    angle = estimateSkew(c);
    if (Math.abs(angle) >= 0.5) c = rotate(c, -angle);
  }
  const mask = binarize(c);
  const box = inkBox(mask);
  if (!box || box.w < 4 || box.h < 4) throw new Error('No text found in the selected area. Try a tighter crop around one line of text.');
  const ink = maskCanvas(mask, box);
  const lines = splitLines(mask, box).map(b => ({ ...refineLine(c, mask, b), srcH: b.h / k0 }));
  return { ink, aspect: box.w / box.h, angle, lines };
}

// Small text loses its letter shapes when binarised at native size (strokes are 1-2
// antialiased pixels), so re-cut each small line from the grey image, upscale it, then binarise.
const MIN_LINE_H = 48;
function refineLine(src, mask, b) {
  if (b.h >= MIN_LINE_H) return { ink: maskCanvas(mask, b), aspect: b.w / b.h, dark: mask.inverted };
  const pad = 2;
  const x0 = Math.max(0, b.x - pad), y0 = Math.max(0, b.y - pad);
  const x1 = Math.min(src.width, b.x + b.w + pad), y1 = Math.min(src.height, b.y + b.h + pad);
  const k = Math.min(8, MIN_LINE_H / b.h);
  const up = makeCanvas((x1 - x0) * k, (y1 - y0) * k);
  const cx = ctx2d(up);
  cx.imageSmoothingEnabled = true; cx.imageSmoothingQuality = 'high';
  cx.drawImage(src, x0, y0, x1 - x0, y1 - y0, 0, 0, up.width, up.height);
  const m2 = binarize(up);
  const box2 = inkBox(m2);
  if (!box2) return { ink: maskCanvas(mask, b), aspect: b.w / b.h, dark: mask.inverted };
  return { ink: maskCanvas(m2, box2), aspect: box2.w / box2.h, dark: m2.inverted };
}

// Splits the ink box into text lines at empty rows. Fragments much shorter than the tallest
// line (i dots, accents, stray marks) are merged into their nearest neighbour.
function splitLines({ w, m }, box) {
  const rows = new Uint32Array(box.h);
  for (let y = 0; y < box.h; y++) {
    let n = 0;
    for (let x = box.x; x < box.x + box.w; x++) n += m[(y + box.y) * w + x];
    rows[y] = n;
  }
  const empty = Math.floor(Math.max(...rows) * 0.01);
  let segs = [];
  for (let y = 0; y < box.h; y++) {
    if (rows[y] <= empty) continue;
    const last = segs[segs.length - 1];
    if (last && last.y1 === y - 1) last.y1 = y; else segs.push({ y0: y, y1: y });
  }
  const tallest = () => Math.max(...segs.map(s => s.y1 - s.y0 + 1));
  for (;;) {
    const i = segs.findIndex(s => s.y1 - s.y0 + 1 < tallest() * 0.35);
    if (i < 0 || segs.length < 2) break;
    const up = i > 0 ? segs[i].y0 - segs[i - 1].y1 : Infinity;
    const down = i < segs.length - 1 ? segs[i + 1].y0 - segs[i].y1 : Infinity;
    const j = up <= down ? i - 1 : i + 1;
    const merged = { y0: Math.min(segs[i].y0, segs[j].y0), y1: Math.max(segs[i].y1, segs[j].y1) };
    segs = segs.filter((_, k) => k !== i && k !== j);
    segs.push(merged);
    segs.sort((a, b) => a.y0 - b.y0);
  }
  return segs.map(s => {
    let x0 = box.x + box.w, x1 = box.x;
    for (let y = s.y0; y <= s.y1; y++) for (let x = box.x; x < box.x + box.w; x++) {
      if (m[(y + box.y) * w + x]) { if (x < x0) x0 = x; if (x > x1) x1 = x; }
    }
    return { x: x0, y: box.y + s.y0, w: x1 - x0 + 1, h: s.y1 - s.y0 + 1 };
  });
}

// Pairs the image's lines with the typed lines and picks the line with the most text to match on.
function pickLine(target, text) {
  const typed = text.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  const k = target.lines.length;
  if (k <= 1) return { ...(target.lines[0] || target), text: typed.join(' '), index: 0, of: 1 };
  if (typed.length !== k) {
    throw new Error(typed.length === 1
      ? `Your selection has ${k} lines of text, but the text box has 1. Put each line on its own line (Shift+Enter), or select just one line of the image.`
      : `Your selection has ${k} lines of text, but the text box has ${typed.length}. Make the lines in the text box match the image, or select just one line.`);
  }
  const index = typed.reduce((best, s, i) => (s.length > typed[best].length ? i : best), 0);
  return { ...target.lines[index], text: typed[index], index, of: k };
}

// ---------- candidate rendering ----------

const renderCache = new Map();

// srcH: the ink height of the target line in source pixels. Small targets went through
// blur + upscale + threshold, which thickens strokes, so candidates go through the same steps.
// dark: render light text on a dark background, matching the target's polarity.
function renderCandidate(text, family, weight, srcH = Infinity, dark = false) {
  const degrade = srcH < MIN_LINE_H;
  dark = degrade && dark; // polarity only matters once the text is small enough to blur
  const key = `${family}|${weight}|${text}|${degrade ? Math.round(srcH * 2) : 'x'}|${dark ? 'd' : 'l'}`;
  if (renderCache.has(key)) return renderCache.get(key);
  const probe = ctx2d(makeCanvas(10, 10));
  const font = `${weight} ${RENDER_SIZE}px "${family}"`;
  probe.font = font;
  const tw = Math.ceil(probe.measureText(text).width);
  const c = makeCanvas(tw + RENDER_SIZE, RENDER_SIZE * 2);
  const cx = ctx2d(c);
  cx.fillStyle = dark ? '#000' : '#fff'; cx.fillRect(0, 0, c.width, c.height);
  cx.fillStyle = dark ? '#fff' : '#000'; cx.font = font; cx.textBaseline = 'alphabetic';
  cx.fillText(text, RENDER_SIZE / 2, RENDER_SIZE * 1.35);
  // Crisp render with known colours: a fixed threshold is enough (no Otsu, no polarity check).
  let mask = degrade ? binarize(c) : quickMask(c);
  let box = inkBox(mask);
  if (box && degrade) {
    // Re-render natively at the size that gives the target's ink height, so the browser's
    // small-size rasterising (grid fitting, antialiasing) matches how small text is drawn.
    const px = RENDER_SIZE * srcH / box.h;
    const sfont = `${weight} ${px.toFixed(2)}px "${family}"`;
    probe.font = sfont;
    const small = makeCanvas(probe.measureText(text).width + px, px * 2);
    const sx = ctx2d(small);
    sx.fillStyle = dark ? '#000' : '#fff'; sx.fillRect(0, 0, small.width, small.height);
    sx.fillStyle = dark ? '#fff' : '#000'; sx.font = sfont; sx.textBaseline = 'alphabetic';
    sx.fillText(text, px / 2, px * 1.35);
    const k = Math.min(8, MIN_LINE_H / srcH);
    const up = makeCanvas(small.width * k, small.height * k);
    const ux = ctx2d(up);
    ux.imageSmoothingEnabled = true; ux.imageSmoothingQuality = 'high';
    ux.drawImage(small, 0, 0, up.width, up.height);
    mask = binarize(up);
    box = inkBox(mask);
  }
  const out = box ? { ink: maskCanvas(mask, box), aspect: box.w / box.h } : null;
  if (renderCache.size > 4000) renderCache.clear();
  renderCache.set(key, out);
  return out;
}

const mean = a => { let s = 0; for (const v of a) s += v; return s / a.length; };

// aspectTol: proportions are only accurate to about a pixel of the source text's height.
function compare(targetField, targetDensity, targetAspect, cand, W, H, aspectTol = 0) {
  const f = sampleField(cand.ink, W, H);
  let inter = 0, sa = 0, sb = 0;
  for (let i = 0; i < f.length; i++) { inter += Math.min(f[i], targetField[i]); sa += f[i]; sb += targetField[i]; }
  const shape = (2 * inter) / (sa + sb || 1);
  const aspect = Math.exp(-Math.max(0, Math.abs(Math.log(cand.aspect / targetAspect)) - aspectTol) * 2.2);
  const density = Math.exp(-Math.abs(Math.log((mean(f) + 1e-3) / (targetDensity + 1e-3))) * 1.6);
  return { score: 0.55 * shape + 0.27 * aspect + 0.18 * density, shape, aspect, density };
}

// ---------- detection ----------

export async function detect(cropCanvas, text, { deskew = true, topK = 20 } = {}) {
  text = text.trim();
  if (!text) throw new Error('Type the text that appears in your selection so FontLens can compare glyphs.');
  await initEngine();
  const t0 = performance.now();
  const block = prepareTarget(cropCanvas, { deskew });
  const target = { ...pickLine(block, text), angle: block.angle };
  text = target.text;
  const W = Math.max(16, Math.min(520, Math.round(CMP_H * target.aspect)));
  const field = sampleField(target.ink, W, CMP_H);
  const density = mean(field);

  // Stage 1: pre-rank the whole dataset from glyph metrics, keep the most likely designs.
  const loadable = f => !f.src || f.src === 'google' || f.src === 'fontsource';
  const shortlist = shortlistGroups(stage1({ ...targetFeatures(target.ink), srcH: target.srcH, dark: target.dark }, text).filter(loadable), STAGE2_FAMILIES);
  const t1 = performance.now();

  // Stage 2: load text-only subsets of the shortlist and compare rendered pixels.
  const aliases = await loadSubsetFaces(shortlist, text);
  const t2 = performance.now();
  const candidates = [...systemCandidates];
  for (const fam of shortlist) {
    const font = { ...googleFont(fam), groupKey: groupKey(fam) };
    for (const w of fam.w) {
      const alias = aliases.get(`${fam.f}|${w}`);
      if (alias) candidates.push({ font, weight: w, render: alias, renderWeight: 400 });
    }
  }
  if (candidates.length === systemCandidates.length) {
    throw new Error("Couldn't download candidate fonts from Google Fonts. Check your connection and try again.");
  }

  const scored = [];
  for (const c of candidates) {
    const r = renderCandidate(text, c.render, c.renderWeight ?? c.weight, target.srcH, target.dark);
    if (!r) continue;
    scored.push({ font: c.font, weight: c.weight, ...compare(field, density, target.aspect, r, W, CMP_H, target.srcH < MIN_LINE_H ? 1 / target.srcH : 0) });
  }
  scored.sort((a, b) => b.score - a.score);

  // One entry per design: keep the best-scoring weight and family; list the group's other members.
  const seen = new Set(), ranked = [];
  const keyOf = s => (s.font.free ? `g${s.font.groupKey}` : s.font.family);
  for (let s of scored) {
    const k = keyOf(s);
    if (seen.has(k)) continue;
    seen.add(k);
    // Members scoring within a hair of each other are the same design: headline the best-known one.
    if (s.font.free) {
      const ties = scored.filter(t => keyOf(t) === k && t.score >= s.score - 0.02);
      const pick = ties.reduce((a, b) => (b.font.popularity < a.font.popularity ? b : a));
      if (pick !== s) s = { ...pick, score: s.score, shape: s.shape, aspect: s.aspect, density: s.density };
    }
    if (s.font.free) {
      const fam = dataset.byName.get(s.font.family.toLowerCase());
      s.font.variants = groupOf(fam).filter(m => m !== fam).map(m => m.f);
    }
    // Calibrated from synthetic tests: exact matches score ~0.96, near-misses 0.83-0.89.
    s.confidence = Math.max(0, Math.min(1, (s.score - 0.75) / 0.22));
    ranked.push(s);
  }

  // Free alternatives: the closest open-licence families in this run, same category first.
  const free = ranked.filter(r => r.font.free);
  for (const r of ranked) {
    const pool = [];
    if (r.font.alts) pool.push(...r.font.alts);
    for (const f of free) if (f.font.cat === r.font.cat) pool.push(f.font.family);
    for (const f of free) pool.push(f.font.family);
    r.alternatives = [...new Set(pool)].filter(n => n !== r.font.family).slice(0, 3);
  }

  return {
    matches: ranked.slice(0, topK),
    angle: target.angle,
    inkPreview: target.ink,
    line: { index: target.index, of: target.of, text },
    processingMs: Math.round(performance.now() - t0),
    timings: { stage1: Math.round(t1 - t0), fonts: Math.round(t2 - t1), stage2: Math.round(performance.now() - t2) },
    indexSize: datasetInfo().styles,
    rendered: candidates.length,
  };
}

// ---------- sample generator (for demos and self-tests) ----------

export function makeSample({ text = 'Summer Sale', family = 'Montserrat', weight = 700, angle = 0, noise = 0.04, bg = '#f6efe4', fg = '#1d1b4b' } = {}) {
  const size = 72;
  const probe = ctx2d(makeCanvas(10, 10));
  probe.font = `${weight} ${size}px "${family}"`;
  const tw = probe.measureText(text).width;
  let c = makeCanvas(tw + 80, size * 1.9);
  const cx = ctx2d(c);
  cx.fillStyle = bg; cx.fillRect(0, 0, c.width, c.height);
  cx.fillStyle = fg; cx.font = `${weight} ${size}px "${family}"`;
  cx.fillText(text, 40, size * 1.3);
  if (angle) c = rotate(c, angle);
  if (noise) {
    const x = ctx2d(c), img = x.getImageData(0, 0, c.width, c.height);
    for (let i = 0; i < img.data.length; i += 4) {
      const n = (Math.random() - 0.5) * 255 * noise;
      img.data[i] += n; img.data[i + 1] += n; img.data[i + 2] += n;
    }
    x.putImageData(img, 0, 0);
  }
  return c;
}

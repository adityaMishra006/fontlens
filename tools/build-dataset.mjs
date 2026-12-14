// Builds the FontLens font dataset from the Google Fonts catalogue.
//
//   cd tools && npm install && node build-dataset.mjs [--limit N]
//
// For every Latin family it downloads a small subset (space plus printable ASCII) of the
// regular and bold styles, rasterises each glyph and writes:
//   data/fonts-index.json     family list: name, category, licence, weights, popularity, style offset
//   data/fonts-metrics.bin    Int16, per style x 95 chars x 6:
//                             advance, xMin, xMax, yMin, yMax (1/1000 em), ink area (1/10000 em²)
//   data/fonts-profiles.bin   Uint8, per style x 62 alphanumerics x 16:
//                             12 row bins over y = -300..1000 (1/1000 em), 4 column bins across the
//                             glyph's ink box; each a share of the glyph's ink (0-255)
// Families sharing one Latin design (e.g. per-script editions) are grouped: see group-families.mjs.
// Font files are cached in tools/.cache/ttf, so re-runs only download new families.

import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import opentype from 'opentype.js';
import { groupFamilies } from './group-families.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const TTF = path.join(ROOT, 'tools', '.cache', 'ttf');
const OUT = path.join(ROOT, 'data');
const CHARS = Array.from({ length: 95 }, (_, i) => String.fromCharCode(32 + i)).join('');
const PCHARS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz';
const FIELDS = 6, ROW_BINS = 12, COL_BINS = 4, Y_MIN = -300, Y_MAX = 1000, STEP = 8;
const PSIZE = ROW_BINS + COL_BINS;
const CONCURRENCY = 8;
const limitArg = process.argv.indexOf('--limit');
const LIMIT = limitArg > 0 ? +process.argv[limitArg + 1] : Infinity;

const CATEGORY = { 'Sans Serif': 'sans', 'Serif': 'serif', 'Display': 'display', 'Handwriting': 'script', 'Monospace': 'mono' };

async function getJson(url) {
  const r = await fetch(url, { headers: { 'User-Agent': 'fontlens-dataset-builder' } });
  if (!r.ok) throw new Error(`${r.status} ${url}`);
  return r.json();
}

// Licence comes from the google/fonts repo layout: apache/, ufl/, everything else is ofl/.
async function licenceMap() {
  const map = new Map();
  for (const [dir, lic] of [['apache', 'Apache 2.0'], ['ufl', 'UFL']]) {
    try {
      const items = await getJson(`https://api.github.com/repos/google/fonts/contents/${dir}`);
      for (const it of items) map.set(it.name, lic);
    } catch (e) { console.warn(`Could not list ${dir}/ licences (${e.message}); defaulting to OFL`); }
  }
  return map;
}
const repoKey = family => family.toLowerCase().replace(/[^a-z0-9]/g, '');

// Regular (400 or nearest) plus bold (700 or nearest at 600+), upright only.
function pickWeights(fonts) {
  const ws = Object.keys(fonts).filter(k => /^\d+$/.test(k)).map(Number).sort((a, b) => a - b);
  if (!ws.length) return [];
  const near = (target, pool) => pool.reduce((a, b) => (Math.abs(b - target) < Math.abs(a - target) ? b : a));
  const regular = near(400, ws);
  const heavy = ws.filter(w => w >= 600 && w !== regular);
  return heavy.length ? [regular, near(700, heavy)] : [regular];
}

// Flattens an opentype.js path (scaled by k) into line segments.
function edges(cmds, k) {
  const out = [];
  let sx = 0, sy = 0, px = 0, py = 0;
  const line = (x, y) => { if (y !== py) out.push(px, py, x, y); px = x; py = y; };
  for (const c of cmds) {
    if (c.type === 'M') { if (px !== sx || py !== sy) line(sx, sy); sx = px = c.x * k; sy = py = c.y * k; }
    else if (c.type === 'L') line(c.x * k, c.y * k);
    else if (c.type === 'Q') {
      const x0 = px, y0 = py;
      for (let t = 1; t <= 8; t++) { const u = t / 8, v = 1 - u; line(v * v * x0 + 2 * v * u * c.x1 * k + u * u * c.x * k, v * v * y0 + 2 * v * u * c.y1 * k + u * u * c.y * k); }
    } else if (c.type === 'C') {
      const x0 = px, y0 = py;
      for (let t = 1; t <= 10; t++) {
        const u = t / 10, v = 1 - u;
        line(v ** 3 * x0 + 3 * v * v * u * c.x1 * k + 3 * v * u * u * c.x2 * k + u ** 3 * c.x * k,
          v ** 3 * y0 + 3 * v * v * u * c.y1 * k + 3 * v * u * u * c.y2 * k + u ** 3 * c.y * k);
      }
    } else if (c.type === 'Z') line(sx, sy);
  }
  if (px !== sx || py !== sy) line(sx, sy);
  return out;
}

// Scanline fill with the nonzero rule, so overlapping contours count once.
function rasterise(seg, box) {
  const rows = new Float64Array(ROW_BINS), cols = new Float64Array(COL_BINS);
  let area = 0;
  const bw = Math.max(1, box.x2 - box.x1);
  for (let y = Math.floor(box.y1 / STEP) * STEP + STEP / 2; y < box.y2; y += STEP) {
    const xs = [];
    for (let i = 0; i < seg.length; i += 4) {
      const y0 = seg[i + 1], y1 = seg[i + 3];
      if ((y >= y0 && y < y1) || (y >= y1 && y < y0)) {
        xs.push([seg[i] + (y - y0) * (seg[i + 2] - seg[i]) / (y1 - y0), y1 > y0 ? 1 : -1]);
      }
    }
    xs.sort((a, b) => a[0] - b[0]);
    let wind = 0, rowLen = 0;
    for (let i = 0; i < xs.length - 1; i++) {
      wind += xs[i][1];
      if (!wind) continue;
      const a = xs[i][0], b = xs[i + 1][0];
      rowLen += b - a;
      const c0 = (a - box.x1) / bw * COL_BINS, c1 = (b - box.x1) / bw * COL_BINS;
      for (let c = Math.max(0, Math.floor(c0)); c < Math.min(COL_BINS, Math.ceil(c1)); c++) {
        cols[c] += Math.max(0, Math.min(c + 1, c1) - Math.max(c, c0)) / (c1 - c0 || 1) * (b - a);
      }
    }
    area += rowLen * STEP;
    const r = Math.min(ROW_BINS - 1, Math.max(0, Math.floor((y - Y_MIN) / (Y_MAX - Y_MIN) * ROW_BINS)));
    rows[r] += rowLen;
  }
  return { area, rows, cols };
}

function measure(buf) {
  const font = opentype.parse(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength));
  const k = 1000 / font.unitsPerEm;
  const metrics = new Int16Array(CHARS.length * FIELDS);
  const profiles = new Uint8Array(PCHARS.length * PSIZE);
  let present = 0;
  [...CHARS].forEach((ch, i) => {
    const g = font.charToGlyph(ch);
    const o = i * FIELDS;
    if (!g || g.index === 0) { metrics[o] = -1; return; }
    const bb = g.getBoundingBox();
    const box = { x1: bb.x1 * k, x2: bb.x2 * k, y1: bb.y1 * k, y2: bb.y2 * k };
    metrics[o] = Math.round(g.advanceWidth * k);
    present++;
    if (!(box.x2 > box.x1 && box.y2 > box.y1)) return; // blank glyph such as space
    const { area, rows, cols } = rasterise(edges(g.path.commands, k), box);
    metrics[o + 1] = Math.round(box.x1); metrics[o + 2] = Math.round(box.x2);
    metrics[o + 3] = Math.round(box.y1); metrics[o + 4] = Math.round(box.y2);
    metrics[o + 5] = Math.min(32767, Math.round(area / 100));
    const pi = PCHARS.indexOf(ch);
    if (pi >= 0 && area > 0) {
      const sr = rows.reduce((a, b) => a + b, 0) || 1, sc = cols.reduce((a, b) => a + b, 0) || 1;
      rows.forEach((v, r) => { profiles[pi * PSIZE + r] = Math.round(v / sr * 255); });
      cols.forEach((v, c) => { profiles[pi * PSIZE + ROW_BINS + c] = Math.round(v / sc * 255); });
    }
  });
  return present >= 52 ? { metrics, profiles } : null; // needs most letters
}

async function download(fam, weights) {
  const files = weights.map(w => path.join(TTF, `${repoKey(fam.family)}-${w}.ttf`));
  const have = await Promise.all(files.map(f => fs.access(f).then(() => true, () => false)));
  if (have.every(Boolean)) return files;
  const url = `https://fonts.googleapis.com/css2?family=${encodeURIComponent(fam.family).replace(/%20/g, '+')}:wght@${weights.join(';')}&text=${encodeURIComponent(CHARS)}`;
  const css = await (await fetch(url)).text();
  const faces = [...css.matchAll(/font-weight:\s*(\d+);[\s\S]*?src:\s*url\(([^)]+)\)/g)].map(m => ({ w: +m[1], url: m[2] }));
  await Promise.all(weights.map(async (w, i) => {
    if (have[i]) return;
    const face = faces.find(f => f.w === w);
    if (!face) return;
    await fs.writeFile(files[i], Buffer.from(await (await fetch(face.url)).arrayBuffer()));
  }));
  return files;
}

async function buildFamily(fam) {
  const weights = pickWeights(fam.fonts);
  if (!weights.length) return [];
  const files = await download(fam, weights);
  const styles = [];
  for (let i = 0; i < weights.length; i++) {
    try {
      const m = measure(await fs.readFile(files[i]));
      if (m) styles.push({ w: weights[i], ...m });
    } catch { /* missing or unparseable font: skip style */ }
  }
  return styles;
}

async function main() {
  await fs.mkdir(TTF, { recursive: true });
  await fs.mkdir(OUT, { recursive: true });
  console.log('Fetching catalogue…');
  const meta = await getJson('https://fonts.google.com/metadata/fonts');
  const lic = await licenceMap();
  const fams = meta.familyMetadataList
    .filter(f => f.subsets.includes('latin') && CATEGORY[f.category])
    .sort((a, b) => a.popularity - b.popularity)
    .slice(0, LIMIT);
  console.log(`${fams.length} Latin families`);

  const results = new Array(fams.length);
  let next = 0, done = 0, failed = 0;
  await Promise.all(Array.from({ length: CONCURRENCY }, async () => {
    while (next < fams.length) {
      const i = next++;
      try { results[i] = await buildFamily(fams[i]); } catch { failed++; results[i] = []; }
      if (++done % 100 === 0 || done === fams.length) console.log(`  ${done}/${fams.length} (${failed} failed)`);
    }
  }));

  const families = [], metrics = [], profiles = [];
  fams.forEach((f, i) => {
    if (!results[i]?.length) return;
    families.push({ f: f.family, c: CATEGORY[f.category], l: lic.get(repoKey(f.family)) || 'OFL', p: f.popularity, w: results[i].map(s => s.w), s: metrics.length });
    for (const s of results[i]) { metrics.push(s.metrics); profiles.push(s.profiles); }
  });
  // Extra datasets (tools/fetch_datasets.py): Fontsource and Font Squirrel families not on Google Fonts.
  const manifestPath = path.join(ROOT, 'tools', '.cache', 'extra', 'manifest.json');
  const extra = await fs.readFile(manifestPath, 'utf8').then(JSON.parse, () => []);
  const known = new Set(families.map(f => repoKey(f.f)));
  let added = 0;
  for (const [i, e] of extra.entries()) {
    if (known.has(repoKey(e.family))) continue;
    const styles = [];
    for (const [k, file] of e.files.entries()) {
      try {
        const m = measure(await fs.readFile(path.join(ROOT, 'tools', file)));
        if (m) styles.push({ w: e.weights[k], ...m });
      } catch { /* unparseable: skip style */ }
    }
    if (!styles.length) continue;
    known.add(repoKey(e.family));
    const fam = { f: e.family, c: e.category, l: e.licence, p: 10000 + i, w: styles.map(s => s.w), s: metrics.length, src: e.source, id: e.id, u: e.url };
    if (e.foundry) fam.fd = e.foundry;
    families.push(fam);
    for (const st of styles) { metrics.push(st.metrics); profiles.push(st.profiles); }
    added++;
  }
  console.log(`Added ${added} families from extra datasets`);
  const concat = (parts, T) => { const out = new T(parts.reduce((n, p) => n + p.length, 0)); let o = 0; for (const p of parts) { out.set(p, o); o += p.length; } return out; };
  const mBin = concat(metrics, Int16Array), pBin = concat(profiles, Uint8Array);
  const index = {
    version: new Date().toISOString().slice(0, 10), chars: CHARS, fields: FIELDS,
    pchars: PCHARS, rowBins: ROW_BINS, colBins: COL_BINS, yRange: [Y_MIN, Y_MAX],
    styles: metrics.length, families,
  };
  const grouped = groupFamilies(index, mBin, pBin);
  console.log(`Grouped ${grouped.families} families into ${grouped.groups} shared designs`);
  await fs.writeFile(path.join(OUT, 'fonts-metrics.bin'), Buffer.from(mBin.buffer));
  await fs.writeFile(path.join(OUT, 'fonts-profiles.bin'), Buffer.from(pBin.buffer));
  await fs.writeFile(path.join(OUT, 'fonts-index.json'), JSON.stringify(index));
  console.log(`Wrote ${families.length} families, ${metrics.length} styles, ${((mBin.byteLength + pBin.byteLength) / 1e6).toFixed(1)} MB`);
}

main().catch(e => { console.error(e); process.exit(1); });

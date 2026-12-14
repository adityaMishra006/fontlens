// Font creator: make an installable font in the style of a sample (or from scratch), adjust it,
// and draw any letter yourself. Needs the FontLens server (the work happens there).
import { server, api, onAuthChange } from './server.js';

const $ = (s, r = document) => r.querySelector(s);
let ctx; // { toast, esc, openAuth }
const esc = s => ctx.esc(s);
const toast = m => ctx.toast(m);

const LOCAL_KEY = 'fl-created-fonts';     // fonts made without an account: [{ id, token, name }]
const SOURCE_TEXT = { sample: 'From your sample', generated: 'Generated in your style', drawn: 'Drawn by you' };
const SLIDERS = [
  { key: 'width', label: 'Width', min: 0.6, max: 1.6, step: 0.01, fmt: v => `${Math.round(v * 100)}%`, def: 1 },
  { key: 'weight', label: 'Weight', min: -40, max: 40, step: 1, fmt: v => (v > 0 ? `+${v}` : `${v}`), def: 0 },
  { key: 'slant', label: 'Slant', min: -20, max: 20, step: 0.5, fmt: v => `${(+v).toFixed(1)}°`, def: 0 },
  { key: 'x_height', label: 'x-height', min: 300, max: 650, step: 5, fmt: v => `${Math.round(v)}`, def: 0 },
  { key: 'spacing', label: 'Letter spacing', min: -40, max: 160, step: 1, fmt: v => `${Math.round(v)}`, def: 0 },
];

let pending = null;          // a sample handed over from the results page: { blob, text, family }
let current = null;          // the open project
let fontVersion = 0;

export function initCreator(c) {
  ctx = c;
  onAuthChange(() => { if (location.hash.startsWith('#/create')) renderCreator(); });
}

/** Called from the results page: opens the creator with the selected text as the sample. */
export function createFromSample(canvas, text, family) {
  canvas.toBlob(blob => {
    pending = { blob, text, family, url: URL.createObjectURL(blob) };
    location.hash = '#/create';
  }, 'image/png');
}

// ---------- local list of fonts made without an account ----------
const localFonts = () => { try { return JSON.parse(localStorage.getItem(LOCAL_KEY)) || []; } catch { return []; } };
const saveLocal = list => localStorage.setItem(LOCAL_KEY, JSON.stringify(list.slice(0, 50)));
const tokenFor = id => localFonts().find(f => f.id === id)?.token;
function req(path, opts = {}) {
  const t = current && path.includes(current.id) ? tokenFor(current.id) : null;
  return api(path, { ...opts, headers: t ? { 'X-Font-Token': t } : undefined });
}

// ---------- page ----------
export async function renderCreator(id) {
  const body = $('#createBody');
  if (!server.online) {
    body.innerHTML = `<div class="card"><h2>The font creator isn't available here yet</h2>
      <p class="muted">Letters are traced and fonts are built on the FontLens server, and this copy of the site runs without one.
      Font identification and the <a href="#/tools">font tools</a> work fully in your browser.</p>
      <p class="muted small">Running FontLens yourself? Start the backend (see the README on GitHub) and the creator turns on.</p></div>`;
    return;
  }
  id = id || location.hash.split('?')[0].split('/')[2];
  if (id) return openProject(id);
  current = null;
  renderStart(body);
}

async function renderStart(body) {
  const q = new URLSearchParams(location.hash.split('?')[1] || '');
  if (q.get('det') && !pending?.blob) {   // from the browser extension: the image of a detection
    pending = { det: q.get('det'), text: q.get('text') || '', url: `/api/images/${encodeURIComponent(q.get('det'))}` };
  }
  const mine = server.user ? (await api('/api/fontgen').catch(() => ({ items: [] }))).items : [];
  const local = localFonts().filter(l => !mine.some(m => m.id === l.id));
  const list = [...mine.map(m => ({ id: m.id, name: m.name, note: `${m.counts.sample} letters from your sample` })),
    ...local.map(l => ({ id: l.id, name: l.name, note: 'Made without an account · kept for 7 days' }))];
  body.innerHTML = `
    <div class="create-grid">
      <form class="card create-card" id="fromSample">
        <h2>From a sample</h2>
        <p class="muted small">Upload an image of text in the style you want, and type the text in it. Letters in the image are traced; every other letter is generated to match.</p>
        <label class="drop-mini" id="sampleDrop">
          ${pending ? `<img src="${pending.url}" alt="Your sample">` : '<span>Choose an image of the text<br><span class="muted small">PNG, JPG or WEBP · one or a few lines, as large as you can</span></span>'}
          <input type="file" id="sampleFile" accept="image/png,image/jpeg,image/webp" hidden>
        </label>
        <div class="field"><label for="sampleText">Text in the image</label>
          <textarea id="sampleText" rows="2" placeholder="Exactly as it appears, one line per line of the image">${esc(pending?.text || '')}</textarea></div>
        <div class="field"><label for="sampleName">Font name</label>
          <input id="sampleName" maxlength="60" value="${esc(pending?.family ? `My ${pending.family.split(' ')[0]}` : 'My Font')}"></div>
        <details class="small"><summary>Base font for the generated letters (optional)</summary>
          <p class="muted small">By default the closest open-licence font is picked from your sample.</p>
          <input id="sampleBase" list="baseList" placeholder="Pick automatically"></details>
        <p class="error" id="sampleErr" hidden></p>
        <button class="btn btn-primary" type="submit" id="sampleGo">Create my font</button>
        <p class="muted small">Tip: more distinct letters in the sample (like “The quick brown fox”) means more of your font comes straight from it.</p>
      </form>
      <form class="card create-card" id="fromScratch">
        <h2>From scratch</h2>
        <p class="muted small">Start from an open-licence font, reshape it with the sliders, then draw the letters you want to change.</p>
        <div class="field"><label for="scratchCat">Style</label>
          <select id="scratchCat"><option value="sans-serif">Sans serif</option><option value="serif">Serif</option>
          <option value="display">Display</option><option value="handwriting">Handwriting</option><option value="monospace">Monospace</option></select></div>
        <div class="field"><label for="scratchBase">Or a specific base font</label><input id="scratchBase" list="baseList" placeholder="e.g. Lora"></div>
        <div class="field"><label for="scratchName">Font name</label><input id="scratchName" maxlength="60" value="My Font"></div>
        <p class="error" id="scratchErr" hidden></p>
        <button class="btn btn-ghost" type="submit">Start drawing</button>
      </form>
    </div>
    <datalist id="baseList"></datalist>
    ${list.length ? `<h2 class="create-h">Your fonts</h2><ul class="font-projects">${list.map(p => `
      <li><a href="#/create/${esc(p.id)}"><b>${esc(p.name)}</b></a><span class="muted small">${esc(p.note)}</span></li>`).join('')}</ul>` : ''}
    ${!server.user ? '<p class="muted small">Fonts made without an account stay in this browser for 7 days. <button type="button" class="linkish" id="createLogin">Log in</button> to keep them.</p>' : ''}`;
  fillBases('');
  $('#createLogin')?.addEventListener('click', () => ctx.openAuth('login'));
  const onFile = e => {
    const f = e.target.files[0];
    if (!f) return;
    pending = { text: pending?.text, family: pending?.family, blob: f, url: URL.createObjectURL(f) };
    $('#sampleDrop').innerHTML = `<img src="${pending.url}" alt="Your sample"><input type="file" id="sampleFile" accept="image/png,image/jpeg,image/webp" hidden>`;
    $('#sampleFile').addEventListener('change', onFile);
  };
  $('#sampleFile').addEventListener('change', onFile);
  $('#fromSample').addEventListener('submit', async e => {
    e.preventDefault();
    const err = $('#sampleErr'); err.hidden = true;
    if (!pending?.blob && !pending?.det) { err.textContent = 'Choose an image of the text first.'; err.hidden = false; return; }
    const text = $('#sampleText').value.trim();
    if (!text) { err.textContent = 'Type the text that is in the image.'; err.hidden = false; return; }
    const fd = new FormData();
    if (pending.blob) fd.append('file', pending.blob, 'sample.png'); else fd.append('detection_id', pending.det);
    fd.append('text', text);
    fd.append('name', $('#sampleName').value);
    if ($('#sampleBase').value.trim()) fd.append('base_family', $('#sampleBase').value.trim());
    await create(fd, $('#sampleGo'), err, 'Tracing your letters…');
  });
  $('#fromScratch').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = new FormData();
    fd.append('name', $('#scratchName').value);
    fd.append('category', $('#scratchCat').value);
    if ($('#scratchBase').value.trim()) fd.append('base_family', $('#scratchBase').value.trim());
    await create(fd, e.submitter, $('#scratchErr'), 'Building…');
  });
}

async function fillBases(q) {
  const items = (await api(`/api/fontgen/bases?limit=100&q=${encodeURIComponent(q)}`).catch(() => ({ items: [] }))).items;
  const dl = $('#baseList');
  if (dl) dl.innerHTML = items.map(i => `<option value="${esc(i.family)}">${esc(i.category)}</option>`).join('');
}

async function create(fd, btn, err, busy) {
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = busy;
  try {
    const p = await api('/api/fontgen', { method: 'POST', form: fd });
    if (p.edit_token) saveLocal([{ id: p.id, token: p.edit_token, name: p.name }, ...localFonts()]);
    pending = null;
    location.hash = `#/create/${p.id}`;
  } catch (e) {
    err.textContent = e.message; err.hidden = false;
  } finally { btn.disabled = false; btn.textContent = label; }
}

// ---------- editor ----------
async function openProject(id) {
  const body = $('#createBody');
  if (!current || current.id !== id) body.innerHTML = '<p class="muted">Loading your font…</p>';
  current = { id };
  try {
    current = await req(`/api/fontgen/${id}`);
  } catch (e) {
    body.innerHTML = `<div class="card"><p class="error">${esc(e.message)}</p><a class="btn btn-ghost" href="#/create">Back to the font creator</a></div>`;
    if (e.status === 404) saveLocal(localFonts().filter(f => f.id !== id));
    return;
  }
  renderEditor();
}

const family = () => `flc-${current.id}-${fontVersion}`;
async function loadFont() {
  const res = await req(`/api/fontgen/${current.id}/font.woff2`, { raw: true });
  if (!res.ok) throw new Error('Could not load the font.');
  const buf = await res.arrayBuffer();
  fontVersion++;
  const face = new FontFace(family(), buf);
  await face.load();
  document.fonts.add(face);
}

function renderEditor() {
  const p = current;
  const body = $('#createBody');
  const st = p.style;
  const anon = !p.saved;
  body.innerHTML = `
    <div class="creator-head">
      <div class="field grow"><label for="fontName">Font name</label><input id="fontName" maxlength="60" value="${esc(p.name)}"></div>
      <div class="creator-actions">
        <button class="btn btn-primary" type="button" data-dl="ttf">Download .ttf</button>
        <button class="btn btn-ghost" type="button" data-dl="woff2">.woff2 for websites</button>
        <button class="btn btn-ghost" type="button" id="copyFace">Copy @font-face</button>
        <button class="btn btn-ghost danger" type="button" id="delFont">Delete</button>
      </div>
    </div>
    ${anon ? `<p class="note small">${server.user ? 'This font was made before you logged in.' : 'Made without an account: it stays in this browser for 7 days.'}
      <button type="button" class="linkish" id="claimFont">${server.user ? 'Keep it in your account' : 'Log in to keep it'}</button></p>` : ''}
    <div class="creator-grid">
      <div>
        <div class="card preview-card">
          <div class="preview-tools">
            <input id="cPreviewText" value="The quick brown fox jumps over the lazy dog 0123456789" aria-label="Preview text">
            <input id="cPreviewSize" type="range" min="24" max="140" value="56" aria-label="Preview size">
          </div>
          <div class="creator-preview" id="cPreview" contenteditable="false"></div>
          <p class="muted small" id="buildNote"></p>
        </div>
        ${p.has_sample ? `<div class="card sample-card"><span class="label">Your sample</span>
          <img id="sampleImg" alt="Your sample"><p class="muted small">“${esc(p.sample_text)}”</p></div>` : ''}
        <h2 class="create-h">Letters <span class="muted small">· click one to draw it yourself</span></h2>
        <div class="legend small"><span class="src-dot sample"></span>From your sample (${p.counts.sample})
          <span class="src-dot generated"></span>Generated (${p.counts.generated}) <span class="src-dot drawn"></span>Drawn (${p.counts.drawn})</div>
        <div class="glyph-grid" id="glyphGrid"></div>
      </div>
      <aside class="card creator-side">
        <h3>Style</h3>
        <p class="muted small">${p.has_sample ? 'Measured from your sample. Adjust to taste: the generated letters follow.' : 'Reshape the base font.'}</p>
        ${SLIDERS.map(s => {
          const v = st[s.key] || (s.key === 'x_height' ? 500 : s.def);
          return `<div class="slider"><label for="s-${s.key}">${s.label} <output id="o-${s.key}">${s.fmt(v)}</output></label>
            <input type="range" id="s-${s.key}" data-key="${s.key}" min="${s.min}" max="${s.max}" step="${s.step}" value="${v}"></div>`;
        }).join('')}
        <button class="btn btn-sm btn-ghost" type="button" id="resetStyle">Reset to ${p.has_sample ? 'measured' : 'base'}</button>
        <h3>Base font</h3>
        <p class="muted small">Letters that aren't in your sample start from this open-licence font.</p>
        <div class="base-row"><input id="baseFamily" list="baseList2" value="${esc(p.base.family)}" aria-label="Base font">
          <button class="btn btn-sm btn-ghost" type="button" id="baseApply">Use</button></div>
        <datalist id="baseList2"></datalist>
        <p class="muted small">${esc(p.base.family)} · ${esc(p.base.licence)}. Your font includes a note that it is derived from it, as the licence asks.</p>
      </aside>
    </div>`;

  if (p.has_sample) {
    req(`/api/fontgen/${p.id}/sample.png`, { raw: true }).then(r => r.blob()).then(b => { $('#sampleImg').src = URL.createObjectURL(b); }).catch(() => {});
  }
  api(`/api/fontgen/bases?limit=100`).then(d => { const dl = $('#baseList2'); if (dl) dl.innerHTML = d.items.map(i => `<option value="${esc(i.family)}">${esc(i.category)}</option>`).join(''); }).catch(() => {});
  showFont();

  // events
  $('#cPreviewText').addEventListener('input', paintPreview);
  $('#cPreviewSize').addEventListener('input', paintPreview);
  body.querySelectorAll('[data-dl]').forEach(b => b.addEventListener('click', () => download(b.dataset.dl)));
  $('#copyFace').addEventListener('click', () => {
    const css = `@font-face {\n  font-family: '${p.name}';\n  src: url('/fonts/${p.file_name}.woff2') format('woff2');\n  font-display: swap;\n}\n\nbody { font-family: '${p.name}', sans-serif; }`;
    navigator.clipboard.writeText(css).then(() => toast('@font-face copied. Put the .woff2 file in your /fonts folder.'));
  });
  $('#delFont').addEventListener('click', async () => {
    if (!confirm(`Delete “${p.name}”? This can't be undone.`)) return;
    await req(`/api/fontgen/${p.id}`, { method: 'DELETE' });
    saveLocal(localFonts().filter(f => f.id !== p.id));
    toast('Font deleted');
    location.hash = '#/create';
  });
  $('#claimFont')?.addEventListener('click', async () => {
    if (!server.user) return ctx.openAuth('login');
    current = await req(`/api/fontgen/${p.id}/claim`, { method: 'POST' });
    saveLocal(localFonts().filter(f => f.id !== p.id));
    toast('Saved to your account');
    renderEditor();
  });
  let nameT;
  $('#fontName').addEventListener('input', e => {
    clearTimeout(nameT);
    nameT = setTimeout(() => update({ name: e.target.value }), 700);
  });
  let sliderT;
  body.querySelectorAll('.slider input').forEach(inp => {
    const s = SLIDERS.find(x => x.key === inp.dataset.key);
    inp.addEventListener('input', () => {
      $(`#o-${s.key}`).textContent = s.fmt(+inp.value);
      clearTimeout(sliderT);
      sliderT = setTimeout(() => update({ overrides: { [s.key]: +inp.value } }), 450);
    });
  });
  $('#resetStyle').addEventListener('click', () => update({ overrides: Object.fromEntries(SLIDERS.map(s => [s.key, null])) }, true));
  $('#baseApply').addEventListener('click', () => update({ base_family: $('#baseFamily').value.trim() }, true));
}

async function showFont() {
  const note = $('#buildNote');
  try {
    await loadFont();
  } catch (e) { if (note) note.textContent = e.message; return; }
  paintPreview();
  paintGrid();
  if (note) note.textContent = `${current.counts.sample + current.counts.generated + current.counts.drawn} characters · built in ${(current.build_ms / 1000).toFixed(1)} s`;
}

function paintPreview() {
  const el = $('#cPreview');
  if (!el) return;
  el.style.fontFamily = `'${family()}', 'Adobe NotDef', sans-serif`;
  el.style.fontSize = `${$('#cPreviewSize').value}px`;
  el.textContent = $('#cPreviewText').value || 'Type something';
}

function paintGrid() {
  const p = current;
  $('#glyphGrid').innerHTML = [...p.charset].map(ch => {
    const src = p.sources[ch] || 'generated';
    return `<button type="button" class="glyph ${src}" data-ch="${esc(ch)}" title="${esc(ch)} · ${SOURCE_TEXT[src]}">
      <span class="g" style="font-family:'${family()}'">${esc(ch)}</span><span class="src-dot ${src}"></span></button>`;
  }).join('');
  $('#glyphGrid').onclick = e => { const b = e.target.closest('.glyph'); if (b) openGlyph(b.dataset.ch); };
}

let busy = false;
async function update(patch, full = false) {
  if (busy) return;
  busy = true;
  const note = $('#buildNote');
  if (note) note.textContent = 'Rebuilding your font…';
  try {
    current = await req(`/api/fontgen/${current.id}`, { method: 'PATCH', json: patch });
    if (patch.name) { const l = localFonts(); const f = l.find(x => x.id === current.id); if (f) { f.name = current.name; saveLocal(l); } }
    if (full) renderEditor(); else showFont();
  } catch (e) {
    toast(e.message);
    if (note) note.textContent = '';
  } finally { busy = false; }
}

async function download(ext) {
  const res = await req(`/api/fontgen/${current.id}/font.${ext}`, { raw: true });
  if (!res.ok) return toast('Download failed. Try again.');
  const a = document.createElement('a');
  a.href = URL.createObjectURL(await res.blob());
  a.download = `${current.file_name}.${ext}`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

// ---------- glyph drawing ----------
// The canvas is 1000 x 1250 font units at 0.4 px per unit: the top edge is 1000 units above the
// baseline, so the baseline is at y = 400, cap height (700) at y = 120.
const CW = 400, CH = 500, BASE = 400, U = 0.4;

function openGlyph(ch) {
  const p = current;
  const src = p.sources[ch] || 'generated';
  let dlg = $('#glyphDialog');
  if (!dlg) {
    dlg = document.createElement('dialog');
    dlg.id = 'glyphDialog';
    dlg.className = 'dialog glyph-dialog';
    document.body.append(dlg);
  }
  const xh = p.style.x_height || 500;
  dlg.innerHTML = `
    <form method="dialog" class="dialog-close"><button aria-label="Close">×</button></form>
    <h2>Draw “${esc(ch)}”</h2>
    <p class="muted small">${SOURCE_TEXT[src]}. Draw over the faint guide, or clear it and start fresh. Black is ink.</p>
    <div class="draw-wrap">
      <canvas id="guideCv" width="${CW}" height="${CH}" aria-hidden="true"></canvas>
      <canvas id="drawCv" width="${CW}" height="${CH}" aria-label="Drawing area for ${esc(ch)}"></canvas>
    </div>
    <div class="draw-tools">
      <label class="small">Brush <input type="range" id="brush" min="4" max="70" value="${Math.max(8, Math.round((p.measured.stroke || 90) * U))}"></label>
      <div class="seg"><button type="button" id="penBtn" aria-pressed="true">Pen</button><button type="button" id="eraseBtn" aria-pressed="false">Eraser</button></div>
      <button type="button" class="btn btn-sm btn-ghost" id="traceBtn">Start from current letter</button>
      <button type="button" class="btn btn-sm btn-ghost" id="clearBtn">Clear</button>
      <button type="button" class="btn btn-sm btn-ghost" id="undoBtn">Undo</button>
    </div>
    <div class="draw-actions">
      ${src === 'drawn' ? '<button type="button" class="btn btn-ghost" id="revertBtn">Remove my drawing</button>' : ''}
      ${src === 'sample' ? '<button type="button" class="btn btn-ghost" id="skipBtn">Use a generated letter instead</button>' : ''}
      ${src !== 'sample' && p.skip_sample.includes(ch) ? '<button type="button" class="btn btn-ghost" id="unskipBtn">Use the letter from my sample</button>' : ''}
      <button type="button" class="btn btn-primary" id="saveGlyph">Save letter</button>
    </div>`;
  dlg.showModal();

  const guide = $('#guideCv').getContext('2d');
  const cv = $('#drawCv'); const g = cv.getContext('2d');
  // guide lines and the current letter, faint
  const line = (y, label) => { guide.strokeStyle = '#c9cbd6'; guide.beginPath(); guide.moveTo(0, y); guide.lineTo(CW, y); guide.stroke(); guide.fillStyle = '#9aa0b4'; guide.font = '11px system-ui'; guide.fillText(label, 4, y - 3); };
  guide.fillStyle = '#fff'; guide.fillRect(0, 0, CW, CH);
  line(BASE, 'baseline'); line(BASE - 700 * U, 'cap height'); line(BASE - xh * U, 'x-height'); line(BASE + 220 * U, 'descender');
  const drawCurrent = (ctx2, color) => {
    ctx2.fillStyle = color;
    ctx2.font = `${1000 * U}px '${family()}'`;
    ctx2.textBaseline = 'alphabetic';
    const w = ctx2.measureText(ch).width;
    ctx2.fillText(ch, (CW - w) / 2, BASE);
  };
  drawCurrent(guide, 'rgba(90, 100, 140, .18)');

  const history = [];
  const snap = () => { history.push(g.getImageData(0, 0, CW, CH)); if (history.length > 30) history.shift(); };
  let erasing = false, drawing = false, last = null;
  const pos = e => { const r = cv.getBoundingClientRect(); return [(e.clientX - r.left) * CW / r.width, (e.clientY - r.top) * CH / r.height]; };
  cv.addEventListener('pointerdown', e => {
    cv.setPointerCapture(e.pointerId); snap(); drawing = true; last = pos(e);
    stroke(last, last);
  });
  cv.addEventListener('pointermove', e => { if (!drawing) return; const p2 = pos(e); stroke(last, p2); last = p2; });
  cv.addEventListener('pointerup', () => { drawing = false; });
  function stroke(a, b) {
    g.globalCompositeOperation = erasing ? 'destination-out' : 'source-over';
    g.strokeStyle = '#000'; g.lineCap = 'round'; g.lineJoin = 'round'; g.lineWidth = +$('#brush').value;
    g.beginPath(); g.moveTo(...a); g.lineTo(...b); g.stroke();
  }
  $('#penBtn').onclick = () => { erasing = false; $('#penBtn').setAttribute('aria-pressed', 'true'); $('#eraseBtn').setAttribute('aria-pressed', 'false'); };
  $('#eraseBtn').onclick = () => { erasing = true; $('#penBtn').setAttribute('aria-pressed', 'false'); $('#eraseBtn').setAttribute('aria-pressed', 'true'); };
  $('#clearBtn').onclick = () => { snap(); g.clearRect(0, 0, CW, CH); };
  $('#undoBtn').onclick = () => { const h = history.pop(); if (h) g.putImageData(h, 0, 0); };
  $('#traceBtn').onclick = () => { snap(); g.globalCompositeOperation = 'source-over'; drawCurrent(g, '#000'); };
  if (src === 'drawn') drawCurrent(g, '#000');

  const done = async (fn, msg) => {
    try { current = await fn(); dlg.close(); toast(msg); renderEditor(); } catch (e) { toast(e.message); }
  };
  $('#saveGlyph').onclick = () => cv.toBlob(blob => {
    const fd = new FormData(); fd.append('file', blob, 'glyph.png');
    $('#saveGlyph').disabled = true; $('#saveGlyph').textContent = 'Saving…';
    done(() => req(`/api/fontgen/${p.id}/glyphs/${ch.codePointAt(0)}`, { method: 'PUT', form: fd }), `“${ch}” saved`)
      .finally(() => { const b = $('#saveGlyph'); if (b) { b.disabled = false; b.textContent = 'Save letter'; } });
  }, 'image/png');
  $('#revertBtn')?.addEventListener('click', () => done(() => req(`/api/fontgen/${p.id}/glyphs/${ch.codePointAt(0)}`, { method: 'DELETE' }), 'Drawing removed'));
  $('#skipBtn')?.addEventListener('click', () => done(() => req(`/api/fontgen/${p.id}`, { method: 'PATCH', json: { skip_sample: [...p.skip_sample, ch] } }), `Using a generated “${ch}”`));
  $('#unskipBtn')?.addEventListener('click', () => done(() => req(`/api/fontgen/${p.id}`, { method: 'PATCH', json: { skip_sample: p.skip_sample.filter(c => c !== ch) } }), `Using “${ch}” from your sample`));
}

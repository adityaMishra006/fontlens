import { LICENCES, CATEGORY_LABEL, GENERIC, googleCssUrl, cssSnippet } from './fonts.js';
import { initEngine, detect, makeSample, makeCanvas, getFont, popularFamilies, loadSubsetFaces, ensureDisplayFonts, datasetInfo } from './engine.js';
import { server, api, connect, keepConnecting, onAuthChange, setUser, has, adaptResult } from './server.js';
import { renderAccount, renderAdmin, openAuth, initAccount } from './account.js';
import { renderTools, initTools } from './tools.js';
import { renderCreator, initCreator, createFromSample } from './creator.js';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
export const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const store = {
  get(k, d) { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { toast('Storage is full. Delete some history items.'); } },
};

const MAX_BYTES = 10 * 1024 * 1024;
const TYPES = ['image/png', 'image/jpeg', 'image/webp'];
const HISTORY_LIMIT = 10;

let toastTimer;
export function toast(msg) {
  const t = $('#toast');
  t.textContent = msg; t.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.remove('show'), 3200);
}
export function showError(el, msg) { el.textContent = msg; el.hidden = !msg; }

// ---------- UI fonts (the matching dataset is loaded separately by the engine) ----------
$('#fontIndexCss').href = googleCssUrl([
  { family: 'Inter', weights: [400, 500, 600, 700, 800, 900] },
  { family: 'Playfair Display', weights: [700] },
  { family: 'JetBrains Mono', weights: [400] },
  { family: 'Montserrat', weights: [700] },
  { family: 'Pacifico', weights: [400] },
]);

// ---------- router ----------
export const query = () => new URLSearchParams(location.hash.split('?')[1] || '');
function route() {
  const path = location.hash.replace(/^#\/?/, '').split('?')[0];
  const [name, arg] = path.split('/');
  // links from emails
  if (['verify', 'reset', 'join'].includes(name)) return handleEmailLink(name, query().get('token'));
  const page = $(`.page[data-page="${name || 'home'}"]`) ? (name || 'home') : 'home';
  $$('.page').forEach(p => { p.hidden = p.dataset.page !== page; });
  $$('.nav a[data-route]').forEach(a => a.classList.toggle('active', a.dataset.route === page));
  $('#nav').classList.remove('open');
  $('.menu-btn').setAttribute('aria-expanded', 'false');
  if (page === 'history') renderHistory();
  if (page === 'detect') warmIndex();
  if (page === 'r') renderShared(arg);
  if (page === 'account') renderAccount(query().get('tab'));
  if (page === 'admin') renderAdmin(query().get('tab'));
  if (page === 'tools') renderTools(query().get('tab'));
  if (page === 'create') renderCreator(arg);
  const titles = { home: 'FontLens: identify any font from an image or website', detect: 'Identify a font · FontLens', inspect: 'Website font inspector · FontLens', history: 'History · FontLens', api: 'API · FontLens', account: 'Account · FontLens', tools: 'Font generator, pairing and type tools · FontLens', create: 'Create your own font · FontLens', extension: 'Browser extension · FontLens', admin: 'Admin · FontLens', r: 'Shared result · FontLens' };
  document.title = titles[page];
  window.scrollTo(0, 0);
}
window.addEventListener('hashchange', route);
$('.menu-btn').addEventListener('click', e => {
  const open = $('#nav').classList.toggle('open');
  e.currentTarget.setAttribute('aria-expanded', String(open));
});

async function handleEmailLink(kind, token) {
  try {
    if (kind === 'verify') {
      await api('/api/auth/verify', { method: 'POST', json: { token } });
      await connect();
      toast('Email confirmed. Thanks!');
      location.hash = '#/account';
    } else if (kind === 'reset') {
      location.hash = '#/';
      openAuth('reset', { token });
    } else if (kind === 'join') {
      if (!server.user) { location.hash = '#/'; openAuth('login', { after: () => handleEmailLink('join', token) }); toast('Log in with the invited email address to join.'); return; }
      const ws = await api('/api/workspaces/join', { method: 'POST', json: { token } });
      toast(`You joined ${ws.name}.`);
      location.hash = '#/account?tab=team';
    }
  } catch (e) {
    toast(e.message);
    location.hash = '#/';
  }
}

// ---------- auth state in the header ----------
onAuthChange(user => {
  $('#navLogin').hidden = !server.online || !!user;
  $('#navAccount').hidden = !user;
  $('#navAdmin').hidden = !user?.is_admin;
  $('#navAccount').textContent = user ? 'Account' : 'Account';
  $('#dropHint').textContent = has('pdf') ? 'PNG, JPG, WEBP or PDF, up to 10 MB' : 'PNG, JPG or WEBP, up to 10 MB';
  loadWorkspaces();
});
$('#navLogin').addEventListener('click', () => openAuth('login'));

async function loadWorkspaces() {
  const sel = $('#wsSelect'), hsel = $('#historyWs');
  [sel, hsel].forEach(s => { s.innerHTML = '<option value="">My history</option>'; });
  $('#wsField').hidden = true; hsel.hidden = true;
  if (!server.user) return;
  try {
    const { workspaces } = await api('/api/workspaces');
    for (const w of workspaces) {
      [sel, hsel].forEach(s => s.insertAdjacentHTML('beforeend', `<option value="${esc(w.id)}">${esc(w.name)} (team)</option>`));
    }
    $('#wsField').hidden = !workspaces.length; hsel.hidden = !workspaces.length;
  } catch { /* not critical */ }
}

// ---------- font index warm-up (for in-browser matching and samples) ----------
let warmed = false;
function warmIndex() {
  if (warmed) return; warmed = true;
  const bar = $('#indexStatus');
  bar.classList.add('show');
  bar.textContent = 'Loading font dataset…';
  initEngine()
    .then(i => { bar.textContent = `Font dataset ready: ${i.families.toLocaleString()} families, ${i.styles.toLocaleString()} styles`; setTimeout(() => bar.classList.remove('show'), 2200); })
    .catch(() => { warmed = false; bar.textContent = 'Could not load the font dataset. Check your connection.'; });
}

// ---------- input ----------
const state = { image: null, sel: null, lastResult: null, shown: 5, sourceName: '' };

function goDetect() { if (!location.hash.startsWith('#/detect')) location.hash = '#/detect'; }

async function acceptFile(file) {
  goDetect();
  const err = $('#inputError');
  if (!file) return;
  if (file.type === 'application/pdf') return acceptPdf(file);
  if (!TYPES.includes(file.type)) return showError(err, `Unsupported file type${file.type ? ` (${file.type})` : ''}. Use PNG, JPG or WEBP${has('pdf') ? ', or PDF' : ''}.`);
  if (file.size > MAX_BYTES) return showError(err, `That file is ${(file.size / 1048576).toFixed(1)} MB. The limit is 10 MB.`);
  showError(err, '');
  try {
    const bmp = await createImageBitmap(file);
    const c = makeCanvas(bmp.width, bmp.height);
    c.getContext('2d').drawImage(bmp, 0, 0);
    loadImage(c, file.name || 'Pasted image');
  } catch { showError(err, "This image couldn't be read. Try another file."); }
}

async function acceptPdf(file) {
  const err = $('#inputError');
  if (!server.online) return showError(err, 'PDF input needs a FontLens account. Use a PNG, JPG or WEBP screenshot instead.');
  if (!server.user) { openAuth('login'); return showError(err, 'Log in (free) to use PDFs.'); }
  if (file.size > MAX_BYTES) return showError(err, 'PDFs can be up to 10 MB.');
  showError(err, '');
  toast('Reading the PDF…');
  try {
    const fd = new FormData(); fd.append('file', file);
    const { pages } = await api('/api/pdf/pages', { method: 'POST', form: fd });
    const dlg = $('#pdfDialog');
    $('#pdfPages').innerHTML = pages.map((src, i) => `<button type="button" class="pdf-page" data-i="${i}"><img src="${src}" alt="Page ${i + 1}"><span>Page ${i + 1}</span></button>`).join('');
    dlg.showModal();
    $('#pdfPages').onclick = async e => {
      const b = e.target.closest('.pdf-page'); if (!b) return;
      dlg.close();
      const img = new Image(); img.src = pages[+b.dataset.i]; await img.decode();
      const c = makeCanvas(img.naturalWidth, img.naturalHeight); c.getContext('2d').drawImage(img, 0, 0);
      loadImage(c, `${file.name}, page ${+b.dataset.i + 1}`);
    };
  } catch (e) { showError(err, e.message); }
}
$('#pdfCancel').addEventListener('click', () => $('#pdfDialog').close());

function loadImage(canvas, name, presetText = '') {
  state.image = canvas; state.sel = null; state.sourceName = name;
  const view = $('#cropCanvas');
  view.width = canvas.width; view.height = canvas.height;
  view.getContext('2d').drawImage(canvas, 0, 0);
  $('#cropRect').hidden = true;
  $('#cropPanel').hidden = false;
  $('#glyphText').value = presetText;
  fitTextBox();
  $('#ocrStatus').textContent = '';
  showError($('#detectError'), '');
  $('#results').hidden = true;
  (presetText ? $('#detectBtn') : $('#glyphText')).focus({ preventScroll: true });
  $('#cropPanel').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

const fileInput = $('#fileInput');
fileInput.addEventListener('change', () => { acceptFile(fileInput.files[0]); fileInput.value = ''; });

function wireDrop(el, onClick) {
  el.addEventListener('click', e => { if (e.target.closest('button')) return; onClick(); });
  el.addEventListener('keydown', e => { if ((e.key === 'Enter' || e.key === ' ') && e.target === el) { e.preventDefault(); onClick(); } });
  el.addEventListener('dragover', e => { e.preventDefault(); el.classList.add('drag'); });
  el.addEventListener('dragleave', () => el.classList.remove('drag'));
  el.addEventListener('drop', e => { e.preventDefault(); el.classList.remove('drag'); acceptFile(e.dataTransfer.files[0]); });
}
wireDrop($('#dropzone'), () => fileInput.click());
wireDrop($('#heroDrop'), () => fileInput.click());

window.addEventListener('paste', e => {
  if (e.target.closest('input, textarea')) return;
  const item = [...(e.clipboardData?.items || [])].find(i => i.kind === 'file' && i.type.startsWith('image/'));
  if (item) { e.preventDefault(); acceptFile(item.getAsFile()); }
});

$('#urlForm').addEventListener('submit', async e => {
  e.preventDefault();
  const url = $('#imgUrl').value.trim();
  const err = $('#inputError');
  if (!url) return;
  showError(err, '');
  try {
    let blob;
    if (server.online) { // the server fetches it, so the image's site doesn't need to allow other origins
      const res = await api('/api/fetch-image', { method: 'POST', json: { url }, raw: true });
      if (!res.ok) throw new Error((await res.json()).detail);
      blob = await res.blob();
    } else {
      const res = await fetch(url, { mode: 'cors' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      blob = await res.blob();
    }
    await acceptFile(new File([blob], url.split('/').pop() || 'image', { type: blob.type }));
  } catch (x) {
    showError(err, server.online ? x.message : "That image's server doesn't allow other sites to load it. Save the image and upload it, or copy it and paste with Ctrl+V.");
  }
});

const SAMPLE_TEXTS = ['Summer Sale', 'Fresh Coffee', 'Design Week', 'Hello World', 'Grand Opening', 'Typography', 'Night Market'];
async function useSample() {
  goDetect();
  $('#indexStatus').classList.add('show');
  await initEngine();
  const pool = popularFamilies(400).filter(f => !f.src || f.src === 'google');
  const fam = pool[Math.floor(Math.random() * pool.length)];
  const weight = fam.w[Math.floor(Math.random() * fam.w.length)];
  const text = SAMPLE_TEXTS[Math.floor(Math.random() * SAMPLE_TEXTS.length)];
  const angle = Math.round((Math.random() * 16 - 8) * 10) / 10;
  const alias = (await loadSubsetFaces([fam], text)).get(`${fam.f}|${weight}`);
  if (!alias) { toast("Couldn't load a sample font. Try again."); return; }
  const c = makeSample({ text, family: alias, weight: 400, angle });
  state.sampleAnswer = `${fam.f} ${weight}`;
  loadImage(c, 'Sample image', text);
  toast('Sample loaded. Click "Identify font" to see if FontLens can guess it.');
}
$('#sampleBtn').addEventListener('click', useSample);
$('#heroSample').addEventListener('click', e => { e.stopPropagation(); useSample(); });

// ---------- crop ----------
const stage = $('#cropStage'), rectEl = $('#cropRect');
let drag = null;
function toImg(e) {
  const r = $('#cropCanvas').getBoundingClientRect();
  const k = state.image.width / r.width;
  return { x: Math.max(0, Math.min(r.width, e.clientX - r.left)) * k, y: Math.max(0, Math.min(r.height, e.clientY - r.top)) * k, k };
}
function drawRect() {
  if (!state.sel) { rectEl.hidden = true; return; }
  const r = $('#cropCanvas').getBoundingClientRect();
  const k = r.width / state.image.width;
  Object.assign(rectEl.style, { left: `${state.sel.x * k}px`, top: `${state.sel.y * k}px`, width: `${state.sel.w * k}px`, height: `${state.sel.h * k}px` });
  rectEl.hidden = false;
}
stage.addEventListener('pointerdown', e => {
  if (!state.image) return;
  stage.setPointerCapture(e.pointerId);
  drag = toImg(e);
});
stage.addEventListener('pointermove', e => {
  if (!drag) return;
  const p = toImg(e);
  state.sel = { x: Math.min(drag.x, p.x), y: Math.min(drag.y, p.y), w: Math.abs(p.x - drag.x), h: Math.abs(p.y - drag.y) };
  drawRect();
});
stage.addEventListener('pointerup', () => {
  drag = null;
  if (state.sel && (state.sel.w < 8 || state.sel.h < 8)) { state.sel = null; drawRect(); }
  else if (state.sel) $('#glyphText').focus({ preventScroll: true });
});
window.addEventListener('resize', drawRect);
$('#resetCrop').addEventListener('click', () => { state.sel = null; drawRect(); });

function cropCanvas() {
  const src = state.image;
  const s = state.sel || { x: 0, y: 0, w: src.width, h: src.height };
  const c = makeCanvas(s.w, s.h);
  c.getContext('2d').drawImage(src, s.x, s.y, s.w, s.h, 0, 0, c.width, c.height);
  return c;
}
const toBlob = c => new Promise(ok => c.toBlob(ok, 'image/png'));

// ---------- OCR (glyph reading, FR-DT-3) ----------
let tesseractLoading;
function loadTesseract() {
  if (window.Tesseract) return Promise.resolve();
  tesseractLoading ??= new Promise((ok, fail) => {
    const s = document.createElement('script');
    s.src = 'https://cdn.jsdelivr.net/npm/tesseract.js@5/dist/tesseract.min.js';
    s.onload = ok; s.onerror = () => { tesseractLoading = null; fail(); };
    document.head.appendChild(s);
  });
  return tesseractLoading;
}
async function readText(canvas) {
  if (server.online) {
    const fd = new FormData(); fd.append('file', await toBlob(canvas), 'crop.png');
    return (await api('/api/ocr', { method: 'POST', form: fd })).text;
  }
  await loadTesseract();
  const { data } = await window.Tesseract.recognize(canvas, 'eng');
  return (data.text || '').split('\n').map(s => s.trim()).filter(Boolean).join('\n');
}
$('#ocrBtn').addEventListener('click', async () => {
  if (!state.image) return;
  const st = $('#ocrStatus'), btn = $('#ocrBtn');
  btn.disabled = true; st.textContent = 'Reading text…';
  try {
    const lines = await readText(cropCanvas());
    if (lines) { $('#glyphText').value = lines; fitTextBox(); st.textContent = 'Check the text and correct any misread characters.'; }
    else st.textContent = "Couldn't read any text. Type it in instead.";
  } catch (e) { st.textContent = e.message && server.online ? e.message : "The text reader couldn't load. Type the text in instead."; }
  btn.disabled = false;
});

// ---------- detection ----------
function fitTextBox() {
  const t = $('#glyphText');
  t.style.height = 'auto';
  t.style.height = `${t.scrollHeight + 2}px`;
}
$('#glyphText').addEventListener('input', fitTextBox);
$('#glyphText').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); runDetect(); }
});
$('#detectBtn').addEventListener('click', runDetect);

async function detectOnServer(crop, text) {
  const fd = new FormData();
  fd.append('file', await toBlob(crop), 'crop.png');
  fd.append('text', text);
  fd.append('top_k', '20');
  const ws = $('#wsSelect').value;
  if (ws) fd.append('workspace_id', ws);
  return adaptResult(await api('/api/detect', { method: 'POST', form: fd }), crop);
}

async function runDetect() {
  if (!state.image) return;
  const btn = $('#detectBtn'), err = $('#detectError');
  showError(err, '');
  const text = $('#glyphText').value;
  if (!text.trim()) { showError(err, 'Type the text that appears in your selection so FontLens can compare letter shapes. Or click "Read text".'); $('#glyphText').focus(); return; }
  btn.disabled = true; btn.textContent = 'Comparing against the font index…';
  await new Promise(r => setTimeout(r, 30));
  try {
    const crop = cropCanvas();
    if (server.online) {
      state.lastResult = await detectOnServer(crop, text);
      const q = state.lastResult.quota;
      $('#quotaNote').textContent = q?.limit ? `${q.used} of ${q.limit} free detections used today.` : '';
    } else {
      const res = await detect(crop, text, { deskew: $('#deskew').checked, topK: 20 });
      state.lastResult = { ...res, text: text.trim(), crop, id: `det_${Date.now().toString(36)}` };
      saveLocalHistory(state.lastResult);
    }
    state.shown = 5;
    renderResults();
    $('#results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (e) {
    showError(err, e.message || 'Something went wrong. Try a tighter crop.');
    if (e.status === 429 && !server.user) toast('Sign up free to keep a history of your detections.');
  }
  btn.disabled = false; btn.textContent = 'Identify font';
}

const pct = s => Math.round(Math.max(0, Math.min(1, s)) * 100);

function renderResults() {
  const r = state.lastResult;
  $('#results').hidden = false;
  $('#origThumb').src = r.crop.toDataURL();
  $('#inkThumb').hidden = !r.inkPreview;
  if (r.inkPreview) $('#inkThumb').src = r.inkPreview.toDataURL();
  const tilt = Math.abs(r.angle) >= 0.5 ? ` · straightened ${r.angle > 0 ? '+' : ''}${r.angle.toFixed(1)}°` : '';
  const lineNote = r.line.of > 1 ? ` · matched on line ${r.line.index + 1} of ${r.line.of}` : '';
  const scope = r.server ? 'Matched on the FontLens server' : `Searched ${r.indexSize.toLocaleString()} font styles in your browser, compared the closest ${r.rendered} in detail`;
  $('#resultMeta').textContent = `${scope} · ${(r.processingMs / 1000).toFixed(2)} s${tilt}${lineNote}`;
  const best = r.matches[0]?.confidence ?? 0;
  const warn = $('#lowConfidence');
  warn.hidden = best >= 0.3;
  warn.textContent = 'No font is a close match. Check that the text box matches your selection exactly, including capitals, punctuation and line breaks. If the image is a photo or very small, try a tighter selection around one line.';
  const shown = r.matches.slice(0, state.shown);
  ensureDisplayFonts([...new Set(shown.flatMap(m => [m.font.family, ...m.alternatives]))]);
  $('#previewText').value = '';
  $('#matchList').innerHTML = shown.map((m, i) => matchCard(m, i, r.text)).join('');
  $('#moreBtn').hidden = state.shown >= r.matches.length;
  $('#resultActions').hidden = !(r.server && server.user);
  const call = $('#createCallout');
  call.hidden = !server.online;
  call.classList.toggle('strong', best < 0.5);
  $('#createCalloutText').textContent = best < 0.5
    ? "Couldn't find this font? Make your own in this style: the letters in your image are traced and the rest are generated to match."
    : 'Want a font in exactly this style? Make your own from this sample and download it, free.';
}

const VARIANTS_SHOWN = 6;
function variantsLine(variants = []) {
  if (!variants.length) return '';
  const link = v => { const f = getFont(v); return `<a href="${esc(f?.src || `https://fonts.google.com/specimen/${encodeURIComponent(v).replace(/%20/g, '+')}`)}" target="_blank" rel="noopener">${esc(v)}</a>`; };
  const head = variants.slice(0, VARIANTS_SHOWN).map(link).join(', ');
  const rest = variants.slice(VARIANTS_SHOWN);
  const more = rest.length ? `<details class="variants-more"><summary>and ${rest.length} more</summary>${rest.map(link).join(', ')}</details>` : '';
  return `<div class="variants"><span class="muted">Same Latin letters as:</span> ${head}${more}</div>`;
}

const sourceLink = f => f.system || !f.free ? 'Find a licence' : `View on ${f.sourceLabel || f.foundry || 'the font page'}`;
const firstLine = t => String(t).split('\n').find(s => s.trim()) || t;
const specimenUrl = (f, w, text) => `/api/fonts/${encodeURIComponent(f.family)}/specimen.png?weight=${w}&text=${encodeURIComponent(firstLine(text).slice(0, 80))}`;

export function matchCard(m, i, text, { actions = true } = {}) {
  const f = m.font, p = pct(m.confidence);
  const level = p >= 80 ? 'high' : p < 60 ? 'low' : '';
  const style = m.style || (m.weight >= 600 ? 'Bold' : 'Regular');
  const lic = f.free ? `<span class="tag free">Free · ${esc(f.licence)}</span>` : `<span class="tag paid">Paid · Proprietary</span>`;
  const generic = GENERIC[f.cat] || 'sans-serif';
  const imgSpec = !f.web && f.specimen; // not loadable in browsers: show the server's rendering
  const specimen = imgSpec
    ? `<div class="specimen specimen-img" data-default="${esc(text)}"><img src="${f.specimen}" alt="${esc(text)} in ${esc(f.family)}" data-family="${esc(f.family)}" data-weight="${m.weight}"></div>`
    : `<div class="specimen" style="font-family:'${esc(f.family)}', ${generic};font-weight:${m.weight}" data-default="${esc(text)}">${esc(text)}</div>`;
  const scoreTitle = m.shape !== m.score ? `Shape ${pct(m.shape)}% · proportions ${pct(m.aspect)}% · stroke weight ${pct(m.density)}%` : `Similarity score ${m.score.toFixed(3)}`;
  return `
  <li class="match${i === 0 ? ' top' : ''}" data-i="${i}">
    <span class="rank">${i + 1}</span>
    <div class="match-head">
      <span class="match-name">${esc(f.family)}<small>${esc(style)} · ${CATEGORY_LABEL[f.cat] || ''}</small></span>
      <span class="score ${level}" title="${scoreTitle}"><span class="bar"><i style="width:${p}%"></i></span>${p}%</span>
    </div>
    ${specimen}
    <div class="match-meta">${lic}<span class="tag">${esc(f.foundry)}</span>
      <a href="${esc(f.src)}" target="_blank" rel="noopener">${sourceLink(f)} ↗</a>
    </div>
    <p class="licence-note">${esc(f.licenceText || LICENCES[f.licence] || '')}</p>
    ${variantsLine(f.variants)}
    <div class="alts"><span class="muted">Free alternatives:</span>
      ${m.alternatives.map(a => `<button type="button" class="alt-chip" style="font-family:'${esc(a)}'" data-alt="${esc(a)}" aria-pressed="false">${esc(a)}</button>`).join('')}
    </div>
    ${actions ? `<div class="match-actions">
      <button type="button" class="btn btn-sm btn-ghost" data-act="css">Copy CSS</button>
      <button type="button" class="btn btn-sm btn-ghost" data-act="show-css" aria-expanded="false">Show CSS</button>
      ${has('collections') ? '<button type="button" class="btn btn-sm btn-ghost" data-act="collect">Save to collection</button>' : ''}
      <span class="fb" role="group" aria-label="Is this the right font?">Right font?
        <button type="button" class="yes" data-fb="1" aria-pressed="false">Yes</button>
        <button type="button" class="no" data-fb="0" aria-pressed="false">No</button>
      </span>
    </div>` : ''}
    <pre class="css-box" hidden><code>${esc(cssSnippet(f, m.weight))}</code></pre>
  </li>`;
}

$('#moreBtn').addEventListener('click', () => { state.shown = 20; renderResults(); });

let previewTimer;
$('#previewText').addEventListener('input', e => {
  const v = e.target.value;
  $$('#matchList .specimen').forEach(s => {
    const img = $('img', s);
    if (!img) { s.textContent = v || s.dataset.default; return; }
    clearTimeout(previewTimer);
    previewTimer = setTimeout(() => {
      $$('#matchList .specimen-img img').forEach(im => { im.src = specimenUrl({ family: im.dataset.family }, im.dataset.weight, v || im.closest('.specimen').dataset.default); });
    }, 350);
  });
});

$('#matchList').addEventListener('click', async e => {
  const li = e.target.closest('.match');
  if (!li) return;
  const m = state.lastResult.matches[+li.dataset.i];
  const font = m.font, weight = m.weight;

  const alt = e.target.closest('.alt-chip');
  if (alt) {
    const on = alt.getAttribute('aria-pressed') !== 'true';
    $$('.alt-chip', li).forEach(c => c.setAttribute('aria-pressed', 'false'));
    const spec = $('.specimen', li);
    if ($('img', spec)) return;
    if (on) {
      alt.setAttribute('aria-pressed', 'true');
      const af = getFont(alt.dataset.alt);
      if (!af) return;
      spec.style.fontFamily = `'${af.family}', ${GENERIC[af.cat]}`;
      spec.style.fontWeight = af.weights.includes(weight) ? weight : af.weights[0];
    } else {
      spec.style.fontFamily = `'${font.family}', ${GENERIC[font.cat]}`;
      spec.style.fontWeight = weight;
    }
    return;
  }

  const act = e.target.closest('[data-act]')?.dataset.act;
  if (act === 'css') {
    try { await navigator.clipboard.writeText(cssSnippet(font, weight)); toast(`CSS for ${font.family} copied`); }
    catch { toast('Copy failed. Use "Show CSS" and copy it by hand.'); }
  } else if (act === 'show-css') {
    const box = $('.css-box', li), btn = e.target.closest('button');
    box.hidden = !box.hidden;
    btn.textContent = box.hidden ? 'Show CSS' : 'Hide CSS';
    btn.setAttribute('aria-expanded', String(!box.hidden));
  } else if (act === 'collect') {
    saveToCollection(font.family, e.target.closest('button'));
  }

  const fb = e.target.closest('[data-fb]');
  if (fb) {
    $$('[data-fb]', li).forEach(b => b.setAttribute('aria-pressed', String(b === fb)));
    const correct = fb.dataset.fb === '1';
    if (state.lastResult.server) {
      try { await api('/api/feedback', { method: 'POST', json: { region_id: state.lastResult.regionId, family: font.family, is_correct: correct } }); }
      catch (x) { return toast(x.message); }
    } else {
      const all = store.get('fl_feedback', []);
      all.push({ detection: state.lastResult.id, family: font.family, weight, correct, at: Date.now() });
      store.set('fl_feedback', all.slice(-500));
    }
    toast(correct ? 'Thanks! Marked as correct.' : 'Thanks. Marked as incorrect, which helps us improve.');
  }
});

async function saveToCollection(family, btn) {
  try {
    let { collections } = await api('/api/collections');
    let col = collections[0];
    if (collections.length > 1) {
      const names = collections.map((c, i) => `${i + 1}. ${c.name}`).join('\n');
      const pick = prompt(`Save ${family} to which collection?\n${names}\n\nType a number:`, '1');
      if (!pick) return;
      col = collections[+pick - 1];
      if (!col) return toast('No collection with that number.');
    }
    if (!col) {
      const name = prompt('Name your first collection:', 'My fonts');
      if (!name) return;
      col = await api('/api/collections', { method: 'POST', json: { name } });
    }
    await api(`/api/collections/${col.id}/items`, { method: 'POST', json: { family } });
    btn.textContent = 'Saved';
    toast(`${family} saved to ${col.name}`);
  } catch (e) { toast(e.message); }
}

$('#createFromResult').addEventListener('click', () => {
  const r = state.lastResult;
  createFromSample(r.crop, r.text, r.matches[0]?.font.family);
});

$('#shareBtn').addEventListener('click', async () => {
  try {
    const { url } = await api(`/api/history/${state.lastResult.id}/share`, { method: 'POST' });
    await navigator.clipboard.writeText(url).catch(() => prompt('Copy this link:', url));
    toast('Share link copied. Anyone with the link can see this result.');
  } catch (e) { toast(e.message); }
});

// ---------- history (FR-AC-3, FR-AC-4) ----------
function thumb(canvas) {
  const k = Math.min(1, 240 / canvas.width, 90 / canvas.height);
  const c = makeCanvas(canvas.width * k, canvas.height * k);
  const x = c.getContext('2d');
  x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height);
  x.drawImage(canvas, 0, 0, c.width, c.height);
  return c.toDataURL('image/jpeg', 0.8);
}
function saveLocalHistory(r) {
  const items = store.get('fl_history', []);
  items.unshift({
    id: r.id, at: Date.now(), text: r.text, source: state.sourceName, thumb: thumb(r.crop),
    matches: r.matches.slice(0, 5).map(m => ({ family: m.font.family, weight: m.weight, score: m.confidence })),
  });
  store.set('fl_history', items.slice(0, HISTORY_LIMIT));
}

async function renderHistory() {
  const list = $('#historyList');
  if (server.online && !server.user) {
    $('#clearHistory').hidden = true;
    $('#historyNote').textContent = 'Log in to keep a history of your detections. Without an account, uploads are deleted after 24 hours.';
    list.innerHTML = '<div class="empty"><p>History is saved to your account.</p><button class="btn btn-primary" type="button" id="histLogin">Log in or sign up</button></div>';
    $('#histLogin').onclick = () => openAuth('signup');
    return;
  }
  if (server.user) return renderServerHistory();
  const items = store.get('fl_history', []);
  $('#historyNote').textContent = 'Your last 10 detections, stored in this browser only.';
  $('#clearHistory').hidden = !items.length;
  list.innerHTML = items.length ? items.map(h => histCard({ id: h.id, img: h.thumb, text: h.text, at: h.at, top: h.matches[0], rest: h.matches.slice(1, 4) })).join('')
    : `<div class="empty"><p>No detections yet.</p><a class="btn btn-primary" href="#/detect">Identify a font</a></div>`;
}

function histCard({ id, img, text, at, top, rest = [], shared, server: srv }) {
  return `<article class="hist" data-id="${esc(id)}">
      ${img ? `<img src="${esc(img)}" alt="Text sample: ${esc(text)}" loading="lazy">` : '<div class="hist-noimg">Image deleted</div>'}
      <div>
        <h3>${esc(top?.family || 'No match')} <span class="muted small">· ${pct(top?.score ?? top?.confidence ?? 0)}%</span>${shared ? ' <span class="tag">Shared</span>' : ''}</h3>
        <p class="muted small" style="margin:0">“${esc(text)}” · ${new Date(at).toLocaleString()}</p>
        ${rest.length ? `<ol>${rest.map(m => `<li>${esc(m.family)} ${pct(m.score)}%</li>`).join('')}</ol>` : ''}
      </div>
      <div class="hist-actions">
        ${srv ? `<button type="button" class="btn btn-sm btn-ghost" data-open="${esc(id)}">Open</button>` : ''}
        <button type="button" class="btn btn-sm btn-ghost" data-del="${esc(id)}" aria-label="Delete this detection">Delete</button>
      </div>
    </article>`;
}

async function renderServerHistory() {
  const list = $('#historyList'), ws = $('#historyWs').value;
  list.innerHTML = '<p class="muted">Loading…</p>';
  try {
    const h = await api(`/api/history?limit=100${ws ? `&workspace_id=${encodeURIComponent(ws)}` : ''}`);
    $('#historyNote').textContent = ws ? 'Detections shared with your team.'
      : 'Your detections, saved to your account until you delete them.';
    $('#clearHistory').hidden = !h.items.length || !!ws;
    list.innerHTML = h.items.length ? h.items.map(it => histCard({ id: it.id, img: it.image_url, text: it.text, at: it.created_at, top: it.top, shared: it.shared, server: true })).join('')
      : `<div class="empty"><p>No detections yet.</p><a class="btn btn-primary" href="#/detect">Identify a font</a></div>`;
  } catch (e) { list.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}
$('#historyWs').addEventListener('change', renderServerHistory);

$('#historyList').addEventListener('click', async e => {
  const open = e.target.closest('[data-open]')?.dataset.open;
  if (open) return openDetection(open);
  const id = e.target.closest('[data-del]')?.dataset.del;
  if (!id) return;
  if (server.user) {
    try { await api(`/api/history/${id}`, { method: 'DELETE' }); } catch (x) { return toast(x.message); }
  } else store.set('fl_history', store.get('fl_history', []).filter(h => h.id !== id));
  renderHistory(); toast('Deleted');
});
$('#clearHistory').addEventListener('click', async () => {
  if (!confirm(server.user ? 'Delete all your detection history and uploaded images? This cannot be undone.' : 'Delete all detection history on this device? This cannot be undone.')) return;
  if (server.user) { try { await api('/api/history', { method: 'DELETE' }); } catch (x) { return toast(x.message); } }
  else store.set('fl_history', []);
  renderHistory(); toast('History deleted');
});

async function imageCanvas(url) {
  const img = new Image(); img.src = url;
  try { await img.decode(); } catch { return makeCanvas(1, 1); }
  const c = makeCanvas(img.naturalWidth, img.naturalHeight); c.getContext('2d').drawImage(img, 0, 0);
  return c;
}

async function openDetection(id) {
  try {
    const det = await api(`/api/history/${id}`);
    const crop = det.image_url ? await imageCanvas(det.image_url) : makeCanvas(1, 1);
    location.hash = '#/detect';
    state.lastResult = adaptResult(det, crop);
    state.shown = 5;
    renderResults();
    $('#results').scrollIntoView({ block: 'start' });
  } catch (e) { toast(e.message); }
}

// ---------- shared results (FR-RS-8) ----------
async function renderShared(token) {
  const body = $('#sharedBody');
  body.innerHTML = '<p class="muted">Loading…</p>';
  try {
    const det = await api(`/api/share/${encodeURIComponent(token)}`);
    const r = adaptResult(det, null);
    $('#sharedMeta').textContent = `Detected ${new Date(det.created_at).toLocaleDateString()} · text: “${r.text.replace(/\n/g, ' / ')}”`;
    ensureDisplayFonts([...new Set(r.matches.flatMap(m => [m.font.family, ...m.alternatives]))]);
    body.innerHTML = `${det.image_url ? `<div class="original"><span class="label">Original</span><div class="original-imgs"><img src="${esc(det.image_url)}" alt="Original text"></div></div>` : ''}
      <ol class="match-list">${r.matches.slice(0, 5).map((m, i) => matchCard(m, i, r.text, { actions: false })).join('')}</ol>
      <p class="center"><a class="btn btn-primary" href="#/detect">Identify a font yourself</a></p>`;
  } catch (e) { body.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}

// ---------- website inspector (FR-WI-1, FR-WI-2) ----------
const SAMPLE_PAGE = `<!DOCTYPE html><html><head>
<link href="https://fonts.googleapis.com/css2?family=Playfair+Display:wght@700&family=Inter:wght@400;600&family=JetBrains+Mono&display=swap" rel="stylesheet">
<style>body{font-family:Inter,sans-serif}h1,h2{font-family:'Playfair Display',serif;font-weight:700}h1{font-size:48px}h2{font-size:28px}
button{font-family:Inter,sans-serif;font-weight:600;font-size:15px}code{font-family:'JetBrains Mono',monospace;font-size:14px}nav a{font-size:14px;font-weight:600}</style>
</head><body><nav><a href="#">Shop</a> <a href="#">Journal</a> <a href="#">About</a></nav>
<h1>Slow mornings, good coffee</h1><p>Small-batch roasts delivered every fortnight.</p><h2>This week's roast</h2>
<p>Notes of cocoa and dried cherry. <code>SKU-2041</code></p><button>Subscribe</button></body></html>`;

$('#inspSample').addEventListener('click', () => {
  $('#inspUrl').value = '';
  $('#inspHtml').value = SAMPLE_PAGE;
  $('#htmlDetails').open = true;
  runInspect();
});
$('#inspectForm').addEventListener('submit', e => { e.preventDefault(); runInspect(); });

async function runInspect() {
  const err = $('#inspError'), st = $('#inspStatus'), out = $('#inspResults');
  showError(err, ''); out.innerHTML = '';
  let url = $('#inspUrl').value.trim();
  let html = $('#inspHtml').value.trim();
  if (url && !/^https?:\/\//i.test(url)) url = `https://${url}`;
  if (!html && !url) return showError(err, 'Enter a website URL or paste HTML source.');
  if (!html && server.online) {
    st.textContent = 'Loading the page on the FontLens server and reading its styles…';
    try {
      const res = await api('/api/inspect', { method: 'POST', json: { url } });
      await initEngine().catch(() => {});
      st.textContent = res.mode === 'rendered' ? 'Read from the rendered page.' : "Read from the page's HTML and stylesheets.";
      out.innerHTML = renderServerInspect(res);
    } catch (e) { st.textContent = ''; showError(err, e.message); }
    return;
  }
  if (!html) {
    st.textContent = 'Fetching page…';
    try {
      const res = await fetch(url);
      if (!res.ok) throw new Error();
      html = await res.text();
    } catch {
      st.textContent = '';
      $('#htmlDetails').open = true;
      return showError(err, "This site doesn't allow other websites to read it. Open it in a new tab, press Ctrl+U, copy the page source and paste it in the box below, then click Inspect again.");
    }
  }
  st.textContent = 'Rendering page and reading computed styles…';
  const frame = document.createElement('iframe');
  frame.setAttribute('sandbox', 'allow-same-origin'); // no scripts run
  frame.setAttribute('aria-hidden', 'true');
  frame.style.cssText = 'position:fixed;left:-10000px;top:0;width:1280px;height:900px;border:0;visibility:hidden';
  const base = url ? `<base href="${esc(url)}">` : '';
  frame.srcdoc = /<head[^>]*>/i.test(html) ? html.replace(/<head[^>]*>/i, m => m + base) : base + html;
  document.body.appendChild(frame);
  await new Promise(r => { frame.onload = r; setTimeout(r, 8000); });
  const doc = frame.contentDocument;
  try { await Promise.race([doc.fonts.ready, new Promise(r => setTimeout(r, 4000))]); } catch {}
  const fonts = collectFonts(doc);
  await initEngine().catch(() => {});
  frame.remove();
  st.textContent = '';
  if (!fonts.length) return showError(err, 'No visible text was found on that page.');
  out.innerHTML = renderInspect(fonts, url);
}

function collectFonts(doc) {
  const win = doc.defaultView, map = new Map();
  const skip = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG', 'HEAD', 'TITLE', 'META']);
  for (const el of doc.body?.querySelectorAll('*') || []) {
    if (skip.has(el.tagName.toUpperCase())) continue;
    const own = [...el.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join(' ').replace(/\s+/g, ' ').trim();
    if (!own) continue;
    const cs = win.getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    const stack = cs.fontFamily;
    const primary = stack.split(',')[0].trim().replace(/^["']|["']$/g, '');
    const rendered = [...doc.fonts].some(f => f.family.replace(/["']/g, '') === primary && f.status === 'loaded');
    const e = map.get(primary) || { family: primary, stack, weights: new Map(), sizes: new Map(), tags: new Map(), count: 0, sample: own.slice(0, 80), rendered: false };
    e.count++;
    e.rendered ||= rendered;
    const inc = (m, k) => m.set(k, (m.get(k) || 0) + 1);
    inc(e.weights, cs.fontWeight); inc(e.sizes, `${Math.round(parseFloat(cs.fontSize))}px`); inc(e.tags, el.tagName.toLowerCase());
    map.set(primary, e);
  }
  return [...map.values()].sort((a, b) => b.count - a.count);
}

function licenceBits(family) {
  const known = getFont(family);
  const lic = known ? (known.free ? `<span class="tag free">Free · ${esc(known.licence)}</span>` : `<span class="tag paid">Proprietary</span>`)
    : `<span class="tag">Licence unknown</span>`;
  const link = known ? `<a href="${esc(known.src)}" target="_blank" rel="noopener">${known.free ? esc(known.foundry) : 'Find a licence'} ↗</a>`
    : `<a href="https://www.google.com/search?q=${encodeURIComponent(family + ' font')}" target="_blank" rel="noopener">Search ↗</a>`;
  return `${lic} ${link}`;
}

function renderInspect(fonts, url) {
  const chips = m => [...m.entries()].sort((a, b) => b[1] - a[1]).map(([k, n]) => `<span class="tag">${esc(k)} <span class="muted">×${n}</span></span>`).join('');
  const sortNum = m => new Map([...m.entries()].sort((a, b) => parseFloat(a[0]) - parseFloat(b[0])));
  const summary = `<div class="insp-summary">
    <div class="stat"><b>${fonts.length}</b><span>font families</span></div>
    <div class="stat"><b>${fonts.reduce((s, f) => s + f.weights.size, 0)}</b><span>family-weight pairs</span></div>
    <div class="stat"><b>${fonts.reduce((s, f) => s + f.count, 0)}</b><span>text elements</span></div>
  </div>`;
  return summary + fonts.map(f => `<article class="font-row">
      <div class="font-row-head"><h3>${esc(f.family)}</h3><div>${licenceBits(f.family)}</div></div>
      <div class="stack">font-family: ${esc(f.stack)}</div>
      <div class="sample" style="font-family:${esc(f.stack)}">${esc(f.sample)}</div>
      <dl class="kv">
        <dt>Weights</dt><dd>${chips(sortNum(f.weights))}</dd>
        <dt>Sizes</dt><dd>${chips(sortNum(f.sizes))}</dd>
        <dt>Elements</dt><dd>${chips(f.tags)}</dd>
      </dl>
    </article>`).join('') + (url ? '' : '<p class="muted small">Add the page URL above so relative stylesheet and font links resolve.</p>');
}

function renderServerInspect(res) {
  const tags = a => a.map(x => `<span class="tag">${esc(x)}</span>`).join('') || '<span class="muted">-</span>';
  const fonts = res.fonts;
  ensureDisplayFonts(fonts.map(f => f.family));
  const summary = `<div class="insp-summary">
    <div class="stat"><b>${fonts.length}</b><span>font families</span></div>
    <div class="stat"><b>${fonts.reduce((s, f) => s + f.weights.length, 0)}</b><span>family-weight pairs</span></div>
    <div class="stat"><b>${(res.processing_ms / 1000).toFixed(1)} s</b><span>${esc(res.title || new URL(res.final_url || res.url).hostname)}</span></div>
  </div>`;
  return summary + fonts.map(f => `<article class="font-row">
      <div class="font-row-head"><h3>${esc(f.family)}</h3><div>${licenceBits(f.family)} <span class="tag">${esc(f.loaded_as)}</span></div></div>
      <div class="stack">font-family: ${esc(f.stack.join(', '))}</div>
      <div class="sample" style="font-family:'${esc(f.family)}', ${esc(f.stack.slice(1).join(', ') || 'sans-serif')}">The quick brown fox jumps over the lazy dog</div>
      <dl class="kv">
        <dt>Weights</dt><dd>${tags(f.weights)}</dd>
        <dt>Sizes</dt><dd>${tags(f.sizes)}</dd>
        <dt>Elements</dt><dd>${tags(f.elements)}</dd>
        ${f.selectors?.length ? `<dt>Selectors</dt><dd>${tags(f.selectors)}</dd>` : ''}
      </dl>
    </article>`).join('');
}

// ---------- boot ----------
initAccount({ toast, esc, setUser, onDone: () => route() });
initTools({ toast, esc });
initCreator({ toast, esc, openAuth });
const heroFine = $('#heroFine').textContent;
function connected(online) {
  $('#privacyNote').textContent = online
    ? 'Privacy: images you check without an account are deleted after 24 hours. Signed-in history is kept until you delete it, and you can export or delete all your data from your account.'
    : 'Privacy: in this version, images are analysed on your device and are not uploaded. History is stored only in this browser, and you can delete it any time.';
  $('#heroFine').textContent = online ? heroFine : 'Free, no sign-up. Images are processed in your browser and never uploaded.';
}
connect().then(online => {
  connected(online);
  route();
  // The backend was asleep: once it answers, redraw only pages that need it, so nobody loses their place.
  keepConnecting(() => {
    connected(true);
    const page = location.hash.replace(/^#\/?/, '').split(/[/?]/)[0];
    if (['create', 'account', 'history', 'admin', 'r', 'verify', 'reset', 'join'].includes(page)) route();
    toast('Connected to the FontLens server: accounts and the font creator are ready.');
  });
});
if (!/^#\/?(verify|reset|join)\b/.test(location.hash)) route(); // email links wait for the server check
if ('requestIdleCallback' in window) requestIdleCallback(() => setTimeout(warmIndex, 1500));
// Expose for testing in the console
window.FontLens = { detect, makeSample, initEngine, popularFamilies, loadSubsetFaces, datasetInfo, server, api };

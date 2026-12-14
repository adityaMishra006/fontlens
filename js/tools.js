// Tools page: font (fancy text) generator, font pairing generator, font browser, type scale generator.
import { CATEGORY_LABEL, GENERIC, SOURCE_LABEL, cssSnippet, fontsourceUrl } from './fonts.js';
import { initEngine, getFont, popularFamilies, ensureDisplayFonts } from './engine.js';
import { server, api, has } from './server.js';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
let ctx; // { toast, esc }
const esc = s => ctx.esc(s);
const toast = m => ctx.toast(m);
const copy = (text, what) => navigator.clipboard.writeText(text).then(() => toast(`${what} copied`), () => toast('Copy failed. Select the text and copy it by hand.'));

export function initTools(c) { ctx = c; }

const TABS = { text: textGenerator, pairing: pairingGenerator, browse: fontBrowser, scale: typeScale };
export async function renderTools(tab) {
  tab = TABS[tab] ? tab : 'text';
  $$('#toolTabs [data-tab]').forEach(b => {
    b.setAttribute('aria-selected', String(b.dataset.tab === tab));
    b.onclick = () => { location.hash = `#/tools?tab=${b.dataset.tab}`; };
  });
  const body = $('#toolBody');
  body.onclick = body.oninput = body.onchange = body.onkeydown = null;
  body.innerHTML = '<p class="muted">Loading…</p>';
  try { await TABS[tab](body); } catch (e) { body.innerHTML = `<p class="error">${esc(e.message || 'Something went wrong.')}</p>`; }
}

// ======================= 1. Font (fancy text) generator =======================
// Unicode has styled copies of the Latin alphabet (mostly in the Mathematical Alphanumeric
// Symbols block). Pasting them works anywhere plain text does: bios, posts, names.
const UP = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', LO = 'abcdefghijklmnopqrstuvwxyz', DG = '0123456789';
const cp = n => String.fromCodePoint(n);
function mathAlpha(upStart, loStart, digStart, holes = {}) {
  const m = {};
  [...UP].forEach((c, i) => { m[c] = holes[c] ?? cp(upStart + i); });
  [...LO].forEach((c, i) => { m[c] = holes[c] ?? cp(loStart + i); });
  if (digStart) [...DG].forEach((c, i) => { m[c] = cp(digStart + i); });
  return m;
}
const fromStrings = (up, lo, dg) => {
  const m = {}; const U = [...up], L = [...lo], D = dg ? [...dg] : [];
  [...UP].forEach((c, i) => { if (U[i]) m[c] = U[i]; });
  [...LO].forEach((c, i) => { if (L[i]) m[c] = L[i]; });
  [...DG].forEach((c, i) => { if (D[i]) m[c] = D[i]; });
  return m;
};
const SCRIPT_HOLES = { B: 'ℬ', E: 'ℰ', F: 'ℱ', H: 'ℋ', I: 'ℐ', L: 'ℒ', M: 'ℳ', R: 'ℛ', e: 'ℯ', g: 'ℊ', o: 'ℴ' };
const FRAKTUR_HOLES = { C: 'ℭ', H: 'ℌ', I: 'ℑ', R: 'ℜ', Z: 'ℨ' };
const DOUBLE_HOLES = { C: 'ℂ', H: 'ℍ', N: 'ℕ', P: 'ℙ', Q: 'ℚ', R: 'ℝ', Z: 'ℤ' };
const SMALL_CAPS = 'ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ';
const UPSIDE = { a: 'ɐ', b: 'q', c: 'ɔ', d: 'p', e: 'ǝ', f: 'ɟ', g: 'ƃ', h: 'ɥ', i: 'ᴉ', j: 'ɾ', k: 'ʞ', l: 'l', m: 'ɯ', n: 'u', o: 'o', p: 'd', q: 'b', r: 'ɹ', s: 's', t: 'ʇ', u: 'n', v: 'ʌ', w: 'ʍ', x: 'x', y: 'ʎ', z: 'z',
  A: '∀', B: 'ᗺ', C: 'Ɔ', D: 'ᗡ', E: 'Ǝ', F: 'Ⅎ', G: '⅁', H: 'H', I: 'I', J: 'ſ', K: 'ꓘ', L: '˥', M: 'W', N: 'N', O: 'O', P: 'Ԁ', Q: 'Ό', R: 'ᴚ', S: 'S', T: '⊥', U: '∩', V: 'Λ', W: 'M', X: 'X', Y: '⅄', Z: 'Z',
  1: 'Ɩ', 2: 'ᄅ', 3: 'Ɛ', 4: 'ㄣ', 5: 'ϛ', 6: '9', 7: 'ㄥ', 8: '8', 9: '6', 0: '0', '.': '˙', ',': "'", "'": ',', '"': '„', '!': '¡', '?': '¿', '(': ')', ')': '(', '[': ']', ']': '[', '{': '}', '}': '{', '<': '>', '>': '<', '&': '⅋', _: '‾' };

const STYLES = [
  { name: 'Bold', map: mathAlpha(0x1D400, 0x1D41A, 0x1D7CE) },
  { name: 'Italic', map: mathAlpha(0x1D434, 0x1D44E, 0, { h: 'ℎ' }) },
  { name: 'Bold italic', map: mathAlpha(0x1D468, 0x1D482) },
  { name: 'Script', map: mathAlpha(0x1D49C, 0x1D4B6, 0, SCRIPT_HOLES) },
  { name: 'Bold script', map: mathAlpha(0x1D4D0, 0x1D4EA) },
  { name: 'Fraktur', map: mathAlpha(0x1D504, 0x1D51E, 0, FRAKTUR_HOLES) },
  { name: 'Bold fraktur', map: mathAlpha(0x1D56C, 0x1D586) },
  { name: 'Double-struck', map: mathAlpha(0x1D538, 0x1D552, 0x1D7D8, DOUBLE_HOLES) },
  { name: 'Sans', map: mathAlpha(0x1D5A0, 0x1D5BA, 0x1D7E2) },
  { name: 'Sans bold', map: mathAlpha(0x1D5D4, 0x1D5EE, 0x1D7EC) },
  { name: 'Sans italic', map: mathAlpha(0x1D608, 0x1D622) },
  { name: 'Sans bold italic', map: mathAlpha(0x1D63C, 0x1D656) },
  { name: 'Monospace', map: mathAlpha(0x1D670, 0x1D68A, 0x1D7F6) },
  { name: 'Fullwidth', map: mathAlpha(0xFF21, 0xFF41, 0xFF10) },
  { name: 'Circled', map: mathAlpha(0x24B6, 0x24D0, 0, { 0: '⓪', ...Object.fromEntries([...'123456789'].map((d, i) => [d, cp(0x2460 + i)])) }) },
  { name: 'Circled (filled)', map: fromStrings([...UP].map((_, i) => cp(0x1F150 + i)).join(''), [...LO].map((_, i) => cp(0x1F150 + i)).join(''), '⓿❶❷❸❹❺❻❼❽❾') },
  { name: 'Squared', map: fromStrings([...UP].map((_, i) => cp(0x1F130 + i)).join(''), [...LO].map((_, i) => cp(0x1F130 + i)).join('')) },
  { name: 'Squared (filled)', map: fromStrings([...UP].map((_, i) => cp(0x1F170 + i)).join(''), [...LO].map((_, i) => cp(0x1F170 + i)).join('')) },
  { name: 'Parenthesized', map: fromStrings([...UP].map((_, i) => cp(0x249C + i)).join(''), [...LO].map((_, i) => cp(0x249C + i)).join(''), '0⑴⑵⑶⑷⑸⑹⑺⑻⑼') },
  { name: 'Small caps', map: fromStrings(SMALL_CAPS, SMALL_CAPS) },
  { name: 'Upside down', map: UPSIDE, reverse: true },
  { name: 'Strikethrough', combine: '̶' },
  { name: 'Underline', combine: '̲' },
  { name: 'Slash', combine: '̸' },
  { name: 'Spaced', fn: t => [...t].join(' ') },
  { name: 'Bubble words', fn: t => t.split(/(\s+)/).map(w => (/\s/.test(w) ? w : `( ${w} )`)).join('') },
  { name: 'Sparkles', fn: t => `✧･ﾟ: *✧ ${t} ✧*:･ﾟ✧` },
  { name: 'Hearts', fn: t => `♡ ${t} ♡` },
  { name: 'Brackets', fn: t => `【${t}】` },
  { name: 'Wave', fn: t => `˜”*°•.˜”*°• ${t} •°*”˜.•°*”˜` },
];

export function stylize(text, style) {
  if (style.fn) return style.fn(text);
  if (style.combine) return [...text].map(ch => (/\s/.test(ch) ? ch : ch + style.combine)).join('');
  const out = [...text].map(ch => style.map[ch] ?? ch);
  return (style.reverse ? out.reverse() : out).join('');
}

function textGenerator(body) {
  const saved = localStorage.getItem('fl_gen_text') || 'FontLens Generator';
  body.innerHTML = `
    <div class="panel">
      <label for="genInput"><strong>Type your text</strong></label>
      <input id="genInput" type="text" maxlength="300" value="${esc(saved)}" autocomplete="off">
      <p class="muted small">Copy any style and paste it into Instagram, X, TikTok, Discord, WhatsApp, game names and more.
        These are Unicode characters, not real fonts: screen readers may read them oddly and search won't find them, so avoid them for important text.</p>
    </div>
    <ul class="gen-list" id="genList"></ul>`;
  const draw = () => {
    const t = $('#genInput').value || 'FontLens Generator';
    localStorage.setItem('fl_gen_text', $('#genInput').value);
    $('#genList').innerHTML = STYLES.map((s, i) => {
      const v = stylize(t, s);
      return `<li class="gen-item"><span class="gen-name">${esc(s.name)}</span><span class="gen-out" lang="und">${esc(v)}</span>
        <button class="btn btn-sm btn-ghost" type="button" data-copy="${i}">Copy</button></li>`;
    }).join('');
  };
  draw();
  $('#genInput').addEventListener('input', draw);
  body.onclick = e => {
    const i = e.target.dataset.copy;
    if (i === undefined) return;
    copy(stylize($('#genInput').value || 'FontLens Generator', STYLES[+i]), STYLES[+i].name);
    e.target.textContent = 'Copied'; setTimeout(() => { e.target.textContent = 'Copy'; }, 1200);
  };
}

// ======================= shared: the catalogue in the browser =======================
let all = null;
async function catalogue() {
  if (!all) { await initEngine(); all = popularFamilies(100000); }
  return all;
}
const browserLoadable = f => !f.src || f.src === 'google' || f.src === 'fontsource';
const stack = f => `'${f.f}', ${GENERIC[f.c] || 'sans-serif'}`;
const famUrl = f => f.u || `https://fonts.google.com/specimen/${f.f.replace(/ /g, '+')}`;
const nearest = (ws, w) => ws.reduce((a, b) => (Math.abs(b - w) < Math.abs(a - w) ? b : a), ws[0]);

// One CSS block for several fonts: a single Google Fonts link for Google families plus @font-face for Fontsource ones.
function combinedCss(list) {
  const g = list.filter(x => !x.f.src || x.f.src === 'google');
  const fsrc = list.filter(x => x.f.src === 'fontsource');
  let css = '';
  if (g.length) {
    const fams = [...new Map(g.map(x => [x.f.f, x])).values()].map(x => {
      const ws = [...new Set(g.filter(y => y.f.f === x.f.f).map(y => y.w))].sort((a, b) => a - b);
      return `family=${x.f.f.replace(/ /g, '+')}:wght@${ws.join(';')}`;
    });
    css += `<!-- in <head> -->\n<link rel="preconnect" href="https://fonts.googleapis.com">\n<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n<link href="https://fonts.googleapis.com/css2?${fams.join('&')}&display=swap" rel="stylesheet">\n\n`;
  }
  for (const x of fsrc) css += `@font-face {\n  font-family: '${x.f.f}';\n  font-weight: ${x.w};\n  font-display: swap;\n  src: url(${fontsourceUrl(x.f.id, x.w)}) format('woff2');\n}\n`;
  return css;
}

// ======================= 2. Font pairing generator =======================
const PAIR_RULES = {
  serif: ['sans'], sans: ['serif', 'sans'], display: ['sans', 'serif'], script: ['sans', 'serif'], mono: ['sans'],
};
const pick = arr => arr[Math.floor(Math.random() * arr.length)];

async function pairingGenerator(body) {
  const cat = (await catalogue()).filter(browserLoadable);
  const pool = c => cat.filter(f => f.c === c).slice(0, c === 'sans' || c === 'serif' ? 300 : 150);
  const NOT_BODY = /condensed|narrow|compressed|extended|expanded|display|stencil|outline|inline|shadow|hairline|\bSC\b|caps|poster|headline/i;
  const bodyPool = c => cat.filter(f => f.c === c && f.w.includes(400) && !NOT_BODY.test(f.f)).slice(0, 120); // readable, popular text faces
  const state = JSON.parse(sessionStorage.getItem('fl_pair') || 'null') || {};
  const lock = { head: false, body: false };

  body.innerHTML = `
    <div class="panel pair-controls">
      <label>Heading style <select id="pairHeadCat"><option value="any">Any</option><option value="serif">Serif</option><option value="sans">Sans serif</option><option value="display">Display</option><option value="script">Script</option><option value="mono">Monospace</option></select></label>
      <label>Heading font <input id="pairHead" list="pairNames" placeholder="Random"></label>
      <label>Body font <input id="pairBody" list="pairNames" placeholder="Random"></label>
      <datalist id="pairNames">${cat.slice(0, 1500).map(f => `<option value="${esc(f.f)}">`).join('')}</datalist>
      <button class="btn btn-primary" id="pairGo" type="button">Generate pairing <kbd>Space</kbd></button>
    </div>
    <article class="pair-preview" id="pairPreview" aria-live="polite"></article>
    <div class="row-gap"><button class="btn btn-ghost" type="button" id="pairCss">Copy CSS</button>
      ${has('collections') ? '<button class="btn btn-ghost" type="button" id="pairSave">Save both to a collection</button>' : ''}
      <span class="muted small">Tip: lock a font you like, then keep generating.</span></div>
    <pre class="css-box" id="pairCode"></pre>`;

  const generate = () => {
    const hc = $('#pairHeadCat').value;
    const typedH = getFont($('#pairHead').value) && cat.find(f => f.f.toLowerCase() === $('#pairHead').value.trim().toLowerCase());
    const typedB = getFont($('#pairBody').value) && cat.find(f => f.f.toLowerCase() === $('#pairBody').value.trim().toLowerCase());
    let head = typedH || (lock.head && state.head && cat.find(f => f.f === state.head)) ||
      pick(pool(hc === 'any' ? pick(['serif', 'sans', 'sans', 'display', 'serif']) : hc));
    let bodyF = typedB || (lock.body && state.body && cat.find(f => f.f === state.body));
    for (let tries = 0; !bodyF || (bodyF.f === head.f || (bodyF.g !== undefined && bodyF.g === head.g)); tries++) {
      bodyF = pick(bodyPool(pick(PAIR_RULES[head.c] || ['sans'])));
      if (tries > 20) break;
    }
    state.head = head.f; state.body = bodyF.f;
    sessionStorage.setItem('fl_pair', JSON.stringify(state));
    draw(head, bodyF);
  };
  const draw = (h, b) => {
    const hw = nearest(h.w, h.c === 'sans' ? 700 : h.c === 'serif' ? 700 : 400), bw = nearest(b.w, 400), bb = nearest(b.w, 700);
    ensureDisplayFonts([h.f, b.f]);
    $('#pairPreview').innerHTML = `
      <div class="pair-meta">
        <span><button class="lock" type="button" data-lock="head" aria-pressed="${lock.head}" title="Keep this heading font">${lock.head ? '🔒' : '🔓'}</button>
          Heading: <a href="${esc(famUrl(h))}" target="_blank" rel="noopener">${esc(h.f)}</a> ${hw} · ${esc(CATEGORY_LABEL[h.c] || '')}</span>
        <span><button class="lock" type="button" data-lock="body" aria-pressed="${lock.body}" title="Keep this body font">${lock.body ? '🔒' : '🔓'}</button>
          Body: <a href="${esc(famUrl(b))}" target="_blank" rel="noopener">${esc(b.f)}</a> ${bw} · ${esc(CATEGORY_LABEL[b.c] || '')}</span>
      </div>
      <p class="pair-eyebrow" style="font-family:${esc(stack(b))};font-weight:${bb}">Field notes · Issue 12</p>
      <h2 class="pair-h1" style="font-family:${esc(stack(h))};font-weight:${hw}">The quiet art of slow mornings</h2>
      <h3 class="pair-h2" style="font-family:${esc(stack(h))};font-weight:${hw}">Why small rituals change big days</h3>
      <p class="pair-body" style="font-family:${esc(stack(b))};font-weight:${bw}">Good typography is invisible until it isn't. A strong heading sets the mood in a glance, while the body face has one job: to stay out of the way for paragraph after paragraph. Contrast in structure, not in mood, is what makes two typefaces feel like they belong together. <strong style="font-weight:${bb}">Bold text should still read like the same voice.</strong></p>
      <p class="pair-body" style="font-family:${esc(stack(b))};font-weight:${bw}">0123456789 · “Quotes” — dashes &amp; ampersands</p>`;
    const list = [{ f: h, w: hw }, { f: b, w: bw }, { f: b, w: bb }];
    $('#pairCode').textContent = `${combinedCss(list)}h1, h2, h3 { font-family: ${stack(h)}; font-weight: ${hw}; }\nbody { font-family: ${stack(b)}; font-weight: ${bw}; }\nstrong, b { font-weight: ${bb}; }`;
    $('#pairPreview').dataset.head = h.f; $('#pairPreview').dataset.body = b.f;
  };

  const restored = state.head && cat.find(f => f.f === state.head), restoredB = state.body && cat.find(f => f.f === state.body);
  if (restored && restoredB) draw(restored, restoredB); else generate();

  $('#pairGo').addEventListener('click', generate);
  body.onkeydown = null;
  document.onkeydown = e => {
    if (!location.hash.includes('tab=pairing') || e.code !== 'Space' || e.target.closest?.('input, textarea, select, button')) return;
    e.preventDefault(); generate();
  };
  body.onclick = async e => {
    const l = e.target.closest('[data-lock]')?.dataset.lock;
    if (l) {
      lock[l] = !lock[l];
      draw(cat.find(f => f.f === state.head), cat.find(f => f.f === state.body));
      return;
    }
    if (e.target.id === 'pairCss') copy($('#pairCode').textContent, 'CSS');
    if (e.target.id === 'pairSave') {
      try {
        const { collections } = await api('/api/collections');
        const col = collections.find(c => c.name === 'Font pairings') || await api('/api/collections', { method: 'POST', json: { name: 'Font pairings' } });
        for (const [fam, note] of [[state.head, `Heading, paired with ${state.body}`], [state.body, `Body, paired with ${state.head}`]]) {
          await api(`/api/collections/${col.id}/items`, { method: 'POST', json: { family: fam, note } }).catch(() => {});
        }
        toast('Saved to "Font pairings"');
      } catch (x) { toast(x.message); }
    }
  };
}

// ======================= 3. Font browser / tester =======================
const PAGE = 36;
async function fontBrowser(body) {
  const cat = await catalogue();
  const srcCount = s => cat.filter(f => (f.src || 'google') === s).length;
  body.innerHTML = `
    <div class="panel browse-controls">
      <label class="span2">Preview text <input id="brText" type="text" value="${esc(localStorage.getItem('fl_br_text') || 'The quick brown fox jumps over the lazy dog')}" maxlength="120"></label>
      <label>Search <input id="brSearch" type="search" placeholder="Font name"></label>
      <label>Style <select id="brCat"><option value="">All</option>${Object.entries(CATEGORY_LABEL).map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select></label>
      <label>Source <select id="brSrc"><option value="">All (${cat.length.toLocaleString()})</option>
        ${['google', 'fontsource', 'fontsquirrel'].map(s => `<option value="${s}">${SOURCE_LABEL[s]} (${srcCount(s).toLocaleString()})</option>`).join('')}</select></label>
      <label>Sort <select id="brSort"><option value="p">Most popular</option><option value="az">A to Z</option><option value="new">Recently added sources</option></select></label>
      <label>Size <input id="brSize" type="range" min="16" max="96" value="36"> </label>
      <label>Weight <select id="brWeight"><option value="400">Regular</option><option value="700">Bold</option></select></label>
      <label class="check"><input type="checkbox" id="brDark"> Dark background</label>
    </div>
    <p class="muted small" id="brCount"></p>
    <ul class="browse-list" id="brList"></ul>
    <button class="btn btn-ghost btn-block" id="brMore" type="button">Show more</button>`;
  let shown = PAGE, results = [];
  const filter = () => {
    const q = $('#brSearch').value.trim().toLowerCase(), c = $('#brCat').value, s = $('#brSrc').value, sort = $('#brSort').value;
    results = cat.filter(f => (!q || f.f.toLowerCase().includes(q)) && (!c || f.c === c) && (!s || (f.src || 'google') === s));
    if (!server.online) results = results.filter(browserLoadable);
    if (sort === 'az') results = [...results].sort((a, b) => a.f.localeCompare(b.f));
    if (sort === 'new') results = [...results].sort((a, b) => (b.src ? 1 : 0) - (a.src ? 1 : 0) || a.p - b.p);
    shown = PAGE; draw();
  };
  const draw = () => {
    const text = $('#brText').value || 'The quick brown fox';
    localStorage.setItem('fl_br_text', $('#brText').value);
    const size = +$('#brSize').value, want = +$('#brWeight').value, dark = $('#brDark').checked;
    const page = results.slice(0, shown);
    ensureDisplayFonts(page.filter(browserLoadable).map(f => f.f));
    $('#brCount').textContent = `${results.length.toLocaleString()} families${server.online ? '' : ' (Font Squirrel fonts need the FontLens server)'}`;
    $('#brList').classList.toggle('dark', dark);
    $('#brList').innerHTML = page.map(f => {
      const w = nearest(f.w, want);
      const sample = browserLoadable(f)
        ? `<div class="br-sample" style="font-family:${esc(stack(f))};font-weight:${w};font-size:${size}px">${esc(text)}</div>`
        : `<div class="br-sample"><img loading="lazy" alt="${esc(text)} in ${esc(f.f)}" style="height:${Math.round(size * 1.3)}px" src="/api/fonts/${encodeURIComponent(f.f)}/specimen.png?weight=${w}&text=${encodeURIComponent(text.slice(0, 80))}${dark ? '&dark=true' : ''}"></div>`;
      return `<li class="br-item">
        <div class="br-head"><strong>${esc(f.f)}</strong>
          <span class="muted small">${esc(CATEGORY_LABEL[f.c] || '')} · ${f.w.length} weight${f.w.length > 1 ? 's' : ''} · ${esc(f.fd || SOURCE_LABEL[f.src || 'google'])} · ${esc(f.l)}</span>
          <span class="br-actions"><a href="${esc(famUrl(f))}" target="_blank" rel="noopener">Get font ↗</a>
          ${browserLoadable(f) ? `<button class="link-btn" type="button" data-css="${esc(f.f)}" data-w="${w}">Copy CSS</button>` : ''}
          <button class="link-btn" type="button" data-pair="${esc(f.f)}">Pair it</button></span></div>
        ${sample}</li>`;
    }).join('') || '<li class="muted">No fonts match.</li>';
    $('#brMore').hidden = shown >= results.length;
  };
  let t;
  body.oninput = e => { clearTimeout(t); t = setTimeout(e.target.id === 'brText' || e.target.id === 'brSize' ? draw : filter, 200); };
  body.onchange = e => { if (e.target.tagName === 'SELECT' || e.target.type === 'checkbox') (['brWeight', 'brDark'].includes(e.target.id) ? draw : filter)(); };
  body.onclick = e => {
    if (e.target.id === 'brMore') { shown += PAGE; draw(); }
    const css = e.target.dataset.css;
    if (css) copy(cssSnippet(getFont(css), +e.target.dataset.w), `CSS for ${css}`);
    const pair = e.target.dataset.pair;
    if (pair) {
      const f = cat.find(x => x.f === pair);
      sessionStorage.setItem('fl_pair', JSON.stringify({}));
      location.hash = '#/tools?tab=pairing';
      setTimeout(() => {
        const field = f && (f.c === 'sans' || f.c === 'serif') && f.w.includes(400) && Math.random() < 0.5 ? '#pairBody' : '#pairHead';
        const inp = $(field); if (inp) { inp.value = pair; $('#pairGo').click(); }
      }, 400);
    }
  };
  filter();
}

// ======================= 4. Type scale generator =======================
const RATIOS = [['1.067', 'Minor second'], ['1.125', 'Major second'], ['1.2', 'Minor third'], ['1.25', 'Major third'], ['1.333', 'Perfect fourth'], ['1.414', 'Augmented fourth'], ['1.5', 'Perfect fifth'], ['1.618', 'Golden ratio']];
const STEPS = [['h1', 5], ['h2', 4], ['h3', 3], ['h4', 2], ['h5', 1], ['body', 0], ['small', -1]];

async function typeScale(body) {
  const cat = (await catalogue()).filter(browserLoadable);
  body.innerHTML = `
    <div class="panel scale-controls">
      <label>Base size (px) <input id="tsBase" type="number" min="10" max="32" value="16"></label>
      <label>Scale <select id="tsRatio">${RATIOS.map(([v, n]) => `<option value="${v}" ${v === '1.25' ? 'selected' : ''}>${v} · ${n}</option>`).join('')}</select></label>
      <label>Heading font <input id="tsHead" list="tsNames" value="Playfair Display"></label>
      <label>Body font <input id="tsBody" list="tsNames" value="Inter"></label>
      <label>Units <select id="tsUnit"><option value="rem">rem</option><option value="px">px</option><option value="clamp">Fluid (clamp)</option></select></label>
      <label>Line height (body) <input id="tsLh" type="number" min="1" max="2.2" step="0.05" value="1.6"></label>
      <datalist id="tsNames">${cat.slice(0, 1500).map(f => `<option value="${esc(f.f)}">`).join('')}</datalist>
    </div>
    <div class="scale-out">
      <div class="scale-preview" id="tsPreview"></div>
      <div><div class="row-between"><strong>CSS</strong><button class="btn btn-sm btn-ghost" id="tsCopy" type="button">Copy CSS</button></div>
      <pre class="css-box" id="tsCode"></pre></div>
    </div>`;
  const draw = () => {
    const base = Math.min(32, Math.max(10, +$('#tsBase').value || 16)), r = +$('#tsRatio').value, unit = $('#tsUnit').value, lh = +$('#tsLh').value || 1.6;
    const find = v => cat.find(f => f.f.toLowerCase() === v.trim().toLowerCase());
    const h = find($('#tsHead').value) || find('Playfair Display'), b = find($('#tsBody').value) || find('Inter');
    ensureDisplayFonts([h.f, b.f]);
    const hw = nearest(h.w, 700), bw = nearest(b.w, 400);
    const size = s => base * r ** s;
    const fmt = s => {
      const px = size(s);
      if (unit === 'px') return `${px.toFixed(1)}px`;
      if (unit === 'rem') return `${(px / 16).toFixed(3)}rem`;
      const min = Math.max(base, px * 0.75); // shrinks large headings on small screens
      return s <= 0 ? `${(px / 16).toFixed(3)}rem` : `clamp(${(min / 16).toFixed(3)}rem, ${(min / 16 * 0.6).toFixed(3)}rem + ${((px - min * 0.6) / 12).toFixed(2)}vw, ${(px / 16).toFixed(3)}rem)`;
    };
    $('#tsPreview').innerHTML = STEPS.map(([tag, s]) => {
      const isHead = tag.startsWith('h');
      return `<div class="ts-row"><span class="ts-label">${tag} · ${size(s).toFixed(1)}px</span>
        <div style="font-family:${esc(stack(isHead ? h : b))};font-weight:${isHead ? hw : bw};font-size:${size(s)}px;line-height:${isHead ? 1.15 : lh}">${tag === 'body' ? 'Body text sets the rhythm of the page. Keep lines between 45 and 75 characters.' : tag === 'small' ? 'Captions, labels and legal text' : 'Typography in harmony'}</div></div>`;
    }).join('');
    $('#tsCode').textContent = `${combinedCss([{ f: h, w: hw }, { f: b, w: bw }])}:root {
${STEPS.map(([tag, s]) => `  --fs-${tag}: ${fmt(s)};`).join('\n')}
  --font-heading: ${stack(h)};
  --font-body: ${stack(b)};
}

body { font-family: var(--font-body); font-size: var(--fs-body); font-weight: ${bw}; line-height: ${lh}; }
h1, h2, h3, h4, h5 { font-family: var(--font-heading); font-weight: ${hw}; line-height: 1.15; }
${STEPS.filter(([t]) => t.startsWith('h')).map(([t]) => `${t} { font-size: var(--fs-${t}); }`).join('\n')}
small { font-size: var(--fs-small); }`;
  };
  body.oninput = draw; body.onchange = draw;
  body.onclick = e => { if (e.target.id === 'tsCopy') copy($('#tsCode').textContent, 'CSS'); };
  draw();
}

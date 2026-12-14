// FontLens content script. Injected on demand (activeTab), never on its own. It reads fonts the
// page uses, runs the hover inspector and the area picker, and shows results in a panel.
(() => {
  if (window.__fontlens) return;

  const GENERIC = new Set(['serif', 'sans-serif', 'monospace', 'cursive', 'fantasy', 'system-ui', 'ui-serif',
    'ui-sans-serif', 'ui-monospace', 'ui-rounded', 'emoji', 'math', 'fangsong', '-apple-system', 'blinkmacsystemfont']);
  const WEIGHTS = { 100: 'Thin', 200: 'ExtraLight', 300: 'Light', 400: 'Regular', 500: 'Medium', 600: 'SemiBold', 700: 'Bold', 800: 'ExtraBold', 900: 'Black' };
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // ---------- which font in a stack is actually drawing the text ----------
  function splitStack(stack) {
    const out = []; let cur = ''; let q = null;
    for (const ch of stack) {
      if (q) { if (ch === q) q = null; else cur += ch; continue; }
      if (ch === '"' || ch === "'") { q = ch; continue; }
      if (ch === ',') { out.push(cur.trim()); cur = ''; continue; }
      cur += ch;
    }
    if (cur.trim()) out.push(cur.trim());
    return out.filter(Boolean);
  }
  const canvas = document.createElement('canvas').getContext('2d');
  const availCache = new Map();
  function installed(fam) {
    if (availCache.has(fam)) return availCache.get(fam);
    const probe = 'mmmmmmmmmmlli1WQ@#&g';
    let ok = false;
    for (const base of ['monospace', 'serif', 'sans-serif']) {
      canvas.font = `72px ${base}`; const w0 = canvas.measureText(probe).width;
      canvas.font = `72px "${fam}", ${base}`; const w1 = canvas.measureText(probe).width;
      if (Math.abs(w0 - w1) > 0.5) { ok = true; break; }
    }
    availCache.set(fam, ok);
    return ok;
  }
  const webfontLoaded = fam => {
    for (const f of document.fonts) if (f.status === 'loaded' && f.family.replace(/^["']|["']$/g, '').toLowerCase() === fam.toLowerCase()) return true;
    return false;
  };
  function rendered(stack) {
    for (const fam of splitStack(stack)) {
      if (GENERIC.has(fam.toLowerCase())) return { family: fam, kind: 'generic' };
      if (webfontLoaded(fam)) return { family: fam, kind: 'web font' };
      if (installed(fam)) return { family: fam, kind: 'installed' };
    }
    return { family: 'serif', kind: 'generic' };
  }

  function fontInfo(el) {
    const cs = getComputedStyle(el);
    const r = rendered(cs.fontFamily);
    const w = Number(cs.fontWeight) || 400;
    return {
      family: r.family, kind: r.kind, stack: cs.fontFamily, weight: w, weightName: WEIGHTS[Math.round(w / 100) * 100] || '',
      style: cs.fontStyle, size: cs.fontSize, lineHeight: cs.lineHeight, letterSpacing: cs.letterSpacing,
      color: cs.color, transform: cs.textTransform,
      css: `font-family: ${cs.fontFamily};\nfont-weight: ${cs.fontWeight};\nfont-style: ${cs.fontStyle};\nfont-size: ${cs.fontSize};\nline-height: ${cs.lineHeight};${cs.letterSpacing !== 'normal' ? `\nletter-spacing: ${cs.letterSpacing};` : ''}`,
    };
  }

  // ---------- fonts used on the page ----------
  function pageFonts() {
    const tally = new Map();
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    let n = 0;
    while (walker.nextNode() && n < 8000) {
      const t = walker.currentNode; const text = t.nodeValue.trim();
      const el = t.parentElement;
      if (!text || !el || ['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE'].includes(el.tagName)) continue;
      const rect = el.getBoundingClientRect();
      if (!rect.width || !rect.height) continue;
      n++;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden' || cs.display === 'none') continue;
      const r = rendered(cs.fontFamily);
      const key = `${r.family}|${cs.fontWeight}|${cs.fontStyle}`;
      const e = tally.get(key) || { family: r.family, kind: r.kind, stack: cs.fontFamily, weight: Number(cs.fontWeight), style: cs.fontStyle, chars: 0, sizes: new Set(), sample: '' };
      e.chars += text.length;
      e.sizes.add(Math.round(parseFloat(cs.fontSize)));
      if (text.length > e.sample.length && text.length < 90) e.sample = text;
      tally.set(key, e);
    }
    const total = [...tally.values()].reduce((a, b) => a + b.chars, 0) || 1;
    return [...tally.values()].sort((a, b) => b.chars - a.chars).slice(0, 30).map(e => ({
      ...e, sizes: [...e.sizes].sort((a, b) => a - b), share: e.chars / total,
      weightName: WEIGHTS[Math.round(e.weight / 100) * 100] || '',
    }));
  }

  // ---------- shared UI: a panel in a shadow root, so page styles can't touch it ----------
  const host = document.createElement('div');
  host.setAttribute('data-fontlens', '');
  host.style.cssText = 'all: initial; position: fixed; z-index: 2147483647; top: 0; left: 0; width: 0; height: 0;';
  const root = host.attachShadow({ mode: 'closed' });
  root.innerHTML = `<style>
    * { box-sizing: border-box; }
    .panel { position: fixed; top: 16px; right: 16px; width: 340px; max-height: calc(100vh - 32px); overflow: auto; background: #fff; color: #15142b;
      border-radius: 14px; box-shadow: 0 18px 50px rgba(20, 18, 50, .28); font: 14px/1.45 system-ui, -apple-system, 'Segoe UI', sans-serif; }
    .head { display: flex; align-items: center; gap: 8px; padding: 12px 14px; border-bottom: 1px solid #ececf3; position: sticky; top: 0; background: #fff; }
    .mark { width: 22px; height: 22px; border-radius: 6px; background: #4338ca; color: #fff; font: 700 11px Georgia, serif; display: grid; place-items: center; }
    .title { font-weight: 700; flex: 1; }
    .x { border: 0; background: none; font-size: 20px; line-height: 1; cursor: pointer; color: #6b6b80; padding: 2px 6px; }
    .body { padding: 12px 14px 14px; }
    .muted { color: #6b6b80; font-size: 12.5px; }
    .err { color: #b42318; }
    .m { border: 1px solid #ececf3; border-radius: 10px; padding: 10px; margin-top: 10px; }
    .m-top { display: flex; justify-content: space-between; gap: 8px; align-items: baseline; }
    .fam { font-weight: 700; }
    .pct { font-variant-numeric: tabular-nums; color: #4338ca; font-weight: 700; }
    .spec { display: block; max-width: 100%; margin: 8px 0 4px; }
    .row { display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }
    a, button.b { font: 600 12.5px system-ui, sans-serif; border-radius: 8px; padding: 6px 10px; border: 1px solid #d9d9e6; background: #fff; color: #15142b; text-decoration: none; cursor: pointer; }
    button.p { background: #4338ca; color: #fff; border-color: #4338ca; }
    dl { display: grid; grid-template-columns: auto 1fr; gap: 4px 12px; margin: 6px 0 0; }
    dt { color: #6b6b80; } dd { margin: 0; overflow-wrap: anywhere; }
    .sw { display: inline-block; width: 12px; height: 12px; border-radius: 3px; vertical-align: -1px; border: 1px solid #0002; margin-right: 4px; }
    .spin { width: 16px; height: 16px; border: 2px solid #d9d9e6; border-top-color: #4338ca; border-radius: 50%; animation: s .8s linear infinite; display: inline-block; vertical-align: -3px; margin-right: 6px; }
    @keyframes s { to { transform: rotate(360deg); } }
    .tip { position: fixed; pointer-events: none; background: #15142b; color: #fff; border-radius: 8px; padding: 8px 10px; font: 12.5px/1.45 system-ui, sans-serif; max-width: 320px; box-shadow: 0 8px 24px #0004; }
    .tip b { font-size: 13.5px; } .tip .k { color: #a5a3c8; }
    .box { position: fixed; pointer-events: none; outline: 2px solid #6d5efc; background: #6d5efc14; border-radius: 2px; }
    .veil { position: fixed; inset: 0; cursor: crosshair; background: #15142b22; }
    .sel { position: fixed; border: 2px solid #6d5efc; background: #6d5efc22; pointer-events: none; }
    .hint { position: fixed; top: 14px; left: 50%; transform: translateX(-50%); background: #15142b; color: #fff; padding: 8px 14px; border-radius: 999px; font: 600 13px system-ui, sans-serif; pointer-events: none; }
    .toast { position: fixed; bottom: 20px; left: 50%; transform: translateX(-50%); background: #15142b; color: #fff; padding: 8px 14px; border-radius: 999px; font: 600 13px system-ui, sans-serif; }
  </style><div id="ui"></div>`;
  const ui = root.getElementById('ui');
  const mount = () => { if (!host.isConnected) document.documentElement.append(host); };
  const node = html => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstElementChild; };
  function toast(msg) {
    mount();
    const t = node(`<div class="toast">${esc(msg)}</div>`);
    ui.append(t); setTimeout(() => t.remove(), 2200);
  }
  const copy = (text, what) => navigator.clipboard.writeText(text).then(() => toast(`${what} copied`), () => toast('Copy failed'));

  let panel = null;
  function showPanel(data) {
    mount();
    panel?.remove();
    panel = node(`<div class="panel" role="dialog" aria-label="FontLens"><div class="head"><span class="mark">Aa</span>
      <span class="title">${esc(data.title || 'FontLens')}</span><button class="x" aria-label="Close">×</button></div><div class="body"></div></div>`);
    panel.querySelector('.x').onclick = () => { panel.remove(); panel = null; };
    const body = panel.querySelector('.body');
    if (data.state === 'loading') body.innerHTML = `<p><span class="spin"></span>${esc(data.message || 'Identifying…')}</p>`;
    else if (data.state === 'error') body.innerHTML = `<p class="err">${esc(data.message)}</p>${data.link ? `<div class="row"><a href="${esc(data.link.href)}" target="_blank" rel="noopener">${esc(data.link.label)}</a></div>` : ''}`;
    else if (data.state === 'info') body.innerHTML = infoHtml(data.info, data.text);
    else if (data.state === 'results') body.innerHTML = resultsHtml(data);
    body.addEventListener('click', e => {
      const b = e.target.closest('[data-copy]');
      if (b) copy(b.dataset.copy, b.dataset.what || 'CSS');
      if (e.target.closest('[data-identify]')) chrome.runtime.sendMessage({ type: 'identify-selection' });
    });
    ui.append(panel);
  }

  function infoHtml(f, text) {
    return `<p class="muted">From the page's CSS for ${text ? `“${esc(text.slice(0, 60))}${text.length > 60 ? '…' : ''}”` : 'this text'}:</p>
      <dl><dt>Font</dt><dd><b>${esc(f.family)}</b> <span class="muted">(${esc(f.kind)})</span></dd>
      <dt>Weight</dt><dd>${f.weight} ${esc(f.weightName)}${f.style !== 'normal' ? ` · ${esc(f.style)}` : ''}</dd>
      <dt>Size</dt><dd>${esc(f.size)} / ${esc(f.lineHeight)}</dd>
      ${f.letterSpacing !== 'normal' ? `<dt>Tracking</dt><dd>${esc(f.letterSpacing)}</dd>` : ''}
      <dt>Colour</dt><dd><span class="sw" style="background:${esc(f.color)}"></span>${esc(f.color)}</dd>
      <dt>Stack</dt><dd class="muted">${esc(f.stack)}</dd></dl>
      <div class="row"><button class="b" data-copy="${esc(f.css)}">Copy CSS</button>
      <button class="b p" data-identify>Match the pixels</button></div>
      <p class="muted">“Match the pixels” compares the text as drawn against FontLens's catalogue, useful when the CSS name is a renamed or self-hosted font.</p>`;
  }

  function resultsHtml(d) {
    if (!d.matches.length) return '<p>No matches.</p>';
    return `${d.text ? `<p class="muted">Text: “${esc(d.text.slice(0, 80))}”</p>` : ''}
      ${d.lowConfidence ? '<p class="muted">No font is a close match. Try a tighter selection around one line of text.</p>' : ''}
      ${d.matches.map(m => `<div class="m"><div class="m-top"><span class="fam">${esc(m.family)} <span class="muted">${esc(m.style)}</span></span><span class="pct">${m.pct}%</span></div>
        ${m.specimen ? `<img class="spec" src="${m.specimen}" alt="${esc(m.family)} specimen">` : ''}
        <div class="muted">${esc(m.licence)} · ${esc(m.sourceLabel || '')}</div>
        <div class="row">${m.url ? `<a href="${esc(m.url)}" target="_blank" rel="noopener">Get the font</a>` : ''}
        <button class="b" data-copy="${esc(m.css)}">Copy CSS</button></div></div>`).join('')}
      <div class="row"><a href="${esc(d.openUrl)}" target="_blank" rel="noopener">Open in FontLens</a>
      <a href="${esc(d.createUrl)}" target="_blank" rel="noopener">Create a font in this style</a></div>`;
  }

  // ---------- hover inspector ----------
  let inspecting = null;
  function startInspect() {
    if (inspecting) return stopInspect();
    mount();
    const box = node('<div class="box"></div>'); const tip = node('<div class="tip"></div>');
    const hint = node('<div class="hint">Hover over text · click to copy its CSS · Esc to stop</div>');
    ui.append(box, tip, hint);
    let last = null, raf = 0;
    const textEl = (x, y) => {
      let el = document.elementFromPoint(x, y);
      while (el && el !== document.body && ![...el.childNodes].some(c => c.nodeType === 3 && c.nodeValue.trim())) el = el.parentElement;
      return el && el !== document.body && el !== document.documentElement ? el : null;
    };
    const move = e => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const el = textEl(e.clientX, e.clientY);
        if (!el) { box.style.display = tip.style.display = 'none'; last = null; return; }
        const r = el.getBoundingClientRect();
        Object.assign(box.style, { display: 'block', left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px` });
        if (el !== last) {
          const f = fontInfo(el); last = el;
          tip.innerHTML = `<b>${esc(f.family)}</b> <span class="k">${esc(f.kind)}</span><br>${f.weight} ${esc(f.weightName)}${f.style !== 'normal' ? ` ${esc(f.style)}` : ''} · ${esc(f.size)} / ${esc(f.lineHeight)}<br><span class="sw" style="background:${esc(f.color)}"></span>${esc(f.color)}`;
        }
        tip.style.display = 'block';
        const tx = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8), ty = e.clientY + 18 + tip.offsetHeight > innerHeight ? e.clientY - tip.offsetHeight - 10 : e.clientY + 18;
        Object.assign(tip.style, { left: `${tx}px`, top: `${ty}px` });
      });
    };
    const click = e => {
      const el = textEl(e.clientX, e.clientY);
      if (!el) return;
      e.preventDefault(); e.stopPropagation();
      const f = fontInfo(el);
      copy(f.css, `${f.family} CSS`);
    };
    const key = e => { if (e.key === 'Escape') stopInspect(); };
    addEventListener('mousemove', move, true); addEventListener('click', click, true); addEventListener('keydown', key, true);
    inspecting = () => {
      removeEventListener('mousemove', move, true); removeEventListener('click', click, true); removeEventListener('keydown', key, true);
      box.remove(); tip.remove(); hint.remove();
    };
  }
  function stopInspect() { inspecting?.(); inspecting = null; }

  // ---------- area picker ----------
  function pickRegion() {
    stopInspect();
    mount();
    return new Promise(resolve => {
      const veil = node('<div class="veil"></div>'); const sel = node('<div class="sel"></div>');
      const hint = node('<div class="hint">Drag around one line of text · Esc to cancel</div>');
      ui.append(veil, sel, hint);
      sel.style.display = 'none';
      let start = null;
      const done = rect => { veil.remove(); sel.remove(); hint.remove(); removeEventListener('keydown', key, true); resolve(rect); };
      const key = e => { if (e.key === 'Escape') done(null); };
      addEventListener('keydown', key, true);
      veil.addEventListener('mousedown', e => { start = [e.clientX, e.clientY]; e.preventDefault(); });
      veil.addEventListener('mousemove', e => {
        if (!start) return;
        const [x0, y0] = start;
        Object.assign(sel.style, { display: 'block', left: `${Math.min(x0, e.clientX)}px`, top: `${Math.min(y0, e.clientY)}px`, width: `${Math.abs(e.clientX - x0)}px`, height: `${Math.abs(e.clientY - y0)}px` });
      });
      veil.addEventListener('mouseup', e => {
        if (!start) return;
        const [x0, y0] = start;
        const r = { x: Math.min(x0, e.clientX), y: Math.min(y0, e.clientY), w: Math.abs(e.clientX - x0), h: Math.abs(e.clientY - y0) };
        done(r.w >= 8 && r.h >= 6 ? r : null);
      });
    }).then(async rect => {
      // let the overlay disappear from the screen before the screenshot is taken
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      return rect && { ...rect, dpr: devicePixelRatio, vw: innerWidth };
    });
  }

  function selectionInfo() {
    const s = getSelection();
    if (!s || s.isCollapsed || !s.rangeCount) return null;
    const range = s.getRangeAt(0);
    let el = range.commonAncestorContainer;
    if (el.nodeType !== 1) el = el.parentElement;
    const r = range.getBoundingClientRect();
    return { info: fontInfo(el), text: s.toString().trim(), rect: { x: r.left, y: r.top, w: r.width, h: r.height, dpr: devicePixelRatio, vw: innerWidth } };
  }

  function imageRect(src) {
    const img = [...document.images].find(i => i.currentSrc === src || i.src === src);
    if (!img) return null;
    const r = img.getBoundingClientRect();
    const vis = { x: Math.max(0, r.left), y: Math.max(0, r.top), w: Math.min(innerWidth, r.right) - Math.max(0, r.left), h: Math.min(innerHeight, r.bottom) - Math.max(0, r.top) };
    return vis.w > 8 && vis.h > 8 ? { ...vis, dpr: devicePixelRatio, vw: innerWidth } : null;
  }

  window.__fontlens = { pageFonts, fontInfo, showPanel, startInspect, stopInspect, pickRegion, selectionInfo, imageRect };
})();

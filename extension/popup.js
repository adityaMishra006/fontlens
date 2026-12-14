const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

// ?tab=<id> lets the popup be opened as a page (for testing); normally it's the active tab
const forced = +new URLSearchParams(location.search).get('tab');
const tab = forced ? await chrome.tabs.get(forced) : (await chrome.tabs.query({ active: true, currentWindow: true }))[0];

$('#pick').onclick = () => { chrome.runtime.sendMessage({ type: 'pick-region', tabId: tab.id }); window.close(); };
$('#inspect').onclick = () => { chrome.runtime.sendMessage({ type: 'inspect', tabId: tab.id }); window.close(); };

async function listFonts() {
  const list = $('#fonts');
  try {
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ['content/content.js'] });
    const [{ result }] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => window.__fontlens.pageFonts() });
    if (!result.length) { list.innerHTML = '<li class="muted">No visible text on this page.</li>'; return; }
    list.innerHTML = result.map(f => `<li>
      <div class="f-top"><b>${esc(f.family)}</b><span class="share">${Math.max(1, Math.round(f.share * 100))}%</span></div>
      <div class="muted small">${f.weight} ${esc(f.weightName)}${f.style !== 'normal' ? ` ${esc(f.style)}` : ''} · ${esc(f.kind)} · ${f.sizes.slice(0, 4).join(', ')}${f.sizes.length > 4 ? '…' : ''} px</div>
      ${f.sample ? `<div class="sample small">“${esc(f.sample)}”</div>` : ''}
      <button class="copy small" data-css="${esc(`font-family: ${f.stack};\nfont-weight: ${f.weight};${f.style !== 'normal' ? `\nfont-style: ${f.style};` : ''}`)}">Copy CSS</button>
    </li>`).join('');
    list.onclick = e => {
      const b = e.target.closest('[data-css]');
      if (b) navigator.clipboard.writeText(b.dataset.css).then(() => { b.textContent = 'Copied'; setTimeout(() => { b.textContent = 'Copy CSS'; }, 1200); });
    };
  } catch {
    list.innerHTML = '<li class="muted">FontLens can\'t read this page (browser pages and the web store are off limits). Try it on a website.</li>';
    $('#pick').disabled = $('#inspect').disabled = true;
  }
}

async function status() {
  const s = await chrome.runtime.sendMessage({ type: 'status' });
  $('#status').innerHTML = s.online
    ? `${s.user ? `Signed in as ${esc(s.user.email)}` : 'Not signed in: 30 free identifications a day.'} <a href="${esc(s.server)}/#/${s.user ? 'history' : 'detect'}" target="_blank">Open FontLens</a>`
    : `Can't reach FontLens at ${esc(s.server)}. <a href="options.html" target="_blank">Settings</a>`;
}

listFonts();
status();

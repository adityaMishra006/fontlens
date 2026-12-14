import { DEFAULT_SERVER, getServer } from './config.js';

const $ = s => document.querySelector(s);
$('#server').value = await getServer();

function originPattern(url) {
  const u = new URL(url);
  return `${u.protocol}//${u.hostname}/*`;
}

$('#form').addEventListener('submit', async e => {
  e.preventDefault();
  const url = $('#server').value.trim().replace(/\/+$/, '') || DEFAULT_SERVER;
  let pattern;
  try { pattern = originPattern(url); } catch { $('#msg').textContent = 'Enter a full address, like https://fonts.example.com'; return; }
  const granted = await chrome.permissions.request({ origins: [pattern] }).catch(() => false);
  if (!granted && !/^http:\/\/(localhost|127\.0\.0\.1):8000/.test(url)) {
    $('#msg').textContent = 'FontLens needs permission to talk to that server. Save again and allow it.';
    return;
  }
  await chrome.storage.sync.set({ server: url });
  $('#msg').textContent = 'Saved.';
});

$('#test').addEventListener('click', async () => {
  const s = await chrome.runtime.sendMessage({ type: 'status' });
  $('#msg').textContent = s.online ? `Connected to ${s.server}${s.user ? ` · signed in as ${s.user.email}` : ' · not signed in'}.` : s.error;
});

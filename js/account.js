// Sign-in dialog, the account dashboard (profile, API keys, collections, team,
// batch jobs, data) and the admin console. All of it needs the backend.
import { server, api, connect, has } from './server.js';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
let ctx; // { toast, esc, setUser, onDone }
const esc = s => ctx.esc(s);
const toast = m => ctx.toast(m);
const date = d => (d ? new Date(d).toLocaleDateString() : '-');

export function initAccount(c) {
  ctx = c;
  wireAuthDialog();
  $('#logoutBtn').addEventListener('click', async () => {
    await api('/api/auth/logout', { method: 'POST' }).catch(() => {});
    ctx.setUser(null);
    toast('Logged out');
    location.hash = '#/';
  });
  // Google sign-in returns with #/account?google=ok or ?error=...
  const q = new URLSearchParams(location.hash.split('?')[1] || '');
  if (q.get('error')) setTimeout(() => toast(q.get('error')), 300);
}

// ---------- auth dialog ----------
let authMode = 'login', authOpts = {};
export function openAuth(mode = 'login', opts = {}) {
  if (!server.online) return toast('Accounts need the FontLens server.');
  authOpts = opts;
  setMode(mode);
  $('#authError').hidden = true;
  $('#authPassword').value = '';
  $('#authDialog').showModal();
  (mode === 'reset' ? $('#authPassword') : $('#authEmail')).focus();
}
function setMode(mode) {
  authMode = mode;
  const titles = { login: 'Log in', signup: 'Create your free account', forgot: 'Reset your password', reset: 'Choose a new password' };
  const submit = { login: 'Log in', signup: 'Sign up', forgot: 'Email me a link', reset: 'Save password' };
  $('#authTitle').textContent = titles[mode];
  $('#authSubmit').textContent = submit[mode];
  $$('#authForm [data-for]').forEach(el => { el.hidden = !el.dataset.for.split(' ').includes(mode); });
  $('#authEmail').closest('.field').hidden = mode === 'reset';
  $('#googleBtn').hidden = !server.google || !['login', 'signup'].includes(mode);
  $$('#authForm [data-mode]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.mode === mode)));
  $('#authForm .tabs').hidden = !['login', 'signup'].includes(mode);
  $('#authPassword').autocomplete = mode === 'login' ? 'current-password' : 'new-password';
}
function wireAuthDialog() {
  $$('#authForm [data-mode]').forEach(b => b.addEventListener('click', () => setMode(b.dataset.mode)));
  $('#forgotBtn').addEventListener('click', () => setMode('forgot'));
  $('#authCancel').addEventListener('click', () => $('#authDialog').close());
  $('#authForm').addEventListener('submit', async e => {
    e.preventDefault();
    const err = $('#authError'), btn = $('#authSubmit');
    const email = $('#authEmail').value.trim(), password = $('#authPassword').value;
    err.hidden = true;
    if (authMode !== 'reset' && !/^\S+@\S+\.\S+$/.test(email)) { err.textContent = 'Enter a valid email address.'; err.hidden = false; return; }
    btn.disabled = true;
    try {
      if (authMode === 'login') {
        ctx.setUser((await api('/api/auth/login', { method: 'POST', json: { email, password } })).user);
        toast('Welcome back');
      } else if (authMode === 'signup') {
        ctx.setUser((await api('/api/auth/signup', { method: 'POST', json: { email, password, name: $('#authName').value.trim() } })).user);
        toast('Account created. Check your inbox to confirm your email.');
      } else if (authMode === 'forgot') {
        await api('/api/auth/forgot', { method: 'POST', json: { email } });
        toast('If that address has an account, a reset link is on its way.');
      } else if (authMode === 'reset') {
        ctx.setUser((await api('/api/auth/reset', { method: 'POST', json: { token: authOpts.token, password } })).user);
        toast('Password changed. Other devices have been signed out.');
      }
      $('#authDialog').close();
      const after = authOpts.after; authOpts = {};
      if (after) after(); else ctx.onDone();
    } catch (x) { err.textContent = x.message; err.hidden = false; }
    btn.disabled = false;
  });
}

// ---------- account dashboard ----------
const TABS = { profile: tabProfile, api: tabApi, collections: tabCollections, team: tabTeam, batch: tabBatch, data: tabData };
let pollTimer;

export async function renderAccount(tab) {
  clearTimeout(pollTimer);
  const body = $('#accountBody');
  if (!server.online) { body.innerHTML = '<p class="muted">Accounts need the FontLens server.</p>'; return; }
  if (!server.user) {
    $('#accountMeta').textContent = '';
    $('#logoutBtn').hidden = true;
    body.innerHTML = '<div class="empty"><p>Log in to see your account.</p><button class="btn btn-primary" type="button" id="acctLogin">Log in or sign up</button></div>';
    $('#acctLogin').onclick = () => openAuth('login');
    return;
  }
  const u = server.user;
  $('#logoutBtn').hidden = false;
  $('#accountMeta').innerHTML = `${esc(u.email)}${u.email_verified ? '' : ' · <span class="warn-inline">email not confirmed</span>'}`;
  tab = TABS[tab] ? tab : 'profile';
  $$('#accountTabs [data-tab]').forEach(b => {
    b.setAttribute('aria-selected', String(b.dataset.tab === tab));
    b.onclick = () => { location.hash = `#/account?tab=${b.dataset.tab}`; };
  });
  body.innerHTML = '<p class="muted">Loading…</p>';
  try { await TABS[tab](body); } catch (e) { body.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}
const refresh = () => renderAccount(new URLSearchParams(location.hash.split('?')[1] || '').get('tab'));

async function tabProfile(body) {
  const u = server.user;
  body.innerHTML = `
    ${u.email_verified ? '' : `<div class="card notice">Confirm your email to unlock API keys and team invites. <button class="btn btn-sm btn-ghost" id="resend" type="button">Resend the link</button></div>`}
    <form class="card form-grid" id="profileForm">
      <h3>Profile</h3>
      <label>Name <input name="name" value="${esc(u.name)}" maxlength="120"></label>
      <label>Country <input name="country" value="${esc(u.country || '')}" maxlength="2" placeholder="IN" pattern="[A-Za-z]{2}"></label>
      <label class="check"><input type="checkbox" name="training_consent" ${u.training_consent ? 'checked' : ''}> Let FontLens use my uploads to improve matching (off by default)</label>
      <div class="span2"><button class="btn btn-primary" type="submit">Save</button></div>
    </form>
    <form class="card form-grid" id="pwForm">
      <h3>${u.has_password ? 'Change password' : 'Set a password'}</h3>
      ${u.has_password ? '<label>Current password <input type="password" name="current_password" autocomplete="current-password" required></label>' : ''}
      <label>New password <input type="password" name="new_password" minlength="10" autocomplete="new-password" required></label>
      <div class="span2 row-gap"><button class="btn btn-primary" type="submit">Save password</button>
        <button class="btn btn-ghost" type="button" id="logoutAll">Sign out of all devices</button></div>
    </form>`;
  $('#resend')?.addEventListener('click', async () => { await api('/api/auth/resend-verification', { method: 'POST' }).then(() => toast('Link sent. Check your inbox.')).catch(e => toast(e.message)); });
  $('#profileForm').addEventListener('submit', async e => {
    e.preventDefault();
    const f = new FormData(e.target);
    const json = Object.fromEntries([...f.entries()].map(([k, v]) => [k, String(v).trim() || null]));
    json.name = json.name || '';
    json.training_consent = f.has('training_consent');
    if (json.country) json.country = json.country.toUpperCase();
    try { ctx.setUser((await api('/api/auth/me', { method: 'PATCH', json })).user); toast('Saved'); } catch (x) { toast(x.message); }
  });
  $('#pwForm').addEventListener('submit', async e => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target));
    try { await api('/api/auth/password', { method: 'POST', json: f }); e.target.reset(); toast('Password saved. Other devices were signed out.'); await connect(); } catch (x) { toast(x.message); }
  });
  $('#logoutAll').addEventListener('click', async () => {
    await api('/api/auth/logout-all', { method: 'POST' }).catch(() => {});
    ctx.setUser(null); location.hash = '#/'; toast('Signed out everywhere');
  });
}

async function tabApi(body) {
  const k = await api('/api/keys');
  const u = k.usage;
  const max = Math.max(1, ...k.daily.map(d => d.calls));
  body.innerHTML = `
    <div class="insp-summary">
      <div class="stat"><b>${u.today.toLocaleString()}</b><span>calls today</span></div>
      <div class="stat"><b>${u.remaining_today.toLocaleString()}</b><span>left today (fair use: ${u.daily_limit.toLocaleString()} a day)</span></div>
      <div class="stat"><b>${u.calls_this_month.toLocaleString()}</b><span>calls this month · always free</span></div>
    </div>
    ${k.daily.length ? `<div class="card"><h3>Calls per day</h3><div class="spark" role="img" aria-label="API calls per day">${k.daily.map(d => `<span title="${esc(d.date)}: ${d.calls}" style="height:${Math.max(4, d.calls / max * 100)}%"></span>`).join('')}</div></div>` : ''}
    <div class="card">
      <div class="row-between"><h3>API keys</h3>
        <form id="newKey" class="row-gap"><input name="name" placeholder="Key name" maxlength="60" aria-label="Key name"><button class="btn btn-primary btn-sm" type="submit">Create key</button></form></div>
      <div id="newKeyOut"></div>
      ${k.keys.length ? `<div class="table-scroll"><table class="compare"><thead><tr><th>Name</th><th>Key</th><th>Created</th><th>Last used</th><th></th></tr></thead><tbody>
        ${k.keys.map(x => `<tr${x.revoked_at ? ' class="muted"' : ''}><td>${esc(x.name)}</td><td><code>${esc(x.prefix)}…</code></td><td>${date(x.created_at)}</td><td>${x.revoked_at ? 'Revoked' : date(x.last_used_at)}</td>
          <td>${x.revoked_at ? '' : `<button class="btn btn-sm btn-ghost" data-rotate="${x.id}" type="button">Rotate</button> <button class="btn btn-sm btn-ghost" data-revoke="${x.id}" type="button">Revoke</button>`}</td></tr>`).join('')}
      </tbody></table></div>` : '<p class="muted">No keys yet.</p>'}
    </div>
    <div class="card"><h3>Webhook signing secret</h3>
      <p class="muted small">Batch-job webhooks carry <code>X-FontLens-Signature: t=…,v1=…</code>, an HMAC-SHA256 of <code>{t}.{body}</code> with this secret.</p>
      <p><code id="whSecret">${k.webhook_secret ? esc(k.webhook_secret) : 'Not created yet'}</code> <button class="btn btn-sm btn-ghost" id="whNew" type="button">${k.webhook_secret ? 'Rotate' : 'Create'}</button></p>
    </div>
    <p class="muted small">Reference: <a href="#/api">API guide</a> · <a href="/api/docs" target="_blank" rel="noopener">OpenAPI docs</a></p>`;
  const showKey = (x, verb) => {
    $('#newKeyOut').innerHTML = `<div class="notice card"><p><strong>${verb}.</strong> Copy it now: it won't be shown again.</p><p><code>${esc(x.key)}</code> <button class="btn btn-sm btn-ghost" id="copyKey" type="button">Copy</button></p></div>`;
    $('#copyKey').onclick = () => navigator.clipboard.writeText(x.key).then(() => toast('Key copied'));
  };
  $('#newKey').addEventListener('submit', async e => {
    e.preventDefault();
    try { const x = await api('/api/keys', { method: 'POST', json: { name: e.target.name.value } }); await tabApi(body); showKey(x, 'Key created'); } catch (x) { toast(x.message); }
  });
  body.onclick = async e => {
    const rot = e.target.dataset.rotate, rev = e.target.dataset.revoke;
    if (rot && confirm('Rotate this key? The old one stops working immediately.')) {
      try { const x = await api(`/api/keys/${rot}/rotate`, { method: 'POST' }); await tabApi(body); showKey(x, 'New key created'); } catch (x) { toast(x.message); }
    }
    if (rev && confirm('Revoke this key? Apps using it stop working immediately.')) {
      await api(`/api/keys/${rev}`, { method: 'DELETE' }).then(() => toast('Key revoked')).catch(x => toast(x.message));
      tabApi(body);
    }
  };
  $('#whNew').addEventListener('click', async () => {
    try { $('#whSecret').textContent = (await api('/api/keys/webhook-secret', { method: 'POST' })).webhook_secret; toast('Webhook secret updated'); } catch (x) { toast(x.message); }
  });
}

async function tabCollections(body) {
  const { collections } = await api('/api/collections');
  body.innerHTML = `
    <form id="newCol" class="row-gap card"><input name="name" placeholder="New collection name" maxlength="120" required aria-label="Collection name"><button class="btn btn-primary btn-sm" type="submit">Create</button></form>
    ${collections.length ? collections.map(c => `<div class="card">
      <div class="row-between"><h3>${esc(c.name)} ${c.workspace_id ? '<span class="tag">Team</span>' : ''}</h3>
        <button class="btn btn-sm btn-ghost" data-delcol="${c.id}" type="button">Delete</button></div>
      ${c.items.length ? `<ul class="col-items">${c.items.map(i => `<li><span>${esc(i.family)}</span> ${i.font ? `<span class="tag ${i.font.is_free ? 'free' : 'paid'}">${esc(i.font.licence)}</span> <a href="${esc(i.font.source_url)}" target="_blank" rel="noopener">${esc(i.font.source_label)} ↗</a>` : ''}
        <button class="link-btn" data-col="${c.id}" data-fam="${esc(i.family)}" type="button">Remove</button></li>`).join('')}</ul>` : '<p class="muted small">Empty. Use "Save to collection" on a result.</p>'}
    </div>`).join('') : '<p class="muted">No collections yet.</p>'}`;
  $('#newCol').addEventListener('submit', async e => {
    e.preventDefault();
    await api('/api/collections', { method: 'POST', json: { name: e.target.name.value } }).catch(x => toast(x.message));
    tabCollections(body);
  });
  body.onclick = async e => {
    const d = e.target.dataset;
    if (d.delcol && confirm('Delete this collection?')) { await api(`/api/collections/${d.delcol}`, { method: 'DELETE' }).catch(x => toast(x.message)); tabCollections(body); }
    if (d.col) { await api(`/api/collections/${d.col}/items/${encodeURIComponent(d.fam)}`, { method: 'DELETE' }).catch(x => toast(x.message)); tabCollections(body); }
  };
}

async function tabTeam(body) {
  const { workspaces } = await api('/api/workspaces');
  const canCreate = has('workspaces');
  body.innerHTML = `
    ${canCreate ? `<form id="newWs" class="row-gap card"><input name="name" placeholder="Workspace name, e.g. Acme brand team" maxlength="120" required aria-label="Workspace name"><button class="btn btn-primary btn-sm" type="submit">Create workspace</button></form>`
      : ''}
    ${workspaces.map(w => {
      const admin = w.role !== 'member';
      return `<div class="card" data-ws="${w.id}">
        <div class="row-between"><h3>${esc(w.name)} <span class="tag">${esc(w.role)}</span></h3>
          ${w.role === 'owner' ? `<button class="btn btn-sm btn-ghost" data-delws type="button">Delete workspace</button>` : ''}</div>
        <h4>Members</h4>
        <ul class="col-items">${w.members.map(m => `<li><span>${esc(m.name || m.email)}</span> <span class="muted small">${esc(m.email)}</span> <span class="tag">${esc(m.role)}</span>
          ${admin && m.role !== 'owner' ? `<select data-role="${m.user_id}" aria-label="Role for ${esc(m.email)}"><option ${m.role === 'member' ? 'selected' : ''}>member</option><option ${m.role === 'admin' ? 'selected' : ''}>admin</option></select>
            <button class="link-btn" data-rm="${m.user_id}" type="button">Remove</button>` : ''}</li>`).join('')}
          ${w.invites.map(i => `<li><span class="muted">${esc(i.email)}</span> <span class="tag">invited · ${esc(i.role)}</span> <button class="link-btn" data-uninvite="${i.id}" type="button">Cancel</button></li>`).join('')}</ul>
        ${admin ? `<form class="row-gap" data-invite><input type="email" name="email" placeholder="colleague@company.com" required aria-label="Email to invite">
          <select name="role" aria-label="Role"><option>member</option><option>admin</option></select><button class="btn btn-sm btn-primary" type="submit">Invite</button></form>
        <h4>Approved brand fonts</h4>
        <p class="muted small">Batch jobs in this workspace flag any text that isn't set in one of these.</p>
        <form class="row-gap" data-approved><input name="fonts" value="${esc((w.approved_fonts || []).join(', '))}" placeholder="Inter, Playfair Display" aria-label="Approved fonts, comma separated"><button class="btn btn-sm btn-ghost" type="submit">Save</button></form>` : `<p class="muted small">Approved fonts: ${esc((w.approved_fonts || []).join(', ') || 'none set')}</p>`}
      </div>`;
    }).join('') || (canCreate ? '<p class="muted">No workspaces yet.</p>' : '')}`;
  $('#newWs')?.addEventListener('submit', async e => {
    e.preventDefault();
    await api('/api/workspaces', { method: 'POST', json: { name: e.target.name.value } }).then(() => toast('Workspace created')).catch(x => toast(x.message));
    tabTeam(body);
  });
  body.onsubmit = async e => {
    const card = e.target.closest('[data-ws]'); if (!card) return;
    e.preventDefault();
    const ws = card.dataset.ws;
    if (e.target.matches('[data-invite]')) {
      await api(`/api/workspaces/${ws}/invites`, { method: 'POST', json: { email: e.target.email.value, role: e.target.role.value } })
        .then(() => toast('Invite sent')).catch(x => toast(x.message));
    } else if (e.target.matches('[data-approved]')) {
      const fonts = e.target.fonts.value.split(',').map(s => s.trim()).filter(Boolean);
      await api(`/api/workspaces/${ws}`, { method: 'PATCH', json: { name: card.querySelector('h3').firstChild.textContent.trim(), approved_fonts: fonts } })
        .then(() => toast('Approved fonts saved')).catch(x => toast(x.message));
    }
    tabTeam(body);
  };
  body.onclick = async e => {
    const card = e.target.closest('[data-ws]'); if (!card) return;
    const ws = card.dataset.ws, d = e.target.dataset;
    if ('delws' in d && confirm('Delete this workspace? Its shared history stays with the people who ran each detection.')) await api(`/api/workspaces/${ws}`, { method: 'DELETE' }).catch(x => toast(x.message));
    else if (d.rm && confirm('Remove this member?')) await api(`/api/workspaces/${ws}/members/${d.rm}`, { method: 'DELETE' }).catch(x => toast(x.message));
    else if (d.uninvite) await api(`/api/workspaces/${ws}/invites/${d.uninvite}`, { method: 'DELETE' }).catch(x => toast(x.message));
    else return;
    tabTeam(body);
  };
  body.onchange = async e => {
    const card = e.target.closest('[data-ws]'); const uid = e.target.dataset.role;
    if (!card || !uid) return;
    await api(`/api/workspaces/${card.dataset.ws}/members/${uid}`, { method: 'PATCH', json: { role: e.target.value } }).then(() => toast('Role updated')).catch(x => toast(x.message));
  };
}

async function tabBatch(body) {
  const [{ jobs }, { workspaces }] = await Promise.all([api('/api/batch'), api('/api/workspaces')]);
  body.innerHTML = `
    <form class="card form-grid" id="batchForm">
      <h3>New batch job</h3>
      <label class="span2">Images (PNG, JPG or WEBP, up to 100) <input type="file" name="files" accept="image/png,image/jpeg,image/webp" multiple required></label>
      <label>Workspace <select name="workspace_id"><option value="">None</option>${workspaces.map(w => `<option value="${w.id}">${esc(w.name)}</option>`).join('')}</select></label>
      <label>Approved fonts <span class="muted small">(for a brand audit)</span><input name="approved_fonts" placeholder="Inter, Playfair Display"></label>
      <label class="span2">Webhook URL <span class="muted small">(optional, called when the job finishes)</span><input type="url" name="webhook_url" placeholder="https://example.com/hooks/fontlens"></label>
      <p class="muted small span2">Text in each image is read automatically. Leave the approved fonts empty to just identify fonts.</p>
      <div class="span2"><button class="btn btn-primary" type="submit">Start batch</button></div>
    </form>
    <div class="card"><h3>Jobs</h3>
    ${jobs.length ? `<div class="table-scroll"><table class="compare"><thead><tr><th>Started</th><th>Status</th><th>Progress</th><th>Audit</th><th>Reports</th></tr></thead><tbody>
      ${jobs.map(j => `<tr><td>${new Date(j.created_at).toLocaleString()}</td><td>${esc(j.status)}</td><td>${j.completed} / ${j.total}</td><td>${j.approved_fonts?.length ? esc(j.approved_fonts.join(', ')) : '-'}</td>
        <td>${j.status === 'done' ? `<a href="/api/batch/${j.id}/report.csv">CSV</a> · <a href="/api/batch/${j.id}/report.pdf" target="_blank" rel="noopener">PDF</a> · <button class="link-btn" data-job="${j.id}" type="button">View</button>` : ''}</td></tr>`).join('')}
    </tbody></table></div>` : '<p class="muted">No batch jobs yet.</p>'}</div>
    <div id="jobDetail"></div>`;
  $('#batchForm').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = new FormData(e.target);
    if (!fd.get('webhook_url')) fd.delete('webhook_url');
    const btn = e.target.querySelector('button'); btn.disabled = true;
    try { const j = await api('/api/batch', { method: 'POST', form: fd }); toast(`Batch started: ${j.total} images`); tabBatch(body); } catch (x) { toast(x.message); btn.disabled = false; }
  });
  body.onclick = async e => {
    const id = e.target.dataset.job; if (!id) return;
    const j = await api(`/api/batch/${id}`);
    const label = { approved: 'On brand', 'off-brand': 'Off brand', unsure: 'Check by hand', 'no-text': 'No text found', 'no text': 'No text found' };
    $('#jobDetail').innerHTML = `<div class="card"><h3>Results</h3>
      ${j.audit_summary ? `<p>${Object.entries(j.audit_summary).map(([k, n]) => `<span class="tag">${esc(label[k] || k)}: ${n}</span>`).join(' ')}</p>` : ''}
      <div class="table-scroll"><table class="compare"><thead><tr><th>Image</th><th>Text</th><th>Top match</th><th>Confidence</th>${j.approved_fonts?.length ? '<th>Audit</th>' : ''}</tr></thead><tbody>
      ${j.results.flatMap(r => r.status !== 'done' ? [`<tr><td>${esc(r.name)}</td><td colspan="4" class="muted">${esc(r.error || r.status)}</td></tr>`]
        : r.regions.map(g => `<tr><td>${esc(r.name)}</td><td>${esc(g.text)}</td><td>${esc(g.matches[0]?.family || '-')}</td><td>${g.matches[0] ? Math.round(g.matches[0].confidence * 100) + '%' : '-'}</td>${j.approved_fonts?.length ? `<td>${esc(label[g.audit] || g.audit)}</td>` : ''}</tr>`)).join('')}
      </tbody></table></div></div>`;
  };
  if (jobs.some(j => j.status === 'queued' || j.status === 'running')) pollTimer = setTimeout(() => { if (location.hash.includes('tab=batch')) tabBatch(body); }, 3000);
}

async function tabData(body) {
  body.innerHTML = `
    <div class="card"><h3>Export your data</h3>
      <p class="muted">Download everything FontLens stores about you as JSON: profile, history, feedback, collections, keys (without secrets) and fonts you created.</p>
      <a class="btn btn-ghost" href="/api/account/export" download>Download my data</a></div>
    <div class="card"><h3>Delete your account</h3>
      <p class="muted">Deletes your account, history, uploaded images, collections, fonts you created and API keys straight away.</p>
      <form id="delForm" class="form-grid">
        ${server.user.has_password ? '<label>Password <input type="password" name="password" autocomplete="current-password" required></label>' : ''}
        <label>Type DELETE to confirm <input name="confirm" required pattern="DELETE" autocomplete="off"></label>
        <div class="span2"><button class="btn btn-danger" type="submit">Delete my account</button></div>
      </form></div>`;
  $('#delForm').addEventListener('submit', async e => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.target));
    try {
      await api('/api/account/delete', { method: 'POST', json: { password: f.password || '', confirm: f.confirm } });
      ctx.setUser(null); location.hash = '#/'; toast('Your account has been deleted.');
    } catch (x) { toast(x.message); }
  });
}

// ---------- admin console ----------
const ADMIN = { stats: adminStats, review: adminReview, users: adminUsers, fonts: adminFonts };
export async function renderAdmin(tab) {
  const body = $('#adminBody');
  if (!server.user?.is_admin) { body.innerHTML = '<p class="muted">Admins only.</p>'; return; }
  tab = ADMIN[tab] ? tab : 'stats';
  $$('#adminTabs [data-tab]').forEach(b => {
    b.setAttribute('aria-selected', String(b.dataset.tab === tab));
    b.onclick = () => { location.hash = `#/admin?tab=${b.dataset.tab}`; };
  });
  body.innerHTML = '<p class="muted">Loading…</p>';
  try { await ADMIN[tab](body); } catch (e) { body.innerHTML = `<p class="error">${esc(e.message)}</p>`; }
}

function bars(days, key, label) {
  const max = Math.max(1, ...days.map(d => d[key]));
  return `<div class="card"><h3>${label}</h3><div class="spark" role="img" aria-label="${label} per day, last ${days.length} days">${days.map(d => `<span title="${d.date}: ${d[key]}" style="height:${Math.max(3, d[key] / max * 100)}%"></span>`).join('')}</div>
    <p class="muted small">${days.reduce((s, d) => s + d[key], 0).toLocaleString()} in ${days.length} days</p></div>`;
}
async function adminStats(body) {
  const s = await api('/api/admin/stats');
  const fb = s.feedback, c = s.catalogue;
  body.innerHTML = `
    <div class="insp-summary">
      <div class="stat"><b>${s.totals.users.toLocaleString()}</b><span>users · ${s.totals.active_api_keys} active API keys</span></div>
      <div class="stat"><b>${s.totals.detections.toLocaleString()}</b><span>detections · ${(s.totals.fonts_created ?? 0).toLocaleString()} fonts created</span></div>
      <div class="stat"><b>${s.latency_24h.p50 != null ? (s.latency_24h.p50 / 1000).toFixed(2) + ' s' : '-'}</b><span>p50 latency · p95 ${s.latency_24h.p95 != null ? (s.latency_24h.p95 / 1000).toFixed(2) + ' s' : '-'}</span></div>
      <div class="stat"><b>${fb.correct + fb.incorrect ? Math.round(fb.top1_accuracy * 100) + '%' : '-'}</b><span>top-1 accuracy from ${fb.correct + fb.incorrect} votes</span></div>
    </div>
    <p class="muted small">Font index: ${c.families.toLocaleString()} families, ${c.styles.toLocaleString()} styles${c.by_source ? ' · ' + Object.entries(c.by_source).map(([k, v]) => `${esc(k)} ${v.toLocaleString()}`).join(' · ') : ''}</p>
    <div class="admin-grid">${bars(s.days, 'detections', 'Detections')}${bars(s.days, 'signups', 'Sign-ups')}${bars(s.days, 'api_calls', 'API calls')}</div>`;
}
async function adminReview(body) {
  const { items } = await api('/api/admin/review');
  body.innerHTML = items.length ? items.map(i => `<div class="card review" data-id="${i.id}">
    ${i.image_url && i.training_consent ? `<img src="${esc(i.image_url)}" alt="Submitted text: ${esc(i.text)}" loading="lazy">` : `<p class="muted small">${i.image_url ? 'Image hidden: the user did not consent to review.' : 'Image deleted.'}</p>`}
    <p>“${esc(i.text)}” · marked wrong: <strong>${esc(i.family)}</strong>${i.suggested ? ` · user suggests ${esc(i.suggested)}` : ''}</p>
    <p class="muted small">Results: ${i.matches.map(m => `${esc(m.family)} ${Math.round(m.confidence * 100)}%`).join(', ')}</p>
    <form class="row-gap"><input name="fam" placeholder="Correct family (optional)" aria-label="Correct family" value="${esc(i.suggested || '')}"><button class="btn btn-sm btn-primary" type="submit">Resolve</button></form>
  </div>`).join('') : '<p class="muted">Nothing to review.</p>';
  body.onsubmit = async e => {
    e.preventDefault();
    const id = e.target.closest('[data-id]').dataset.id;
    await api(`/api/admin/review/${id}`, { method: 'POST', json: { correct_family: e.target.fam.value.trim() || null } }).then(() => toast('Resolved')).catch(x => toast(x.message));
    adminReview(body);
  };
}
async function adminUsers(body, q = '') {
  const { users } = await api(`/api/admin/users?q=${encodeURIComponent(q)}`);
  body.innerHTML = `<form id="userSearch" class="row-gap"><input name="q" value="${esc(q)}" placeholder="Search by email" aria-label="Search users"><button class="btn btn-sm btn-ghost" type="submit">Search</button></form>
    <div class="table-scroll"><table class="compare"><thead><tr><th>Email</th><th>Plan</th><th>Joined</th><th>Keys</th><th></th></tr></thead><tbody>
    ${users.map(u => `<tr><td>${esc(u.email)}${u.admin ? ' <span class="tag">admin</span>' : ''}${u.verified ? '' : ' <span class="muted small">unverified</span>'}</td><td>${esc(u.plan)}</td><td>${date(u.created_at)}</td>
      <td>${u.keys.map(k => `<code>${esc(k.prefix)}</code>${k.revoked ? ' (revoked)' : ` <button class="link-btn" data-revoke="${k.id}" type="button">revoke</button>`}`).join('<br>') || '-'}</td>
      <td>${u.admin ? '' : `<button class="btn btn-sm btn-ghost" data-suspend="${u.id}" data-on="${!u.suspended}" type="button">${u.suspended ? 'Unsuspend' : 'Suspend'}</button>`}</td></tr>`).join('')}
    </tbody></table></div>`;
  $('#userSearch').onsubmit = e => { e.preventDefault(); adminUsers(body, e.target.q.value); };
  body.onclick = async e => {
    const d = e.target.dataset;
    if (d.suspend) {
      const on = d.on === 'true';
      const reason = on ? prompt('Reason for suspending (kept in the audit log):', '') : '';
      if (on && reason === null) return;
      await api(`/api/admin/users/${d.suspend}/suspend`, { method: 'POST', json: { suspended: on, reason } }).then(() => toast(on ? 'Suspended' : 'Unsuspended')).catch(x => toast(x.message));
    } else if (d.revoke && confirm('Revoke this API key?')) {
      await api(`/api/admin/keys/${d.revoke}/revoke`, { method: 'POST' }).then(() => toast('Key revoked')).catch(x => toast(x.message));
    } else return;
    adminUsers(body, q);
  };
}
async function adminFonts(body) {
  const { fonts } = await api('/api/admin/fonts');
  body.innerHTML = `<form class="card form-grid" id="fontForm">
      <h3>Add a font to the index</h3>
      <label class="span2">Font file (TTF or OTF) <input type="file" name="file" accept=".ttf,.otf,font/ttf,font/otf" required></label>
      <label>Family name <span class="muted small">(read from the file if empty)</span><input name="family" maxlength="120"></label>
      <label>Category <select name="category"><option value="sans">Sans serif</option><option value="serif">Serif</option><option value="mono">Monospace</option><option value="display">Display</option><option value="script">Script</option></select></label>
      <label>Licence <input name="licence" value="OFL" maxlength="40"></label>
      <label>Foundry <input name="foundry" maxlength="120"></label>
      <label class="span2">Official page <input type="url" name="source_url" placeholder="https://"></label>
      <label class="check"><input type="checkbox" name="is_free" value="true" checked> Free for commercial use</label>
      <p class="muted small span2">The file is measured and matched from the next detection. It is never offered for download.</p>
      <div class="span2"><button class="btn btn-primary" type="submit">Add font</button></div>
    </form>
    <div class="card"><h3>Added fonts</h3>${fonts.length ? `<ul class="col-items">${fonts.map(f => `<li>${esc(f.family)} <span class="tag">${f.weight}</span> <span class="tag">${esc(f.licence)}</span></li>`).join('')}</ul>` : '<p class="muted">None yet.</p>'}</div>`;
  $('#fontForm').addEventListener('submit', async e => {
    e.preventDefault();
    const fd = new FormData(e.target);
    if (!fd.has('is_free')) fd.set('is_free', 'false');
    try { const r = await api('/api/admin/fonts', { method: 'POST', form: fd }); toast(`${r.family} ${r.weight} added`); adminFonts(body); } catch (x) { toast(x.message); }
  });
}

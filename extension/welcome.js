// The welcome and settings page: Google sign-in, reading sent mail in this browser, the review
// of which emails to share, uploading only those, and checking the style guide and profile
// Claude drafts from them. The Google access token never leaves this page and is revoked after
// reading; the server gets only an ID token (who the user is) and the approved emails.

const $ = (s) => document.querySelector(s);
// welcome.html#demo (demo.js) swaps in sample data; otherwise this is the extension's own storage.
const LOCAL = window.DEMO ? window.DEMO_STORE : chrome.storage.local;
const MAX_SENT = 500;           // the newest sent emails, however far back (no date limit; 500 since Dec 11)
let emails = [];          // parsed sent emails, each with .keep
let refreshing = false;
let readStats = null;     // what readSent found, for the line at the top of the review

for (const el of document.querySelectorAll('.owner')) el.textContent = OWNER;

const READ_NOTE = 'This can take a few minutes: Gmail limits how fast emails can be read.';

function show(id, title, text, note) {
  for (const s of document.querySelectorAll('main > section')) s.hidden = s.id !== id;
  if (id === 'working') {
    $('#workingTitle').textContent = title || 'Working…';
    $('#workingText').textContent = text || '';
    $('#workingNote').textContent = note || '';
  }
}

async function api(method, path, body) {
  const { token } = await LOCAL.get('token');
  const res = await fetch(SERVER + path, {
    method,
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = {};
  try { data = await res.json(); } catch (_) {}
  if (!res.ok) {
    const err = new Error(data.error || `The server answered ${res.status}.`);
    err.status = res.status;
    throw err;
  }
  return data;
}

async function clientId() {
  try {
    const cfg = await (await fetch('oauth.json')).json();
    return cfg.client_id || '';
  } catch (_) {
    return '';
  }
}

// Google sign-in: an ID token (for the server) and a short-lived Gmail read token (for this page).
async function googleSignIn() {
  if (window.DEMO) return { access: 'demo', idToken: 'demo' };
  const id = await clientId();
  if (!id) throw new Error(`Google sign-in isn't set up yet. Ask ${OWNER}.`);
  const url = 'https://accounts.google.com/o/oauth2/v2/auth?' + new URLSearchParams({
    client_id: id,
    response_type: 'token id_token',
    redirect_uri: chrome.identity.getRedirectURL(),
    scope: 'openid email profile https://www.googleapis.com/auth/gmail.readonly',
    nonce: crypto.randomUUID(),
    prompt: 'select_account consent',
  });
  let redirect;
  try {
    redirect = await chrome.identity.launchWebAuthFlow({ url, interactive: true });
  } catch (_) {
    throw new Error('Google sign-in was closed before it finished.');
  }
  const h = new URLSearchParams(new URL(redirect).hash.slice(1));
  if (h.get('error') || !h.get('access_token') || !h.get('id_token')) {
    throw new Error("Google sign-in didn't finish. If you unticked \"Read your email\", tick it and try again.");
  }
  return { access: h.get('access_token'), idToken: h.get('id_token') };
}

// Gmail limits how fast one user's mail can be read. Busy answers (429, 403 rate limit, 5xx) are
// retried with growing waits instead of skipping the email (Dec 11: 371 of 649 were skipped).
async function gmail(access, path) {
  for (let attempt = 0; ; attempt++) {
    const res = await fetch('https://gmail.googleapis.com/gmail/v1/users/me/' + path, {
      headers: { Authorization: `Bearer ${access}` },
    });
    if (res.ok) return res.json();
    let reason = '';
    try { reason = JSON.stringify(await res.json()); } catch (_) {}
    const busy = res.status === 429 || res.status >= 500 || (res.status === 403 && /rate|quota|limit/i.test(reason));
    if (!busy || attempt >= 6) {
      const err = new Error(`Gmail answered ${res.status} while reading sent mail.`);
      err.status = res.status;
      try { err.reason = JSON.parse(reason).error.message; } catch (_) { err.reason = reason.slice(0, 200); }
      throw err;
    }
    await new Promise((r) => setTimeout(r, Math.min(16000, 1000 * 2 ** attempt) + Math.random() * 500));
  }
}

async function readSent(access) {
  const me = await gmail(access, 'profile');
  const ids = [];
  let page = '';
  while (ids.length < MAX_SENT) {
    const r = await gmail(access, `messages?labelIds=SENT&maxResults=500${page ? '&pageToken=' + page : ''}`);
    ids.push(...(r.messages || []).map((m) => m.id));
    if (!r.nextPageToken) break;
    page = r.nextPageToken;
  }
  const out = [];
  let next = 0;
  let done = 0;
  const total = Math.min(ids.length, MAX_SENT);
  let skipped = 0;
  let failed = 0;       // Gmail refused even after retries
  let unreadable = 0;   // downloaded but couldn't be parsed
  let firstRefusal = '';  // Gmail's own words for the first refusal, shown in the review
  const worker = async () => {
    while (next < total) {
      const id = ids[next++];
      let msg = null;
      try {
        msg = await gmail(access, `messages/${id}?format=full`);
      } catch (e) {
        failed++;
        if (!firstRefusal) firstRefusal = `${e.status}: ${e.reason || ''}`;
        console.warn('Write in my voice: Gmail refused a message', e.status, e.reason);
      }
      if (msg) {
        try {
          const parsed = parseMessage(msg, [me.emailAddress]);
          if (parsed) out.push(parsed);
          else skipped++;
        } catch (e) {
          unreadable++;
          console.warn('Write in my voice: could not read a message', e);
        }
      }
      done++;
      if (done % 20 === 0) show('working', 'Reading your sent emails…', `${done} of ${total}`, READ_NOTE);
    }
  };
  await Promise.all(Array.from({ length: 4 }, worker));   // 4 at a time stays under Gmail's per-user limit
  out.sort((a, b) => b.date.localeCompare(a.date));
  readStats = { total, skipped, failed, unreadable, firstRefusal, kept: out.length,
                oldest: out.length ? out[out.length - 1].date : '' };
  return out;
}

function revoke(access) {
  // Cancel the Gmail permission now that reading is done (no lingering access).
  fetch('https://oauth2.googleapis.com/revoke', {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: 'token=' + encodeURIComponent(access),
  }).catch(() => {});
}

// ---------- review ----------

function groupsOf() {
  const map = new Map();
  for (const e of emails) {
    const { addr, name } = recipientKey(e);
    if (!map.has(addr)) map.set(addr, { addr, name, items: [] });
    map.get(addr).items.push(e);
  }
  return [...map.values()].sort((a, b) => b.items.length - a.items.length);
}

function renderReview() {
  const box = $('#groups');
  box.replaceChildren();
  for (const g of groupsOf()) {
    const det = document.createElement('details');
    const sum = document.createElement('summary');
    const gbox = document.createElement('input');
    gbox.type = 'checkbox';
    const kept = g.items.filter((e) => e.keep).length;
    gbox.checked = kept === g.items.length;
    gbox.indeterminate = kept > 0 && kept < g.items.length;
    gbox.addEventListener('click', (ev) => {
      ev.stopPropagation();
      for (const e of g.items) e.keep = gbox.checked;
      renderReview();
    });
    const label = document.createElement('span');
    label.textContent = g.name === g.addr ? g.addr : `${g.name} (${g.addr})`;
    const priv = g.items.filter((e) => e.private).length;
    const count = document.createElement('span');
    count.className = 'count';
    count.textContent = `${kept} of ${g.items.length} shared` + (priv ? ` · ${priv} private` : '');
    sum.append(gbox, label, count);
    det.append(sum);
    det.addEventListener('toggle', () => {
      if (!det.open || det.childElementCount > 1) return;
      for (const e of g.items) {
        const row = document.createElement('label');
        row.className = 'row cell';
        const box1 = document.createElement('input');
        box1.type = 'checkbox';
        box1.checked = e.keep;
        box1.addEventListener('change', () => { e.keep = box1.checked; renderReview(); });
        const what = document.createElement('span');
        what.textContent = `${e.date} · ${e.subject || '(no subject)'}`;
        const snip = document.createElement('span');
        snip.className = 'snip';
        snip.textContent = e.text.replace(/\s+/g, ' ').slice(0, 80);
        row.append(box1, what, snip);
        if (e.private) {
          const f = document.createElement('span');
          f.className = 'flag';
          f.textContent = 'private';
          row.append(f);
        }
        det.append(row);
      }
    });
    box.append(det);
  }
  const n = emails.filter((e) => e.keep).length;
  $('#uploadBtn').textContent = `Share ${n} email${n === 1 ? '' : 's'}`;
  $('#uploadBtn').disabled = n === 0;
}

$('#searchBtn').addEventListener('click', () => {
  const term = $('#search').value.trim().toLowerCase();
  if (!term) return;
  let n = 0;
  for (const e of emails) {
    if (e.keep && (e.subject + ' ' + e.text + ' ' + e.to.join(' ')).toLowerCase().includes(term)) {
      e.keep = false;
      n++;
    }
  }
  $('#searchNote').textContent = `Unticked ${n}`;
  renderReview();
});

// ---------- the steps ----------

async function signIn() {
  $('#signinErr').textContent = '';
  let google;
  try {
    show('working', 'Signing in…', 'Finish in the Google window.');
    google = await googleSignIn();
    const su = await (await fetch(SERVER + '/signup', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id_token: google.idToken }),
    })).json().then((d) => { if (!d.token) throw new Error(d.error || 'Sign-up failed.'); return d; });
    await LOCAL.set({ token: su.token, name: su.name, email: su.email });
    show('working', 'Reading your sent emails…', '', READ_NOTE);
    emails = (await readSent(google.access)).map((e) => ({ ...e, keep: !e.private }));
    revoke(google.access);
    google = null;
    if (!emails.length) throw new Error("No sent emails were found in this account.");
    if (readStats) {
      const priv = emails.filter((e) => e.private).length;
      const since = readStats.oldest ? new Date(readStats.oldest + 'T12:00').toLocaleDateString(undefined, { month: 'short', year: 'numeric' }) : '';
      const extra = [readStats.failed ? `${readStats.failed} Gmail wouldn't send ("${readStats.firstRefusal}")` : '',
                     readStats.unreadable ? `${readStats.unreadable} unreadable` : ''].filter(Boolean).join(', ');
      $('#readNote').textContent = `${readStats.kept} emails since ${since}` + (priv ? ` · ${priv} private, unticked` : '') +
        (readStats.skipped ? ` · ${readStats.skipped} left out (to yourself, automated or very short)` : '') + (extra ? ` · ${extra}` : '');
      $('#readNote').title = `Read your newest ${readStats.total} sent emails.`;
    }
    show('review');
    renderReview();
  } catch (e) {
    if (google) revoke(google.access);
    show(refreshing ? 'settings' : 'signin');
    (refreshing ? $('#settingsNote') : $('#signinErr')).textContent = e.message;
  }
}

$('#signinBtn').addEventListener('click', () => { refreshing = false; signIn(); });

$('#cancelBtn').addEventListener('click', () => {
  emails = [];
  refreshing ? openSettings() : show('signin');
});

$('#uploadBtn').addEventListener('click', async () => {
  const chosen = emails.filter((e) => e.keep).map(({ id, date, to, cc, subject, text }) => ({ id, date, to, cc, subject, text }));
  emails = [];
  try {
    show('working', 'Sharing your emails…');
    await api('POST', '/me/emails', { emails: chosen });
    if (refreshing) {
      refreshing = false;
      await openSettings();
      $('#settingsNote').textContent = `Updated: ${chosen.length} emails.`;
      return;
    }
    show('resumeStep');   // the questionnaire (askQuestions) is skipped for now
  } catch (e) {
    show('signin');
    $('#signinErr').textContent = e.message;
  }
});

// A short questionnaire for what emails don't show (current role, sign-offs, phrases to avoid).
async function askQuestions() {
  const pr = await api('GET', '/me/profile');
  const box = $('#questionList');
  box.replaceChildren();
  for (const [key, q] of Object.entries(pr.questions || {})) {
    const label = document.createElement('label');
    label.className = 'q';
    label.textContent = q;
    const input = document.createElement('textarea');
    input.className = 'answer';
    input.dataset.key = key;
    input.rows = 2;
    input.value = (pr.answers || {})[key] || '';
    label.append(input);
    box.append(label);
  }
  show('questions');
}

$('#answersBtn').addEventListener('click', async () => {
  const answers = {};
  for (const el of document.querySelectorAll('textarea.answer')) answers[el.dataset.key] = el.value.trim();
  try {
    await api('POST', '/me/answers', { answers });
    show('resumeStep');
  } catch (e) {
    $('#answersNote').textContent = e.message;
    show('questions');
  }
});

// ---------- resume ----------

async function fileBase64(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

// {pdf_base64} from the file picker, else {text} from the box, else null.
async function resumePayload(fileEl, textEl) {
  const file = fileEl.files && fileEl.files[0];
  if (file) {
    if (!/\.pdf$/i.test(file.name) && file.type !== 'application/pdf') {
      throw new Error('Upload a PDF (in Word: File → Save As → PDF), or paste the text instead.');
    }
    if (file.size > 5_000_000) throw new Error('That PDF is over 5 MB. Try exporting a smaller one.');
    return { pdf_base64: await fileBase64(file) };
  }
  const text = textEl.value.trim();
  return text ? { text } : null;
}

$('#resumeBtn').addEventListener('click', async () => {
  $('#resumeNote').textContent = '';
  try {
    const payload = await resumePayload($('#resumeFile'), $('#resumeText'));
    if (!payload) return ($('#resumeNote').textContent = 'Add a PDF or paste it, or Skip.');
    show('working', 'Saving your resume…');
    await api('POST', '/me/resume', payload);
    await draftProfile();
  } catch (e) {
    show('resumeStep');
    $('#resumeNote').textContent = e.message;
  }
});

$('#resumeSkipBtn').addEventListener('click', () => draftProfile().catch((e) => {
  show('resumeStep');
  $('#resumeNote').textContent = e.message;
}));

// ---------- (Check) marks: Claude's guesses, which the user confirms or fixes ----------

const checksIn = (text) => (text.match(/\(check\)/gi) || []).length;

function showChecks(textarea, label) {
  const n = checksIn(textarea.value);
  label.textContent = n ? `${n} guess${n === 1 ? '' : 'es'} left to check` : 'All checked';
  label.className = 'muted' + (n ? ' left' : '');
}

$('#profileText').addEventListener('input', () => showChecks($('#profileText'), $('#checkCount')));
$('#setProfile').addEventListener('input', () => showChecks($('#setProfile'), $('#setCheckCount')));

$('#updateResumeBtn').addEventListener('click', async () => {
  const note = $('#resumeUpdateNote');
  note.textContent = '';
  try {
    const payload = await resumePayload($('#setResumeFile'), $('#setResumeText'));
    if (!payload) return (note.textContent = 'Choose a PDF or paste your resume first.');
    $('#updateResumeBtn').disabled = true;
    note.textContent = 'Updating… about 30 seconds';
    const r = await api('POST', '/me/resume', payload);
    if (r.updating) {
      for (;;) {
        await new Promise((res) => setTimeout(res, 2000));
        const st = await api('GET', '/me/resume');
        if (st.status === 'done') {
          $('#setProfile').value = st.profile;
          note.textContent = 'Done. Check "About you" above, then Save.';
          break;
        }
        if (st.status !== 'running') throw new Error(st.error || "Claude couldn't finish. Try again.");
      }
    } else {
      note.textContent = 'Saved.';
    }
    $('#setResumeFile').value = '';
    $('#setResumeText').value = '';
    $('#resumeStatus').textContent = resumeLine({ resume: payload.pdf_base64 ? 'pdf' : 'text', resume_updated: new Date().toISOString() });
  } catch (e) {
    note.textContent = e.message;
  } finally {
    $('#updateResumeBtn').disabled = false;
  }
});

function resumeLine(pr) {
  if (!pr.resume) return 'None yet. Adding one fills in your career.';
  const when = pr.resume_updated ? new Date(pr.resume_updated).toLocaleDateString() : '';
  return `On file${when ? ' since ' + when : ''}. A new one updates only your career details.`;
}

async function draftProfile() {
  show('working', 'Learning how you write…', 'About a minute.');
  await api('POST', '/me/setup', {});
  for (;;) {
    await new Promise((r) => setTimeout(r, 2000));
    const st = await api('GET', '/me/setup');
    if (st.status === 'running' && st.step) show('working', 'Learning how you write…', st.step);
    if (st.status === 'done') {
      $('#profileText').value = st.profile;
      $('#styleText').value = st.style_guide;
      showChecks($('#profileText'), $('#checkCount'));
      show('profileStep');
      return;
    }
    if (st.status !== 'running') throw new Error(st.error || "Claude couldn't finish. Try again.");
  }
}

$('#saveProfileBtn').addEventListener('click', async () => {
  const left = checksIn($('#profileText').value);
  if (left && !confirm(`${left} line${left === 1 ? ' still says' : 's still say'} (Check). Claude won't use ${left === 1 ? 'it' : 'them'} until you remove the mark. Save anyway?`)) return;
  try {
    await api('POST', '/me/profile', { profile: $('#profileText').value, style_guide: $('#styleText').value });
    show('done');
  } catch (e) {
    $('#saveNote').textContent = e.message;
  }
});

$('#toSettingsBtn').addEventListener('click', () => openSettings());

// Settings → Redo my profile: Claude drafts the style guide and profile again from the emails (and
// resume) already shared, skipping sign-in and reading Gmail. Nothing changes until Save.
$('#redoProfileBtn').addEventListener('click', async () => {
  const note = $('#redoNote');
  if (!confirm('Redo your profile and style guide from the emails you shared? It takes about a minute. ' +
               'Your current version stays until you click Save.')) return;
  $('#redoProfileBtn').disabled = true;
  try {
    note.textContent = 'Starting…';
    await api('POST', '/me/setup', {});
    for (;;) {
      await new Promise((r) => setTimeout(r, 2000));
      const st = await api('GET', '/me/setup');
      if (st.status === 'running') { note.textContent = st.step || 'Working…'; continue; }
      if (st.status !== 'done') throw new Error(st.error || "Claude couldn't finish. Try again.");
      $('#setProfile').value = st.profile;
      $('#setStyle').value = st.style_guide;
      showChecks($('#setProfile'), $('#setCheckCount'));
      note.textContent = 'New drafts are in the boxes above. Review them, then Save.';
      $('#setProfile').scrollIntoView({ behavior: 'smooth', block: 'start' });
      break;
    }
  } catch (e) {
    note.textContent = e.message;
  } finally {
    $('#redoProfileBtn').disabled = false;
  }
});

async function openSettings() {
  const me = await api('GET', '/me');
  const pr = await api('GET', '/me/profile');
  $('#hello').textContent = `Settings · ${me.name}`;
  $('#usage').textContent = `${me.emails} emails shared · $${me.month_usd.toFixed(2)} of $${me.cap_usd.toFixed(2)} this month`;
  $('#setProfile').value = pr.profile;
  showChecks($('#setProfile'), $('#setCheckCount'));
  $('#setStyle').value = pr.style_guide;
  $('#resumeStatus').textContent = resumeLine(pr);
  $('#settingsNote').textContent = '';
  show('settings');
}

$('#saveSettingsBtn').addEventListener('click', async () => {
  try {
    await api('POST', '/me/profile', { profile: $('#setProfile').value, style_guide: $('#setStyle').value });
    $('#settingsNote').textContent = 'Saved.';
  } catch (e) {
    $('#settingsNote').textContent = e.message;
  }
});

$('#refreshBtn').addEventListener('click', () => { refreshing = true; signIn(); });

$('#signoutBtn').addEventListener('click', async () => {
  await LOCAL.clear();
  show('signin');
});

$('#deleteBtn').addEventListener('click', async () => {
  if (!confirm(`Delete everything ${OWNER}'s server stores for you (shared emails, profile, style guide, edits)? This can't be undone.`)) return;
  try {
    await api('POST', '/me/delete', { confirm: 'delete' });
    await LOCAL.clear();
    show('signin');
    $('#signinErr').textContent = 'Your data was deleted.';
  } catch (e) {
    $('#settingsNote').textContent = e.message;
  }
});

// The version, so it's easy to tell which copy of the extension is running.
try { $('#version').textContent = 'Version ' + chrome.runtime.getManifest().version + (window.DEMO ? ' · demo' : ''); } catch (_) {}

// ---------- start ----------

(async () => {
  const { token } = await LOCAL.get('token');
  if (!token) return show('signin');
  try {
    const me = await api('GET', '/me');
    if (me.setup_done) return openSettings();
    if (me.emails >= 5) return show('resumeStep');
    show('signin');
  } catch (e) {
    if (e.status === 401) await LOCAL.clear();
    show('signin');
    $('#signinErr').textContent = e.status === 401 ? '' : e.message;
  }
})();

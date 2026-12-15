// Demo mode for the setup page: open welcome.html?demo (or #demo) to click through every screen with made-up
// data. Nothing signs in to Google, nothing is read from Gmail, nothing is sent to the server and
// nothing is stored. Loaded before welcome.js; does nothing unless the address ends in #demo.
(() => {
  // Typing #demo onto an already-open page only changes the address, without reloading it (so the
  // real page stayed). Reload whenever the #part changes, and also accept ?demo, which always loads fresh.
  window.addEventListener('hashchange', () => location.reload());
  if (location.hash !== '#demo' && !new URLSearchParams(location.search).has('demo')) return;
  window.DEMO = true;

  const mem = {};
  window.DEMO_STORE = {
    get: async (k) => (typeof k === 'string' ? { [k]: mem[k] } : { ...mem }),
    set: async (o) => { Object.assign(mem, o); },
    clear: async () => { for (const k of Object.keys(mem)) delete mem[k]; },
  };

  const enc = (s) => btoa(unescape(encodeURIComponent(s))).replace(/\+/g, '-').replace(/\//g, '_');
  const people = [
    ['Jeff Lee', 'jeff@acme.example', (i) => `Hi Jeff,\n\nThanks for the chat on Tuesday! I'd love to hear how the partnerships team is set up. Let me know if you have 15 minutes next week.\n\nThanks,\nAlex`],
    ['Mom', 'mom@family.example', (i) => `See you Sunday! I'll bring the pie.`],
    ['Sam Ortiz', 'sam@friends.example', (i) => `Hey Sam - dinner Friday at 7 works. Want me to book?`],
    ['Dr. Patel', 'office@clinic.example', (i) => `Hello,\n\nCould you send my prescription refill to the pharmacy? Thank you,\nAlex`],
    ['Leasing Office', 'leasing@building.example', (i) => `Hello,\n\nThe kitchen sink is leaking again. Could someone take a look this week?\n\nThanks,\nAlex`],
  ];
  const msgs = Array.from({ length: 30 }, (_, i) => {
    const [name, addr, body] = people[i % people.length];
    return { id: 'd' + i, threadId: 't' + i, internalDate: String(Date.UTC(2026, 10, 30 - i)),
             payload: { mimeType: 'text/plain', headers: [{ name: 'To', value: `${name} <${addr}>` },
                                                          { name: 'Subject', value: ['Partnerships chat', 'Sunday', 'Dinner', 'Appointment', 'Sink'][i % 5] }],
                        body: { data: enc(body(i)) } } };
  });
  const state = { emails: 0, setupPolls: 0, resumePolls: 0, setupDone: false, resume: null,
                  profile: '', style: '' };
  const draftProfile = [
    'CURRENT STATUS',
    '- I lead partnerships at a fintech startup in New York.',
    '- I moved to Brooklyn in 2025 (Check).',
    '',
    'WORK HISTORY',
    '- Partnerships lead, startup (2024 to now).',
    '- Sales at Google, about 2 years (Check).',
    '',
    'PEOPLE I WRITE TO OFTEN',
    '- Sam: a close friend.',
    '- Jeff: works in partnerships at Acme (Check).',
  ].join('\n');
  const draftStyle = [
    'RULES THAT MATTER MOST',
    '- Work emails: "Hi Name," and "Thanks," then "Alex" on its own line.',
    '- Family and friends: no greeting, no sign-off, one or two lines.',
    '- Short: median 24 words. Spaced hyphens for asides; no semicolons.',
  ].join('\n');

  const json = (d, status = 200) => new Response(JSON.stringify(d), { status, headers: { 'Content-Type': 'application/json' } });
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));

  window.fetch = async (url, opts = {}) => {
    url = String(url);
    const body = typeof opts.body === 'string' && opts.body.startsWith('{') ? JSON.parse(opts.body) : null;
    const method = opts.method || 'GET';
    await wait(150);
    if (url.endsWith('oauth.json')) return json({ client_id: 'demo' });
    if (url.includes('oauth2.googleapis.com/revoke')) return json({});
    if (url.includes('gmail.googleapis.com')) {
      await wait(40);
      if (url.endsWith('/profile')) return json({ emailAddress: 'alex@example.com' });
      if (url.includes('/messages?')) return json({ messages: msgs.map((m) => ({ id: m.id })) });
      return json(msgs.find((m) => m.id === url.match(/messages\/(\w+)/)[1]));
    }
    const path = url.replace(/^https:\/\/[^/]+/, '');
    if (path === '/signup') return json({ token: 'demo', name: 'Alex Demo', email: 'alex@example.com', setup_done: state.setupDone });
    if (path === '/me/emails') { state.emails = body.emails.length; return json({ ok: true, stored: state.emails, left_out_private: 0 }); }
    if (path === '/me/resume' && method === 'POST') {
      state.resume = body.pdf_base64 ? 'pdf' : 'text';
      state.resumePolls = 0;
      return json({ ok: true, updating: state.setupDone });
    }
    if (path === '/me/resume') {
      return json(++state.resumePolls < 3 ? { status: 'running' }
        : { status: 'done', resume: state.resume, profile: state.profile + '\n- (from your new resume) Head of Partnerships, 2026.' });
    }
    if (path === '/me/setup' && method === 'POST') { state.setupPolls = 0; return json({ ok: true }); }
    if (path === '/me/setup') {
      const steps = ['Sorting your emails by who they went to (30)…', 'Measuring how you write…', 'Writing your style guide and profile…'];
      state.setupPolls++;
      if (state.setupPolls <= steps.length) return json({ status: 'running', step: steps[state.setupPolls - 1] });
      return json({ status: 'done', profile: draftProfile, style_guide: draftStyle });
    }
    if (path === '/me/profile' && method === 'POST') {
      if (body.profile !== undefined) state.profile = body.profile;
      if (body.style_guide !== undefined) state.style = body.style_guide;
      state.setupDone = true;
      return json({ ok: true });
    }
    if (path === '/me/profile') return json({ profile: state.profile, style_guide: state.style, answers: {}, questions: {},
                                              resume: state.resume, resume_updated: state.resume ? new Date().toISOString() : null });
    if (path === '/me/delete') { state.setupDone = false; state.emails = 0; return json({ ok: true }); }
    if (path === '/me') return json({ name: 'Alex Demo', email: 'alex@example.com', cap_usd: 5, month_usd: 0.42,
                                      emails: state.emails, setup_done: state.setupDone });
    return json({ error: 'Not in the demo.' }, 404);
  };

  document.addEventListener('DOMContentLoaded', () => {
    const b = document.createElement('div');
    b.textContent = 'Demo mode: sample data only. Nothing is read, sent or saved.';
    b.style.cssText = 'background:#fef7e0;color:#7a4a00;font:13px Arial,sans-serif;padding:8px;text-align:center';
    document.body.prepend(b);
  });
})();

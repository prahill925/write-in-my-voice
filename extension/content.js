// Write in my voice (first called Write as Patrick): adds a button above every Gmail compose box.
//
// Describe the email and press Write: Claude drafts it on the server, then the
// model on this Mac puts it in Patrick's voice. Leave the description empty to
// rewrite what's already in the email (that never leaves the Mac). The panel
// shows the first version that passes the fact check as soon as it's ready;
// "Try again" moves through the others. With one version (the setup since Dec 9) a
// version with no flags goes straight into the compose box and the panel shrinks to
// Change it / Try again / Shorter / More context / Undo. Nothing is ever sent, and Undo
// puts back what was there before.
//
// Gmail's page structure isn't documented. The selectors below are the ones
// that matter if Google changes it: BODY_SEL (compose box), KEEP_SEL (signature
// and quoted text to leave alone) and the thread readers in threadContext().

(() => {
  'use strict';

  const BODY_SEL = [
    'div[contenteditable="true"][g_editable="true"]',
    'div[contenteditable="true"][role="textbox"][aria-label="Message Body"]',
  ].join(', ');
  const KEEP_SEL = '.gmail_quote, .gmail_signature, .gmail_signature_prefix, [data-smartmail="gmail_signature"]';
  const TABLE_PARTS = new Set(['TABLE', 'THEAD', 'TBODY', 'TFOOT', 'TR', 'COLGROUP']);
  const BLOCK = new Set(['DIV', 'P', 'LI', 'UL', 'OL', 'BLOCKQUOTE', 'TABLE', 'TR', 'PRE', 'H1', 'H2', 'H3', 'H4']);
  const START_CMD = 'launchctl kickstart -k gui/$(id -u)/local.patrick.write-as-patrick';
  const panels = new WeakMap(); // compose box -> its panel
  const live = new Set(); // panels on the page, for route()
  const actions = new WeakMap(); // panel control -> what clicking it does, for route()
  const SHOW_BY_S = 20; // if nothing has passed every check by then, show the closest version with its notes...
  const SHOW_BY_MAX_S = 35; // ...unless a check or repair is still running, up to this long
  const TIPS = [
    'Name the person and role: "Email Jeff, a recruiter at Acme."',
    '"Say that…" keeps your words; "Tell them about…" adds details from your profile.',
    'Wrong facts about you? Add context to your profile.',
  ];
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const words = (t) => (t || '').split(/\s+/).filter(Boolean);

  // How many words differ between two versions (added + removed), by longest common subsequence.
  function wordsChanged(a, b) {
    const x = words(a), y = words(b);
    let prev = new Array(y.length + 1).fill(0);
    for (let i = 1; i <= x.length; i++) {
      const cur = [0];
      for (let j = 1; j <= y.length; j++) {
        cur[j] = x[i - 1] === y[j - 1] ? prev[j - 1] + 1 : Math.max(prev[j], cur[j - 1]);
      }
      prev = cur;
    }
    return x.length + y.length - 2 * prev[y.length];
  }

  // ---------- helpers ----------

  function call(method, path, body) {
    return new Promise((resolve) => {
      try {
        chrome.runtime.sendMessage({ method, path, body }, (res) => {
          if (chrome.runtime.lastError) resolve({ ok: false, kind: 'extension', error: chrome.runtime.lastError.message });
          else resolve(res || { ok: false, kind: 'extension', error: 'No response.' });
        });
      } catch (_) {
        resolve({ ok: false, kind: 'extension', error: 'The extension was reloaded. Refresh Gmail.' });
      }
    });
  }

  // Build elements without innerHTML (Gmail enforces Trusted Types).
  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') el.className = v;
      else if (k === 'text') el.textContent = v;
      else if (k.startsWith('on')) {
        el.addEventListener(k.slice(2), v);
        if (k === 'onclick') actions.set(el, v);
      }
      else if (v === true) el.setAttribute(k, '');
      else if (v !== false && v != null) el.setAttribute(k, v);
    }
    for (const c of children.flat()) if (c != null) el.append(c);
    return el;
  }

  // Text of the compose box, without the signature or quoted text.
  function toText(node) {
    let out = '';
    for (const n of node.childNodes) {
      if (n.nodeType === Node.TEXT_NODE) {
        out += n.nodeValue.replace(/ /g, ' ');
      } else if (n.nodeType === Node.ELEMENT_NODE) {
        if (n.matches(KEEP_SEL)) continue;
        if (n.tagName === 'BR') {
          out += '\n';
          continue;
        }
        const inner = toText(n);
        if (BLOCK.has(n.tagName)) {
          if (out && !out.endsWith('\n')) out += '\n';
          out += inner;
          if (!out.endsWith('\n')) out += '\n';
        } else {
          out += inner;
        }
      }
    }
    return out;
  }

  function composeText(body) {
    return toText(body).replace(/\n{3,}/g, '\n\n').trim();
  }

  // The thread being replied to, if this compose box is a reply.
  function threadContext(body) {
    const dialog = body.closest('[role="dialog"]');
    const subjectBox = (dialog || document).querySelector('input[name="subjectbox"]');
    const subjectValue = subjectBox ? subjectBox.value.trim() : '';
    const isReply = !dialog || /^(re|fwd?):/i.test(subjectValue);
    if (!isReply) return null;
    const bodies = [...document.querySelectorAll('div.a3s')].filter(
      (el) => !el.closest('[contenteditable="true"]') && el.innerText.trim()
    );
    if (!bodies.length) return null;
    const messages = bodies.slice(-4).map((el) => {
      const container = el.closest('.gs') || el.closest('[data-message-id]') || el.parentElement;
      const sender = container && container.querySelector('.gD');
      const name = sender ? sender.getAttribute('name') || sender.innerText : '';
      const email = sender ? sender.getAttribute('email') || '' : '';
      return { from: email ? `${name} <${email}>` : name, text: el.innerText.trim().slice(0, 6000) };
    });
    const heading = document.querySelector('h2.hP');
    const subject = (heading && heading.innerText.trim()) || subjectValue;
    return { subject, messages };
  }

  // Who the email is to (To and Cc chips), so the server can find past emails to them.
  // Looks only inside this compose window; returns nothing if it can't find its edges.
  function recipients(body) {
    let root = null;
    for (let el = body.parentElement, i = 0; el && i < 15; el = el.parentElement, i++) {
      if (el.querySelector('input[name="subjectbox"], input[name="to"]')) { root = el; break; }
    }
    if (!root) return [];
    const found = new Map();
    for (const el of root.querySelectorAll('[email], [data-hovercard-id], input[name="to"], input[name="cc"]')) {
      if (el.closest('div.a3s, .gmail_quote')) continue; // inside a quoted message
      const raw = [el.getAttribute('email'), el.getAttribute('data-hovercard-id'), el.value].filter(Boolean).join(' ');
      for (const m of raw.matchAll(/[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g)) {
        const email = m[0].toLowerCase();
        const label = (el.getAttribute('name') || el.getAttribute('data-name') || el.textContent || '').trim();
        if (!found.has(email)) found.set(email, { email, name: label.includes('@') ? '' : label.slice(0, 100) });
      }
    }
    return [...found.values()].slice(0, 10);
  }

  // Replace the text above the signature/quoted text; return what was there for Undo.
  function insertText(body, text) {
    const saved = [...body.childNodes].map((n) => n.cloneNode(true));
    const kids = [...body.childNodes];
    const keepAt = kids.findIndex(
      (n) => n.nodeType === Node.ELEMENT_NODE && (n.matches(KEEP_SEL) || n.querySelector(KEEP_SEL))
    );
    (keepAt === -1 ? kids : kids.slice(0, keepAt)).forEach((n) => n.remove());
    const frag = document.createDocumentFragment();
    for (const line of text.split('\n')) {
      frag.append(line.trim() ? h('div', { text: line }) : h('div', {}, h('br')));
    }
    if (keepAt !== -1) frag.append(h('div', {}, h('br')));
    body.insertBefore(frag, body.firstChild);
    body.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText' }));
    return saved;
  }

  function restore(body, saved) {
    body.replaceChildren(...saved.map((n) => n.cloneNode(true)));
    body.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText' }));
  }

  // ---------- the panel ----------

  const CSS = `
    :host { all: initial; }
    .wrap { font: 13px/1.45 "Google Sans", Roboto, Arial, sans-serif; color: #1f1f1f; }
    .bar { display: flex; justify-content: flex-end; }
    button { font: inherit; border: 1px solid #c4c7c5; background: #fff; color: #1f1f1f; border-radius: 16px;
             padding: 4px 12px; cursor: pointer; margin: 0 6px 0 0; }
    button:hover { background: #f2f2f2; }
    button:disabled { opacity: .45; cursor: default; }
    button.primary { background: #0b57d0; border-color: #0b57d0; color: #fff; }
    button.primary:hover { background: #0a4cba; }
    .open { font-size: 12px; padding: 3px 10px; }
    .panel { border: 1px solid #dadce0; border-radius: 8px; padding: 10px; margin: 6px 0; background: #fafbfc;
             max-height: 70vh; overflow-y: auto; overscroll-behavior: contain; box-sizing: border-box; }
    .ctx { font-size: 12px; color: #444; margin-bottom: 6px; display: flex; gap: 6px; align-items: center; }
    textarea { box-sizing: border-box; width: 100%; min-height: 56px; font: inherit; padding: 6px 8px;
               border: 1px solid #c4c7c5; border-radius: 6px; resize: vertical; background: #fff; }
    .row { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 0; margin-top: 8px; }
    .status { font-size: 12px; color: #444; margin-top: 8px; min-height: 1em; }
    .status.err { color: #b3261e; }
    .result { margin-top: 8px; }
    .text { white-space: pre-wrap; background: #fff; border: 1px solid #dadce0; border-radius: 6px;
            padding: 8px 10px; margin: 0; font: inherit; }
    .tabs { display: flex; gap: 6px; margin-bottom: 6px; }
    .tab { font-size: 12px; padding: 3px 12px; }
    .tab.active { background: #e8f0fe; border-color: #0b57d0; color: #0b57d0; }
    .extras { margin: 6px 0 0; padding: 6px 10px; background: #e8f0fe; color: #174ea6; border-radius: 6px; font-size: 12px; }
    .flags { margin: 6px 0 0; padding: 6px 10px 6px 24px; background: #fef7e0; color: #7a4a00; border-radius: 6px;
             font-size: 12px; }
    details { margin-top: 6px; font-size: 12px; color: #555; }
    details pre { white-space: pre-wrap; font: inherit; margin: 4px 0 0; color: #555; }
    .foot { font-size: 11px; color: #666; margin-top: 6px; }
    .opt { font-size: 12px; color: #444; margin-left: auto; display: flex; gap: 5px; align-items: center; cursor: pointer; }
    .used { margin: 4px 0 0; padding-left: 18px; color: #555; }
    .head { display: flex; align-items: center; gap: 2px; margin: -10px -10px 6px; padding: 8px 8px 4px 10px;
            position: sticky; top: -10px; background: #fafbfc; z-index: 1; }
    .title { font-size: 12px; font-weight: 500; color: #5f6368; margin-right: auto; }
    button.icon { border: none; background: transparent; border-radius: 50%; width: 24px; height: 24px; padding: 0;
                  margin: 0; font-size: 15px; line-height: 24px; color: #5f6368; }
    button.icon:hover { background: #e8eaed; }
    .info { font-size: 12px; color: #444; background: #fff; border: 1px solid #dadce0; border-radius: 6px;
            padding: 6px 10px; margin-bottom: 8px; }
    .info .opt { margin-left: 0; }
    .usedsum { margin-top: 6px; }
    input.change { flex: 1 1 180px; min-width: 140px; box-sizing: border-box; font: inherit; padding: 4px 12px;
                   border: 1px solid #c4c7c5; border-radius: 16px; margin: 0 6px 0 0; background: #fff; color: #1f1f1f; }
    .footrow { display: flex; align-items: center; gap: 10px; margin-top: 6px; }
    .footrow .foot { margin-top: 0; }
    button.link { border: none; background: none; padding: 0; margin: 0; color: #0b57d0; font-size: 11px; border-radius: 0; }
    button.link:hover { background: none; text-decoration: underline; }
    .idle { margin-top: 10px; padding-top: 8px; border-top: 1px solid #e3e3e3; }
    .idlelabel { font-size: 12px; color: #555; }
    [hidden] { display: none !important; }
  `;

  class Panel {
    constructor(body) {
      this.body = body;
      this.jobId = null;
      this.job = null;
      this.src = null;        // per version source: { model: {...}, claude: {...} }
      this.tab = 'A';
      this.pollToken = null;  // the current poll loop (see poll())
      this.note = '';         // a status line that should stay (e.g. after Insert)
      this.original = null;   // the email before the first version went in, for Undo
      this.inBody = null;     // which version is in the email now (job:index)
      this.autoDone = null;   // the last version put in automatically
      this.showAsk = true;    // show the request box (hidden once a version is in the email)
      this.inText = '';       // the text of the version in the email now
      this.action = null;     // the button that made the next version ("Shorter", ...)
      this.changeNote = '';   // what that button changed, e.g. "Shorter: 141 → 95 words."
      this.armed = null;      // after Insert: record the text when the email is sent
      this.ctx = null;

      // Its own tag and a full style reset, so none of Gmail's styles (such as
      // pointer-events: none on the reply box) reach the panel.
      this.host = document.createElement('write-as-patrick');
      this.host.style.cssText = 'all: initial; display: block; margin: 2px 0 4px; pointer-events: auto;';
      const root = this.host.attachShadow({ mode: 'open' });
      root.append(h('style', { text: CSS }));
      this.build();
      root.append(this.el.wrap);
      this.root = root;
      this.isolate();
      this.place();
      live.add(this);
      window.addEventListener('resize', () => this.fit());
      this.body.addEventListener('input', () => { if (!this.el.panel.hidden) this.updateIdle(); });
    }

    // Put the panel just above the message body. In a reply, Gmail lays the body
    // over the space above it, so if the two overlap, move the panel up a level
    // (outside whatever the body is laid over) and check again.
    place() {
      const at = (anchor) => {
        if (this.host.parentNode !== anchor.parentNode || this.host.nextSibling !== anchor) {
          anchor.parentNode.insertBefore(this.host, anchor);
        }
      };
      this.unplaced = false;
      let anchor = this.body;
      for (let level = 0; level < 6 && anchor.parentElement; level++) {
        if (!TABLE_PARTS.has(anchor.parentElement.tagName)) {
          at(anchor);
          const overlap = this.overlaps();
          if (overlap === null) this.unplaced = true; // not laid out yet: scan() tries again
          if (!overlap) return;
        }
        anchor = anchor.parentElement;
      }
      at(this.body); // nothing better found
    }

    // In a compose window, keep the whole panel inside it: cap the panel's height to the room
    // between its top and Gmail's Send row (less space for Gmail's own writing bar), and let it
    // scroll inside itself beyond that. Gmail's window doesn't scroll the panel into view.
    fit() {
      const p = this.el.panel;
      if (p.hidden) return;
      const dialog = this.body.closest('[role="dialog"]');
      if (!dialog) { p.style.maxHeight = ''; return; }   // inline reply: the page scrolls; CSS cap applies
      const send = [...dialog.querySelectorAll('[role="button"]')].find((b) =>
        /^Send\b/.test((b.getAttribute('data-tooltip') || b.getAttribute('aria-label') || '').trim()));
      const floor = send ? send.getBoundingClientRect().top - 56 : dialog.getBoundingClientRect().bottom - 120;
      const room = Math.min(floor, window.innerHeight - 8) - p.getBoundingClientRect().top;
      p.style.maxHeight = Math.max(180, Math.floor(room)) + 'px';
    }

    // Whether the panel and the message body overlap on screen (null: can't tell yet).
    overlaps() {
      const a = this.host.getBoundingClientRect();
      const b = this.body.getBoundingClientRect();
      if (!a.height || !b.height) return null;
      return a.bottom > b.top + 1 && a.top < b.bottom - 1;
    }

    // The panel control showing at a point on the screen, if any.
    controlAt(x, y) {
      const inside = (r) => r.width && r.height && x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
      if (!inside(this.host.getBoundingClientRect())) return null;
      for (const el of this.root.querySelectorAll('button, summary, label, textarea, input[type="text"]')) {
        if (inside(el.getBoundingClientRect())) return el;
      }
      return null;
    }

    activate(el) {
      if (el.disabled) return;
      if (el.tagName === 'SUMMARY') el.parentElement.open = !el.parentElement.open;
      else if (el.tagName === 'LABEL') {
        const box = el.querySelector('input[type="checkbox"]');
        if (box) box.checked = !box.checked;
      }
      else if (actions.has(el)) actions.get(el)();
    }

    // Gmail's compose window moves the cursor back into the message body on any
    // click near it, and treats keys typed outside its own text fields as shortcuts.
    // From outside, the panel looks like part of the message area, so its clicks and
    // keys stop at the panel. If Gmail still gets in first, put the cursor back.
    isolate() {
      const wrap = this.el.wrap;
      for (const t of ['mousedown', 'mouseup', 'click', 'dblclick', 'auxclick', 'contextmenu',
                       'pointerdown', 'pointerup', 'touchstart', 'touchend', 'selectstart',
                       'focusin', 'focusout', 'dragstart', 'drop',
                       'keydown', 'keypress', 'keyup', 'beforeinput', 'input', 'paste', 'copy', 'cut',
                       'compositionstart', 'compositionupdate', 'compositionend', 'wheel']) {
        wrap.addEventListener(t, (e) => e.stopPropagation());
      }
      const typable = (el) => el && (el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT' && el.type === 'text'));
      wrap.addEventListener('mouseup', (e) => {
        if (typable(e.target) && this.root.activeElement !== e.target) e.target.focus();
      });
      wrap.addEventListener('keydown', (e) => {
        const el = e.target;
        if (!typable(el) || !e.defaultPrevented || e.key.length !== 1 || e.metaKey || e.ctrlKey || e.altKey) return;
        el.setRangeText(e.key, el.selectionStart, el.selectionEnd, 'end');
      });
    }

    build() {
      const e = (this.el = {});
      e.openBtn = h('button', { class: 'open', onclick: () => this.toggle() }, 'Write in my voice');
      e.infoBtn = h('button', { class: 'icon', title: 'Background and settings', 'aria-label': 'Background and settings',
                                onclick: () => { e.info.hidden = !e.info.hidden; } }, 'ⓘ');
      e.closeBtn = h('button', { class: 'icon', title: 'Close', 'aria-label': 'Close', onclick: () => this.toggle(false) }, '×');
      e.head = h('div', { class: 'head' }, h('span', { class: 'title', text: 'Write in my voice' }), e.infoBtn, e.closeBtn);
      e.useContext = h('input', { type: 'checkbox', checked: true });
      e.usedSummary = h('div', { class: 'usedsum', hidden: true });
      e.usedList = h('ul', { class: 'used' });
      e.info = h('div', { class: 'info', hidden: true },
        h('label', { class: 'opt', title: 'Sends your profile and up to 4 matching past emails to Claude with this request' },
          e.useContext, h('span', { text: 'Use my profile and past emails' })),
        e.usedSummary, e.usedList);
      e.useThread = h('input', { type: 'checkbox', checked: true });
      e.ctxText = h('span');
      e.ctx = h('label', { class: 'ctx', hidden: true }, e.useThread, e.ctxText);
      e.input = h('textarea', {
        placeholder: "What should it say? Leave it empty to rewrite what's in the email. ⌘↩ to write.",
        onkeydown: (ev) => {
          if (ev.key === 'Enter' && (ev.metaKey || ev.ctrlKey)) this.start();
          if (ev.key === 'Escape') this.toggle(false);
        },
      });
      e.writeBtn = h('button', { class: 'primary', onclick: () => this.start() }, 'Write');
      e.tips = h('details', { class: 'tips' }, h('summary', { text: 'Tips for good results' }),
        h('ul', { class: 'used' }, ...TIPS.map((t) => h('li', { text: t }))));
      e.moreContext = h('input', { type: 'checkbox' });
      e.ask = h('div', { class: 'ask' }, e.ctx, e.input,
        h('div', { class: 'row' }, e.writeBtn,
          h('label', { class: 'opt', title: 'Claude adds the 2–4 facts from your profile most relevant to this email' },
            e.moreContext, h('span', { text: 'Add more from my profile' }))),
        e.tips);
      e.status = h('div', { class: 'status' });
      e.tabA = h('button', { class: 'tab', onclick: () => this.setTab('A') }, 'Version A');
      e.tabB = h('button', { class: 'tab', onclick: () => this.setTab('B') }, 'Version B');
      e.tabs = h('div', { class: 'tabs', hidden: true }, e.tabA, e.tabB);
      e.text = h('pre', { class: 'text' });
      e.flags = h('ul', { class: 'flags', hidden: true });
      e.extras = h('div', { class: 'extras', hidden: true });
      e.draft = h('pre');
      e.details = h('details', {}, h('summary', { text: "Claude's plain draft (before your voice)" }), e.draft);
      e.change = h('input', {
        type: 'text', class: 'change', placeholder: 'Change it, e.g. "mention Tuesday" ↩',
        onkeydown: (ev) => {
          if (ev.key === 'Enter') { ev.preventDefault(); this.refine('custom'); }
          if (ev.key === 'Escape') this.toggle(false);
        },
      });
      e.insertBtn = h('button', { class: 'primary', onclick: () => this.insert() }, 'Insert');
      e.againBtn = h('button', { onclick: () => this.tryAgain() }, 'Try again');
      e.shorterBtn = h('button', { onclick: () => this.refine('shorter') }, 'Shorter');
      e.contextBtn = h('button', { title: 'Adds the most relevant facts from your profile and past emails',
                               onclick: () => this.refine('context') }, 'More context');
      e.undoBtn = h('button', { hidden: true, onclick: () => this.undo() }, 'Undo');
      e.foot = h('div', { class: 'foot' });
      e.editReq = h('button', { class: 'link', hidden: true, onclick: () => this.editRequest() }, 'Edit request');
      // The change row lives under a version once there is one; before that (or after you
      // edit the email yourself) it sits under the request box and acts on the email's text.
      e.actions = h('div', { class: 'row' }, e.change, e.insertBtn, e.againBtn, e.shorterBtn, e.contextBtn, e.undoBtn);
      e.slot = h('div', {}, e.actions);
      e.result = h('div', { class: 'result', hidden: true },
        e.tabs, e.text, e.flags, e.extras, e.details, e.slot,
        h('div', { class: 'footrow' }, e.foot, e.editReq));
      e.idleBox = h('div', { class: 'idle', hidden: true },
        h('div', { class: 'idlelabel', text: "Or change what's already in your email:" }));
      e.panel = h('div', { class: 'panel', hidden: true }, e.head, e.info, e.ask, e.idleBox, e.status, e.result);
      e.wrap = h('div', { class: 'wrap' }, h('div', { class: 'bar' }, e.openBtn), e.panel);
    }

    // With no version showing and nothing running, offer the change row for the email's own text.
    updateIdle() {
      const e = this.el;
      const idle = e.result.hidden && !this.pollToken && !this.submitting;
      e.idleBox.hidden = !(idle && !e.panel.hidden && composeText(this.body));
      if (!idle) return;
      e.idleBox.append(e.actions);
      e.insertBtn.hidden = e.againBtn.hidden = e.undoBtn.hidden = true;
      e.shorterBtn.hidden = e.contextBtn.hidden = e.change.hidden = false;
      this.fit();
    }

    editRequest() {
      this.showAsk = true;
      this.render();
      this.el.input.focus();
    }

    toggle(show) {
      const open = show === undefined ? this.el.panel.hidden : show;
      this.el.panel.hidden = !open;
      this.el.openBtn.hidden = open;   // the panel's own header has the name and ×
      if (!open) return;
      this.ctx = threadContext(this.body);
      if (this.ctx) {
        const last = this.ctx.messages[this.ctx.messages.length - 1];
        const who = (last.from || '').replace(/\s*<.*>$/, '') || 'this thread';
        this.el.ctxText.textContent = `Use the email thread for context (replying to ${who}${this.ctx.subject ? ' · ' + this.ctx.subject : ''})`;
      }
      this.el.ctx.hidden = !this.ctx;
      this.place();
      this.updateIdle();
      this.fit();
      this.el.input.focus();
    }

    setStatus(text, isError = false) {
      this.el.status.textContent = text || '';
      this.el.status.className = 'status' + (isError ? ' err' : '');
      this.el.status.hidden = !text;
    }

    async start() {
      this.showAsk = true;
      this.action = null;
      const description = this.el.input.value.trim();
      const text = composeText(this.body);
      let payload;
      if (description) {
        payload = { mode: 'write', description, text,
                    thread: this.ctx && this.el.useThread.checked ? this.ctx : null,
                    recipients: recipients(this.body), use_context: this.el.useContext.checked,
                    more_context: this.el.moreContext.checked };
      } else if (text) {
        // Rewrite what's in the email. Claude does it (since Dec 10), so the same options apply.
        payload = { mode: 'rewrite', text,
                    thread: this.ctx && this.el.useThread.checked ? this.ctx : null,
                    recipients: recipients(this.body), use_context: this.el.useContext.checked,
                    more_context: this.el.moreContext.checked };
      } else {
        this.setStatus('Type what you want to say first.', true);
        return;
      }
      await this.submit(payload, 'Writing…');
    }

    async refine(instruction) {
      const change = instruction === 'custom' ? this.el.change.value.trim() : '';
      if (instruction === 'custom' && !change) return;
      const status = instruction === 'shorter' ? 'Making it shorter…' : instruction === 'context'
        ? 'Adding more context…' : 'Making the change…';
      const text = composeText(this.body);
      const same = (a, b) => words(a).join(' ') === words(b).join(' ');
      const action = { shorter: 'Shorter', context: 'More context', custom: 'Change it', casual: 'More casual' }[instruction];
      if (this.jobId && this.inText && same(text, this.inText)) {
        // The email still holds the last version: refine it, keeping the chain of changes.
        this.action = action;
        const shownClaude = this.src && this.src.claude.current;
        const shownLibrary = this.src && this.src.library.current;
        await this.submit({ mode: 'refine', base: this.jobId, instruction,
                            change, direct_index: shownClaude ? shownClaude.index : null,
                            direct_indexes: { claude: shownClaude ? shownClaude.index : null,
                                              library: shownLibrary ? shownLibrary.index : null } }, status);
      } else {
        // His own text, or a version he edited by hand: change the email as it is now.
        if (!text) return this.setStatus("There's no text in the email to change.", true);
        this.action = action;
        this.inText = text;       // what the change note compares against
        this.original = null;     // Undo goes back to the email as it is now
        await this.submit({ mode: 'edit', text, instruction, change,
                            thread: this.ctx && this.el.useThread.checked ? this.ctx : null,
                            recipients: recipients(this.body) }, status);
      }
      if (instruction === 'custom') this.el.change.value = '';
    }

    async submit(payload, firstStatus) {
      this.el.writeBtn.disabled = true;
      this.el.result.hidden = true;
      this.el.idleBox.hidden = true;
      this.submitting = true;
      this.note = '';
      this.setStatus(firstStatus);
      const r = await call('POST', '/jobs', payload);
      this.el.writeBtn.disabled = false;
      this.submitting = false;
      if (!r.ok) return this.fail(r);
      this.jobId = r.data.id;
      this.job = null;
      const fresh = () => ({ seen: new Set(), current: null, shownAfter: null, waiting: true });
      this.src = { model: fresh(), claude: fresh(), library: fresh() };
      this.tab = 'A';
      this.inserted = null;
      this.started = Date.now();
      this.poll(this.jobId);
    }

    // A/B test: job.ab maps the tabs to two of "model" (Claude's draft in Patrick's voice via
    // his model), "claude" (Claude writing directly) and "library" (Claude writing directly with
    // his labeled email library), at random. Claude-direct versions carry a "variant".
    hasModel() {
      return !this.job || !this.job.ab || Object.values(this.job.ab).includes('model');
    }

    sourceName(source) {
      const j = this.job || {};
      if (source === 'library') return 'Claude + your email library';
      if (source === 'claude') return this.hasModel() ? 'Claude writing directly' : 'Claude, current setup';
      return `your model (${j.voice || 'v1'}), from Claude's draft`;
    }

    sourceOf(tab = this.tab) {
      return this.job && this.job.ab ? this.job.ab[tab] : 'model';
    }

    tabOf(source) {
      if (!this.job || !this.job.ab) return 'A';
      return this.job.ab.A === source ? 'A' : 'B';
    }

    pool(source) {
      if (!this.job) return [];
      if (source === 'model') return this.job.candidates || [];
      return (this.job.direct || []).filter((c) => (c.variant || 'claude') === source);
    }

    // Each call starts a fresh loop and retires the one before it. (Before Dec 10 a call
    // while the last loop was still finishing was ignored, so a quick second click left
    // the new job unwatched and its version never went in.)
    async poll(id) {
      const token = {};
      this.pollToken = token;
      const mine = () => this.jobId === id && this.pollToken === token;
      try {
        while (mine()) {
          const r = await call('GET', `/jobs/${id}`);
          if (!mine()) return;
          if (!r.ok) return this.fail(r);
          this.job = r.data;
          const modelDone = ['done', 'error', 'cancelled'].includes(this.job.status);
          const waited = (Date.now() - this.started) / 1000;
          const m = this.src.model;
          if (m.waiting && this.hasModel()) {
            const closestOk = waited > SHOW_BY_MAX_S || (waited > SHOW_BY_S && !this.job.busy);
            const c = this.pick(modelDone, closestOk);
            if (c) this.showIn('model', c, waited);
          }
          for (const source of Object.values(this.job.ab || {})) {
            if (source === 'model' || !this.src[source].waiting) continue;
            const c = this.pickClaude(source);
            if (c) this.showIn(source, c, waited);
          }
          this.render();
          if (modelDone && !this.job.busy) return;
          await sleep(300);
        }
      } finally {
        if (this.pollToken === token) this.pollToken = null;
      }
    }

    // Best unseen model version: one that passed the fact check and Claude's review if there
    // is one; a flagged one only when nothing else is coming.
    pick(finished, closestOk = false) {
      const seen = this.src.model.seen;
      const unseen = this.pool('model').filter((c) => !seen.has(c.index));
      const byRank = (a, b) => (a.superseded ? 1 : 0) - (b.superseded ? 1 : 0) || a.rank - b.rank;
      const checked = unseen.filter((c) => c.checked !== false);
      const clean = checked.filter((c) => !c.flags.length).sort(byRank);
      if (clean.length) return clean[0];
      if (closestOk && checked.length) return checked.sort(byRank)[0];
      if (finished && unseen.length) return unseen.sort(byRank)[0];
      return null;
    }

    pickClaude(source = 'claude') {
      const seen = this.src[source].seen;
      const ready = this.pool(source).filter((c) => !seen.has(c.index) && c.checked !== false);
      return ready.find((c) => !c.flags.length) || ready[0] || null;
    }

    showIn(source, c, seconds) {
      const s = this.src[source];
      const nothingShown = Object.values(this.src).every((x) => !x.current);
      s.current = c;
      s.seen.add(c.index);
      s.waiting = false;
      if (seconds && !s.shownAfter) s.shownAfter = seconds;
      if (nothingShown) this.tab = this.tabOf(source);   // show whichever is ready first
      if (nothingShown) this.showAsk = false;   // room for the result; "Edit request" brings it back
    }

    setTab(tab) {
      this.tab = tab;
      this.render();
    }

    render() {
      const j = this.job;
      if (!j) return;
      const e = this.el;
      const source = this.sourceOf();
      const s = this.src[source];
      const c = s.current;
      const anyShown = Object.values(this.src).some((x) => x.current);
      if (j.status === 'error' && !anyShown) {
        this.setStatus(j.error || 'Something went wrong.', true);
        return;
      }
      if (!anyShown) {
        const msg = {
          queued: 'Waiting for the model…',
          writing: this.hasModel() ? 'Writing the draft…'
            : Object.keys(j.ab || {}).length > 1 ? 'Writing both versions…' : 'Writing…',
          loading: 'Loading your model (first use after a break)…',
          voicing: 'Putting it in your voice…',
          cancelled: 'Stopped because another draft was started.',
        }[j.status];
        const checking = j.status === 'voicing' && j.candidates.some((x) => x.checked === false);
        if (j.status === 'done' && !j.candidates.length && !(j.direct || []).length) {
          this.setStatus('No version came back. Try again.', true);
        } else this.setStatus(checking ? 'Checking it against your request…' : msg || '');
        e.result.hidden = true;
        return;
      }
      // One version (no A/B tabs): a version with no flags goes straight into the email,
      // and the panel shrinks to the change controls. Undo puts back what was there before.
      if (c && this.autoMode() && !c.flags.length && this.autoDone !== this.key(c)) {
        this.autoDone = this.key(c);
        this.putIn(c, source);
      }
      const inBody = !!c && this.inBody === this.key(c);
      e.ask.hidden = !this.showAsk;
      this.setStatus(this.note);
      // Tabs (blind until you insert)
      const single = j.ab && Object.keys(j.ab).length < 2;   // one Claude version: no tabs, no test
      e.tabs.hidden = !j.ab || single;
      for (const [tab, el] of [['A', e.tabA], ['B', e.tabB]]) {
        const ts = this.sourceOf(tab);
        const src = this.src[ts];
        if (!src) continue;   // single mode has no Version B
        const failed = ts !== 'model' && ((j.direct_errors || {})[ts] || (this.hasModel() && j.direct_error)) &&
          !this.pool(ts).length;
        el.textContent = `Version ${tab}` + (src.current ? '' : failed ? ' (failed)' : ' (writing…)');
        el.className = 'tab' + (tab === this.tab ? ' active' : '');
      }
      if (!c) {
        const failed = source !== 'model' && ((j.direct_errors || {})[source] || (this.hasModel() && j.direct_error));
        e.text.textContent = failed ? `Claude couldn't write this one: ${failed}` : 'Still writing this version…';
        e.text.hidden = false;
        e.flags.hidden = e.extras.hidden = true;
        e.insertBtn.disabled = e.againBtn.disabled = true;
      } else {
        e.text.textContent = c.text;
        e.text.hidden = inBody;
        e.flags.replaceChildren(...c.flags.map((f) => h('li', { text: f })));
        e.flags.hidden = !c.flags.length;
        const extras = (c.review && c.review.extras) || [];
        const fixed = (c.repair && c.repair.fixed) || [];
        const notes = [];
        if (fixed.length) notes.push('Claude fixed: ' + fixed.join('; '));
        if (extras.length) notes.push('Not in your request: ' + extras.join('; '));
        e.extras.textContent = notes.join(' · ');
        e.extras.hidden = !notes.length;
        e.insertBtn.disabled = e.againBtn.disabled = false;
      }
      // Claude's plain draft would reveal which tab is which, so it waits until you insert.
      e.draft.textContent = j.draft || '';
      e.details.hidden = j.mode === 'rewrite' || source !== 'model' || (j.ab && !this.inserted);
      const used = j.context || {};
      const n = (used.emails || []).length;
      e.usedSummary.hidden = !used.profile && !n;
      e.usedSummary.textContent = 'Background used for this email: ' +
        [used.profile ? 'your profile' : '', n ? `${n} past email${n > 1 ? 's' : ''}` : ''].filter(Boolean).join(' + ');
      e.usedList.replaceChildren(...(used.emails || []).map((m) =>
        h('li', { text: `${m.date} · ${m.to ? 'to ' + m.to + ' · ' : ''}${m.subject}` })));
      e.shorterBtn.hidden = e.contextBtn.hidden = e.change.hidden = !j.can_refine;
      e.insertBtn.hidden = inBody;
      e.undoBtn.hidden = !this.original;
      e.editReq.hidden = !e.ask.hidden;
      const wasHidden = e.result.hidden;
      e.result.hidden = false;
      e.slot.append(e.actions);
      e.idleBox.hidden = true;
      if (wasHidden) this.place();
      e.foot.textContent = this.footText(source, c, inBody);
      this.fit();
    }

    footText(source, c, inBody) {
      const j = this.job;
      const busy = source !== 'model' ? ((j.direct_busy_by || {})[source] ?? j.direct_busy)
        : ['queued', 'voicing', 'writing', 'loading'].includes(j.status);
      const tabs = j.ab && Object.keys(j.ab).length > 1;
      if (!tabs) {
        if (inBody) return this.changeNote ? `${this.changeNote} Edit it there, or change it here.`
          : "It's in your email. Edit it there, or change it here.";
        if (c && c.flags.length) return 'Check the notes above, then Insert.';
        return busy ? 'Writing another version…' : '';
      }
      // A/B test modes (not in use since Dec 9): the old detailed footer.
      const s = this.src[source];
      const all = this.pool(source);
      const clean = all.filter((x) => x.checked !== false && !x.flags.length).length;
      const ready = s.shownAfter ? ` (ready in ${s.shownAfter.toFixed(0)} s)` : '';
      let check = '';
      if (c) {
        const reviewed = (c.review && !c.review.error) || (c.check && !c.check.error);
        check = c.flags.length ? 'check the flags against your request'
          : reviewed ? "Claude's checks OK" : 'fact check OK';
      }
      const parts = [`Version ${this.tab}${ready}`, check, `${all.length} written, ${clean} with no flags` +
        (busy ? ' · writing more in the background' : '')];
      if (this.inserted) parts.push(`You inserted Version ${this.inserted.tab}: ${this.sourceName(this.inserted.source)}`);
      return parts.filter(Boolean).join(' · ');
    }

    async tryAgain() {
      if (!this.job) return;
      this.action = 'Try again';
      const source = this.sourceOf();
      const s = this.src[source];
      if (source !== 'model') {
        const c = this.pickClaude(source);
        if (c) { this.showIn(source, c); this.render(); return; }
        s.current = null;
        s.waiting = true;
        this.render();
        const r = await call('POST', `/jobs/${this.jobId}/more`, { source });
        if (!r.ok) return this.fail(r);
        this.poll(this.jobId);
        return;
      }
      const finished = ['done', 'cancelled'].includes(this.job.status);
      const c = this.pick(finished);
      if (c) { this.showIn('model', c); this.render(); return; }
      s.current = null;
      s.waiting = true;
      this.render();
      if (finished) {
        const r = await call('POST', `/jobs/${this.jobId}/more`, {});
        if (!r.ok) return this.fail(r);
      }
      this.poll(this.jobId);
    }

    key(c) {
      return `${this.jobId}:${c.index}`;
    }

    // One version and no A/B tabs: versions go straight into the email.
    autoMode() {
      const j = this.job;
      return !!j && !(j.ab && Object.keys(j.ab).length > 1);
    }

    // Put a version in the email. The first time, keep what was there for Undo.
    putIn(c, source) {
      const before = insertText(this.body, c.text);
      if (!this.original) this.original = before;
      this.changeNote = '';
      if (this.action && this.inText) {
        const a = words(this.inText).length, b = words(c.text).length, n = wordsChanged(this.inText, c.text);
        this.changeNote = n === 0 ? `${this.action}: Claude returned the same email.`
          : `${this.action}: ${a} → ${b} words` + (n <= 6 ? ` (only ${n} word${n > 1 ? 's' : ''} changed).` : '.');
      }
      this.inText = c.text;
      this.action = null;
      this.inBody = this.key(c);
      this.showAsk = false;
      this.note = '';
      this.place();
      call('POST', `/jobs/${this.jobId}/inserted`, { index: c.index, source });
      this.inserted = { source, tab: this.tab };
      this.armSend(this.jobId);
    }

    insert() {
      const source = this.sourceOf();
      const c = this.src[source].current;
      if (!c) return;
      this.putIn(c, source);
      this.render();
    }

    undo() {
      if (!this.original) return;
      restore(this.body, this.original);
      this.original = null;
      this.inBody = null;
      this.inText = '';
      this.changeNote = '';
      this.armed = null;
      this.note = 'Put back what was there before. Insert brings this version back.';
      this.render();
    }

    // After Insert, record the email as sent, to measure how much it was edited.
    // Gmail's Send button and ⌘↩ both count. Nothing is recorded if the email isn't sent.
    armSend(jobId) {
      this.armed = jobId;
      if (this.sendHooked) return;
      this.sendHooked = true;
      const mine = (el) => {
        for (let a = el, i = 0; a && i < 25; a = a.parentElement, i++) if (a.contains(this.body)) return true;
        return false;
      };
      // Gmail sends on mousedown, and the compose box is gone by the time "click" fires,
      // so the email is read at pointerdown/mousedown (click stays as a fallback).
      // recordSent disarms itself, so this records once per Insert.
      const onPress = (e) => {
        if (!this.armed || (e.button !== undefined && e.button !== 0)) return;
        const b = e.target && e.target.closest && e.target.closest('[role="button"]');
        if (!b) return;
        const label = (b.getAttribute('data-tooltip') || b.getAttribute('aria-label') || '').trim();
        if (/^Send\b/.test(label) && mine(b)) this.recordSent();
      };
      for (const t of ['pointerdown', 'mousedown', 'click']) window.addEventListener(t, onPress, true);
      this.body.addEventListener('keydown', (e) => {
        if (this.armed && e.key === 'Enter' && (e.metaKey || e.ctrlKey)) this.recordSent();
      }, true);
    }

    recordSent() {
      const jobId = this.armed;
      this.armed = null;
      const text = composeText(this.body);
      if (jobId && text) call('POST', `/jobs/${jobId}/sent`, { text });
    }

    fail(r) {
      if (this.src) this.src.model.waiting = this.src.claude.waiting = false;
      let msg = (r.data && r.data.error) || r.error || 'Something went wrong.';
      if (r.kind === 'offline' && r.hosted) msg = "Can't reach the writing service. Check your internet connection and try again.";
      else if (r.kind === 'offline') msg = `Can't reach the writer on your Mac. It starts on its own at login; to start it now, run this in Terminal: ${START_CMD}`;
      else if (r.status === 403 && !r.hosted) msg = "The extension and the server don't match. Reload the extension at chrome://extensions, then refresh Gmail.";
      this.setStatus(msg, true);
      this.submitting = false;
      this.updateIdle();
    }
  }

  // ---------- clicks ----------

  // In a reply, Gmail's conversation view can keep clicks from reaching the panel:
  // a listener higher up that takes them first, or an invisible layer on top. So
  // mouse clicks on the panel's controls are handled here, at the top of the page,
  // before Gmail sees them. Keyboard use goes through the controls as usual.
  function route(e) {
    if (!e.isTrusted || e.button !== 0 || (e.type === 'click' && e.detail === 0)) return;
    for (const p of live) {
      if (!p.host.isConnected) {
        if (!p.body.isConnected) live.delete(p);
        continue;
      }
      const el = p.controlAt(e.clientX, e.clientY);
      if (!el) continue;
      const reached = e.composedPath().includes(p.host);
      // Something visible of Gmail's (a menu, contact suggestions) is on top: it gets the click.
      if (!reached && !seeThrough(e.clientX, e.clientY, p.host)) return;
      e.stopPropagation();
      // Gmail doesn't see the click, and the browser places the cursor in the text box.
      const typing = el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT' && el.type === 'text');
      // The browser handles these itself when the click reaches the panel: the cursor goes
      // into a text box, and a label or its checkbox toggles the box. (Toggling it here too
      // undid a click on the box itself.)
      if ((typing || el.tagName === 'LABEL') && reached) return;
      if (e.cancelable) e.preventDefault();
      if (typing) {
        if (p.root.activeElement !== el) el.focus();
      } else if (e.type === 'click') {
        p.activate(el);
      }
      return;
    }
  }

  // Whether what's on top of the panel at (x, y) shows nothing there itself: no
  // background on it or on anything between it and the panel's surroundings.
  function seeThrough(x, y, host) {
    let el = document.elementFromPoint(x, y);
    while (el && !el.contains(host)) {
      const s = getComputedStyle(el);
      if (s.backgroundImage !== 'none' || !/^rgba\(.*,\s*0\)$/.test(s.backgroundColor)) return false;
      el = el.parentElement;
    }
    return true;
  }

  for (const t of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
    window.addEventListener(t, route, true);
  }

  // ---------- attach to compose boxes as they appear ----------

  function scan() {
    for (const body of document.querySelectorAll(BODY_SEL)) {
      if (!body.parentElement) continue;
      const panel = panels.get(body);
      if (panel) {
        // Gmail sometimes re-renders around the compose box; put the button back.
        if (!panel.host.isConnected || panel.unplaced) panel.place();
        continue;
      }
      try {
        panels.set(body, new Panel(body));
      } catch (err) {
        console.warn('Write as Patrick: could not attach to a compose box', err);
      }
    }
  }

  let timer = null;
  new MutationObserver(() => {
    clearTimeout(timer);
    timer = setTimeout(scan, 250);
  }).observe(document.body, { childList: true, subtree: true });
  scan();
})();

// Shared by the welcome page and its tests (node test_mailparse.js): turns Gmail API messages
// into the user's own words, and the settings friends need. Nothing here sends anything anywhere.

const SERVER = 'https://YOUR-APP.fly.dev';   // your deployed server (see server/README.md)
const OWNER = 'the owner';   // who runs the service, shown in messages

// Private topics (health, money, family estate). Emails that
// match start unticked in the review, and the server leaves them out too.
const PRIVATE = new RegExp(String.raw`\b(therap(y|ist|ists)|prescriptions?|pharmacy|medications?|diagnos\w*|doctors?|physicians?|dermatolog\w*|surgery|surgeon|hospital|clinic|medical|health insurance|copay|deductible|psychiatr\w*|counsel(ing|or)|dentist|MRI|biopsy|IRA|RMD|401\(?k\)?|roth|brokerage|tax return|taxes|W-?2|1099|(?<!real )estate|probate|executor|inheritance|beneficiar(y|ies)|trustee|social security|SSN|routing number|account number|net worth|salary|compensation|passport|driver'?s license|tax|1099\w*|funeral|memorial|obit\w*|condolences?|passed away|hospice|patients?|prior authorization|dental|x-?rays?|consents?|chiropract\w*|insurance claim|process your claim|offer letter|termination|severance|benefits enrollment|\$\d{2,3}k|investors?|investments?|ETFs?|payment confirmation|date of birth|DOB|personal details)\b`, 'i');
const PHONE = /(?<!\d)(\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]\d{4}(?!\d)/g;
const NOISE_SUBJECT = /unsubscribe|receipt|^\s*(test|xyz)\s*$/i;
const NO_REPLY = /(no-?reply|donotreply|notifications?@|mailer-daemon)/i;

function b64url(data) {
  const bin = atob(data.replace(/-/g, '+').replace(/_/g, '/'));
  const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0));
  return new TextDecoder('utf-8').decode(bytes);
}

function header(msg, name) {
  const h = ((msg.payload && msg.payload.headers) || []).find((x) => x.name.toLowerCase() === name);
  return h ? h.value : '';
}

function addresses(value) {
  // "A B <a@b.com>, c@d.com" -> ["A B <a@b.com>", "c@d.com"]
  return (value.match(/("[^"]*"|[^,])+/g) || []).map((s) => s.trim()).filter((s) => s.includes('@'));
}

function partText(part, type) {
  if (!part) return '';
  if (part.mimeType === type && part.body && part.body.data) return b64url(part.body.data);
  for (const p of part.parts || []) {
    const t = partText(p, type);
    if (t) return t;
  }
  return '';
}

function htmlToText(html) {
  return html.replace(/<br\s*\/?>/gi, '\n').replace(/<\/(p|div|li|tr)>/gi, '\n').replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&#39;/g, "'")
    .replace(/&quot;/g, '"');
}

// Only the sender's own words: no quoted reply, forwarded message or signature.
function ownText(text) {
  const lines = text.replace(/\r\n/g, '\n').split('\n');
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i];
    // "On Mon, Dec 8, 2026 at 9:00 AM Jeff <j@x.com> wrote:" (Gmail sometimes wraps it onto two lines)
    if (/^On\s.+/.test(l) && (/wrote:\s*$/.test(l) || /wrote:\s*$/.test(lines[i + 1] || ''))) break;
    if (/^-{2,}\s*(Original Message|Forwarded message)/i.test(l) || /^-- ?$/.test(l)) break;
    if (/^(From|Sent|To):\s/.test(l) && out.length) break;   // Outlook-style quoted header
    if (/^Sent from my (iPhone|iPad|Android)/i.test(l)) break;
    if (/^>/.test(l)) continue;
    out.push(l);
  }
  return out.join('\n').replace(/\n{3,}/g, '\n\n').trim();
}

// A Gmail API message (format=full) -> {id, date, to, cc, subject, text, private} or null to skip.
function parseMessage(msg, myAddresses = []) {
  const subject = header(msg, 'subject');
  const to = addresses(header(msg, 'to'));
  const cc = addresses(header(msg, 'cc'));
  const mine = myAddresses.map((a) => a.toLowerCase());
  const others = [...to, ...cc].filter((a) => !mine.some((m) => a.toLowerCase().includes(m)));
  if (!others.length || NOISE_SUBJECT.test(subject) || others.every((a) => NO_REPLY.test(a))) return null;
  let body = partText(msg.payload, 'text/plain');
  if (!body) body = htmlToText(partText(msg.payload, 'text/html'));
  if (!body && msg.payload && msg.payload.body && msg.payload.body.data) body = b64url(msg.payload.body.data);
  const text = ownText(body).replace(PHONE, '[PHONE]');
  if (text.split(/\s+/).filter(Boolean).length < 3) return null;
  const ms = Number(msg.internalDate || Date.parse(header(msg, 'date')) || 0);
  const date = new Date(ms).toISOString().slice(0, 10);
  return { id: msg.id, thread: msg.threadId, date, to, cc, subject, text: text.slice(0, 4000),
           private: PRIVATE.test(subject + ' ' + text) };
}

// Name and address of the first person an email went to, for grouping in the review.
function recipientKey(email) {
  const first = email.to[0] || email.cc[0] || '';
  const m = first.match(/^\s*"?([^"<]*?)"?\s*<([^>]+)>/);
  const addr = (m ? m[2] : first).trim().toLowerCase();
  return { addr, name: (m && m[1].trim()) || addr };
}

if (typeof module !== 'undefined') module.exports = { parseMessage, ownText, recipientKey, PRIVATE, SERVER };

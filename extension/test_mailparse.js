// node test_mailparse.js : checks the in-browser parsing of Gmail API messages (no network).
const m = require('./mailparse.js');
const enc = (s) => Buffer.from(s, 'utf8').toString('base64').replace(/\+/g, '-').replace(/\//g, '_');
const msg = (id, headers, parts, internalDate = '1765400000000') => ({
  id, threadId: 't' + id, internalDate,
  payload: { mimeType: 'multipart/alternative', headers: Object.entries(headers).map(([name, value]) => ({ name, value })), parts },
});
const plain = (t) => ({ mimeType: 'text/plain', body: { data: enc(t) } });
const html = (t) => ({ mimeType: 'text/html', body: { data: enc(t) } });
let fails = 0;
const check = (name, ok, got) => { console.log((ok ? 'PASS ' : 'FAIL ') + name + (ok ? '' : '  got: ' + JSON.stringify(got))); if (!ok) fails++; };
const ME = ['pat@gmail.com'];

let r = m.parseMessage(msg('1', { To: 'Jeff Lee <jeff@acme.com>', Subject: 'Re: Role' },
  [plain('Hi Jeff,\n\nTuesday works – call me at 917-555-1234. Café?\n\nThanks,\nPat\n\nOn Mon, Dec 8, 2026 at 9:00 AM Jeff Lee <jeff@acme.com>\nwrote:\n> Does Tuesday work?'),
   html('<p>ignored</p>')]), ME);
check('keeps own words, cuts the quoted reply', r && r.text.startsWith('Hi Jeff,') && !r.text.includes('Does Tuesday') && r.text.endsWith('Pat'), r);
check('masks phone numbers', r.text.includes('[PHONE]') && !r.text.includes('555'), r.text);
check('decodes UTF-8 (– and é)', r.text.includes('–') && r.text.includes('Café'), r.text);
check('date from internalDate', /^\d{4}-\d{2}-\d{2}$/.test(r.date), r.date);
check('groups by first recipient', JSON.stringify(m.recipientKey(r)) === JSON.stringify({ addr: 'jeff@acme.com', name: 'Jeff Lee' }), m.recipientKey(r));

r = m.parseMessage(msg('2', { To: '"Lee, Jeff" <jeff@acme.com>, sam@x.com', Cc: 'pat@gmail.com', Subject: 'Hi' },
  [html('<div>Hey both,<br>Dinner at 7?<br></div><div>-- <br>Pat Signature</div>')]), ME);
check('HTML-only email, quoted name with comma, cuts signature',
  r && r.to.length === 2 && r.text.includes('Dinner at 7?') && !r.text.includes('Signature'), r);

check('skips mail only to myself', m.parseMessage(msg('3', { To: 'pat@gmail.com', Subject: 'note' }, [plain('remember the milk please now')]), ME) === null);
check('skips no-reply recipients', m.parseMessage(msg('4', { To: 'no-reply@shop.com', Subject: 'Order' }, [plain('where is my order please')]), ME) === null);
check('skips receipts', m.parseMessage(msg('5', { To: 'a@b.com', Subject: 'Your receipt' }, [plain('thanks for the receipt here')]), ME) === null);
check('skips near-empty emails', m.parseMessage(msg('6', { To: 'a@b.com', Subject: 'x' }, [plain('ok')]), ME) === null);
r = m.parseMessage(msg('7', { To: 'Dr Smith <dr@clinic.com>', Subject: 'Refill' }, [plain('Could you refill my prescription this week?')]), ME);
check('flags private topics', r && r.private === true, r);
r = m.parseMessage(msg('8', { To: 'a@b.com', Subject: 'Fwd: deck' }, [plain('See the deck below!\n\n---------- Forwarded message ---------\nFrom: X\nsecret deck')]), ME);
check('cuts forwarded text', r && r.text === 'See the deck below!', r);
r = m.parseMessage(msg('9', { To: 'a@b.com', Subject: 'Re: x' }, [plain('Sounds great to me!\n\nSent from my iPhone\n\n> earlier')]), ME);
check('cuts "Sent from my iPhone"', r && r.text === 'Sounds great to me!', r);
console.log(fails ? `\n${fails} failed` : '\nAll passed.');
process.exit(fails ? 1 : 0);

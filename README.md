# Write in my voice

A Gmail button that writes emails the way you actually write them. You describe the email ("tell Jeff
Tuesday works, and ask if he can send the deck first"), and it writes it in your own voice (your greetings,
sign-offs, length and phrasing) and puts it straight into the compose box. It never sends anything.

I built it for myself, then turned it into a hosted product a handful of friends use, with sign-up, automated
per-person setup, spending caps and a privacy review step. Built with Claude (Opus 5.5) over about two weeks
in December 2026.

> **Demo:** [watch the 2-minute video](https://www.loom.com/share/a9f1280707874848a5673dd5d054798e) · The setup flow runs without a Google account in demo mode
> (`welcome.html?demo`).

---

## The question I was trying to answer

AI drafts are easy to spot: "I hope this message finds you well," em dashes, "Best regards." I wanted emails
my friends couldn't tell from mine. The open question was **how**: fine-tune a model on my own emails, or
give a frontier model the right context? Published research doesn't settle it for one person's email, so I
tested both on my own data.

## What I tried, and what the data said

**1. Measure the voice.** I exported 2.5 years of sent mail, cleaned and scrubbed 208 emails, and labeled
each one by audience, tone and purpose. From those I wrote a style guide with real counts (43% of my emails
use an exclamation point; zero semicolons; zero em dashes; "Hi Name," 107 times).

**2. Fine-tune a model ($4).** I trained Qwen3.5-9B (LoRA) on 147 pairs of *generic AI draft → my real
email*, so the model learned to turn any draft into my voice. It runs locally on a 16 GB MacBook (4-bit
MLX, ~3 s per email). It picked up my habits but sometimes changed facts, so I added a fact checker
(numbers, names, times, invented pleasantries) and best-of-3 sampling.

**3. Retrain with better data ($8).** Version 2 added recipient/tone labels and two more input styles per
email (reordered drafts and short briefs), plus a 20-email held-out set. On held-out emails:

| | v1 | v2 |
|---|---|---|
| Fact slips | 8% | **3%** |
| Sign-off matches mine | 47% | **62%** |
| Greeting matches mine | 54% | **71%** |

**4. Test it blind, in real use.** The Gmail button showed two versions side by side without saying
which was which: the fine-tuned model, or Claude writing directly with my style guide, profile and my six
most similar past emails. **I picked Claude's version 6 times out of 6.** So I turned the fine-tuned path
off. A second blind test (Claude vs. Claude plus my entire labeled email library) gave near-identical emails,
so the extra cost wasn't worth it either.

**5. Learn from edits.** When I change an inserted email before sending, the button saves what I changed
and shows Claude my 8 most recent edits next time ("written" → "sent"), so it learns patterns, not facts.

**Lesson:** for one person's voice, the context you give a strong model (measured habits, real examples,
the same person's past emails, your own corrections) beat a custom model. The fine-tuning work still paid
off: it produced the labeled data, the style measurements and the fact checks the final product uses.

## The product (friends version)

```
Chrome extension (Gmail)  ──►  Hosted server (Fly.io)  ──►  Claude API
  · button + panel in compose     · per-user accounts, caps      · writes, checks, refines
  · setup pages                   · style guide, profile, emails
  · reads sent mail in-browser    · SQLite on an encrypted volume
```

**Setup takes about 5 minutes and no technical steps:**
1. Sign in with Google (invite-only). The extension reads your newest 500 sent emails **in your browser**.
2. **You review them before anything is uploaded.** Emails that look private (health, money, family
   matters) start unticked.
3. The server repeats what I did by hand: Claude labels each email (audience, tone, purpose, AI-written),
   code measures your habits, and Claude writes your style guide and profile from the counts.
4. Optionally upload a résumé, which fills in career facts emails alone miss. (Tested on my own data, the
   automatic style guide closely matched my hand-built one, but the profile caught only about a third of my
   career facts. Hence the résumé step.)
5. Review your profile. Anything Claude guessed is marked **(Check)** and is never stated in an email until
   you confirm it.

**In Gmail:** click **Write in my voice**, describe the email, press Write. The version goes straight into
the email, with buttons for Try again, Shorter, More context (adds relevant facts from your profile and past
emails) and a free-text "Change it". Every version is checked by a second Claude pass for wrong facts,
dropped points, unrequested additions and tone before it is shown.

**Costs I measured:** setup about $0.50–2 per person; about 3–10 cents per email. Each person has a
monthly cap.

## Privacy and safety choices

- The extension never sends email. It reads sent mail with a read-only Gmail permission, then revokes the
  access token.
- Nothing leaves the browser until the person reviews and ticks the emails to share. Private-topic emails
  are excluded server-side too.
- Tokens are stored hashed; admin endpoints need a separate secret; requests from web pages are refused.
- Users can delete their account and everything stored for it from the settings page.
- Job records keep timings and costs, never email text.

## What's in this repository

| Folder | What it is |
|---|---|
| `extension/` | Chrome extension (Manifest V3): Gmail panel (`content.js`), setup and settings pages (`welcome.*`), sent-mail parsing (`mailparse.js`), demo mode (`demo.js`) |
| `server/` | Hosted server: API and setup pipeline (`app.py`), prompts (`prompts.py`), habit measurement (`stats.py`), storage (`store.py`), admin CLI, tests with Claude stubbed out |
| `experiments/fine-tuning/` | The fine-tuning experiment: training-pair builder, fact checker, local rewrite with best-of-3, held-out evaluation, LoRA adapter merge |

My emails, profile, training data, evaluations and model weights are **not** included.

## Running it

- **Tests (no API calls):** `cd server && python test_app.py` and `cd extension && node test_mailparse.js`.
- **Demo:** load `extension/` unpacked in Chrome, then open its options page with `?demo`.
- **Deploy your own:** see [server/README.md](server/README.md).

## License

All rights reserved. Shared as a portfolio piece.

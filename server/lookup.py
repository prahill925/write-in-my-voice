"""Search one user's sent emails (runs on the server, per user).

Copied from scripts/mail_lookup.py (Patrick's local button) with one change: it takes the
emails as a list instead of reading context/sent-index.jsonl.

search(): background facts for Claude (strong matches only).
similar(): voice examples, with emails to the current recipients first.
"""
import math
import re
from collections import Counter
from datetime import date

MAX_RESULTS = 4
MIN_SCORE = 7.0          # below this, nothing is specific enough to be worth sending
PER_THREAD = 2
MAX_CHARS_EACH = 1500
MIN_SHARE_OF_TOP = 0.5   # keep results scoring at least half the best one
MIN_TERMS = 2            # ...that match at least this many distinct query words (or a recipient)

STOP = set("""
a about above after again all also am an and any are as at be because been before being below between both but by
can could did do does doing down during each few for from further had has have having he her here hers him his how i
if in into is it its just me more most my no nor not now of off on once only or other our out over own same she should
so some such than that the their them then there these they this those through to too under until up very was we were
what when where which while who whom why will with would you your yours
email emails write writing reply respond say tell ask asking let know thanks thank please want would like
hi hello dear best regards patrick new message note quick also make sure explain explaining include mention
him her them someone something get got going go week weeks day days time today tomorrow next last few
i'll i'm i've i'd it's that's don't can't won't let's see sound sounds good great fine okay ok sure yes
minute minutes chat call meet meeting context done particularly really just still back
""".split())

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def tokens(text):
    out = []
    for w in re.findall(r"[a-z0-9][a-z0-9'&.-]*", (text or "").lower()):
        w = w.strip("'.-&")
        if len(w) < 2 or w in STOP or w.isdigit():
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


class Lookup:
    def __init__(self, emails):
        self.emails = list(emails)   # dicts: id, date (YYYY-MM-DD), to, cc, subject, text
        self.docs = []
        df = Counter()
        for e in self.emails:
            people = " ".join(e.get("to", []) + e.get("cc", []))
            toks = tokens(e["subject"]) * 2 + tokens(people.replace("@", " ").replace(".", " ")) + tokens(e["text"])
            tf = Counter(toks)
            self.docs.append((tf, len(toks), {a.lower() for a in EMAIL_RE.findall(people)}))
            df.update(tf.keys())
        n = max(1, len(self.docs))
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}
        self.avgdl = sum(l for _, l, _ in self.docs) / n if self.docs else 1
        dates = [date.fromisoformat(e["date"]) for e in self.emails] or [date.today()]
        self.newest, self.oldest = max(dates), min(dates)

    def __len__(self):
        return len(self.emails)

    def search(self, query, recipients=(), k=MAX_RESULTS):
        """query: free text (request, subject, names). recipients: email addresses."""
        q = set(tokens(query))
        addrs = {a.lower() for a in recipients if "@" in a}
        if not self.docs or (not q and not addrs):
            return []
        span = max(1, (self.newest - self.oldest).days)
        scored = []
        for e, (tf, dl, people) in zip(self.emails, self.docs):
            matched = [t for t in q if t in tf]
            score = 0.0
            for t in matched:
                f = tf[t]
                score += self.idf[t] * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * dl / self.avgdl))
            to_them = bool(addrs & people)
            if to_them:
                score += 6.0
            if score <= 0 or (len(matched) < MIN_TERMS and not to_them):
                continue
            age = (self.newest - date.fromisoformat(e["date"])).days / span
            scored.append((score * (1.0 - 0.3 * age), e))
        if not scored or max(s for s, _ in scored) < MIN_SCORE:
            return []
        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[0][0]
        out, threads = [], Counter()
        for s, e in scored:
            if s < MIN_SHARE_OF_TOP * top or len(out) >= k:
                break
            thread = re.sub(r"^((re|fwd?|fw)\s*:\s*)+", "", e["subject"].lower()).strip()
            if threads[thread] >= PER_THREAD:   # variety over repetition
                continue
            threads[thread] += 1
            out.append({**e, "text": e["text"][:MAX_CHARS_EACH], "score": round(s, 2)})
        return out


    def similar(self, query, recipients=(), k=6, min_words=12, max_words=220, same_person=3):
        """Patrick's emails most like this request, as voice examples: no minimum score,
        one per thread, skipping notes too short or letters too long to show his everyday voice.
        Up to `same_person` emails to the current recipients come first (newest first, short notes
        allowed), marked as such, since they show how he writes to this person."""
        q = set(tokens(query))
        addrs = {a.lower() for a in recipients if "@" in a}
        scored, theirs = [], []
        for e, (tf, dl, people) in zip(self.emails, self.docs):
            n = len(e["text"].split())
            to_them = bool(addrs & people)
            if n > max_words or n < (5 if to_them else min_words):
                continue
            score = sum(self.idf[t] * tf[t] * 2.2 / (tf[t] + 1.2 * (0.25 + 0.75 * dl / self.avgdl)) for t in q if t in tf)
            (theirs if to_them else scored).append((score, e["date"], e))
        theirs.sort(key=lambda x: x[1], reverse=True)          # his latest tone with them
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)   # ties: newer first
        out, threads = [], set()
        for group, cap in ((theirs, same_person), (scored, k)):
            taken = 0
            for _, _, e in group:
                if len(out) >= k or taken >= cap:
                    break
                thread = re.sub(r"^((re|fwd?|fw)\s*:\s*)+", "", e["subject"].lower()).strip()
                if thread in threads:
                    continue
                threads.add(thread)
                taken += 1
                mark = f"[Sent to this same person, {e['date']}]\n" if group is theirs else ""
                out.append(mark + e["text"][:1200])
        return out


def describe(emails):
    """Short lines for the panel and the log: date, people, subject."""
    lines = []
    for e in emails:
        to = ", ".join(re.sub(r"\s*<.*?>", "", p) for p in e.get("to", [])[:2])
        lines.append({"date": e["date"], "to": to, "subject": e["subject"][:90]})
    return lines

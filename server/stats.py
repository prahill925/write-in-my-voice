"""Measure a person's writing habits from their sent emails, the way Patrick's style guide was built
(counts over 186 emails), so Claude writes a new user's guide from numbers, not impressions.

measure(emails, first_name) -> dict with "overall" and "by_audience" (each: count, length, greetings,
sign-offs, punctuation and wording habits, openers, repeated phrases). Emails are dicts with "text"
and optionally "audience" and "ai_written" (from Claude's labels); AI-written ones are left out.
pick_examples(emails) -> a few typical emails per audience, like Patrick's examples.md.

Pure standard library; test with: python3 stats.py (runs on Patrick's sent index if present).
"""
import re
import statistics
import sys
from collections import Counter

GREETING = re.compile(r"^(hi|hey|hello|dear|good (morning|afternoon|evening)|morning|hiya|yo|greetings|happy \w+)\b", re.I)
CLOSINGS = re.compile(r"^(thanks|thank you|thx|best|cheers|regards|best regards|kind regards|warm regards|sincerely|"
                      r"talk soon|speak soon|see you|love|xo|all the best|take care|appreciate it|many thanks|"
                      r"thanks so much|thanks again|thank you so much|have a great \w+)\b", re.I)
CONTRACTED = re.compile(r"\b(i'm|i've|i'd|i'll|it's|that's|don't|can't|won't|didn't|isn't|you're|we're|"
                        r"they're|let's|there's|wasn't|couldn't|wouldn't|shouldn't|aren't|haven't)\b", re.I)
EXPANDED = re.compile(r"\b(i am|i have|i would|i will|it is|that is|do not|cannot|can not|will not|did not|is not|"
                      r"you are|we are|they are|let us|there is|was not|could not|would not|should not|are not|have not)\b", re.I)
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
STOP = set("the a an and or but to of in on for at with is it this that i you we be are was my your our me "
           "as so if from by just also have has had will would can could".split())


def lines_of(text):
    return [l.strip() for l in text.strip().splitlines() if l.strip()]


def greeting_of(text):
    ls = lines_of(text)
    if not ls:
        return "(none)"
    first = ls[0]
    if len(first.split()) <= 6 and (GREETING.match(first) or re.fullmatch(r"[A-Z][\w'.-]*( [A-Z][\w'.-]*)?[,!]", first)):
        words = first.split()
        out = []
        for i, w in enumerate(words):
            core = re.sub(r"[^\w']", "", w)
            if i > 0 and core[:1].isupper() and core.lower() not in ("all", "everyone", "team", "both", "guys", "folks"):
                out.append("Name" + re.sub(r"[\w']", "", w[len(w.rstrip(',!:.')):]))
            else:
                out.append(w)
        g = " ".join(out)
        g = re.sub(r"(Name )+Name", "Name", g)
        return g if GREETING.match(first) else "Name,"
    return "(no greeting)"


def signoff_of(text, first_name):
    ls = lines_of(text)[-3:]
    if not ls:
        return "(none)"
    name = (first_name or "").lower()
    last = ls[-1]
    is_name = len(last.split()) <= 3 and (last.lower().lstrip("-– ").startswith(name) if name else False)
    if is_name and last.startswith(("-", "–")):
        return f"-{first_name}"
    if is_name:
        prev = ls[-2] if len(ls) >= 2 else ""
        if prev and len(prev.split()) <= 5 and (CLOSINGS.match(prev) or prev.endswith(",")):
            return f"{prev} / {first_name}"
        return f"(name only: {first_name})"
    if len(last.split()) <= 5 and CLOSINGS.match(last):
        return f"{last} (no name)"
    return "(no sign-off)"


def body_of(text):
    """Text without the greeting line and the last two short lines (sign-off), for wording counts."""
    ls = lines_of(text)
    if ls and greeting_of(text) not in ("(no greeting)", "(none)"):
        ls = ls[1:]
    while ls and len(ls[-1].split()) <= 5 and len(ls) > 1:
        ls = ls[:-1]
    return "\n".join(ls)


def pct(n, d):
    return round(100 * n / d) if d else 0


def opener_of(text):
    b = body_of(text)
    first = re.split(r"(?<=[.!?])\s", b.strip(), maxsplit=1)[0] if b.strip() else ""
    words = first.split()[:5]
    return " ".join(words) if words else ""


def phrases(texts, min_emails=3, top=25):
    seen = Counter()
    for t in texts:
        toks = re.findall(r"[a-z']+", body_of(t).lower())
        grams = set()
        for n in (3, 4):
            for i in range(len(toks) - n + 1):
                g = toks[i:i + n]
                if sum(w not in STOP for w in g) >= 1:
                    grams.add(" ".join(g))
        seen.update(grams)
    common = [(g, c) for g, c in seen.most_common(400) if c >= min_emails]
    out = []
    for g, c in common:   # skip a 3-gram already inside a kept 4-gram with the same count
        if any(g in k and c == kc for k, kc in out):
            continue
        out.append((g, c))
        if len(out) >= top:
            break
    return [f"{g} ({c})" for g, c in out]


def group_stats(emails, first_name):
    texts = [e["text"] for e in emails]
    n = len(texts)
    if not n:
        return {"count": 0}
    words = [len(t.split()) for t in texts]
    bodies = [body_of(t) for t in texts]
    total_words = sum(len(b.split()) for b in bodies) or 1
    contracted = sum(len(CONTRACTED.findall(b)) for b in bodies)
    expanded = sum(len(EXPANDED.findall(b)) for b in bodies)
    sentences = [s for b in bodies for s in re.split(r"(?<=[.!?])\s+", b) if len(s.split()) >= 2]
    sent_len = [len(s.split()) for s in sentences] or [0]
    paras = [len([p for p in re.split(r"\n\s*\n", t.strip()) if p.strip()]) for t in texts]
    has = lambda rx: sum(1 for b in bodies if re.search(rx, b))
    return {
        "count": n,
        "words_median": int(statistics.median(words)),
        "words_under_100_pct": pct(sum(w < 100 for w in words), n),
        "words_over_200_pct": pct(sum(w > 200 for w in words), n),
        "paragraphs_median": int(statistics.median(paras)),
        "sentence_words_median": int(statistics.median(sent_len)),
        "greetings": [f"{g} ({c})" for g, c in Counter(greeting_of(t) for t in texts).most_common(6)],
        "signoffs": [f"{s} ({c})" for s, c in Counter(signoff_of(t, first_name) for t in texts).most_common(6)],
        "openers": [f"{o} ({c})" for o, c in Counter(opener_of(t) for t in texts).most_common(8) if o and c >= 2],
        "exclamation_emails_pct": pct(has(r"!"), n),
        "question_emails_pct": pct(has(r"\?"), n),
        "contractions_per_100_words": round(100 * contracted / total_words, 1),
        "contracted_vs_expanded": f"{contracted}:{expanded}",
        "em_dash_emails_pct": pct(has("—"), n),
        "spaced_hyphen_emails_pct": pct(has(r"\s-\s"), n),
        "semicolon_emails_pct": pct(has(";"), n),
        "ellipsis_emails_pct": pct(has(r"\.\.\.|…"), n),
        "emoji_emails_pct": pct(sum(1 for b in bodies if EMOJI.search(b)), n),
        "parentheses_emails_pct": pct(has(r"\("), n),
        "bullets_emails_pct": pct(has(r"(?m)^\s*([-*•]|\d+[.)])\s"), n),
        "lowercase_start_pct": pct(sum(1 for b in bodies if b[:1].islower()), n),
        "laughs_emails_pct": pct(has(r"\b(haha+|lol|lmao)\b"), n),
    }


def measure(emails, first_name):
    own = [e for e in emails if not e.get("ai_written")]
    by = {}
    for e in own:
        by.setdefault(e.get("audience") or "Unlabeled", []).append(e)
    out = {"emails_measured": len(own), "left_out_as_ai_written": len(emails) - len(own),
           "overall": group_stats(own, first_name), "repeated_phrases": phrases([e["text"] for e in own]),
           "by_audience": {a: group_stats(es, first_name) for a, es in sorted(by.items(), key=lambda x: -len(x[1]))
                           if len(es) >= 3}}
    return out


def pick_examples(emails, per_audience=3, min_words=12, max_words=220):
    """Typical emails per audience (closest to that audience's median length, newest first on ties)."""
    by = {}
    for e in emails:
        n = len(e["text"].split())
        if e.get("ai_written") or not (min_words <= n <= max_words) or not e.get("audience"):
            continue
        by.setdefault(e["audience"], []).append(e)
    picks = []
    for aud, es in by.items():
        med = statistics.median(len(e["text"].split()) for e in es)
        es = sorted(es, key=lambda e: (abs(len(e["text"].split()) - med), -int(e["date"].replace("-", ""))))
        threads = set()
        for e in es:
            key = re.sub(r"^((re|fwd?|fw)\s*:\s*)+", "", (e.get("subject") or "").lower()).strip()
            if key in threads:
                continue
            threads.add(key)
            picks.append({"id": e["id"], "audience": aud})
            if sum(p["audience"] == aud for p in picks) >= per_audience:
                break
    return picks


if __name__ == "__main__":
    import json
    from pathlib import Path
    idx = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("sent-index.jsonl")
    emails = [json.loads(l) for l in idx.read_text().splitlines() if l.strip()]
    print(json.dumps(measure(emails, "Patrick"), indent=1)[:3500])

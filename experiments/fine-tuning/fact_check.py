"""Flag facts a rewrite added, dropped or changed compared with its draft.

A quick mechanical check, not a full one. It compares numbers and times, names
and other capitalized terms, placeholders, links, time words ("weekend",
"tomorrow"), and phrases that claim a past meeting ("It was nice to meet you").
It allows Patrick's usual shorthand (Nov, ND, AE, NYC, "a couple" for two). It
can't judge meaning, so Claude still reads each rewrite against the draft before
showing it to Patrick.

  .venv/bin/python scripts/fact_check.py draft.txt rewrite.txt
"""

import re
import sys
from collections import Counter
from pathlib import Path

# "one" is left out: it's usually a pronoun ("the one I sent").
NUMBER_WORDS = {
    "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12",
    "fifteen": "15", "twenty": "20", "thirty": "30", "forty": "40", "fifty": "50",
}
NUMBER = re.compile(r"(?<![\w\[])(\d[\d,]*(?:\.\d+)?(?::\d\d)?)")
NUMBER_WORD = re.compile(r"\b(" + "|".join(NUMBER_WORDS) + r")\b", re.I)
LIST_MARKER = re.compile(r"^[ \t]*\d+[.)][ \t]", re.M)
PLACEHOLDER = re.compile(r"\[(?:[A-Z]+|image:[^\]]*)\]")
LINK = re.compile(r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.]+")
TOKEN = re.compile(r"[A-Za-z][\w'&]*(?:\.[A-Za-z][\w'&]*)*\.?")

ABBREVIATIONS = {
    "jan": "january", "feb": "february", "mar": "march", "apr": "april", "jun": "june",
    "jul": "july", "aug": "august", "sep": "september", "sept": "september",
    "oct": "october", "nov": "november", "dec": "december",
    "mon": "monday", "tue": "tuesday", "tues": "tuesday", "wed": "wednesday",
    "weds": "wednesday", "thu": "thursday", "thur": "thursday", "thurs": "thursday",
    "fri": "friday", "bk": "brooklyn", "tv": "television",
    "et": "eastern", "est": "eastern", "edt": "eastern", "pt": "pacific", "pst": "pacific", "pdt": "pacific",
}
# Single-word states only (two-word ones like NY / New York are matched by initials).
# HI, IN, ME, OK, OR and LA are left out: they're usually words, or Los Angeles.
STATES = {
    "al": "alabama", "ak": "alaska", "az": "arizona", "ar": "arkansas", "ca": "california",
    "co": "colorado", "ct": "connecticut", "de": "delaware", "fl": "florida", "ga": "georgia",
    "id": "idaho", "il": "illinois", "ia": "iowa", "ks": "kansas", "ky": "kentucky",
    "md": "maryland", "ma": "massachusetts", "mi": "michigan", "mn": "minnesota",
    "ms": "mississippi", "mo": "missouri", "mt": "montana", "ne": "nebraska", "nv": "nevada",
    "oh": "ohio", "pa": "pennsylvania", "tn": "tennessee", "tx": "texas", "ut": "utah",
    "vt": "vermont", "va": "virginia", "wa": "washington", "wi": "wisconsin", "wy": "wyoming",
}
NOT_NAMES = {"i", "patrick", "cc", "am", "pm", "ok", "okay", "ps", "fyi", "asap"}
CONNECTORS = {"of", "and", "for", "the", "&"}

# A time word in the rewrite, and what counts as the same idea in the draft.
TIME_WORDS = [
    (r"weekend", r"weekend|saturday|sunday"),
    (r"holidays?", r"holiday|thanksgiving|christmas|new year"),
    (r"vacation", r"vacation|holiday|time off|away|travel|trip"),
    (r"trip", r"trip|travel|vacation|visit|conference|flight"),
    (r"today", r"today|this (?:morning|afternoon|evening)|tonight"),
    (r"tonight", r"tonight|evening"),
    (r"tomorrow", r"tomorrow"),
    (r"yesterday", r"yesterday|last night"),
    (r"this (?:morning|afternoon|evening)", r"today|this (?:morning|afternoon|evening)|tonight"),
    (r"last (?:week|night)", r"last|past week|previous|yesterday"),
    (r"next week", r"next|coming week|following week"),
    (r"birthday", r"birth"),
]
PAST_CONTACT = re.compile(
    r"\b(?:was|were) (?:so |really |very )?(?:nice|great|good|lovely|wonderful|fun|a pleasure) (?:to )?"
    r"(?:meet|see|chat|talk|speak|catch)\w*"
    r"|\b(?:great|nice|good|lovely) (?:meeting|seeing|chatting|talking|speaking|catching up)"
    r"|\bthanks? (?:you )?(?:again |so much )?for (?:meeting|chatting|talking|speaking|the (?:call|chat|meeting))",
    re.I)
# A draft that already mentions talking with the recipient.
DRAFT_CONTACT = re.compile(
    r"\b(?:(?:speak|spoke|speaking|talk|talked|talking|chat|chatted|chatting|meet|met|meeting|catch up|caught up)"
    r" with (?:me|you|us)|our (?:conversation|call|chat|meeting|talk|discussion)"
    r"|we (?:spoke|talked|met|chatted|caught up|discussed)|(?:saw|met) you"
    r"|time to (?:meet|speak|chat|talk)|(?:meet|met|meeting) (?:up )?for (?:coffee|lunch|drinks|dinner)"
    r"|(?:our|the) (?:coffee|lunch|call|meeting|conversation|chat) (?:yesterday|today|earlier|last))\b",
    re.I)


def normalize(text):
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'),
                 (" ", " "), ("\xa0", " ")):
        text = text.replace(a, b)
    # Same idea, different wording: keep "24/7" from reading as two new numbers.
    return re.sub(r"\b24/7\b|\b24 hours a day\b", "around the clock", text)


# ---------- numbers ----------

def numbers(text):
    """Map each normalized number to how it was written ("five" and "5" both -> "5")."""
    found = {}
    plain = LIST_MARKER.sub(" ", PLACEHOLDER.sub(" ", text))
    for m in NUMBER.finditer(plain):
        raw = m.group(1).rstrip(",.")
        key = re.sub(r"[:.]00$", "", raw.replace(",", ""))  # 10:00 -> 10, 50.00 -> 50
        found.setdefault(key, raw)
    for m in NUMBER_WORD.finditer(plain):
        found.setdefault(NUMBER_WORDS[m.group(1).lower()], m.group(1))
    return found


def number_present(key, other, other_text):
    low = other_text.lower()
    return (key in other
            or (len(key) == 2 and "20" + key in other)                       # '23 vs 2023
            or (len(key) == 4 and key.startswith("20") and key[2:] in other)
            or (key == "1" and re.search(r"\bone\b", low) is not None)
            or (key == "2" and re.search(r"\b(?:couple|both|pair)\b", low) is not None))


# ---------- names ----------

def word_key(tok):
    cap = tok[0].isupper()
    base = re.sub(r"'(?:s|d|m|ll|ve|re|ing)?$", "", tok)
    key = base.replace(".", "").lower()
    if re.fullmatch(r"[A-Z]{2,}s", base):
        key = key[:-1]  # MBAs -> mba
    if re.fullmatch(r"[A-Z]{2}", base) and key in STATES:
        return STATES[key]  # VT -> vermont
    return ABBREVIATIONS.get(key, key) if cap else key


def is_acronym(tok):
    letters = re.sub(r"'.*$", "", tok).replace(".", "")
    if letters.endswith("s") and len(letters) > 2:
        letters = letters[:-1]  # MBAs
    return len(letters) >= 2 and letters.isupper()


class Scan:
    """Tokens of one text, with lookups used to compare it with another."""

    def __init__(self, text):
        text = re.sub(r"\b([A-Z][a-z]*)-([A-Z])", r"\1\2", text)  # Wi-Fi -> WiFi
        text = PLACEHOLDER.sub(" ", LINK.sub(" ", text))
        self.toks = []
        run, prev = 0, None
        for m in TOKEN.finditer(text):
            raw = m.group(0)
            tok = raw[:-1] if raw.endswith(".") and "." not in raw[:-1] else raw
            before = text[:m.start()]
            line = before.rsplit("\n", 1)[-1]
            stripped = before.rstrip(" \t")
            start = (not stripped or stripped[-1] in ".!?:\n\"(" or
                     re.fullmatch(r"\s*(?:[-*•–]|\d+[.)])\s*", line) is not None)
            cap = tok[0].isupper()
            # Capitalized runs ("New York City") continue across single spaces,
            # but not past a sentence's final period.
            joined = (cap and prev is not None and prev["cap"] and not prev["ends"]
                      and text[prev["end"]:m.start()] == " ")
            if not joined:
                run += 1
            prev = {"cap": cap, "end": m.end(), "ends": raw != tok}
            self.toks.append({"tok": tok, "key": word_key(tok), "cap": cap, "start": start, "run": run})
        self.keys = {t["key"] for t in self.toks}
        # Initials of every 2-4 word stretch (skipping "of", "and"...), for acronyms.
        words = [i for i, t in enumerate(self.toks) if t["key"] not in CONNECTORS]
        self.windows = {}
        for n in (2, 3, 4):
            for j in range(len(words) - n + 1):
                idx = words[j:j + n]
                initials = "".join(self.toks[i]["key"][0] for i in idx)
                self.windows.setdefault(initials, []).append(idx)

    def names(self):
        for i, t in enumerate(self.toks):
            if not t["cap"] or t["key"] in NOT_NAMES or len(t["key"]) < 2:
                continue
            if t["start"] and not (is_acronym(t["tok"]) or any(c.isupper() for c in t["tok"][1:])):
                continue  # any word can start a sentence
            yield i, t


def missing_names(a, b):
    """Names in text a that text b doesn't have, allowing acronyms both ways."""
    covered = set()  # tokens of a whose capitalized stretch is an acronym in b (Notre Dame / ND)
    for initials, spans in a.windows.items():
        if initials in b.keys:
            for idx in spans:
                if all(a.toks[i]["cap"] for i in idx):
                    covered.update(idx)
    out = []
    for i, t in a.names():
        if t["key"] in b.keys or i in covered:
            continue
        if is_acronym(t["tok"]) and 2 <= len(t["key"]) <= 4 and t["key"] in b.windows:
            continue  # AE here, Account Executive there
        run = [x for x in a.toks if x["run"] == t["run"]]
        if any(x is not t and x["key"] in b.keys and x["key"] not in NOT_NAMES for x in run):
            continue  # rest of the name is there (UC Berkeley / Berkeley, Daytime Emmy Award)
        phrase = " ".join(x["tok"] for x in run if x["key"] not in b.keys)
        if phrase and phrase not in out:
            out.append(phrase)
    return out


# ---------- the check ----------

def check(draft, rewrite):
    """Return a list of short flags. An empty list means nothing obvious changed."""
    draft, rewrite = normalize(draft), normalize(rewrite)
    flags = []

    dn, rn = numbers(draft), numbers(rewrite)
    flags += [f'added number: "{rn[k]}"' for k in rn if not number_present(k, dn, draft)]
    flags += [f'dropped number: "{dn[k]}"' for k in dn if not number_present(k, rn, rewrite)]

    dp, rp = Counter(PLACEHOLDER.findall(draft)), Counter(PLACEHOLDER.findall(rewrite))
    for ph in sorted(set(dp) | set(rp)):
        a, b = dp[ph], rp[ph]
        # The greeting's [NAME] may go on a casual note, so allow one fewer [NAME].
        if b > a or (b < a and not (ph == "[NAME]" and b == a - 1 and b > 0)):
            flags.append(f"{'added' if b > a else 'dropped'} placeholder: {ph} (draft {a}, rewrite {b})")

    dl, rl = set(LINK.findall(draft)), set(LINK.findall(rewrite))
    flags += [f"added link: {x}" for x in sorted(rl - dl)]
    flags += [f"dropped link: {x}" for x in sorted(dl - rl)]

    ds, rs = Scan(draft), Scan(rewrite)
    flags += [f'added name or term: "{x}"' for x in missing_names(rs, ds)]
    flags += [f'dropped name or term: "{x}"' for x in missing_names(ds, rs)]

    for word, same in TIME_WORDS:
        m = re.search(rf"\b{word}\b", rewrite, re.I)
        if m and not re.search(same, draft, re.I):
            flags.append(f'added time word: "{m.group(0)}"')

    if not (PAST_CONTACT.search(draft) or DRAFT_CONTACT.search(draft)):
        m = PAST_CONTACT.search(rewrite)
        if m:
            flags.append(f'says you already met or talked: "{m.group(0)}"')

    dw, rw = len(draft.split()), len(rewrite.split())
    if dw >= 40 and rw < 0.45 * dw:
        flags.append(f"much shorter than the draft ({rw} vs {dw} words): check nothing was dropped")
    return flags


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    draft, rewrite = (Path(p).read_text(encoding="utf-8") for p in sys.argv[1:])
    flags = check(draft, rewrite)
    print("\n".join(f"- {f}" for f in flags) if flags else "No flags.")


if __name__ == "__main__":
    main()

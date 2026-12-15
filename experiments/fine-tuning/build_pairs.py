"""Pair each generic version with Patrick's real email, after checking it.

Train set:
  reads  dataset/train_rows.jsonl + dataset/generic.txt
  writes dataset/pairs.jsonl + dataset/pairs-review.md
Test set (only if dataset/generic-test.txt exists):
  reads  dataset/test_rows.jsonl + dataset/generic-test.txt
  writes dataset/test_pairs.jsonl + dataset/test-pairs-review.md

Generic files use one "### E###" header per email.

Errors (stop the build, nothing written): an email in the wrong set or in both,
unknown IDs, duplicates, missing placeholders, generic identical to real.
Warnings (printed, build continues): extra placeholders, too close to the real
email, shorter than the real email, Patrick's own tells.

  python3 scripts/build_pairs.py
"""

import json
import re
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "dataset"
TEST_IDS = {"E047", "E126", "E157", "E159", "E162"}

PLACEHOLDER = re.compile(r"\[[A-Z]+\]|\[image:[^\]]*\]")
# Patrick's habits that shouldn't leak into the generic input.
TELLS = {
    "spaced hyphen": re.compile(r"\w - \w"),
    "exclamation point": re.compile(r"!"),
    '"chat"': re.compile(r"\bchat", re.I),
    '"happy to"': re.compile(r"\bhappy to\b", re.I),
    "\"I'd love\"": re.compile(r"\bI['’]d love\b", re.I),
    '"..."': re.compile(r"\.\.\."),
}

SETS = {
    "train": dict(rows="train_rows.jsonl", generic="generic.txt",
                  pairs="pairs.jsonl", review="pairs-review.md"),
    "test": dict(rows="test_rows.jsonl", generic="generic-test.txt",
                 pairs="test_pairs.jsonl", review="test-pairs-review.md"),
}


def parse_generic(path):
    out, current, buf = {}, None, []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.fullmatch(r"### (E\d{3})\s*", line)
        if m:
            if current:
                out[current] = "\n".join(buf).strip()
            current, buf = m.group(1), []
            if current in out:
                sys.exit(f"ERROR: {current} appears twice in {path.name}")
        elif current:
            buf.append(line)
    if current:
        out[current] = "\n".join(buf).strip()
    return out


def words(text):
    return len(text.split())


def check(name, rows, generic):
    """Return (errors, warnings) for one set."""
    by_id = {r["id"]: r for r in rows}
    errors, warnings = [], []
    for gid, text in generic.items():
        if name == "train" and gid in TEST_IDS:
            errors.append(f"{gid}: test email, must not be in training data")
            continue
        if name == "test" and gid not in TEST_IDS:
            errors.append(f"{gid}: not a test email, must not be in the test set")
            continue
        if gid not in by_id:
            errors.append(f"{gid}: not in {SETS[name]['rows']}")
            continue
        real = by_id[gid]["real"]
        if not text:
            errors.append(f"{gid}: empty generic version")
            continue
        if text.strip() == real.strip():
            errors.append(f"{gid}: generic is identical to the real email")

        need, have = Counter(PLACEHOLDER.findall(real)), Counter(PLACEHOLDER.findall(text))
        missing, extra = need - have, have - need
        if missing:
            errors.append(f"{gid}: missing placeholders {dict(missing)}")
        if extra:
            warnings.append(f"{gid}: extra placeholders {dict(extra)}")

        sim = SequenceMatcher(None, real.split(), text.split()).ratio()
        if sim > 0.6:
            warnings.append(f"{gid}: too close to the real email (word overlap {sim:.2f})")
        ratio = words(text) / max(words(real), 1)
        if ratio < 1.0:
            warnings.append(f"{gid}: shorter than the real email ({ratio:.2f}x)")

        for tell, rx in TELLS.items():
            if rx.search(text):
                warnings.append(f"{gid}: contains Patrick tell: {tell}")
    return errors, warnings


def write(name, rows, generic):
    cfg = SETS[name]
    done = [r for r in rows if r["id"] in generic]
    with open(DATA / cfg["pairs"], "w", encoding="utf-8") as f:
        for r in done:
            f.write(json.dumps({"id": r["id"], "generic": generic[r["id"]], "real": r["real"]},
                               ensure_ascii=False) + "\n")

    title = "Generic → real pairs (spot-check)" if name == "train" else \
        "TEST SET: generic → real pairs (never use for training)"
    lines = [f"# {title}", "",
             "Left: what the model gets as input. Right: what it learns to write (your real email).",
             "Check that each generic version keeps every fact and reads like a typical AI draft.", ""]
    for r in done:
        g = generic[r["id"]]
        lines += [f"## {r['id']} · {r['purpose']} · {r['audience']} · {words(g)} → {words(r['real'])} words", "",
                  "**Generic version (input)**", "", "```text", g, "```", "",
                  "**Your real email (target)**", "", "```text", r["real"], "```", ""]
    (DATA / cfg["review"]).write_text("\n".join(lines), encoding="utf-8")

    ratios = [words(generic[r["id"]]) / max(words(r["real"]), 1) for r in done]
    print(f"[{name}] pairs written: {len(done)} of {len(rows)}  -> dataset/{cfg['pairs']}, dataset/{cfg['review']}")
    if ratios:
        print(f"[{name}] generic length vs real: {min(ratios):.2f}x to {max(ratios):.2f}x, "
              f"median {sorted(ratios)[len(ratios) // 2]:.2f}x")
    if len(rows) - len(done):
        print(f"[{name}] still to write: {len(rows) - len(done)}")


def main():
    loaded = {}
    for name, cfg in SETS.items():
        gpath = DATA / cfg["generic"]
        if not gpath.exists():
            continue
        rows = [json.loads(l) for l in open(DATA / cfg["rows"], encoding="utf-8")]
        loaded[name] = (rows, parse_generic(gpath))

    errors, warnings = [], []
    for name, (rows, generic) in loaded.items():
        e, w = check(name, rows, generic)
        errors += e
        warnings += w
    if len(loaded) == 2:
        both = set(loaded["train"][1]) & set(loaded["test"][1])
        if both:
            errors.append(f"in both train and test: {sorted(both)}")

    for w in warnings:
        print("WARN ", w)
    if errors:
        for e in errors:
            print("ERROR", e)
        sys.exit(f"{len(errors)} error(s). Nothing written.")

    for name, (rows, generic) in loaded.items():
        write(name, rows, generic)


if __name__ == "__main__":
    main()

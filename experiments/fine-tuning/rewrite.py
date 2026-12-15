"""Rewrite a draft email in Patrick's voice with the local fine-tuned model.

Runs entirely on this Mac (MLX). By default it writes 3 rewrites and ranks them:
  1. fewest fact-check flags (scripts/fact_check.py: added, dropped or changed facts),
  2. then fewest leftover AI-draft phrases ("Best regards", "Dear", semicolons...),
  3. then the one that kept the least of the draft's wording (the model's main
     weakness is copying the draft's sentences).
#1 is the suggested pick. Claude still reads it against the draft before use.

  .venv/bin/python scripts/rewrite.py draft.txt               # best of 3, full report
  .venv/bin/python scripts/rewrite.py draft.txt --pick-only   # just the top pick
  .venv/bin/python scripts/rewrite.py draft.txt -n 1          # a single rewrite
  pbpaste | .venv/bin/python scripts/rewrite.py
  .venv/bin/python scripts/rewrite.py --text "Hello [NAME], ..."
  .venv/bin/python scripts/rewrite.py draft.txt --log --audience Family --tone Casual

--log saves the draft and all candidates to evals/email-log.jsonl (private, local)
and prints a run id; scripts/email_log.py then records which version went to Gmail.

The prompt matches training exactly: a user turn "Rewrite in Patrick's voice:"
plus the draft, with Qwen's thinking turned off (training put an empty
<think></think> before every reply).
"""

import argparse
import datetime
import difflib
import json
import random
import re
import sys
from pathlib import Path

from mlx_lm import generate, load
from mlx_lm.sample_utils import make_sampler

from fact_check import check

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = ROOT / "models" / "patrick-voice-4bit"
V2_MODEL = ROOT / "models" / "patrick-voice-v2-e3-step96-4bit"   # v2 run A, epoch 2 (Dec 9 winner)
PROMPT = "Rewrite in Patrick's voice:\n\n"
LOG = ROOT / "evals" / "email-log.jsonl"

# Phrases common in the AI drafts but rare or absent in Patrick's 147 training emails
# (drafts vs. real: "Best/Kind regards"/"Sincerely" 102 vs 0, "Dear" 37 vs 0,
# semicolons 28 vs 0, "regarding" 12 vs 0, "I would" 49 vs 5, "I am" 84 vs 17).
DRAFT_PHRASES = {
    "em dash": r"—",
    "semicolon": r";",
    "Dear": r"^Dear\b",
    "regards/Sincerely": r"\b(?:Best|Kind|Warm) regards\b|^Sincerely,",
    "finds you well": r"finds you well",
    "don't hesitate": r"(?:don't|do not) hesitate",
    "I would": r"\bI would\b",
    "I am": r"\bI am\b",
    "you are/it is": r"\b(?:you are|it is|that is|there is)\b",
    "would be": r"\bwould be\b",
    "I look forward": r"\bI look forward\b",
    "regarding": r"\bregarding\b",
    "however": r"\bhowever\b",
    "genuinely/truly": r"\b(?:genuinely|truly|sincerely)\b",
    "assist": r"\bassist",
    "kindly": r"\bkindly\b",
    "apologize": r"\bapologi[sz]e",
}


def load_model(path=DEFAULT_MODEL):
    return load(str(path))


def build_prompt(tokenizer, draft, labels=None):
    """v1 prompt by default. With labels ({"audience", "tone"}), the v2 prompt the v2 models were
    trained on (same string as scripts/v2_format.py's v2_prompt)."""
    if labels:
        head = f"Rewrite in Patrick's voice (to: {labels['audience']}; tone: {labels['tone']}):\n\n"
    else:
        head = PROMPT
    messages = [{"role": "user", "content": head + draft.strip()}]
    return tokenizer.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=False, enable_thinking=False
    )


def rewrite(model, tokenizer, draft, temp=0.6, top_p=0.9, seed=None):
    if seed is not None:
        import mlx.core as mx
        mx.random.seed(seed)
    prompt = build_prompt(tokenizer, draft)
    max_tokens = min(1500, 2 * len(tokenizer.encode(draft)) + 200)
    out = generate(model, tokenizer, prompt=prompt, max_tokens=max_tokens,
                   sampler=make_sampler(temp=temp, top_p=top_p))
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S)  # just in case
    return out.strip()


def draft_phrases(text):
    found = []
    for name, pat in DRAFT_PHRASES.items():
        found += [name] * len(re.findall(pat, text, re.M | re.I))
    return found


def same_wording(draft, text):
    """Share of wording the rewrite kept from the draft (0-1, word level)."""
    a, b = draft.lower().split(), text.lower().split()
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def best_of(model, tokenizer, draft, n=3, temp=0.6, top_p=0.9, seed=None):
    """Write n rewrites (seeds seed, seed+1, ...) and return them ranked best first."""
    if seed is None:
        seed = random.randrange(1_000_000)
    cands = []
    for i in range(n):
        text = rewrite(model, tokenizer, draft, temp=temp, top_p=top_p, seed=seed + i)
        cands.append({"seed": seed + i, "text": text, "flags": check(draft, text),
                      "draft_phrases": draft_phrases(text), "same": same_wording(draft, text)})
    cands.sort(key=lambda c: (len(c["flags"]), len(c["draft_phrases"]), c["same"]))
    return cands


def report(cands, temp):
    seeds = ", ".join(str(c["seed"]) for c in sorted(cands, key=lambda c: c["seed"]))
    lines = [f"Best of {len(cands)} (temp {temp}, seeds {seeds}). Ranked best first; #1 is the suggested pick."]
    if all(c["flags"] for c in cands):
        lines.append(f"WARNING: all {len(cands)} have fact flags. Check #1 closely, or run again with -n 5.")
    for i, c in enumerate(cands, 1):
        facts = "OK" if not c["flags"] else f"{len(c['flags'])} flag{'s' * (len(c['flags']) > 1)}"
        phrases = (", ".join(sorted(set(c["draft_phrases"]), key=c["draft_phrases"].index))
                   if c["draft_phrases"] else "none")
        lines += ["", f"=== #{i} (seed {c['seed']}) | fact check: {facts} | AI-draft phrases: {phrases}"
                      f" | wording kept from draft: {c['same']:.0%}"]
        lines += [f"  ! {f}" for f in c["flags"]]
        lines += ["", c["text"]]
    return "\n".join(lines)


def log_run(draft, cands, temp, audience=None, tone=None):
    """Append this run to the private email log and return its id."""
    now = datetime.datetime.now()
    run_id = now.strftime("%Y%m%d-%H%M%S")
    record = {"id": run_id, "time": now.isoformat(timespec="seconds"), "audience": audience,
              "tone": tone, "temp": temp, "draft": draft.strip(),
              "candidates": [{"rank": i, "seed": c["seed"], "text": c["text"], "flags": c["flags"],
                              "draft_phrases": c["draft_phrases"], "same_wording": round(c["same"], 3)}
                             for i, c in enumerate(cands, 1)]}
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    return run_id


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?", help="draft file (default: read stdin)")
    ap.add_argument("--text", help="draft text instead of a file")
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--temp", type=float, default=0.6)
    ap.add_argument("--seed", type=int, help="first seed (the others follow: seed+1, seed+2...)")
    ap.add_argument("-n", type=int, default=3, help="how many rewrites to write and rank (default 3)")
    ap.add_argument("--pick-only", action="store_true", help="print only the top pick (flags go to stderr)")
    ap.add_argument("--log", action="store_true", help="save this run to evals/email-log.jsonl")
    ap.add_argument("--audience", help="for the log: Business contact, Company / support, Recruiter / hiring team, "
                                       "Group, Family, Friend / personal contact (the tracker's labels)")
    ap.add_argument("--tone", help="for the log: Professional-casual or Casual")
    args = ap.parse_args()

    if args.text:
        draft = args.text
    elif args.file:
        draft = Path(args.file).read_text(encoding="utf-8")
    else:
        draft = sys.stdin.read()
    if not draft.strip():
        sys.exit("No draft given.")

    model, tokenizer = load_model(args.model)
    cands = best_of(model, tokenizer, draft, n=max(1, args.n), temp=args.temp, seed=args.seed)
    if args.n <= 1 or args.pick_only:
        print(cands[0]["text"])
        for f in cands[0]["flags"]:
            print(f"! {f}", file=sys.stderr)
    else:
        print(report(cands, args.temp))
    if args.log:
        run_id = log_run(draft, cands, args.temp, args.audience, args.tone)
        print(f"\nLogged as run {run_id} in {LOG.relative_to(ROOT)}", file=sys.stderr)


if __name__ == "__main__":
    main()

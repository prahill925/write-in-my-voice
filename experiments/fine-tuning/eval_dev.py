"""Score a voice model on the held-out (dev) emails, to compare retraining rounds.

    .venv/bin/python scripts/eval_dev.py --label v1                      # today's model
    .venv/bin/python scripts/eval_dev.py --label v2a --model models/<new> --tags

For each dev email and each input variant that exists (generic; restructured and
brief once written), it writes --samples rewrites (temp 0.6, fixed seeds) and measures:
  fact slips      the fact checker finds a changed/missing fact vs the input
  keep words      hedge/tense/timing words from the input that the rewrite lost
  greeting/sign-off match   same kind as Patrick's real email (none / Hi / Hey / Hello /
                  Dear; none / name only / -Patrick / Thanks / Best / formal)
  AI phrases      leftover AI-draft phrases (rewrite.draft_phrases)
  copied wording  share of the input's wording kept (lower = less structure copying)
  closeness       word-level similarity to the email Patrick actually sent
Writes evals/v2/dev-eval-<label>.md (private: shows Patrick's real emails) and .json.
Stop the Gmail-button server first on a 16 GB Mac (two models don't fit well):
    launchctl bootout gui/$(id -u)/local.patrick.write-as-patrick
"""
import argparse
import difflib
import json
import re
import statistics
import time
from pathlib import Path

import mlx.core as mx
from mlx_lm import generate, load
from mlx_lm.sample_utils import make_sampler

import rewrite as rw
from fact_check import check
from v2_format import KEEP_WORDS, ROOT, dev_ids, load_rows, load_variants, v2_prompt

OUT_DIR = ROOT / "evals" / "v2"


def greeting_kind(text):
    first = next((l.strip() for l in text.splitlines() if l.strip()), "")
    m = re.match(r"^(hi|hey|hello|dear|good (morning|afternoon))\b", first, re.I)
    if m and len(first.split()) <= 6 and first.rstrip().endswith((",", "!", ":")):
        return {"good": "hi"}.get(m.group(1).lower().split()[0], m.group(1).lower().split()[0])
    return "none"


def signoff_kind(text):
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return "none"
    last = lines[-1]
    if re.fullmatch(r"-\s?Patrick", last):
        return "dash"
    if re.fullmatch(r"Patrick( Rahill)?", last):
        prev = lines[-2].lower() if len(lines) > 1 else ""
        if re.match(r"(thanks|thank you|thx|many thanks)", prev):
            return "thanks"
        if prev.startswith("best"):
            return "best"
        if re.match(r"(kind regards|best regards|regards|sincerely|cheers)", prev):
            return "formal"
        return "name"
    return "none"


def closeness(a, b):
    return difflib.SequenceMatcher(None, a.lower().split(), b.lower().split()).ratio()


def lost_keep_words(inp, out):
    have = {m.group(0).lower() for m in KEEP_WORDS.finditer(out)}
    return sorted({m.group(0).lower() for m in KEEP_WORDS.finditer(inp)} - have)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--model", default=str(rw.DEFAULT_MODEL))
    ap.add_argument("--tags", action="store_true", help="v2 prompt with (to: ...; tone: ...) labels")
    ap.add_argument("--samples", type=int, default=3)
    ap.add_argument("--variants", default="generic,restructured,brief")
    args = ap.parse_args()

    rows, variants, ids = load_rows(), load_variants(), dev_ids()
    if not ids:
        raise SystemExit("No dev set: run scripts/v2_dev_split.py first.")
    model, tok = load(args.model)
    sampler = make_sampler(temp=0.6, top_p=0.9)
    results, t0 = [], time.time()
    for eid in ids:
        r = rows[eid]
        for v in args.variants.split(","):
            inp = variants.get(v, {}).get(eid)
            if not inp:
                continue
            user = v2_prompt(inp, r["audience"], r["tone"]) if args.tags else rw.PROMPT + inp.strip()
            prompt = tok.apply_chat_template([{"role": "user", "content": user}], add_generation_prompt=True,
                                             tokenize=False, enable_thinking=False)
            for k in range(args.samples):
                mx.random.seed(1000 + k)
                out = generate(model, tok, prompt=prompt, sampler=sampler,
                               max_tokens=min(1500, 2 * len(tok.encode(inp)) + 200))
                out = re.sub(r"<think>.*?</think>", "", out, flags=re.S).strip()
                results.append({
                    "id": eid, "variant": v, "sample": k, "audience": r["audience"], "text": out,
                    "fact_flags": check(inp, out), "lost_keep_words": lost_keep_words(inp, out),
                    "greeting_ok": greeting_kind(out) == greeting_kind(r["real"]),
                    "signoff_ok": signoff_kind(out) == signoff_kind(r["real"]),
                    "ai_phrases": len(rw.draft_phrases(out)), "copied": rw.same_wording(inp, out),
                    "closeness": closeness(out, r["real"]),
                })
        print(f"{eid} done ({time.time() - t0:.0f} s)", flush=True)

    def summary(rs):
        n = len(rs)
        return {"outputs": n,
                "fact slips": sum(bool(x["fact_flags"]) for x in rs) / n,
                "lost keep words": sum(bool(x["lost_keep_words"]) for x in rs) / n,
                "greeting matches": sum(x["greeting_ok"] for x in rs) / n,
                "sign-off matches": sum(x["signoff_ok"] for x in rs) / n,
                "AI phrases (avg)": statistics.mean(x["ai_phrases"] for x in rs),
                "copied wording (avg)": statistics.mean(x["copied"] for x in rs),
                "closeness to real (avg)": statistics.mean(x["closeness"] for x in rs)}

    by_variant = {v: summary([x for x in results if x["variant"] == v])
                  for v in dict.fromkeys(x["variant"] for x in results)}
    by_variant["all"] = summary(results)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"dev-eval-{args.label}.json").write_text(json.dumps(
        {"label": args.label, "model": args.model, "tags": args.tags, "summary": by_variant, "results": results},
        indent=1, ensure_ascii=False))
    metrics = list(by_variant["all"].keys())
    lines = [f"# Dev-set evaluation: {args.label} (private)", "",
             f"Model `{args.model}`, prompt {'v2 (with labels)' if args.tags else 'v1'}, {args.samples} samples per input, "
             f"{len(ids)} held-out emails. Rates are shares of outputs (lower is better for slips, AI phrases and "
             "copied wording; higher is better for matches and closeness).", "",
             "| Input | " + " | ".join(metrics) + " |", "|---|" + "---|" * len(metrics)]
    for v, s in by_variant.items():
        lines.append(f"| {v} | " + " | ".join(f"{s[m]:.2f}" if isinstance(s[m], float) else str(s[m]) for m in metrics) + " |")
    lines += ["", "## First sample per email and input", ""]
    for x in [x for x in results if x["sample"] == 0]:
        notes = []
        if x["fact_flags"]:
            notes.append("facts: " + "; ".join(x["fact_flags"]))
        if x["lost_keep_words"]:
            notes.append("lost: " + ", ".join(x["lost_keep_words"]))
        if not x["greeting_ok"]:
            notes.append("greeting differs from real")
        if not x["signoff_ok"]:
            notes.append("sign-off differs from real")
        lines += [f"**{x['id']} · {x['variant']} · {x['audience']}** ({'; '.join(notes) or 'clean'})", "", "```", x["text"], "```", ""]
    (OUT_DIR / f"dev-eval-{args.label}.md").write_text("\n".join(lines))
    print(json.dumps(by_variant, indent=1))


if __name__ == "__main__":
    main()

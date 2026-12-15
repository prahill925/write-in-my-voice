"""Turn the checked pairs into chat-format files for fine-tuning.

Reads:
  dataset/pairs.jsonl        (147 train pairs, from scripts/build_pairs.py)
  dataset/test_pairs.jsonl   (5 test pairs)
Writes:
  dataset/train.jsonl        upload this one for training
  dataset/test.jsonl         keep local, never upload for training

One example per line:
  {"messages": [{"role": "user", "content": "Rewrite in Patrick's voice:\\n\\n<generic>"},
                {"role": "assistant", "content": "<real email>"}]}

Train examples are shuffled with a fixed seed so near-duplicate emails
(e.g. E137-E142) don't sit next to each other. Stops if any test email or its
text shows up in the training file.

  python3 scripts/make_jsonl.py
"""

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "dataset"
TEST_IDS = {"E047", "E126", "E157", "E159", "E162"}
PROMPT = "Rewrite in Patrick's voice:\n\n"
SEED = 42


def load(name):
    return [json.loads(l) for l in open(DATA / name, encoding="utf-8")]


def example(pair):
    return {"messages": [
        {"role": "user", "content": PROMPT + pair["generic"]},
        {"role": "assistant", "content": pair["real"]},
    ]}


def write(path, pairs):
    with open(path, "w", encoding="utf-8") as f:
        for p in pairs:
            f.write(json.dumps(example(p), ensure_ascii=False) + "\n")


def approx_tokens(text):
    return round(len(text) / 4)  # rough rule of thumb for English


def main():
    train, test = load("pairs.jsonl"), load("test_pairs.jsonl")
    train_ids, test_ids = {p["id"] for p in train}, {p["id"] for p in test}

    problems = []
    if train_ids & TEST_IDS:
        problems.append(f"test emails in train: {sorted(train_ids & TEST_IDS)}")
    if test_ids != TEST_IDS:
        problems.append(f"test set is {sorted(test_ids)}, expected {sorted(TEST_IDS)}")
    if len(train_ids) != len(train):
        problems.append("duplicate IDs in train")
    if problems:
        sys.exit("ERROR: " + "; ".join(problems))

    random.Random(SEED).shuffle(train)
    write(DATA / "train.jsonl", train)
    write(DATA / "test.jsonl", test)

    # Re-read what was written and check it, not just what was meant to be written.
    written = (DATA / "train.jsonl").read_text(encoding="utf-8")
    for p in test:
        body = p["real"].split("\n\n", 1)[-1][:80]  # skip the greeting, which can repeat
        if body and body in written:
            sys.exit(f"ERROR: text from test email {p['id']} found in train.jsonl")
    for path in ("train.jsonl", "test.jsonl"):
        for i, line in enumerate(open(DATA / path, encoding="utf-8"), 1):
            msgs = json.loads(line)["messages"]
            assert [m["role"] for m in msgs] == ["user", "assistant"], f"{path} line {i}"
            assert all(m["content"].strip() for m in msgs), f"{path} line {i} empty"

    per_example = [approx_tokens(example(p)["messages"][0]["content"] + p["real"]) for p in train]
    print(f"train.jsonl: {len(train)} examples  |  test.jsonl: {len(test)} examples")
    print(f"Train size: about {sum(per_example):,} tokens per epoch "
          f"(longest example about {max(per_example):,} tokens)")


if __name__ == "__main__":
    main()

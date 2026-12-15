"""Shared pieces for retraining round 2 (v2): the prompt with recipient/tone labels,
the input files, and the hedge/tense/timing words a rewrite must keep.

v1 prompt: "Rewrite in Patrick's voice:\n\n<input>"
v2 prompt: "Rewrite in Patrick's voice (to: Family; tone: Casual):\n\n<input>"
The labels come from the tracker's Audience and Tone columns (train_rows.jsonl).
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
V2 = ROOT / "dataset" / "v2"
DEV_IDS = V2 / "dev_ids.txt"
# Input variants: the existing sentence-level generic drafts plus the two new kinds.
VARIANT_FILES = {
    "generic": ROOT / "dataset" / "generic.txt",
    "restructured": V2 / "restructured.txt",   # reordered, wordier AI-style draft
    "brief": V2 / "briefs.txt",                # the points as short notes
}
AUDIENCES = ("Business contact", "Company / support", "Recruiter / hiring team",
             "Group", "Family", "Friend / personal contact")
TONES = ("Professional-casual", "Casual")

# Words whose loss or change alters a fact: hedges and plans, tense and timing.
KEEP_WORDS = re.compile(
    r"\b(explored|exploring|considering|thinking about|planning|plan to|hoping|hope to|trying|looking into|"
    r"might|maybe|probably|possibly|likely|unlikely|tentatively|"
    r"used to|previously|formerly|recently|already|still|yet|"
    r"during|before|after|until|by the end|by then|since|"
    r"yesterday|today|tonight|tomorrow|last week|next week|this week|this weekend|next month|last month)\b",
    re.I)


def v2_prompt(text, audience, tone):
    return f"Rewrite in Patrick's voice (to: {audience}; tone: {tone}):\n\n{text.strip()}"


def read_sections(path):
    """'### E123' sections -> {id: text}. Missing file -> {}."""
    if not path.exists():
        return {}
    out, cur, buf = {}, None, []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^### (E\d{3})\s*$", line)
        if m:
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur, buf = m.group(1), []
        elif cur:
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


def load_rows():
    return {json.loads(l)["id"]: json.loads(l) for l in (ROOT / "dataset" / "train_rows.jsonl").open()}


def load_variants():
    """{variant: {id: input text}}; 'generic' comes from pairs.jsonl (the checked copy)."""
    pairs = {json.loads(l)["id"]: json.loads(l)["generic"] for l in (ROOT / "dataset" / "pairs.jsonl").open()}
    return {"generic": pairs,
            "restructured": read_sections(VARIANT_FILES["restructured"]),
            "brief": read_sections(VARIANT_FILES["brief"])}


def dev_ids():
    return [l.strip() for l in DEV_IDS.read_text().splitlines() if l.strip()] if DEV_IDS.exists() else []


def missing_keep_words(real, text):
    """Hedge/tense/timing words in Patrick's real email that the input doesn't contain."""
    have = {m.group(0).lower() for m in KEEP_WORDS.finditer(text)}
    return sorted({m.group(0).lower() for m in KEEP_WORDS.finditer(real)} - have)

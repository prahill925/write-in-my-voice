# Fine-tuning experiment

The first approach: teach a small open model to turn a generic AI draft into my email. The data
(`dataset/`), evaluations and weights are private and not included, so these scripts show the method
rather than run as-is.

| Script | What it does |
|---|---|
| `build_pairs.py` | Pairs each generic draft with the real email and checks it: same facts, no copied habits of mine |
| `make_jsonl.py` | Builds the chat-format training file; refuses to include held-out test emails |
| `v2_format.py` | v2 prompt with recipient and tone labels; checks that hedge, tense and timing words survive |
| `rewrite.py` | Runs the 4-bit model locally (MLX), writes 3 versions, ranks them by fact flags and leftover AI phrasing |
| `fact_check.py` | Compares a rewrite with its draft: numbers, times, names, links, new time words, invented "nice to meet you" |
| `eval_dev.py` | Scores a model on held-out emails: fact slips, greeting/sign-off match, AI phrases, closeness |
| `merge_adapters.py` | Builds a merged model from a LoRA adapter without downloading the 19 GB base model |
| `download_model.py` | Resumable checkpoint download from Together |

Setup: Qwen3.5-9B, LoRA rank 16, learning rate 1e-4, batch 8, no packing, trained on Together ($4 per run),
then converted to 4-bit MLX to run on a 16 GB MacBook. Results are in the top-level README.

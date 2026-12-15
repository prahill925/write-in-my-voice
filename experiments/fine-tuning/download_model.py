"""Download a checkpoint of the fine-tuned model from Together.

`tg fine-tuning download` fails when tg is signed in with the browser login
("Training job is not downloadable"); the SDK with TOGETHER_API_KEY works.
Run it through zsh -ic so the key from ~/.zshrc is set:

  zsh -ic '.venv/bin/python scripts/download_model.py merged --job <JOB_ID>'
  zsh -ic '.venv/bin/python scripts/download_model.py adapter --job <JOB_ID>'
  zsh -ic '.venv/bin/python scripts/download_model.py merged --step 38 --job <JOB_ID>'

Writes models/download/<name>.tar.zst, logs progress, and checks the final
size against what the server announced.

Pausing: stop the script at any time. The partial file (<name>.tar.zst.part)
is kept, and rerunning the same command resumes from where it stopped (the
endpoint supports HTTP Range requests).
"""

import argparse
import sys
import time
from pathlib import Path

from together import Together

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "models" / "download"
CHUNK = 8 * 1024 * 1024
LOG_EVERY = 1024 ** 3  # bytes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("checkpoint", choices=["merged", "adapter"])
    ap.add_argument("--step", type=int, help="checkpoint step (default: final model)")
    ap.add_argument("--job", required=True, help="Together fine-tuning job id (ft-...)")
    ap.add_argument("--prefix", default="", help="file name prefix, e.g. v2-e3- (default: none, for v1)")
    args = ap.parse_args()

    name = args.prefix + f"{args.checkpoint}" + (f"-step{args.step}" if args.step else "-final")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    dest = OUT_DIR / f"{name}.tar.zst"
    part = dest.with_suffix(dest.suffix + ".part")

    kwargs = {"ft_id": args.job, "checkpoint": args.checkpoint}
    if args.step:
        kwargs["checkpoint_step"] = args.step

    if dest.exists():
        print(f"Already downloaded: {dest.relative_to(ROOT)}")
        return

    offset = part.stat().st_size if part.exists() else 0
    if offset:
        kwargs["extra_headers"] = {"Range": f"bytes={offset}-"}

    client = Together()
    start = time.time()
    with client.fine_tuning.with_streaming_response.content(**kwargs) as resp:
        if offset and resp.status_code == 206:
            # "bytes START-END/TOTAL"
            total = int(resp.headers["content-range"].rsplit("/", 1)[1])
            mode = "ab"
            print(f"Resuming {name} at {offset / 1e9:.2f} of {total / 1e9:.2f} GB", flush=True)
        else:
            if offset:
                print("Server ignored the resume request; starting over.", flush=True)
            offset = 0
            total = int(resp.headers.get("content-length") or 0)
            mode = "wb"
            print(f"Downloading {name}: {total / 1e9:.2f} GB -> {dest.relative_to(ROOT)}", flush=True)

        done = offset
        next_log = (done // LOG_EVERY + 1) * LOG_EVERY
        with open(part, mode) as f:
            for chunk in resp.iter_bytes(CHUNK):
                f.write(chunk)
                done += len(chunk)
                if done >= next_log:
                    rate = (done - offset) / max(time.time() - start, 1) / 1e6
                    print(f"  {done / 1e9:.1f} / {total / 1e9:.1f} GB ({rate:.0f} MB/s)", flush=True)
                    next_log += LOG_EVERY

    if total and done != total:
        sys.exit(f"Incomplete download: got {done} of {total} bytes. Kept {part.name}; rerun to resume.")
    part.rename(dest)
    mins = (time.time() - start) / 60
    print(f"Done: {dest.relative_to(ROOT)} ({done / 1e9:.2f} GB; this run {mins:.1f} min)", flush=True)


if __name__ == "__main__":
    main()

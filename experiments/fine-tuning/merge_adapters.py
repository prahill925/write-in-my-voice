"""Build a full model for a new LoRA adapter without downloading the base model.

models/merged-final/ is Together's v1 model = base Qwen3.5-9B + v1's LoRA change.
So base + new adapter = merged-final - v1 change + new change, worked out per
weight in float32 and stored in bf16 like the original:

    .venv/bin/python scripts/merge_adapters.py unpack models/download/v2-e3-adapter-step48.tar.zst
    .venv/bin/python scripts/merge_adapters.py check            # proves the method (see below)
    .venv/bin/python scripts/merge_adapters.py build models/adapters/v2-e3-adapter-step48 \
        --out models/patrick-voice-v2-e3-step48-4bit

`build` writes the full-precision model to a temporary folder, converts it to
4-bit MLX exactly like v1 (q_bits 4, group size 64), and deletes the temporary
folder. `check` fetches a few weights of the real base model from Hugging Face
(byte ranges only, a few MB) and compares them with merged-final minus v1's
change: they must agree to bf16 rounding, which confirms the adapter format,
the scale and the weight names.
"""

import argparse
import json
import shutil
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import mlx.core as mx
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MERGED_V1 = ROOT / "models" / "merged-final"
ADAPTERS = ROOT / "models" / "adapters"
V1_ADAPTER = ADAPTERS / "adapter-final"
HF_BASE = "https://huggingface.co/Qwen/Qwen3.5-9B/resolve/main/"


# ---------- adapters ----------

def unpack(archive: Path) -> Path:
    name = archive.name.removesuffix(".tar.zst")
    dest = ADAPTERS / name
    if dest.exists():
        print(f"Already unpacked: {dest.relative_to(ROOT)}")
        return dest
    tmp = dest.with_name(name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    subprocess.run(f'zstd -dc "{archive}" | tar -x -C "{tmp}"', shell=True, check=True)
    # Some archives wrap the files in a folder; flatten to the folder holding adapter_config.json.
    cfg = next(tmp.rglob("adapter_config.json"))
    if cfg.parent != tmp:
        for f in cfg.parent.iterdir():
            f.rename(tmp / f.name)
    tmp.rename(dest)
    print(f"Unpacked {archive.name} -> {dest.relative_to(ROOT)}: {sorted(p.name for p in dest.iterdir())}")
    return dest


def weight_map():
    return json.loads((MERGED_V1 / "model.safetensors.index.json").read_text())["weight_map"]


def load_adapter(path: Path, wmap):
    """Return {base weight name: (A, B, scale)} with A, B as float32 mlx arrays."""
    cfg = json.loads((path / "adapter_config.json").read_text())
    r, alpha = cfg["r"], cfg["lora_alpha"]
    scale = alpha / (r ** 0.5) if cfg.get("use_rslora") else alpha / r
    files = sorted(path.glob("*.safetensors"))
    tensors = {}
    for f in files:
        tensors.update(mx.load(str(f)))
    pairs, unknown = {}, []
    for k in tensors:
        if ".lora_A." not in k:
            if ".lora_B." not in k:
                unknown.append(k)
            continue
        stem = k.split(".lora_A.")[0]
        b_key = next(x for x in tensors if x.startswith(stem + ".lora_B."))
        name = stem.removeprefix("base_model.model.") + ".weight"
        if name not in wmap:  # trained as a text-only model: add the language_model level
            alt = name.replace("model.", "model.language_model.", 1)
            name = alt if alt in wmap else name
        if name not in wmap:
            sys.exit(f"Adapter weight {k} matches no model weight ({name}).")
        pairs[name] = (tensors[k].astype(mx.float32), tensors[b_key].astype(mx.float32), scale)
    if unknown:
        sys.exit(f"Adapter has non-LoRA weights this script doesn't handle: {unknown[:5]}")
    return pairs, cfg


def delta(entry):
    a, b, scale = entry
    return (b @ a) * scale


# ---------- check against the real base model ----------

def fetch(url, start, end):
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def hf_tensor(shard, name, headers={}):
    url = HF_BASE + shard
    if shard not in headers:
        n = struct.unpack("<Q", fetch(url, 0, 7))[0]
        headers[shard] = (n, json.loads(fetch(url, 8, 8 + n - 1)))
    n, header = headers[shard]
    info = header[name]
    s, e = info["data_offsets"]
    raw = fetch(url, 8 + n + s, 8 + n + e - 1)
    assert info["dtype"] == "BF16", info["dtype"]
    u = np.frombuffer(raw, dtype=np.uint16).astype(np.uint32) << 16
    return u.view(np.float32).reshape(info["shape"])


def bf16_round(x):
    """Round float32 numpy values to bf16 (nearest even), kept as float32."""
    u = np.asarray(x, np.float32).view(np.uint32).astype(np.uint64)
    return ((u + 0x7FFF + ((u >> 16) & 1)) >> 16 << 16).astype(np.uint32).view(np.float32)


def q4_error(w, g=64):
    """Relative size of the change 4-bit affine quantization (group size g) makes to w."""
    x = w.reshape(-1, g)
    lo, hi = x.min(1, keepdims=True), x.max(1, keepdims=True)
    s = (hi - lo) / 15
    s[s == 0] = 1
    q = (np.round((x - lo) / s) * s + lo).reshape(w.shape)
    return np.linalg.norm(q - w) / np.linalg.norm(w)


def check(args):
    """Bit-exact agreement isn't possible: the LoRA change (about 3e-5) is the size of one bf16
    step, and Together's merge rounds without bias rather than to nearest, so about a quarter
    of the entries in its file sit one step away from round(base + change). What matters:
      1. Together's file = base + v1's change: slope 1.00 where the change is bigger than rounding.
      2. The build (merged-final - v1 + new, rounded once) is close to base + new:
         far closer than the 4-bit conversion that follows, keeps the new change, leaves
         little of v1's.
    Measured Dec 9, 2026 on three weights: slope 1.000-1.001, build vs ideal 0.26-0.29% of the
    weight vs 9-11% for 4-bit, new change kept 97.5-98.3% (ideal merge 96.4-97.8%), v1 left 1-3%."""
    wmap = weight_map()
    v1, cfg = load_adapter(V1_ADAPTER, wmap)
    new_dir = Path(args.adapter) if args.adapter else None
    new = load_adapter(new_dir, wmap)[0] if new_dir else v1
    print(f"v1 adapter: r={cfg['r']}, alpha={cfg['lora_alpha']}, rslora={cfg.get('use_rslora', False)}, "
          f"{len(v1)} weights; testing with {new_dir.name if new_dir else 'v1 itself'} as the new adapter")
    names = ["model.language_model.layers.8.linear_attn.in_proj_a.weight",
             "model.language_model.layers.27.self_attn.k_proj.weight",
             "model.language_model.layers.7.self_attn.v_proj.weight"]
    untouched = "model.language_model.layers.3.input_layernorm.weight"
    slope = lambda e, d: float((e * d).sum() / (d ** 2).sum())
    n = np.linalg.norm
    ok = True
    base = hf_tensor(wmap[untouched], untouched)
    same = bool((base == np.array(mx.load(str(MERGED_V1 / wmap[untouched]))[untouched].astype(mx.float32))).all())
    print(f"  untouched weight identical to Hugging Face's base: {same}")
    ok &= same
    for name in names:
        base = hf_tensor(wmap[name], name)
        merged = np.array(mx.load(str(MERGED_V1 / wmap[name]))[name].astype(mx.float32))
        d1, d2 = np.array(delta(v1[name])), np.array(delta(new[name]))
        ulp = 2.0 ** (np.floor(np.log2(np.maximum(np.abs(base), 1e-30))) - 7)
        big = np.abs(d1) > 2 * ulp
        built, ideal = bf16_round(merged - d1 + d2), bf16_round(base + d2)
        r = dict(slope=slope((merged - base)[big], d1[big]), off=n(built - ideal) / n(base), q4=q4_error(base),
                 kept=slope(built - base, d2), kept_ideal=slope(ideal - base, d2), left=slope(built - base - d2, d1))
        print(f"  {name.removeprefix('model.language_model.')}: Together's change/v1 {r['slope']:.3f}; "
              f"build vs ideal {r['off']:.2%} of the weight (4-bit: {r['q4']:.1%}); "
              f"new change kept {r['kept']:.1%} (ideal {r['kept_ideal']:.1%}); v1 left {r['left']:+.1%}")
        ok &= abs(r["slope"] - 1) < 0.01 and r["off"] < r["q4"] / 10 and r["kept"] > 0.9 and abs(r["left"]) < 0.05
    print("CHECK PASSED" if ok else "CHECK FAILED")
    sys.exit(0 if ok else 1)


# ---------- build ----------

def build(args):
    wmap = weight_map()
    v1, _ = load_adapter(V1_ADAPTER, wmap)
    new, cfg = load_adapter(Path(args.adapter), wmap)
    if set(new) != set(v1):
        print(f"Note: the adapters cover different weights ({len(v1)} vs {len(new)}).")
    out = Path(args.out).resolve()
    if out.exists():
        sys.exit(f"{out} already exists.")
    tmp = ROOT / "models" / ("tmp-merged-" + out.name)
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    t0 = time.time()
    for f in MERGED_V1.iterdir():
        if not f.name.endswith(".safetensors"):
            shutil.copy2(f, tmp / f.name)
    for shard in sorted(set(wmap.values())):
        weights = mx.load(str(MERGED_V1 / shard))
        out_w = {}
        for name, w in weights.items():
            if name in v1 or name in new:
                x = w.astype(mx.float32)
                if name in v1:
                    x = x - delta(v1[name])
                if name in new:
                    x = x + delta(new[name])
                w = x.astype(w.dtype)
            out_w[name] = w
            mx.eval(w)
        mx.save_safetensors(str(tmp / shard), out_w, metadata={"format": "pt"})
        del weights, out_w
        print(f"  {shard} done ({time.time() - t0:.0f} s)", flush=True)

    from mlx_lm import convert
    convert(hf_path=str(tmp), mlx_path=str(out), quantize=True, q_bits=4, q_group_size=64)
    shutil.rmtree(tmp)
    (out / "SOURCE.txt").write_text(
        f"Built {time.strftime('%Y-%m-%d %H:%M')} by scripts/merge_adapters.py: merged-final - v1 adapter "
        f"+ {Path(args.adapter).name} (r={cfg['r']}, alpha={cfg['lora_alpha']}), 4-bit MLX, group size 64.\n")
    print(f"Built {out.relative_to(ROOT)} in {(time.time() - t0) / 60:.1f} min")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    u = sub.add_parser("unpack")
    u.add_argument("archive")
    c = sub.add_parser("check")
    c.add_argument("adapter", nargs="?", help="new adapter to test with (default: v1's own)")
    b = sub.add_parser("build")
    b.add_argument("adapter")
    b.add_argument("--out", required=True)
    args = ap.parse_args()
    if args.cmd == "unpack":
        unpack(Path(args.archive))
    elif args.cmd == "check":
        check(args)
    else:
        build(args)


if __name__ == "__main__":
    main()

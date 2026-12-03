#!/usr/bin/env python3
"""Write Speakrail's trained token rows (ids 6-27) into a COPY of Google's QAT GGUF.

For llm/llamacpp-amd and llm/llamacpp-amd-e4b.

Rows are quantized to the tensor's own type (Q6_K here) with libggml's ggml_quantize_chunk (gguf-py
can't do Q6_K); each row is a whole number of blocks, so only those rows' bytes change. token_embd
is tied to the output head, so this covers lm_head too (rows file: "lm_head_rows: same as
embed_tokens").

Verifies: changed byte ranges == exactly the row ranges, dequantized patched rows ~ trained rows
(Q6_K error), GGUF re-reads.

Run it with the llama.cpp venv (build_llamacpp.sh cpu venv):
  "$LLAMACPP_SRC/.venv/bin/python" -I scripts/amd/patch_gguf_rows.py --home "$NOVA_HOME" \\
      --llamacpp "$LLAMACPP_SRC" [--dry-run] {12b|e4b|all}
<models> is --models, else MODELS_DIR, else <home>/models.
Reads <models>/gguf/<model>/ and <models>/speakrail-<m>/token_rows.safetensors (fetch_models.py);
writes <models>/patched/<model>/<file>.gguf and PATCHED.json beside it.
"""

import argparse
import ctypes
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

JOBS = {
    "12b": ("gemma-4-12b-it-qat-q4_0", "speakrail-12b"),
    "e4b": ("gemma-4-e4b-it-qat-q4_0", "speakrail-e4b"),
}
TABLES = {
    "embed_tokens": "token_embd.weight",
    "embed_tokens_per_layer": "per_layer_token_embd.weight",
}
# Q6_K round-trip error of the trained rows as measured; above this the patch is wrong, not lossy.
MAX_REL_ERR = 0.05
BLOCK = 1 << 24


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(BLOCK), b""):
            h.update(b)
    return h.hexdigest()


def load_ggml(path: Path):
    lib = ctypes.CDLL(str(path))
    lib.ggml_quantize_chunk.restype = ctypes.c_size_t
    lib.ggml_quantize_chunk.argtypes = [
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_int64,
        ctypes.c_int64,
        ctypes.c_int64,
        ctypes.c_void_p,
    ]
    lib.ggml_quantize_init.argtypes = [ctypes.c_int]
    return lib


def ggml_quant(lib, gguf, np, x, qt):
    x = np.ascontiguousarray(x, dtype=np.float32)
    nrows, n = x.shape
    bs, ts = gguf.GGML_QUANT_SIZES[qt]
    out = np.zeros((nrows, n // bs * ts), dtype=np.uint8)
    lib.ggml_quantize_init(int(qt))
    w = lib.ggml_quantize_chunk(int(qt), x.ctypes.data, out.ctypes.data, 0, nrows, n, None)
    assert w == out.nbytes, (w, out.nbytes)
    return out


def bf16_rows(np, path: Path):
    with open(path, "rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        h = json.loads(f.read(n))
        base = 8 + n
        out = {}
        for k, t in h.items():
            if k == "__metadata__":
                continue
            lo, hi = t["data_offsets"]
            f.seek(base + lo)
            raw = np.frombuffer(f.read(hi - lo), dtype=np.uint16)
            out[k] = (raw.astype(np.uint32) << 16).view(np.float32).reshape(t["shape"])
    return out, h.get("__metadata__")


def changed_bytes(np, src: Path, tmp: Path, ranges) -> tuple[int, int]:
    """-> (bytes changed inside the row ranges, bytes changed outside them)"""
    inside_n = outside_n = 0
    with open(src, "rb") as a, open(tmp, "rb") as b:
        pos = 0
        while True:
            x, y = a.read(BLOCK), b.read(BLOCK)
            if not x and not y:
                break
            if x != y:
                xa, ya = np.frombuffer(x, np.uint8), np.frombuffer(y, np.uint8)
                idx = np.nonzero(xa != ya)[0] + pos
                inside = np.zeros(len(idx), bool)
                for lo, hi in ranges:
                    inside |= (idx >= lo) & (idx < hi)
                inside_n += int(inside.sum())
                outside_n += int((~inside).sum())
            pos += len(x)
    return inside_n, outside_n


def inputs(job: str, models: Path) -> tuple[Path, Path]:
    """-> (Google's GGUF, the trained rows) for one job, or exits with what is missing"""
    gdir, rdir = JOBS[job]
    src = next(iter(sorted((models / "gguf" / gdir).glob("*.gguf"))), None)
    if src is None:
        sys.exit(
            f"patch_gguf_rows.py: no GGUF in {models / 'gguf' / gdir}: run fetch_models.py {job}"
        )
    rows = models / rdir / "token_rows.safetensors"
    if not rows.is_file():
        sys.exit(f"patch_gguf_rows.py: no {rows}: run fetch_models.py {job}")
    return src, rows


def patch(job: str, models: Path, lib, gguf, quants, np) -> dict:
    gdir, _ = JOBS[job]
    src, rows_file = inputs(job, models)
    rows, meta = bf16_rows(np, rows_file)
    first, _, last = (meta or {}).get("ids", "6-27").partition("-")
    first, last = int(first), int(last)
    out_dir = models / "patched" / gdir
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / src.name
    tmp = dst.with_suffix(".gguf.partial")
    subprocess.run(["cp", "--reflink=auto", str(src), str(tmp)], check=True)

    tensors = {t.name: t for t in gguf.GGUFReader(src).tensors}
    ranges, plan = [], []
    for key, arr in rows.items():
        t = tensors[TABLES[key]]
        n_per_row, nrows = int(t.shape[0]), int(t.shape[1])
        assert arr.shape == (last - first + 1, n_per_row), (key, arr.shape, n_per_row)
        q = ggml_quant(lib, gguf, np, arr, t.tensor_type)
        row_bytes = q.shape[1]
        assert row_bytes * nrows == t.n_bytes, (row_bytes, nrows, t.n_bytes)
        off = int(t.data_offset) + first * row_bytes
        plan.append((off, q.tobytes(), t, arr))
        ranges.append((off, off + q.nbytes))
    with open(tmp, "r+b") as f:
        for off, data, _, _ in plan:
            f.seek(off)
            f.write(data)

    # verify 1: byte-level diff is confined to the planned ranges
    diff_inside, diff_outside = changed_bytes(np, src, tmp, ranges)
    assert diff_outside == 0, f"{diff_outside} bytes changed outside the row ranges"
    # verify 2: re-read, dequantize patched rows
    t2 = {t.name: t for t in gguf.GGUFReader(tmp).tensors}
    errs = {}
    for _, _, t, arr in plan:
        d = np.asarray(t2[t.name].data).reshape(int(t.shape[1]), -1)[first : last + 1]
        back = quants.dequantize(d, t.tensor_type).reshape(arr.shape)
        rel = np.linalg.norm(back - arr, axis=1) / np.linalg.norm(arr, axis=1)
        errs[t.name] = round(float(rel.max()), 4)
        assert rel.max() < MAX_REL_ERR, (t.name, rel.max())
    tmp.rename(dst)
    res = {
        "model": job,
        "src": str(src),
        "src_sha256": sha256(src),
        "out": str(dst),
        "out_sha256": sha256(dst),
        "ids": f"{first}-{last}",
        "tables": {t.name: t.tensor_type.name for _, _, t, _ in plan},
        "bytes_changed": diff_inside,
        "bytes_changed_outside_rows": diff_outside,
        "max_rel_err": errs,
        "date": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (out_dir / "PATCHED.json").write_text(json.dumps(res, indent=1) + "\n")
    return res


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Write Speakrail's trained token rows into a copy of Google's QAT GGUF."
    )
    ap.add_argument("--home", type=Path, required=True, help="Nova's home ($NOVA_HOME)")
    ap.add_argument(
        "--models", type=Path, help="the models folder (default MODELS_DIR, else <home>/models)"
    )
    ap.add_argument(
        "--llamacpp", type=Path, required=True, help="the llama.cpp checkout ($LLAMACPP_SRC)"
    )
    ap.add_argument("--dry-run", action="store_true", help="name the files it would use, only")
    ap.add_argument("jobs", nargs="*", help="12b, e4b or all (the default)")
    a = ap.parse_args()
    unknown = [j for j in a.jobs if j not in [*JOBS, "all"]]
    if unknown:
        ap.error(f"invalid choice: {unknown[0]!r} (choose from {', '.join(JOBS)}, all)")
    if "all" in a.jobs and len(a.jobs) > 1:
        ap.error("'all' goes alone: give all, or the models by name")
    # the same folder fetch_models.py and convert_lora.sh use (Nova's MODELS_DIR)
    models = a.models or Path(os.environ.get("MODELS_DIR") or a.home / "models")
    jobs = list(JOBS) if a.jobs in ([], ["all"]) else a.jobs
    libggml = a.home / "bin" / "llamacpp-cpu" / "libggml-base.so"
    if a.dry_run:
        for j in jobs:
            gdir, rdir = JOBS[j]
            print(f"{j}: read {models / 'gguf' / gdir}/*.gguf")
            print(f"{j}: rows {models / rdir / 'token_rows.safetensors'}")
            print(f"{j}: write {models / 'patched' / gdir}/")
        print(f"libggml {libggml}")
        return
    for j in jobs:
        inputs(j, models)
    if not libggml.is_file():
        sys.exit(f"patch_gguf_rows.py: no {libggml}: run build_llamacpp.sh cpu")
    if not (a.llamacpp / "gguf-py").is_dir():
        sys.exit(f"patch_gguf_rows.py: no {a.llamacpp / 'gguf-py'}: run build_llamacpp.sh venv")
    # gguf comes from the pinned checkout and libggml from its cpu build, so the row bytes are
    # what that llama.cpp would write itself.
    sys.path.insert(0, str(a.llamacpp / "gguf-py"))
    import gguf
    import numpy as np
    from gguf import quants

    lib = load_ggml(libggml)
    for j in jobs:
        t0 = time.time()
        res = patch(j, models, lib, gguf, quants, np)
        name = Path(res["out"]).name
        print(
            f"{j}: {name} sha256 {res['out_sha256'][:16]} | changed {res['bytes_changed']} B"
            f" inside rows, {res['bytes_changed_outside_rows']} outside"
            f" | max rel err {res['max_rel_err']} | {time.time() - t0:.0f}s"
        )


if __name__ == "__main__":
    main()

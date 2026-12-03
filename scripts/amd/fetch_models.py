#!/usr/bin/env python3
"""Fetch the AMD configs' model files, each at an exact commit, with Nova's own downloader.

The AMD configs have no [[download]] tables because what they load is made here, not fetched:
the LLM GGUF gets Speakrail's rows written in by patch_gguf_rows.py (the installer's [[patch]]
writes BF16 safetensors only) and the LoRA is converted by convert_lora.sh, from the adapters
and the base config folders fetched below. The installer would also build audio.cpp into
<home>/bin/audiocpp, which the AMD engines don't use. So this lists those files and hands them
to installer.plan() and installer.fetch(): resumable, and a large file is checked by sha256.

Run it with Nova's venv from the repository root:
  .venv/bin/python -I scripts/amd/fetch_models.py [--dry-run] [12b] [e4b]   (default both)
Files go into Nova's models folder (MODELS_DIR, or <NOVA_HOME>/models).
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "nova_core" / "src"))

TOKENIZER = [
    "config.json",
    "generation_config.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "chat_template.jinja",
    "processor_config.json",
]
ADAPTER = [
    "adapter_model.safetensors",
    "adapter_config.json",
    "token_rows.safetensors",
    "tokenizer/*",
    "README.md",
]

# (name, the [[download]] table the installer reads)
SHARED = [
    (
        "turn head",
        {
            "repo": "speakrail/speakrail-voxtral-realtime-2602-turnhead-2611",
            "revision": "f0cfe64e4941c95d3cac650bd7773ea0f75b284c",
            "include": ["turn_head.vxth", "turn_head.vxth.json"],
            "to": "turn_head",
        },
    ),
    (
        "voxtral q4_k",
        {
            "repo": "audio-cpp/audio.cpp-gguf",
            "revision": "fd2fe4c3195bc410f8b817bf7c7519fd822686fb",
            "from": "Voxtral-Mini-4B-Realtime-2602-GGUF",
            "include": ["voxtral-mini-4b-realtime-2602-q4_k.gguf"],
            "to": "voxtral",
        },
    ),
    (
        "pocket english",
        {
            "repo": "audio-cpp/audio.cpp-gguf",
            "revision": "661a224e9d9adbd49c01626f85e426f5f425d771",
            "from": "PocketTTS-GGUF/english",
            "include": ["pocket-tts-english-q8_0.gguf", "embeddings/*.safetensors"],
            "to": "pocket/english",
        },
    ),
]
PER_MODEL = {
    "12b": [
        (
            "speakrail 12B adapter",
            {
                "repo": "speakrail/gemma-4-12B-it-qat-Speakrail",
                "revision": "f1004b2763dafee266f108bb2f5167554b984c48",
                "include": ADAPTER,
                "to": "speakrail-12b",
            },
        ),
        (
            "gemma 12B qat q4_0 gguf",
            {
                "repo": "google/gemma-4-12B-it-qat-q4_0-gguf",
                "revision": "29d097773436b69ff9feafd636ab4cf873786537",
                "include": ["gemma-4-12b-it-qat-q4_0.gguf", "README.md"],
                "to": "gguf/gemma-4-12b-it-qat-q4_0",
            },
        ),
        (
            "12B unquantized config",
            {
                "repo": "google/gemma-4-12B-it-qat-q4_0-unquantized",
                "revision": "b6ed86275a6a5735884e208bfed95b445a684ca2",
                "include": TOKENIZER,
                "to": "base/gemma-4-12b-it-qat-q4_0-unquantized",
            },
        ),
    ],
    "e4b": [
        (
            "speakrail E4B adapter",
            {
                "repo": "speakrail/gemma-4-E4B-it-qat-Speakrail-181026",
                "revision": "41d5549664bd1422f679bb32c3e83ebee9b896ee",
                "include": ADAPTER,
                "to": "speakrail-e4b",
            },
        ),
        (
            "gemma E4B qat q4_0 gguf",
            {
                "repo": "google/gemma-4-E4B-it-qat-q4_0-gguf",
                "revision": "4b4a2c1d584be7264f87aac328a1bc739ce81b6c",
                "include": ["gemma-4-E4B_q4_0-it.gguf", "README.md"],
                "to": "gguf/gemma-4-e4b-it-qat-q4_0",
            },
        ),
        (
            "E4B unquantized config",
            {
                "repo": "google/gemma-4-E4B-it-qat-q4_0-unquantized",
                "revision": "476025a01dbf99361c062bbeca3d6a76bb4c4566",
                "include": TOKENIZER,
                "to": "base/gemma-4-e4b-it-qat-q4_0-unquantized",
            },
        ),
    ],
}


def downloads(models: list[str]) -> list[tuple[str, dict]]:
    return SHARED + [d for m in models for d in PER_MODEL[m]]


def main() -> int:
    ap = argparse.ArgumentParser(description="Fetch the AMD configs' model files.")
    ap.add_argument("--dry-run", action="store_true", help="list what would be fetched, offline")
    ap.add_argument("models", nargs="*", help="12b, e4b or both (the default)")
    a = ap.parse_args()
    unknown = [m for m in a.models if m not in PER_MODEL]
    if unknown:
        ap.error(f"invalid choice: {unknown[0]!r} (choose from {', '.join(PER_MODEL)})")
    from speakrail import installer
    from speakrail.config import CFG

    folder = Path(CFG.models_dir or Path(CFG.home) / "models").expanduser()
    chosen = downloads(a.models or list(PER_MODEL))
    print(f"into {folder}")
    for name, d in chosen:
        print(f"  {name:24} {d['repo']}@{d['revision']} -> {d['to']}")
    if a.dry_run:
        return 0
    try:
        files = installer.plan([d for _, d in chosen], folder)
        todo = installer.missing(files)
        print(f"{len(files)} files, {sum(f.size for f in todo) / 1e9:.2f} GB to fetch")
        installer.fetch(files)
    except installer.InstallError as e:
        print(e, file=sys.stderr)
        return 1
    print("all files in place")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""The environment the gate runs the whole check in: a temp home of the job's own, so neither a
`hermes` in the real home nor the real assistant home can be reached; refusing stand-ins for the
agents first on PATH; the real uv cache, offline, so the pinned ruff resolves without a network."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from speakrail.plugin_api import child_env

from .service import ENV_DROP_KEYS

# Agents a test or the check might start: each name is a script that refuses.
STANDINS = ("hermes", "claude")
# Never handed to the check: an agent session's variables, the user's XDG folders (config, data,
# cache: the real ones would bring the real settings back), the assistant's own variables.
DROP_PREFIXES = ("HERMES_", "_HERMES_", "XDG_", "NOVA_", "SPEAKRAIL_")


def standins(data_dir: Path) -> Path:
    """<data_dir>/standins with a refusing `hermes` and `claude` in it"""
    folder = data_dir / "standins"
    folder.mkdir(parents=True, exist_ok=True)
    for name in STANDINS:
        p = folder / name
        p.write_text(
            f'#!/bin/sh\necho "{name} is not available inside the self-improvement gate" >&2\n'
            "exit 1\n"
        )
        p.chmod(0o755)
    return folder


def gate_home(job_dir: Path, attempt: int) -> Path:
    """one per attempt: an earlier attempt's orphaned worker may still be using its own"""
    return job_dir / f"gate_home-{attempt}"


def fresh_home(home: Path) -> Path:
    """`home` emptied, with an empty assistant home (.nova) in it"""
    shutil.rmtree(home, ignore_errors=True)
    (home / ".nova").mkdir(parents=True)
    return home


def uv_cache(base: dict[str, str]) -> str:
    """the cache uv itself would use in `base`: the pinned ruff is there"""
    if base.get("UV_CACHE_DIR"):
        return base["UV_CACHE_DIR"]
    if base.get("XDG_CACHE_HOME"):
        return base["XDG_CACHE_HOME"] + "/uv"
    return base.get("HOME", "") + "/.cache/uv"


def check_env(ctx, home: Path, standins: Path) -> dict[str, str]:
    """the check's environment, with `home` (a gate_home) emptied as its HOME"""
    base = child_env()
    env = child_env(drop_prefixes=DROP_PREFIXES, drop_keys=ENV_DROP_KEYS)
    fresh_home(home)
    env.update(
        HOME=str(home),
        NOVA_HOME=str(home / ".nova"),
        UV_CACHE_DIR=uv_cache(base),
        UV_OFFLINE="1",
        PATH=f"{standins}{os.pathsep}{base.get('PATH', '')}",
        PYTHON=ctx.core.python,
        SPEAKRAIL_TOKENIZER_DIR=str(ctx.core.tokenizer_dir),
    )
    return env

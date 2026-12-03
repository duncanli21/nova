"""Builds the `ctx.core` of a plugin context from the settings as they are at that moment."""

from __future__ import annotations

import sys
from pathlib import Path

from .. import config
from ..plugin_api.core_view import CoreView


def _parse_persona(text: str) -> str:
    # Imported here: the harness imports this package.
    from ..harness.persona import parse

    return parse(text)


def core_view() -> CoreView:
    cfg = config.CFG
    return CoreView(
        persona_dir=config.persona_folder(),
        sessions_dir=Path(cfg.sessions_dir).expanduser() if cfg.sessions_dir else None,
        tokenizer_dir=Path(cfg.tokenizer_dir).expanduser(),
        # Where `run.py` points the server's output.
        server_log=Path(cfg.home).expanduser() / "logs" / "harness.log",
        python=sys.executable,
        # Not `config.REPO_ROOT`, which is `nova_core/`; this is the checkout holding `plugins/`.
        repo_root=Path(config.__file__).resolve().parents[3],
        parse_persona=_parse_persona,
        service_unit=cfg.service_unit,
    )

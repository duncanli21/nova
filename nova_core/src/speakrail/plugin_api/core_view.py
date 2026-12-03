"""A read-only view of core's paths, for plugins that work on core's own files.

`ctx.core` gives a fresh one on each access; it holds nothing else.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CoreView:
    persona_dir: Path
    # None when the server does not save sessions.
    sessions_dir: Path | None
    tokenizer_dir: Path
    server_log: Path
    # The interpreter the server runs under.
    python: str
    # The checkout the server runs from (the folder holding `plugins/`).
    repo_root: Path
    # Core's reading of a persona file: the text that goes into the prompt.
    parse_persona: Callable[[str], str]
    # The systemd unit the server runs as, "" for none. Stopping it ends every process in its
    # cgroup, so a child that must outlive the server (one that restarts it) starts in a transient
    # unit of its own (`systemd-run --user --scope`).
    service_unit: str

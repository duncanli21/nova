"""The copy of the code an install or a sync runs from: the supervisor script, the `plugin run`
commands it calls and the shipped plugins, as committed at the live checkout's HEAD. A rollback
reset or a sync rebase of the live checkout then cannot change the code that is running."""

from __future__ import annotations

import io
import shutil
import subprocess
import tarfile
from pathlib import Path

from speakrail.plugin_api import child_env

from .service import ENV_DROP, ENV_DROP_KEYS

# What the supervisor needs of the checkout: core (for `plugin run`) and the shipped plugins, which
# core finds beside its own source (parents[3] / "plugins").
PARTS = ("nova_core/src", "plugins")
# `git archive` of a local repository: a few megabytes.
ARCHIVE_TIMEOUT_S = 120
SCRIPT = Path("plugins") / "self_improve" / "supervisor.sh"


def make(repo_root: Path, dest: Path) -> Path:
    """`dest`, replaced by the committed HEAD of `repo_root`'s PARTS; raises on a git failure"""
    out = subprocess.run(
        ["git", "-C", str(repo_root), "archive", "HEAD", *PARTS],
        capture_output=True,
        check=True,
        timeout=ARCHIVE_TIMEOUT_S,
        env=child_env(drop_prefixes=ENV_DROP, drop_keys=ENV_DROP_KEYS),
    ).stdout
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(out)) as t:
        t.extractall(dest, filter="data")
    return dest

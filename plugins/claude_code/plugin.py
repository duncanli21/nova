"""Claude Code as the hand-off agent: fills the `agent` slot with the runner in runner.py.
Settings: command, model, permission_mode, cwd, limit_s. No secrets: Claude Code holds its own
login."""

from __future__ import annotations

import os
import shutil

from speakrail.plugin_api import Plugin

from .runner import ClaudeTasks

plugin = Plugin()


@plugin.check
def claude_found(ctx) -> str | None:
    if shutil.which(ctx.config["command"]) is None:
        return "the executable named by the `command` setting was not found"
    return None


@plugin.provides("agent")
def agent(ctx):
    config = ctx.config
    cwd = config["cwd"]
    if not cwd:
        # a folder of its own under the plugin's data folder, made when first needed: an unset
        # `cwd` must not put an unattended agent in the user's whole home folder
        work = ctx.data_dir / "work"
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        cwd = str(work)
    return ClaudeTasks(
        # absolute: the child starts in the `cwd` setting, where a relative path names another file
        os.path.abspath(shutil.which(config["command"])),
        log_dir=str(ctx.data_dir),
        model=config["model"] or None,
        mode=config["permission_mode"],
        cwd=cwd,
        timeout_s=config["limit_s"],
    )

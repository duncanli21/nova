"""System check: one tool, system_check, with fixed read-only checks of this Linux machine (disk,
memory, gpu, the assistant's own health, network, pending updates). Settings: sessions_dir,
status_command. No secrets. The network check pings one public address; nothing else leaves the
machine."""

from __future__ import annotations

import sys

from speakrail.plugin_api import Plugin

from .checks import CHECK_SPEC, CHECK_TOOL, UPDATES_TIMEOUT_S, system_check

plugin = Plugin()

# Added to the slowest check's own limit, so the tool's limit never cuts that check short: the
# command is started, waited for and killed on its limit, all inside the call.
CALL_MARGIN_S = 5


@plugin.check
def can_run(ctx):
    # The checks read Linux's /proc and /sys and run Linux commands.
    if sys.platform != "linux":
        return "system checks work on Linux only"
    command = ctx.config["status_command"]
    if not all(isinstance(part, str) and part for part in command):
        return "status_command must be a list of non-empty strings"
    return None


@plugin.tool(CHECK_TOOL, CHECK_SPEC, timeout_s=UPDATES_TIMEOUT_S + CALL_MARGIN_S)
async def run_check(ctx, check=""):
    return await system_check(ctx.config, check)

"""ask_frontier on a model hosted on Fireworks: fills the `frontier` slot with the runner in ask.py.
Setting: model. Secret: FIREWORKS_API_KEY, read for each request and never logged."""

from __future__ import annotations

from speakrail.plugin_api import Plugin

from .ask import FrontierTasks

plugin = Plugin()
KEY = "FIREWORKS_API_KEY"


@plugin.check
def key_set(ctx) -> str | None:
    if not ctx.secret(KEY):
        return f"the secret {KEY} is not set"
    return None


@plugin.provides("frontier")
def frontier(ctx):
    return FrontierTasks(
        lambda: ctx.secret(KEY), log_dir=str(ctx.data_dir), model=ctx.config["model"]
    )

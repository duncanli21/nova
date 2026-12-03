"""Thinking sounds: while a reply is slow to start, one short filler from the voice's phrase
cache, so a pause sounds like thinking rather than silence."""

import random

from speakrail.plugin_api import FillIn, Plugin

plugin = Plugin()


def fillers(config) -> tuple[str, ...]:
    """The phrases the user left in, stripped; a blank one is left out."""
    kept = (text.strip() for text in config["fillers"] if isinstance(text, str))
    return tuple(text for text in kept if text)


@plugin.check
def settings_are_sane(ctx) -> str | None:
    delay = ctx.config["delay_s"]
    if isinstance(delay, bool) or not isinstance(delay, int | float) or not delay > 0:
        return "delay_s must be a number greater than 0"
    if not fillers(ctx.config):
        return "fillers must hold at least one non-empty phrase"
    return None


@plugin.fill_in
def fill_in(ctx) -> FillIn | None:
    texts = fillers(ctx.config)
    if not texts:
        return None
    # The one said last, so the next pick is another: a single filler still repeats.
    last = [""]

    def pick() -> str:
        choices = [text for text in texts if text != last[0]] or list(texts)
        last[0] = random.choice(choices)
        return last[0]

    return FillIn(delay_s=float(ctx.config["delay_s"]), texts=texts, pick=pick)

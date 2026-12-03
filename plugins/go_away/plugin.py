"""Go away: dismissing the assistant without her name. While the wake gate is on and she is
awake, one of the phrases puts her to sleep once the current reply has played, as "bye <name>"
does; without the gate, or asleep, it does nothing."""

from speakrail.plugin_api import PhraseContext, Plugin

plugin = Plugin()

# The timeline then reads `(wake gate: dismissed, sleeping after the reply)`, as it always has.
WHY = "dismissed"


@plugin.phrase("go away", "stop listening", "go to sleep")
def dismiss(ctx: PhraseContext, phrase: str) -> None:
    ctx.sleep_after_reply(WHY)

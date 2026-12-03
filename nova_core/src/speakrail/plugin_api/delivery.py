"""A plugin's say over how one reply is shown and spoken (`Plugin.reply_filter`): it sees the
reply's text as it streams, may drop some of it, and may choose how the speech engine delivers
the reply."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Delivery:
    """How the speech engine speaks one reply, for the engines that take it (Breeze)."""

    instruction: str
    cfg_scale: float


@dataclass(frozen=True)
class Fed:
    """What a filter gives back for a piece of text."""

    # What goes on to the page and to speech: may be shorter than what came in (held back, or
    # dropped), or longer when it releases what it held.
    text: str
    # The delivery for the whole reply; set in the one result that decides it, None elsewhere.
    delivery: Delivery | None = None
    # Text the filter removed that the model should still see in its own context, so that it
    # goes on writing what it wrote before; "" for none. The first non-empty one counts.
    kept: str = ""


class ReplyFilter(Protocol):
    def feed(self, text: str, final: bool = False) -> Fed:
        """The next piece of the reply's text; `final` once the reply has no more (`text` may
        be empty then): release whatever is held back."""
        ...


class ReplyContext(Protocol):
    """What a reply filter's factory receives: the app context of its plugin and the reply."""

    # The voice the reply is spoken in: the id of a saved voice, or the name of the clip to
    # clone without its folder.
    voice: str
    # The voice moods switch, as `PromptContext.voice_moods`, read as the reply starts.
    voice_moods: bool

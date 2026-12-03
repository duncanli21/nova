"""Runs the plugins' reply filters (`Plugin.reply_filter`) over one reply's text."""

from __future__ import annotations

import math
from collections.abc import Callable

from .. import config
from ..plugin_api import Delivery, Fed, ReplyFilter
from .registry import PLUGIN_ERRORS, Loaded, _plugin_log, current
from .runtime import _Context

# The plugin whose switch the `voice_moods` setting is, and the key of its `[config]` that says
# whether it starts on. Core names them here only: nothing imports the plugin.
MOODS_PLUGIN = "voice_moods"
MOODS_START_KEY = "on"
# The one worker that speaks a per-segment delivery, so the one engine the mood fact is for.
ENGINE_BREEZE = "breeze"


def _moods_plugin() -> Loaded | None:
    return next((p for p in current().loaded() if p.manifest.name == MOODS_PLUGIN), None)


def moods_loaded() -> bool:
    return _moods_plugin() is not None


def moods_on() -> bool:
    """The voice moods switch: the saved or configured `voice_moods` setting, else what the
    plugin's own `on` says; False without the plugin."""
    loaded = _moods_plugin()
    if loaded is None:
        return False
    return {"on": True, "off": False}.get(
        config.CFG.voice_moods, loaded.config.get(MOODS_START_KEY) is True
    )


class _ReplyContext(_Context):
    def __init__(self, loaded: Loaded, voice: str, engine: str):
        super().__init__(loaded)
        self.voice = voice
        self.voice_moods = moods_on() and engine == ENGINE_BREEZE


def _valid(fed: object) -> bool:
    """A result core can use: text, and a delivery (when there is one) core can send."""
    if not (isinstance(fed, Fed) and isinstance(fed.text, str) and isinstance(fed.kept, str)):
        return False
    given = fed.delivery
    if given is None:
        return True
    return (
        isinstance(given, Delivery)
        and isinstance(given.instruction, str)
        and bool(given.instruction.strip())
        and isinstance(given.cfg_scale, int | float)
        and not isinstance(given.cfg_scale, bool)
        and math.isfinite(given.cfg_scale)
    )


class ReplyFilters:
    """The filters one reply runs through, each on the previous one's output."""

    def __init__(self, live: list[tuple[Loaded, ReplyFilter]]):
        self._live = live

    def feed(self, text: str, final: bool = False) -> Fed:
        delivery, kept = None, ""
        for entry in list(self._live):
            loaded, one = entry
            try:
                fed = one.feed(text, final)
                if not _valid(fed):
                    raise TypeError("not a Fed")
            except PLUGIN_ERRORS as error:
                # The text goes on as the filter was given it: one plugin's fault must not
                # silence the reply.
                _plugin_log(loaded).warning("reply filter failed: %r", error)
                self._live.remove(entry)
                continue
            text = fed.text
            delivery = delivery or fed.delivery
            kept = kept or fed.kept
        return Fed(text, delivery, kept)


def reply_filters(voice: Callable[[], str], *, engine: str) -> ReplyFilters:
    """The filters for a reply that is starting. `voice` says the reply's voice, and is asked only
    when a plugin has a filter, so with one loaded the reply's voice is picked at its first text
    rather than its first clause. `engine` says whether the worker can speak a delivery."""
    live: list[tuple[Loaded, ReplyFilter]] = []
    for loaded, make in current().reply_filters():
        try:
            made = make(_ReplyContext(loaded, voice(), engine))
        except PLUGIN_ERRORS as error:
            _plugin_log(loaded).warning("reply filter could not start: %r", error)
            continue
        if made is not None:
            live.append((loaded, made))
    return ReplyFilters(live)

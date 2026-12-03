"""Saying a short filler while a reply is slow to start, for a plugin that registers `fill_in`."""

from __future__ import annotations

from collections.abc import Callable

from .. import config
from ..plugin_api import FillIn
from .registry import PLUGIN_ERRORS, Loaded, _plugin_log, current
from .runtime import app_context

# The live setting that turns the fillers on and off, and the key of the first provider's
# [config] that says whether they start on, as the voice moods switch names its own.
SETTING = "thinking_sounds"
START_KEY = "on"
DELAY_KEY = "delay_s"


def _first() -> tuple[Loaded, Callable] | None:
    return next(iter(current().fill_ins()), None)


def fillin_loaded() -> bool:
    """Whether any enabled plugin registers a filler."""
    return _first() is not None


def fillin_delay() -> float:
    """The wait before a filler, in seconds: the drawer's saved `thinking_delay_s` when one is set,
    else the first provider's own `delay_s`; 0.0 without a usable one. Read per wait, so a new value
    applies without a restart."""
    found = _first()
    if found is None:
        return 0.0
    saved = config.CFG.thinking_delay_s
    if saved > 0:
        return saved
    delay = found[0].config.get(DELAY_KEY)
    if isinstance(delay, bool) or not isinstance(delay, int | float) or not delay > 0:
        return 0.0
    return float(delay)


def fillin_on(loaded: Loaded | None = None) -> bool:
    """The fillers' switch: the saved or configured `thinking_sounds` setting, else the first
    provider's `on` key; False without one."""
    found = _first() if loaded is None else (loaded,)
    if found is None:
        return False
    return {"on": True, "off": False}.get(
        config.CFG.thinking_sounds, found[0].config.get(START_KEY) is True
    )


def _problem(given: object) -> str:
    if not isinstance(given, FillIn):
        return f"returned {type(given).__name__}, not a FillIn"
    delay = given.delay_s
    if isinstance(delay, bool) or not isinstance(delay, int | float) or not delay > 0:
        return "delay_s must be a number greater than 0"
    if not isinstance(given.texts, tuple) or not given.texts:
        return "texts must be a non-empty tuple"
    if any(not isinstance(text, str) or not text.strip() for text in given.texts):
        return "every text must be non-empty text"
    if not callable(given.pick):
        return "pick must be callable"
    return ""


def fillin_spec() -> tuple[Loaded, FillIn] | None:
    """The first enabled plugin's filler, read once for a session; None without a usable one."""
    entry = _first()
    if entry is None:
        return None
    loaded_plugin, fn = entry
    try:
        given = fn(app_context(loaded_plugin))
    except PLUGIN_ERRORS as error:
        _plugin_log(loaded_plugin).warning("fill_in failed: %r", error)
        return None
    if given is None:
        return None
    if problem := _problem(given):
        _plugin_log(loaded_plugin).warning("fill_in ignored: %s", problem)
        return None
    return loaded_plugin, given


def cached_phrases() -> tuple[str, ...]:
    """Every phrase the enabled plugins want in each voice's phrase cache: what their fillers say,
    in config order and once each. A filler is only ever played from the cache, so its words must
    be rendered like the phrases in data/phrases.json."""
    texts: list[str] = []
    for loaded, fn in current().fill_ins():
        try:
            given = fn(app_context(loaded))
        except PLUGIN_ERRORS as error:
            _plugin_log(loaded).warning("fill_in failed: %r", error)
            continue
        if given is None or _problem(given):
            continue
        texts.extend(given.texts)
    return tuple(dict.fromkeys(texts))

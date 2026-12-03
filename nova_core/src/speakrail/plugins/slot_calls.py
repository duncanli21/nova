"""Core's one way to call a slot's provider."""

from __future__ import annotations

import contextlib
import inspect

from .. import config
from ..plugin_api import SlotUnavailable, slots
from .bounded import BUSY, DONE, EXPIRED, bounded
from .registry import PLUGIN_ERRORS, current, log


async def call_slot(
    slot: str, method: str, *args, default=None, timeout_s: float | None = None, **kwargs
):
    """Call `method` of the plugin that provides `slot`; core's only way to use a slot.

    Never raises to the caller for anything a plugin does: it returns `default` when nothing
    provides the slot, when the slot or method name is not one of `plugin_api.slots`, when the
    method raises (`SystemExit` too), raises `SlotUnavailable`, or does not finish within
    `timeout_s` (else `plugin_slot_timeout_s`). Cancelling the caller still cancels the call and
    propagates. Each failure is logged on the plugins logger with the plugin, slot, method
    and kind of failure (every time it happens); never the arguments, a result or exception text
    (a `SlotUnavailable` message only at DEBUG). The call runs as its own task, so one that
    swallows cancellation is still cut at the limit: it is left to unwind in the background and
    logged if it later fails.

    Sync and async methods both work. What the method returns is passed back as it is, without
    the tool-result check: a caller whose answer can reach the model runs `vet_result` on it.
    The limit only cuts what awaits: a sync method that blocks the event loop cannot be
    interrupted, and freezes every session until it returns. A method that returns an async
    generator is a provider fault: the answer is `default`.
    """
    if not isinstance(slot, str) or not isinstance(method, str):
        log.error("call_slot needs a slot and a method name as text, got %s", _kinds(slot, method))
        return default
    if slot not in slots.SLOTS or method not in slots.methods(slot):
        log.warning("slot %s has no method %s: a mistake in core's call", slot, method)
        return default
    found = current().provider(slot)
    if found is None:
        return default
    plugin = found[0].manifest.name
    where = f"slot {slot}: plugin {plugin} method {method}"
    provider = current().built_slots.get(slot)
    try:
        fn = getattr(provider, method, None)
    except PLUGIN_ERRORS as error:
        log.error("%s: looking it up failed with %s", where, type(error).__name__)
        return default
    if not callable(fn):
        log.error("%s is missing (not callable)", where)
        return default
    limit = config.CFG.plugin_slot_timeout_s if timeout_s is None else timeout_s
    outcome, result = await bounded(
        lambda: fn(*args, **kwargs), limit, log, where, plugin, ("slot", slot, method)
    )
    if outcome is BUSY:
        return default
    if outcome is DONE:
        if not inspect.isasyncgen(result):
            return result
        await _close_quietly(result)
        log.error("%s returned an async generator; it must return a value", where)
    elif outcome is EXPIRED:
        log.warning("%s timed out after %.3g s", where, limit)
    elif isinstance(result, SlotUnavailable):
        # An ordinary event (a service is down), so below WARNING. A provider may put the
        # caller's words in its message, so that is for debugging only.
        log.info("%s unavailable (%s)", where, type(result).__name__)
        log.debug("%s unavailable: %s", where, result)
    else:
        log.error("%s failed with %s", where, type(result).__name__)
    return default


def _kinds(*values) -> str:
    return ", ".join(type(value).__name__ for value in values)


async def _close_quietly(generator) -> None:
    with contextlib.suppress(*PLUGIN_ERRORS):
        await generator.aclose()

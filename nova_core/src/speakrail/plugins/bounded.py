"""A plugin's call bounded in time: run as its own task, given up on at its limit, and held while
it unwinds, so a call that never ends costs one task. Tools, events and slot methods
(runtime.py), drawer panels and actions (panels.py) and the task registry (tasks.py) all call
plugin code this way."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable

from .registry import PLUGIN_ERRORS, log

DONE, FAILED, EXPIRED, BUSY = "done", "failed", "expired", "busy"
# Calls that outlived their limit and are still unwinding, held so none is collected mid-run:
# task -> (key of the tool or slot method, plugin, what it was). While one is running, the same
# key is not started again, so a call that never ends costs one task, not one per attempt.
abandoned: dict[asyncio.Task, tuple[tuple | None, str, str]] = {}
# (plugin, what) already warned about as piling up, until the pile is gone.
_warned: set[tuple[str, str]] = set()


async def invoke(call: Callable):
    """Run `call()` and await what it returns; a plugin's failure comes back as a value, because
    a SystemExit left in a task would stop the event loop."""
    try:
        outcome = call()
        if inspect.isawaitable(outcome):
            outcome = await outcome
    except asyncio.CancelledError as error:
        # Raised by the call itself unless this task is being cancelled; keep the original so the
        # log shows where it came from.
        if asyncio.current_task().cancelling():
            raise
        return FAILED, error
    except PLUGIN_ERRORS as error:
        return FAILED, error
    return DONE, outcome


def _reap(task: asyncio.Task, log_: logging.Logger, what: str) -> None:
    entry = abandoned.pop(task, None)
    if entry is not None:
        _piled_up(entry[1], entry[2])
    if not task.cancelled() and task.exception() is None:
        outcome, error = task.result()
        if outcome is FAILED:
            log_.error("%s failed with %s after it was given up on", what, type(error).__name__)


async def bounded(
    call: Callable, limit: float, log_: logging.Logger, what: str, plugin: str, key: tuple | None
):
    """Run `call()` for at most `limit` seconds as its own task.

    Returns (DONE, result), (FAILED, error), (EXPIRED, None) or, when an earlier call of the
    same `key` was given up on and still runs, (BUSY, None) without starting anything. Awaiting
    the call inline would let one that swallows its cancellation outlast both the limit and its
    caller's cancellation. On expiry the task is cancelled and left to unwind without being
    waited for (held, and logged if it later fails); if the caller is cancelled, the task is
    cancelled and the caller's CancelledError propagates. A call that ends in a cancellation of
    its own is a failure.
    """
    if key is not None and any(k == key for k, _, _ in abandoned.values()):
        log_.debug("%s is still running from an earlier call; this one is not started", what)
        return BUSY, None
    task = asyncio.ensure_future(invoke(call))
    try:
        done, _ = await asyncio.wait({task}, timeout=limit)
    except asyncio.CancelledError:
        _abandon(task, log_, what, plugin, key)
        raise
    if not done:
        _abandon(task, log_, what, plugin, key)
        return EXPIRED, None
    if task.cancelled():
        return FAILED, asyncio.CancelledError()
    # what `invoke` lets through: KeyboardInterrupt goes on to the caller, and any other
    # BaseException a plugin defines is a failure like an exception
    error = task.exception()
    if error is not None and not isinstance(error, KeyboardInterrupt):
        return FAILED, error
    return task.result()


def _abandon(
    task: asyncio.Task, log_: logging.Logger, what: str, plugin: str, key: tuple | None
) -> None:
    abandoned[task] = (key, plugin, what)
    task.add_done_callback(lambda t: _reap(t, log_, what))
    task.cancel()
    if _piled_up(plugin, what) and (plugin, what) not in _warned:
        _warned.add((plugin, what))
        log.warning(
            "plugin %s: %s is still running in more than one instance, each given up on; "
            "something is stuck",
            plugin,
            what,
        )


def _piled_up(plugin: str, what: str) -> bool:
    """Whether more than one abandoned instance of `what` runs. The warning is forgotten only when
    none is left: one still running joined by a new one is the same pile-up."""
    count = sum(1 for _, p, w in abandoned.values() if (p, w) == (plugin, what))
    if count == 0:
        _warned.discard((plugin, what))
    return count > 1


def report_abandoned(still_running: set[asyncio.Task]) -> None:
    for task, (_, plugin, what) in list(abandoned.items()):
        if task not in still_running:
            continue
        log.error(
            "plugin %s: %s is still running after it was given up on; the process will not exit "
            "until it ends",
            plugin,
            what,
        )

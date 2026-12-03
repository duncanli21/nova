"""Runs what the enabled plugins put in the settings drawer: their panels and actions."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Callable
from itertools import islice

from .. import config
from ..plugin_api import AppContext
from .bounded import BUSY, DONE, EXPIRED, FAILED, bounded
from .registry import PLUGIN_ERRORS, Loaded, current, log
from .result import vet_result
from .runtime import BAD_RESULT, STILL_BUSY, TIMED_OUT, _failed, app_context

# A drawer list nobody scrolls; it also bounds the work one poll does on a plugin's rows.
PANEL_MAX_ROWS = 50
# A row is a line or two in a narrow side drawer.
PANEL_TEXT_MAX = 200
# A row's id goes to the page and comes back with every press: a key, not a payload.
PANEL_ID_MAX = 200
# The most items of a panel's answer that are looked at, valid or not: the same bound as the result
# check's value limit, so a long or endless answer costs one poll a fixed amount of work.
PANEL_SCAN_MAX = 5000
# A row has a few buttons, not a list of them.
PANEL_ROW_ACTIONS_MAX = 10


class ActionFailure(dict):
    """One of the fixed error dicts, answered when an action failed, was late or is still busy:
    a type of its own, so that an action's own answer in the same words is never taken for one."""


async def run_action(plugin: str, action: str, row_id: str) -> dict | None:
    """Run a drawer action a plugin registered; None when there is no such plugin or action.

    Bounded and checked like a tool (`plugin_tool_timeout_s`): whatever the action does, the
    answer is a dict the page can show, and one that fails is an `ActionFailure`.
    """
    found = current().action(plugin, action)
    if found is None:
        return None
    loaded, registered = found
    ctx = app_context(loaded)
    what = f"action {action}"
    limit = config.CFG.plugin_tool_timeout_s
    key = ("action", plugin, action)
    outcome, result = await bounded(
        lambda: registered.fn(ctx, row_id), limit, ctx.log, what, ctx.name, key
    )
    if outcome is BUSY:
        return ActionFailure(STILL_BUSY)
    if outcome is EXPIRED:
        ctx.log.warning("%s did not finish in %s s", what, limit)
        return ActionFailure(TIMED_OUT)
    if outcome is FAILED:
        return ActionFailure(_failed(ctx, what, result))
    vetted = vet_result(result)
    if isinstance(vetted, str):
        ctx.log.error("%s returned %s", what, vetted)
        return ActionFailure(BAD_RESULT)
    return vetted


async def panels() -> list[dict]:
    """What the drawer shows for the enabled plugins' panels, in registry order.

    Panels run side by side, each under `plugin_panel_timeout_s`. One that fails, is late or is
    malformed is left out and logged by plugin name; one still running from an earlier poll is
    left out without starting another. A panel that returns None has no section.
    """
    answers = await asyncio.gather(*(_panel(*entry) for entry in current().panels()))
    return [answer for answer in answers if answer is not None]


async def _panel(loaded: Loaded, title: str, fn: Callable) -> dict | None:
    ctx = app_context(loaded)
    what = f"panel {title!r}"
    limit = config.CFG.plugin_panel_timeout_s
    outcome, result = await bounded(
        lambda: _checked_answer(fn, ctx), limit, ctx.log, what, ctx.name, ("panel", ctx.name, title)
    )
    if outcome is BUSY:
        return None
    if outcome is EXPIRED:
        log.warning("plugin %s: %s did not finish in %.3g s; left out", ctx.name, what, limit)
        return None
    if outcome is FAILED:
        log.error(
            "plugin %s: %s failed with %s; left out",
            ctx.name,
            what,
            type(result).__name__,
            exc_info=result,
        )
        return None
    if result is None:
        return None
    if isinstance(result, str):
        log.error("plugin %s: %s answered something refused: %s; left out", ctx.name, what, result)
        return None
    rows = _panel_rows(result["rows"], set(loaded.plugin.actions))

    def fill(text: str) -> str:
        return text.replace("{name}", ctx.assistant_name)

    return {
        "plugin": ctx.name,
        "title": fill(title),
        "rows": rows,
        "actions": {
            name: {"label": fill(action.label), "confirm": fill(action.confirm)}
            for name, action in loaded.plugin.actions.items()
        },
    }


async def _in_thread(fn: Callable, *args):
    """`fn(*args)` in a thread. A thread cannot be stopped, so when this is cancelled it stays
    alive until the thread ends: the call stays busy and is not started a second time meanwhile."""

    def run():
        # A SystemExit left in the thread's task would stop the event loop: carry it as a value.
        try:
            return DONE, fn(*args)
        except PLUGIN_ERRORS as error:
            return FAILED, error

    work = asyncio.ensure_future(asyncio.to_thread(run))
    try:
        outcome, result = await asyncio.shield(work)
    except asyncio.CancelledError:
        while not work.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({work})
        raise
    if outcome is FAILED:
        raise result
    return result


async def _checked_answer(fn: Callable, ctx: AppContext) -> dict | str | None:
    """What a panel answered as plain data `{"rows": [...]}`, the reason it is refused, or None.

    A sync panel runs in a thread, like the check of its answer: the plugin's code, including
    what iterating its list or reading its rows runs, stays under the time limit and off the
    event loop. The check is a tool's (`vet_result`), so what is left is a plain copy.
    """
    if inspect.iscoroutinefunction(fn):
        answer = await fn(ctx)
    else:
        answer = await _in_thread(fn, ctx)
        if inspect.isawaitable(answer):  # a sync callable that hands back a coroutine
            answer = await answer
    if answer is None:
        return None
    return await _in_thread(_checked_rows, answer)


def _checked_rows(answer: object) -> dict | str:
    """`{"rows": [...]}` for the first valid rows of a panel's answer, or the reason it is refused.

    Looks at no more than PANEL_SCAN_MAX items, drops a row whose id is longer than PANEL_ID_MAX
    (cut, it would name another row), keeps up to PANEL_MAX_ROWS of them as new plain
    dicts with `text` and `detail` cut to PANEL_TEXT_MAX, and runs the tool-result check on that
    small copy: how much a panel lists is capped, not a reason to refuse it. Runs in a thread, as
    it calls the plugin's own objects.
    """
    if not isinstance(answer, list):
        return f"a {type(answer).__name__}, not a list"
    picked = []
    try:
        for row in islice(iter(answer), PANEL_SCAN_MAX):
            if len(picked) == PANEL_MAX_ROWS:
                break
            if not (
                isinstance(row, dict)
                and _is_text(row.get("id"))
                and str.__len__(row["id"]) <= PANEL_ID_MAX
                and _is_text(row.get("text"))
            ):
                continue
            detail = row.get("detail")
            actions = row.get("actions")
            picked.append(
                {
                    "id": row["id"],
                    "text": row["text"][:PANEL_TEXT_MAX],
                    "detail": detail[:PANEL_TEXT_MAX] if isinstance(detail, str) else "",
                    "actions": list(islice(iter(actions), PANEL_ROW_ACTIONS_MAX))
                    if isinstance(actions, list)
                    else [],
                }
            )
    except PLUGIN_ERRORS as error:
        # the type only: the error's text may hold a secret
        return f"could not be read ({type(error).__name__})"
    return vet_result({"rows": picked})


def _panel_rows(checked: list[dict], actions: set[str]) -> list[dict]:
    """The checked rows with only the actions the plugin registered."""
    return [{**row, "actions": _listed_actions(row["actions"], actions)} for row in checked]


def _is_text(value: object) -> bool:
    return isinstance(value, str) and value != ""


def _listed_actions(listed: object, registered: set[str]) -> list[str]:
    """The actions a row names that its plugin registered, once each, in the row's order."""
    if not isinstance(listed, list):
        return []
    return [
        name
        for name in dict.fromkeys(a for a in listed if isinstance(a, str))
        if name in registered
    ]

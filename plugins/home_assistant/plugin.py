"""Home Assistant: home_status, home_control, todo_list, todo_done; it also backs the assistant's
own lists, phone push and home position, and keeps reminders (a timed to-do that is also spoken and
pushed; the settings drawer lists and deletes them). Settings: url, allow, area_floors, notify,
reminders; secret HA_TOKEN (a long-lived access token, never logged). Nothing it logs or returns to
the model contains the address or the token."""

from __future__ import annotations

import contextlib
import math
import time

import aiohttp
from speakrail.plugin_api import Plugin, SlotUnavailable

from .client import (
    CONTROL_TIMEOUT_S,
    SERVICE_TIMEOUT_S,
    STATES_TIMEOUT_S,
    TEMPLATE_TIMEOUT_S,
    Client,
    status_of,
)
from .control import MAX_CONTROLLED, SETTLE_S
from .home import (
    CONTROL_SPEC,
    CONTROL_TOOL,
    MAX_LISTS_READ,
    STATUS_SPEC,
    STATUS_TOOL,
    TODO_DONE_SPEC,
    TODO_DONE_TOOL,
    TODO_LIST_SPEC,
    TODO_LIST_TOOL,
    Home,
    area_floor_problem,
)
from .reminders import Reminders, due_ts

plugin = Plugin()

# Time limits of a whole tool call, from what the old code allowed each request (client.py). A call
# cut short is reported as timed out, and home_control and todo_done change things, so a slow but
# successful one must not be cut.
# home_status: all states, then the area and floor template.
STATUS_CALL_TIMEOUT_S = STATES_TIMEOUT_S + TEMPLATE_TIMEOUT_S
# home_control: read the registry, switch up to MAX_CONTROLLED devices, wait, read it again.
CONTROL_CALL_TIMEOUT_S = (
    2 * (STATES_TIMEOUT_S + TEMPLATE_TIMEOUT_S) + MAX_CONTROLLED * CONTROL_TIMEOUT_S + SETTLE_S
)
# todo_list: the lists, then the to-do list and the reminders list.
TODO_LIST_CALL_TIMEOUT_S = STATES_TIMEOUT_S + 2 * SERVICE_TIMEOUT_S
# todo_done: the lists, each list it reads (at most MAX_LISTS_READ), the tick-off, and the re-read.
TODO_DONE_CALL_TIMEOUT_S = STATES_TIMEOUT_S + (MAX_LISTS_READ + 2) * SERVICE_TIMEOUT_S
# Added to each limit above: the requests are summed at their own limits, and a call cut at exactly
# that sum would lose the race against the last of them.
CALL_MARGIN_S = 2

# In the plugin's data folder; an old file elsewhere is not read.
REMINDERS_FILE = "reminders.json"

# The one service of this load of the plugin (the module is imported afresh at each load). It is
# made on first use and never replaced: a second store on the same file would overwrite the first.
_shared: dict[str, Service] = {}


class Service:
    """What the tools, the slots and the reminder loop share: one client, one home, one store."""

    def __init__(self, ctx):
        c = ctx.config
        self.client = Client(c["url"], lambda: ctx.secret("HA_TOKEN"), c["notify"], ctx.log)
        self.reminders = (
            Reminders(ctx.data_dir / REMINDERS_FILE, self.client, ctx.log)
            if c["reminders"]
            else None
        )
        self.home = Home(self.client, c["allow"], c["area_floors"], self.reminders)


def _service(ctx) -> Service:
    if "service" not in _shared:
        _shared["service"] = Service(ctx)
    return _shared["service"]


@contextlib.asynccontextmanager
async def _session(http):
    """the caller's client, or a short-lived one for a caller that has none"""
    if http is None:
        async with aiohttp.ClientSession() as own:
            yield own
    else:
        yield http


@plugin.check
def configured(ctx) -> str | None:
    if not ctx.config["url"]:
        return "no url set"
    if not ctx.secret("HA_TOKEN"):
        return "the secret HA_TOKEN is not set"
    if bad := area_floor_problem(ctx.config["area_floors"]):
        return f"area_floors item {bad!r} is not of the form Room=floor"
    return None


# ---- tools


async def _guarded(ctx, what, call, failed):
    """`call()`'s answer; on any failure the log names the kind and the HTTP status (never the
    address or the token) and `failed(error)` gives the answer, or raises"""
    try:
        return await call()
    except Exception as e:  # noqa: BLE001 -- whatever the failure was, the caller goes on
        ctx.log.warning("%s failed: %s%s", what, type(e).__name__, status_of(e))
        return failed(e)


def _unreachable(e):
    return {"error": f"home assistant unreachable: {type(e).__name__}"}


def _unavailable(e):
    raise SlotUnavailable(type(e).__name__) from None


async def _ask(ctx, fn, *args):
    """the answer of one Home method; an unreachable server is reported by kind, never by address"""
    service = _service(ctx)

    async def call():
        async with _session(ctx.http) as http:
            return await fn(service.home, http, *args)

    return await _guarded(ctx, fn.__name__, call, _unreachable)


@plugin.tool(STATUS_TOOL, STATUS_SPEC, timeout_s=STATUS_CALL_TIMEOUT_S + CALL_MARGIN_S)
async def home_status(ctx, device="", area=""):
    return await _ask(ctx, Home.status, device, area)


@plugin.tool(
    CONTROL_TOOL, CONTROL_SPEC, stateful=True, timeout_s=CONTROL_CALL_TIMEOUT_S + CALL_MARGIN_S
)
async def home_control(ctx, device="", action="", value=None, which=""):
    return await _ask(ctx, Home.control, device, action, value, which)


@plugin.tool(TODO_LIST_TOOL, TODO_LIST_SPEC, timeout_s=TODO_LIST_CALL_TIMEOUT_S + CALL_MARGIN_S)
async def todo_list(ctx, list=""):
    return await _ask(ctx, Home.todo_list, list)


@plugin.tool(
    TODO_DONE_TOOL,
    TODO_DONE_SPEC,
    stateful=True,
    timeout_s=TODO_DONE_CALL_TIMEOUT_S + CALL_MARGIN_S,
)
async def todo_done(ctx, item="", list=""):
    return await _ask(ctx, Home.todo_done, item, list)


# ---- slots


async def _lists_call(ctx, http, fn, *args):
    """Home's answer; the server being unreachable is `SlotUnavailable`: core keeps its own list"""
    service = _service(ctx)

    async def call():
        async with _session(http) as own:
            return await fn(service.home, own, *args)

    return await _guarded(ctx, "lists", call, _unavailable)


class Lists:
    def __init__(self, ctx):
        self.ctx = ctx

    async def list_add(self, http, list_name, item):
        return await _lists_call(self.ctx, http, Home.list_add, list_name, item)

    async def todo_add(self, http, text, due, list_name):
        # Values go to Home untouched: it decides what an empty or missing one means.
        return await _lists_call(self.ctx, http, Home.add_todo, text, due, list_name)


class Notify:
    def __init__(self, ctx):
        self.ctx = ctx

    async def notify(self, http, text, *, title=""):
        return await _service(self.ctx).client.notify(
            text, title=title or self.ctx.assistant_name, http=http
        )


class HomePosition:
    def __init__(self, ctx):
        self.ctx = ctx

    async def home_position(self, http):
        # An unavailable position makes the caller fall back to the configured coordinates.
        return await _guarded(
            self.ctx,
            "home position",
            lambda: _service(self.ctx).client.home_latlon(http),
            _unavailable,
        )


@plugin.provides("lists")
def lists(ctx):
    return Lists(ctx)


@plugin.provides("notify")
def notify(ctx):
    return Notify(ctx)


@plugin.provides("home_position")
def home_position(ctx):
    return HomePosition(ctx)


# ---- the drawer's reminders

# Up to this many seconds are said as seconds, then minutes up to MINUTES_UNTIL_S, then hours: the
# drawer's own wording for a time left (as it said it for timers).
SECONDS_UNTIL_S = 90
MINUTES_UNTIL_S = 5400


def _time_left(seconds: float) -> str:
    if seconds < 0:
        return "overdue"
    if seconds < SECONDS_UNTIL_S:
        return f"in {math.floor(seconds + 0.5)} s"
    if seconds < MINUTES_UNTIL_S:
        return f"in {math.floor(seconds / 60 + 0.5)} min"
    return f"in {seconds / 3600:.1f} h"


def _row(entry, now: float) -> tuple[float, dict] | None:
    """the due time and drawer row of a stored reminder, or None for one that cannot be shown"""
    try:
        due = due_ts(entry)
        row_id, text = entry["id"], entry["text"]
    except Exception:  # noqa: BLE001 -- one unreadable entry must not hide the others
        return None
    if not (isinstance(row_id, str) and row_id and isinstance(text, str)):
        return None
    return due, {"id": row_id, "text": text, "detail": _time_left(due - now), "actions": ["delete"]}


@plugin.panel("Reminders")
async def reminders_panel(ctx) -> list[dict] | None:
    # Async, so it runs on the event loop beside the reminder loop: the store answers from memory
    # and a thread would race that loop's saves.
    store = _service(ctx).reminders
    if store is None:
        return None
    now = time.time()
    shown = [pair for entry in store.pending() if (pair := _row(entry, now))]
    return [row for _, row in sorted(shown, key=lambda pair: pair[0])]


@plugin.action("delete", label="Delete")
async def delete_reminder(ctx, reminder_id: str) -> dict:
    store = _service(ctx).reminders
    if store is None:
        return {"error": "reminders are off"}
    deleted = store.cancel_id(reminder_id)
    return {"deleted": deleted} if deleted else {"error": "no such reminder"}


# ---- the reminder loop


@plugin.on("server_start")
def start_reminders(ctx):
    service = _service(ctx)
    if service.reminders is None:
        return

    async def push(http, text):
        return await service.client.notify(text, title=ctx.assistant_name, http=http)

    ctx.spawn(service.reminders.run(push, ctx.say_later))

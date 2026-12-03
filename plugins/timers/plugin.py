"""Timers: named countdown timers (set_timer, list_timers, cancel_timer) and a drawer panel to see
and cancel them. No settings, no secrets. A timer that ends with no live session is pushed to the
phone through the notify slot, when a plugin fills it."""

from __future__ import annotations

from speakrail.plugin_api import Plugin

from . import timers
from .timers import NOT_RUNNING, TIMER_SPECS

plugin = Plugin()

# The server's context, kept from `server_start`: a timer's task is spawned from it so it rings
# after the session that set it has closed, and is cancelled when the server stops.
_app = None


@plugin.on("server_start")
def keep_context(ctx):
    global _app
    _app = ctx
    timers.load(ctx)  # timers saved before the last stop are re-armed here


@plugin.on("session_start")
async def announce_missed(ctx):
    await timers.announce_missed(ctx)


@plugin.on("server_stop")
def forget_timers(ctx):
    # Core cancels the tasks; the entries would otherwise be listed as running. The file stays,
    # so the next start re-arms them.
    global _app
    _app = None
    timers._timers.clear()
    timers._missed.clear()


@plugin.tool("set_timer", TIMER_SPECS["set_timer"], stateful=True)
async def set_timer(ctx, minutes=None, seconds=None, label=""):
    if _app is None:
        return NOT_RUNNING
    return timers.set_timer(_app, minutes, seconds, label)


@plugin.tool("list_timers", TIMER_SPECS["list_timers"])
async def list_timers(ctx, label=""):
    return timers.list_timers(label)


@plugin.tool("cancel_timer", TIMER_SPECS["cancel_timer"], stateful=True)
async def cancel_timer(ctx, label=""):
    # Timers live on the server context, whose data folder holds them; the session's only speaks.
    return timers.cancel_timer(_app or ctx, label)


@plugin.panel("Timers")
async def timers_panel(ctx):
    # Async, so it reads the timers on the loop that changes them, never from a thread.
    running = timers.list_timers()["timers"]
    return [
        {"id": t["label"], "text": t["label"], "detail": t["remaining"], "actions": ["cancel"]}
        for t in running
    ]


@plugin.action("cancel", label="Cancel")
async def cancel(ctx, row_id):
    # A row names one timer exactly: the tool's looser match could cancel another timer once the
    # row's own has ended.
    running = {t["label"].lower() for t in timers._timers.values()}
    if row_id.lower() not in running:
        return {"cancelled": [], "error": f"no {row_id} timer"}
    return timers.cancel_timer(ctx, row_id)

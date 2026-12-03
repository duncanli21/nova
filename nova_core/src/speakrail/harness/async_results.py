"""amd-port: one registry for "say it later" results that arrive outside a turn (reminders, timers, self-improve).

Producers call `await publish(kind, result, notice=...)`; every live session subscribes once (`subscribe(cb)`), and
cb(kind, result) may be sync or async. A cb that takes a `notice` keyword also gets the line for the page; one that takes
two arguments gets the result alone. publish returns how many subscribers took it, so a producer can fall back (phone push,
queue).
"""
from __future__ import annotations

import asyncio
import inspect

_subs: list = []


def subscribe(cb):
    if cb not in _subs: _subs.append(cb)


def unsubscribe(cb):
    if cb in _subs: _subs.remove(cb)


def _takes_notice(cb) -> bool:
    try:
        params = inspect.signature(cb).parameters.values()
    except (TypeError, ValueError):                                     # a callable whose signature cannot be read
        return False
    return any(p.name == "notice" or p.kind is p.VAR_KEYWORD for p in params)


async def publish(kind: str, result: dict, *, notice: str = "") -> int:
    n = 0
    for cb in list(_subs):
        try:
            r = cb(kind, result, notice=notice) if _takes_notice(cb) else cb(kind, result)
            if asyncio.iscoroutine(r): await r
            n += 1
        except Exception as e:                                          # noqa: BLE001 -- one broken session must not stop the others
            print(f"[async-results] {kind} callback failed: {e!r}", flush=True)
    return n

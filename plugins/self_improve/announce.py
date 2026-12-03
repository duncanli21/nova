"""A finished job is said in the open sessions that presented the access key; with none open it
waits in <data_dir>/announce.json for the next such session and goes to the phone through the
notify slot. A session without the key never hears one: what a job did is the owner's."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os

from speakrail.plugin_api import NO_SESSION_ID

from . import service
from .jobs import _read, _write

# A phone push may take one service call and room to answer (core's house.NOTIFY_TIMEOUT_S).
NOTIFY_TIMEOUT_S = 12.0


# ------------------------------------------------------------------ notifications
def _announce_path() -> str:
    return os.path.join(service.current().data_dir, "announce.json")


def add_announcement(item: dict):
    items = _read(_announce_path(), []) or []
    items.append(item)
    _write(_announce_path(), items)


def take_announcements() -> list[dict]:
    """read-once: the announcements waiting for the next session (outcome of an install, results
    nobody was there to hear)"""
    p = _announce_path()
    tmp = p + ".taken"
    try:
        os.replace(p, tmp)
    except OSError:
        return []
    items = _read(tmp, []) or []
    with contextlib.suppress(OSError):
        os.unlink(tmp)
    return items if isinstance(items, list) else []


async def session_started(ctx):
    """A session with the access key is kept until it ends and hears what waited for it, in order;
    one without the key is neither kept nor told."""
    if not ctx.trusted:
        return
    svc = service.get(ctx)
    svc.sessions[ctx.session_key] = ctx
    # a session without a log folder takes none (as core's did); it still hears live results
    if ctx.session_id == NO_SESSION_ID:
        return
    items = take_announcements()
    took = [await ctx.say_now("improve_yourself", item) == 1 for item in items]
    # say_now answers 0 both for a session that has closed and for a result it refuses
    # (vet_result). A session stays closed once closed, so an item refused before one that was
    # taken is refused for what it is: it is dropped. One refused after the last taken may only
    # have met the close: it waits for the next keyed session, once; refused again, it is dropped.
    last = max((n for n, ok in enumerate(took) if ok), default=-1)
    for n, item in enumerate(items):
        mark = json.dumps(item, sort_keys=True, default=str)
        if took[n]:
            svc.refused.discard(mark)
        elif n < last or mark in svc.refused:
            svc.refused.discard(mark)
            job = item.get("job_id") if isinstance(item, dict) else None
            svc.log.warning("announcement for job %s dropped: no session would take it", job)
        else:
            svc.refused.add(mark)
            add_announcement(item)
    if last < len(items) - 1:  # it refused the last one it was told: it may have closed
        svc.sessions.pop(ctx.session_key, None)


def session_ended(ctx):
    if ctx.trusted:
        service.get(ctx).sessions.pop(ctx.session_key, None)


async def deliver(svc, result: dict, phone_text: str) -> int:
    """a finished job: speak it in every open session that has the access key, and answer how many
    took it; with none, queue it for the next such session and push `phone_text` to the phone"""
    n = 0
    for key, ctx in list(svc.sessions.items()):
        if await ctx.say_now("improve_yourself", result) == 1:
            n += 1
        else:  # its session has closed
            svc.sessions.pop(key, None)
    if n == 0:
        add_announcement(result)
        await _push(phone_text)
    print(
        f"[self-improve] delivered {result.get('job_id')} {result.get('status')} sessions={n}",
        flush=True,
    )
    return n


# ------------------------------------------------------------------ CLI
def _announce_outcome(jid: str, kind: str, text: str):
    item = {
        "job_id": jid,
        "status": kind,
        "say": text,
        "next": "Tell the user this outcome of the self-update in one or two sentences.",
    }
    add_announcement(item)
    try:
        asyncio.run(_push(f"{service.current().assistant_name}: " + text[:200]))
    except Exception as e:
        print(f"[self-improve] phone push failed: {e!r}", flush=True)


async def _push(text: str):
    """The phone push through the notify slot: True only when its provider says it was sent."""
    slot = service.current().slot("notify")
    if slot is None:
        print("phone push skipped: no notify provider", flush=True)
        return False
    try:
        sent = await asyncio.wait_for(slot.notify(None, text), NOTIFY_TIMEOUT_S)
    except Exception as e:  # a push that fails must not lose the announcement
        service.current().log.warning("phone push failed: %s", type(e).__name__)
        return False
    return sent is True

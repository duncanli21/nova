"""Named countdown timers, saved to the plugin's data folder so a restart keeps what is running: a
timer still in the future is re-armed with the time it had left, one that came due while Nova was
down is said once at the first session. On expiry the result is said in every live session, with a
notice on its page; with none the phone gets a push through the notify slot."""

from __future__ import annotations

import asyncio
import json
import os
import re
import time

TIMER_SPECS = {
    "set_timer": {
        "domain": "time",
        "mode": "sync",
        "args": {"minutes?": "number", "seconds?": "number", "label?": "string"},
        "arg_descriptions": {
            "minutes": "duration in minutes (may be fractional)",
            "seconds": "duration in seconds",
            "label": "what the timer is for, e.g. pasta; omit if the user gave none",
        },
        "returns": "{set, label, seconds, ends_at}",
        "description": "Start a countdown timer that rings and is announced aloud when it ends. "
        "Use it for 'set a timer for 10 minutes', 'timer for the pasta, 8 minutes', 'remind me in "
        "5 minutes' (short waits). Give minutes and/or seconds. Several timers can run at once, so "
        "pass a label when the user names one. For a reminder at a clock time or date use the "
        "reminder/to-do tools instead.",
    },
    "list_timers": {
        "domain": "time",
        "mode": "sync",
        "args": {"label?": "string"},
        "arg_descriptions": {"label": "only this timer, e.g. pasta"},
        "returns": "{timers: [{label, remaining_s, remaining}]}",
        "description": "Say which timers are running and how long is left on each. Use it for "
        "'how long is left on the pasta timer', 'what timers do I have', 'is my timer still "
        "running'.",
    },
    "cancel_timer": {
        "domain": "time",
        "mode": "sync",
        "args": {"label?": "string"},
        "arg_descriptions": {"label": "which timer, e.g. pasta; omit if only one timer is running"},
        "returns": "{cancelled: [labels]}",
        "description": "Cancel a running timer: 'cancel the pasta timer', 'stop my timer'. With "
        "no label it cancels the only running timer; if several are running and none is named it "
        "asks which one.",
    },
}
# The phone push is given up after this long: the old core limit for a push (Home Assistant's
# service call limit plus its margin), so a hung push cannot hold the timer's task.
NOTIFY_TIMEOUT_S = 12
# Answered when there is no server context to keep a timer on (before server start, or after
# its stop): a timer set then would never ring.
NOT_RUNNING = {"error": "timers are not running yet; try again in a moment"}
# The saved timers: one file in the plugin's data folder, rewritten on every change.
TIMERS_FILE = "timers.json"

_timers: dict[int, dict] = {}
# Timer records whose due time passed while the server was down; said at the first session, then
# dropped from the file. They stay in it until then, so a stop before the session keeps them.
_missed: list[dict] = []
_next_id = 1


def _wall_now() -> float:
    """The clock a saved due time is in: wall-clock seconds, so a restart or a clock change keeps
    the timer at the time the user asked for."""
    return time.time()


def _mono_now() -> float:
    """The clock a running timer waits on: monotonic, so a wall-clock change does not move it."""
    return time.monotonic()


def _path(ctx) -> str:
    return os.path.join(str(ctx.data_dir), TIMERS_FILE)


def _bad_path(path: str) -> str:
    """Where an unreadable file goes: beside it, never over an earlier one."""
    bad = path + ".bad"
    return bad + f".{int(time.time())}" if os.path.exists(bad) else bad


def _row(tid: int, t: dict) -> dict:
    return {
        "id": tid,
        "label": t["label"],
        "due": t["due_wall"],
        "created": t["created"],
        "seconds": t["seconds"],
    }


def _save(ctx):
    """Write every timer, temp file then rename; a disk error must not lose the running timer."""
    path = _path(ctx)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump([_row(tid, t) for tid, t in _timers.items()] + _missed, f, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError as e:
        ctx.log.warning("could not save timers: %s", type(e).__name__)


def _usable(rec) -> bool:
    """A saved entry this module can run: an id, a label, a due and created time, a duration."""
    if not isinstance(rec, dict):
        return False
    if not isinstance(rec.get("id"), int) or isinstance(rec["id"], bool) or rec["id"] < 1:
        return False
    if not isinstance(rec.get("label"), str) or not rec["label"]:
        return False
    for key in ("due", "created", "seconds"):
        value = rec.get(key)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return False
    return rec["seconds"] >= 1


def load(ctx):
    """Re-arm the timers saved before the last stop. One that came due meanwhile waits for the next
    session; the file it was in is kept as .bad, never guessed at, when it cannot be read."""
    global _next_id
    _timers.clear()
    _missed.clear()
    path = _path(ctx)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list) or not all(_usable(r) for r in data):
            raise ValueError("not a list of timers")
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        bad = _bad_path(path)
        try:
            os.replace(path, bad)
        except OSError:
            bad = f"(could not move it: {type(e).__name__})"
        ctx.log.warning(
            "%s unreadable (%s); kept as %s, starting with no timers",
            path,
            type(e).__name__,
            bad,
        )
        return
    now, mono = _wall_now(), _mono_now()
    for rec in data:
        _next_id = max(_next_id, rec["id"] + 1)
        left = rec["due"] - now
        if left <= 0:
            _missed.append({k: rec[k] for k in ("id", "label", "due", "created", "seconds")})
            continue
        h = ctx.spawn(_ring(ctx, rec["id"], left))
        if h is not None:
            _timers[rec["id"]] = {
                "label": rec["label"],
                "seconds": rec["seconds"],
                "created": rec["created"],
                "due_wall": rec["due"],
                "due": mono + left,
                "handle": h,
            }
    if _timers:
        ctx.log.info("re-armed %d timer(s) from %s", len(_timers), path)


async def announce_missed(ctx):
    """Timers that came due while the server was down: said once at the first session that
    arrives, then dropped (also from the file, so no restart says them again)."""
    for rec in list(_missed):
        result = {
            "timer": rec["label"],
            "done": True,
            "duration": _fmt(rec["seconds"]),
            "say": f"Your {rec['label']} timer went off while I was restarting",
        }
        delivered = await ctx.say_later("timer", result, notice=f"⏰ {rec['label']} timer")
        pushed = False
        if not delivered:
            pushed = await _push(ctx, result["say"])
        _missed.remove(rec)
        _save(ctx)
        print(
            f"[timers] missed {rec['label']!r} sessions={delivered} phone={pushed}",
            flush=True,
        )


def _fmt(s: float) -> str:
    s = max(0, int(round(s)))
    h, r = divmod(s, 3600)
    m, sec = divmod(r, 60)
    parts = (
        ([f"{h} hour{'s' * (h != 1)}"] if h else [])
        + ([f"{m} minute{'s' * (m != 1)}"] if m else [])
        + ([f"{sec} second{'s' * (sec != 1)}"] if sec and not h else [])
    )
    return " ".join(parts) or "0 seconds"


async def _push(ctx, text: str) -> bool:
    """Send `text` to the phone through the notify slot; True only when it says it was sent."""
    slot = ctx.slot("notify")
    if slot is None:
        return False
    try:
        sent = await asyncio.wait_for(
            slot.notify(None, text, title=ctx.assistant_name), NOTIFY_TIMEOUT_S
        )
    except Exception as e:  # a push that fails must not lose the timer's log line
        ctx.log.warning("timer push failed: %s", type(e).__name__)
        return False
    return sent is True


async def _expire(ctx, tid: int):
    t = _timers.pop(tid, None)
    if t is None:
        return
    _save(ctx)  # dropped from the file before it is said, so a restart cannot say it twice
    result = {
        "timer": t["label"],
        "done": True,
        "duration": _fmt(t["seconds"]),
        "say": f"Your {t['label']} timer is done",
    }
    delivered = await ctx.say_later("timer", result, notice=f"⏰ {t['label']} timer")
    pushed = False
    if not delivered:
        pushed = await _push(ctx, f"Your {t['label']} timer is done")
    print(f"[timers] fired {t['label']!r} sessions={delivered} phone={pushed}", flush=True)


async def _ring(ctx, tid: int, secs: float):
    """The timer's own task: wait out the timer, then end it."""
    await asyncio.sleep(secs)
    await _expire(ctx, tid)


def _find(label: str):
    """-> (matches, hint). Exact label first, then substring; no label = all."""
    label = (label or "").strip().lower()
    items = list(_timers.items())
    if not label:
        return items
    exact = [i for i in items if i[1]["label"].lower() == label]
    return exact or [
        i for i in items if label in i[1]["label"].lower() or i[1]["label"].lower() in label
    ]


def _view(t):
    rem = max(0.0, t["due"] - _mono_now())
    return {"label": t["label"], "remaining_s": round(rem), "remaining": _fmt(rem)}


def set_timer(ctx, minutes=None, seconds=None, label="") -> dict:
    global _next_id
    try:
        secs = float(minutes or 0) * 60 + float(seconds or 0)
    except (TypeError, ValueError):
        return {"error": "minutes and seconds must be numbers"}
    if secs < 1 or secs > 24 * 3600:
        return {"error": "timer must be between 1 second and 24 hours"}
    label = re.sub(r"\s*timer$", "", str(label or "").strip(), flags=re.I) or _fmt(secs)
    if any(t["label"].lower() == label.lower() for t in _timers.values()):
        return {"error": f"a {label} timer is already running; cancel it or use another label"}
    tid = _next_id
    _next_id += 1
    h = ctx.spawn(_ring(ctx, tid, secs))
    if h is None:
        return NOT_RUNNING
    created = _wall_now()
    due_wall = created + secs
    _timers[tid] = {
        "label": label,
        "seconds": secs,
        "created": created,
        "due_wall": due_wall,
        "due": _mono_now() + secs,
        "handle": h,
    }
    _save(ctx)
    return {
        "set": True,
        "label": label,
        "duration": _fmt(secs),
        "seconds": round(secs),
        "ends_at": time.strftime("%H:%M:%S", time.localtime(due_wall)),
    }


def list_timers(label="") -> dict:
    ms = _find(label)
    if label and not ms:
        return {"timers": [], "error": f"no {label} timer"}
    return {"timers": [_view(t) for _, t in sorted(ms, key=lambda i: i[1]["due"])]}


def cancel_timer(ctx, label="") -> dict:
    if not _timers:
        return {"cancelled": [], "error": "no timers running"}
    ms = _find(label)
    if not ms:
        return {
            "cancelled": [],
            "error": f"no {label} timer",
            "running": [t["label"] for t in _timers.values()],
        }
    if not (label or "").strip() and len(ms) > 1:
        return {
            "cancelled": [],
            "error": "several timers are running, ask which one",
            "running": [t["label"] for _, t in ms],
        }
    if len(ms) > 1 and not any(t["label"].lower() == label.strip().lower() for _, t in ms):
        return {
            "cancelled": [],
            "error": "that matches several timers, ask which one",
            "running": [t["label"] for _, t in ms],
        }
    tid, t = ms[0]
    t["handle"].cancel()
    _timers.pop(tid, None)
    _save(ctx)
    return {"cancelled": [t["label"]]}

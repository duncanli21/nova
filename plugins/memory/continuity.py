"""Short-term continuity across reconnects: the last lines of a closed session are saved to
last_session.json in the plugin's data folder, and a new session within `continuity_min` minutes
(0 = off) gets them as a fact."""

from __future__ import annotations

import json
import logging
import os
import time

# Lines of a closed conversation that are kept, and the most characters of them a fact shows.
KEEP_LINES, MAX_CHARS = 12, 700


def save(hist, path: str, log: logging.Logger, now: float | None = None) -> bool:
    lines = [str(line) for line in (hist or [])[-KEEP_LINES:]]
    if not any(line.startswith("User:") for line in lines):
        return False  # nothing said: keep the older record
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"ts": now or time.time(), "lines": lines}, f)
        os.replace(tmp, path)
        return True
    except OSError as e:
        log.warning("could not save the last conversation: %s", type(e).__name__)
        return False


def fact(path: str, window_min: float, log: logging.Logger, now: float | None = None) -> str | None:
    if window_min <= 0:
        return None
    try:
        with open(path) as f:
            d = json.load(f)
        age = ((now or time.time()) - float(d["ts"])) / 60
        lines = [str(line).strip() for line in d["lines"] if str(line).strip()]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        log.warning("the last conversation could not be read: %s", type(e).__name__)
        return None
    if age < 0 or age > window_min or not lines:
        return None
    keep, n = [], 0
    for line in reversed(lines):  # newest kept under the cap
        if n + len(line) > MAX_CHARS and keep:
            break
        keep.insert(0, line[:MAX_CHARS])
        n += len(line) + 3
    ago = (
        "less than a minute" if age < 1 else f"{round(age)} minute{'s' if round(age) != 1 else ''}"
    )
    return (
        f"Your previous conversation with the user ended {ago} ago; it went: "
        + " / ".join(keep)
        + ". If they pick it up again, carry on from there; otherwise ignore it"
    )

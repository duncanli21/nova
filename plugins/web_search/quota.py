"""The monthly cap on the paid search backends (Serper and Brave together), so a bug or a chatty
month never bills past `paid_monthly_max` requests (plan 3c-b Task 6; the pattern of the places
plugin's quota.py).

The count lives in paid-quota.json in the plugin's data folder, {"month": "YYYY-MM", "count": n},
written atomically (0600). The month is the UTC calendar month of `now`. A request is counted
before it is sent (a timeout may still be billed) and never refunded. A file that cannot be read
or written fails closed: no paid request until it is fixed or deleted.

Single process: the lock holds the cap between the threads and tasks of one server, not between
two processes sharing one data folder (they can lose each other's counts and overshoot it). Run
one server per home.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import threading
import uuid
from pathlib import Path

FILE = "paid-quota.json"
MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")  # what month_key writes
_lock = threading.Lock()


def month_key(now: datetime.datetime) -> str:
    """the UTC calendar month of `now` (a naive time is taken as UTC)"""
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.UTC)
    return now.astimezone(datetime.UTC).strftime("%Y-%m")


def _count(path: Path, month: str) -> int:
    """this month's count from the file (0 when it is missing or from an earlier month); raises
    ValueError or OSError when it cannot be read as a counter, or when its month is later than
    `month` (a clock stepped back must not start the count again)"""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return 0
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("month"), str):
        raise ValueError("not a counter")
    if not MONTH.fullmatch(data["month"]):
        raise ValueError("not a month")
    count = data.get("count")
    if type(count) is not int or count < 0:
        raise ValueError("not a count")
    if data["month"] > month:  # YYYY-MM sorts as text in time order
        raise ValueError("a later month")
    return count if data["month"] == month else 0


def _write(path: Path, month: str, count: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps({"month": month, "count": count}))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def take(path: Path, now: datetime.datetime, limit: int) -> bool:
    """Record one paid request in `path` and return True only when this month's count was under
    `limit`; a limit of 0 or less, or a file that cannot be read or written, returns False (fail
    closed) and leaves the file as it is."""
    if limit <= 0:
        return False
    month = month_key(now)
    with _lock:
        try:
            count = _count(path, month)
            if count >= limit:
                return False
            _write(path, month, count + 1)
        except (OSError, ValueError):
            return False
    return True

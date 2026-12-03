"""The helpers every provider module of the places plugin shares: distances, the time budget of a
call and the safe error phrase."""

from __future__ import annotations

import asyncio
import math
import re
import time

M_PER_MI = 1609.344


def haversine_m(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    )
    return 2 * 6371000 * math.asin(math.sqrt(h))


def mi(m):
    return round(m / M_PER_MI, 1 if m >= 160 else 2)


def est_minutes(m):
    """no routing call: street distance ~1.3x straight line; walk 3 mph, drive ~18 mph door to
    door in the city"""
    s = m * 1.3 / M_PER_MI
    return max(1, round(s / 3 * 60)), max(1, round(s / 18 * 60 + 1))


def _budget(total):
    t0 = time.monotonic()
    return lambda: total - (time.monotonic() - t0)


def _err(e) -> str:
    """fixed safe phrase + HTTP status: never a URL, query, coordinate or provider text (these
    reach the model and the timeline)"""
    msg = str(e)
    st = re.search(r"(?:\bHTTP |\bstatus=)([345]\d\d)\b", msg[:60])
    status = f" {st[1]}" if st else ""
    if isinstance(e, (TimeoutError, asyncio.TimeoutError)):
        return "timed out"
    if re.match(r"geocoder unreachable", msg):
        return "map lookup unreachable"
    if re.match(r"transitous", msg):
        return "transit planner unavailable" + status
    return type(e).__name__ + status

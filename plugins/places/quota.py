"""Monthly free-cap counter for the Google Places (New) Text Search SKUs and the Maps Grounding
Lite (agent tools: searchText / computeRoutes) SKUs, so a bug or a chatty month never bills.

Caps are Google's free usage caps per SKU per calendar month (pricing list, "Places API (New)"
table, checked 2026-11-22: https://developers.google.com/maps/billing-and-pricing/pricing). Use
stops at STOP_FRACTION of each cap; callers then fall back to OSM.
The counter lives in google-quota.json in the plugin's data folder (0600, written atomically); the
month is the America/Los_Angeles calendar month, which is how Google's billing months run. A call
is counted BEFORE it is sent (a timeout may still be billed) and refunded only when Google answers
with an HTTP 4xx/5xx status."""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import threading
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

from .service import current

LA = ZoneInfo("America/Los_Angeles")
STOP_FRACTION = 0.9
# SKU key -> free events per month (Google's name in the pricing table)
FREE_CAPS = {
    # "Places API Text Search Pro": displayName, formattedAddress, location, primaryTypeDisplayName
    "text_search_pro": 5000,
    # "Places API Text Search Enterprise": + currentOpeningHours, rating, userRatingCount
    "text_search_enterprise": 1000,
    # "Places API Text Search Enterprise + Atmosphere": + reviews
    "text_search_enterprise_atmosphere": 1000,
    # Maps Experience agent tools (mapstools.googleapis.com), pageSize 1-5 without extended details
    "maps_grounding_essentials": 10000,
    # agent tools: extended-details searchText (pageSize 6-10 too) and traffic-aware computeRoutes
    "maps_grounding_pro": 5000,
}
_lock = threading.Lock()
_mem: dict = {
    "month": "",
    "counts": {},
}  # this process's own count: the file can fail, the memory cannot
_blocked: set = set()  # months whose file was present but unreadable: treated as at cap


def reset_memory() -> None:
    """tests only"""
    _mem.update(month="", counts={})
    _blocked.clear()


def _path() -> Path:
    return current().data_dir / "google-quota.json"


def month_key(now: datetime.datetime | None = None) -> str:
    now = now or datetime.datetime.now(LA)
    if now.tzinfo is None:
        now = now.replace(tzinfo=LA)
    return now.astimezone(LA).strftime("%Y-%m")


def _file_counts(month: str) -> dict:
    """{sku: n} from the file for `month`. Missing file / an earlier month = {}. Present but
    unreadable = fails CLOSED: the month is marked blocked (every SKU at cap) until it ends, and
    that is logged."""
    p = _path()
    try:
        raw = p.read_text()
    except FileNotFoundError:
        return {}
    except Exception:  # unreadable: cannot know the count
        raw = None
    try:
        if raw is None:
            raise ValueError("unreadable")
        d = json.loads(raw)
        counts = {str(k): int(v) for k, v in d["counts"].items()}
        if (
            not (os.access(p, os.W_OK) and os.access(p.parent, os.W_OK)) and month not in _blocked
        ):  # readable but unwritable: the count cannot be kept across a restart
            _blocked.add(month)
            print(
                "[quota] google-quota.json is not writable: "
                "Google use is OFF for the rest of this month",
                flush=True,
            )
        return counts if d["month"] == month else {}
    except Exception:
        try:
            stale = (
                month_key(datetime.datetime.fromtimestamp(p.stat().st_mtime, LA)) != month
            )  # a corrupt file from an earlier month is moot
        except Exception:
            stale = False
        if not stale and month not in _blocked:
            _blocked.add(month)
            print(
                "[quota] google-quota.json is unreadable: "
                "Google use is OFF for the rest of this month (fix or delete the file)",
                flush=True,
            )
        return {}


def _counts(now) -> dict:
    """max(file, memory) per SKU for the current LA month"""
    month = month_key(now)
    if _mem["month"] != month:
        _mem.update(month=month, counts={})
    out = dict(_file_counts(month))
    for k, v in _mem["counts"].items():
        out[k] = max(out.get(k, 0), v)
    return out


def used(sku: str, now: datetime.datetime | None = None) -> int:
    return _counts(now).get(sku, 0)


def allow(sku: str, now: datetime.datetime | None = None) -> bool:
    """True while this month's use of the SKU is below STOP_FRACTION of its free cap (unknown SKUs,
    and a month whose counter file is unreadable, are never allowed)"""
    cap = FREE_CAPS.get(sku)
    if cap is None:
        return False
    with _lock:
        c = _counts(now)
        return month_key(now) not in _blocked and c.get(sku, 0) < cap * STOP_FRACTION


def _bump(sku: str, delta: int, now) -> None:
    try:
        with _lock:
            month = month_key(now)
            counts = _counts(now)
            counts[sku] = max(0, counts.get(sku, 0) + delta)
            _mem.update(
                month=month, counts=dict(counts)
            )  # in memory first: a failed write cannot lose it
            if month in _blocked:
                return  # leave the unreadable file as it is
            p = _path()
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_name(f"{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w") as f:
                    f.write(json.dumps({"month": month, "counts": counts}))
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, p)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(tmp)
    except Exception as e:  # a count that cannot be kept is not safe to rely on
        _blocked.add(
            month_key(now)
        )  # fail CLOSED for the rest of the month (this process; a restart re-checks the file)
        print(f"[quota] counter write failed: {type(e).__name__}", flush=True)


def record(sku: str, now: datetime.datetime | None = None) -> None:
    """count one Google call (before it is sent); never raises"""
    _bump(sku, 1, now)


def refund(sku: str, now: datetime.datetime | None = None) -> None:
    """take one back: Google answered with an HTTP error status and did not bill it"""
    _bump(sku, -1, now)

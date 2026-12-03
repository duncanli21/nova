"""amd-port: the home timezone and date/time phrase parsing ('tonight at 8', 'next tuesday', 'in 20 minutes').

One timezone for everything (CFG.home_timezone); dateparser is imported lazily (heavy)."""
from __future__ import annotations

import datetime
import re
import zoneinfo

from ..config import CFG


def home_tz_name() -> str:
    return CFG.home_timezone


def home_tz() -> zoneinfo.ZoneInfo:
    return zoneinfo.ZoneInfo(CFG.home_timezone)


def now() -> datetime.datetime:
    return datetime.datetime.now(home_tz())


# ---- due-date parsing
_DAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"


def _hm(h, m, suffix=None):
    h = int(h)
    if suffix is None and h <= 12: suffix = "pm" if (1 <= h <= 7 or h == 12) else "am"   # bare 'at 3' = 3 pm, 'at 9' = 9 am
    return f"{h}:{m or '00'}" + (f" {suffix}" if suffix and h <= 12 else "")


def normalize_due(s):
    """phrases dateparser misses -> ones it reads"""
    s = " " + re.sub(r"\s+", " ", str(s).lower().strip()) + " "
    s = re.sub(rf" next ({_DAYS}) ", r" \1 ", s)
    s = re.sub(r"\bo'?clock\b", "", s)
    s = re.sub(r"(\d) ?([ap])\.m\.?", r"\1 \2m", s)
    s = re.sub(r" (?:tonight|this evening)(?: at)? (\d{1,2})(?::(\d{2}))? ?(?!\d|[ap]m)", lambda m: f" today at {_hm(m[1], m[2], 'pm')} ", s)
    s = re.sub(r" tomorrow (?:night|evening)(?: at)? (\d{1,2})(?::(\d{2}))? ?(?!\d|[ap]m)", lambda m: f" tomorrow at {_hm(m[1], m[2], 'pm')} ", s)
    for pat, rep in ((r" tonight ", " today at 8:00 pm "), (r" this evening ", " today at 6:00 pm "), (r" tomorrow night ", " tomorrow at 8:00 pm "),
                     (r" tomorrow evening ", " tomorrow at 6:00 pm "), (r" tomorrow morning ", " tomorrow at 9:00 am "),
                     (r" tomorrow afternoon ", " tomorrow at 3:00 pm "), (r" this afternoon ", " today at 3:00 pm "),
                     (r" this morning ", " today at 9:00 am "), (r" (?:at )?noon ", " at 12:00 pm "),
                     (r" (?:at )?midnight ", " at 12:00 am ")):
        s = re.sub(pat, rep, s)
    s = re.sub(r" at (\d{1,2})(?::(\d{2}))?(?! ?[ap]m| ?\d| ?:)", lambda m: " at " + _hm(m[1], m[2]), s)
    return re.sub(r"\s+", " ", s).strip()


_TIME_RE = re.compile(r"\d ?[ap]m\b|\d{1,2}:\d{2}|\bin (?:an?|\d+|half an?) ?(?:min|minute|minutes|hour|hours|hr|hrs)\b|\b(?:an|half an) hour\b")
_DAY_RE = re.compile(rf"\b(today|tomorrow|{_DAYS}|week|month|\d{{1,2}}/\d{{1,2}}|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)")


def parse_due(text, now=None):
    """-> (aware datetime | None, has_time, err): 'next tuesday', 'tonight at 8', 'at 3', 'in 20 minutes', 'tomorrow'"""
    import dateparser
    tz = home_tz()
    now = now or datetime.datetime.now(tz)
    norm = normalize_due(text)
    d = dateparser.parse(norm, settings={"PREFER_DATES_FROM": "future", "TIMEZONE": home_tz_name(), "RETURN_AS_TIMEZONE_AWARE": True,
                                         "RELATIVE_BASE": now.replace(tzinfo=None)})
    if d is None: return None, False, "unparsed"
    d = d.astimezone(tz)
    has_time = bool(_TIME_RE.search(norm))
    if has_time and d < now - datetime.timedelta(seconds=60):
        if not _DAY_RE.search(norm): d += datetime.timedelta(days=1)       # bare 'at 3' = the next 3 o'clock
        else: return d, True, "past"
    return d, has_time, None


def say_due(dt, has_time):
    return dt.strftime("%A %B %-d") + (dt.strftime(" at %-I:%M %p").replace(":00", "") if has_time else "")


def say_due_str(d):
    try:
        return say_due(datetime.datetime.fromisoformat(d), "T" in d or " " in d.strip())
    except ValueError:                      # not an ISO string: say it as it is
        return str(d)

"""Trips by public transport: the spoken time of a trip read into a datetime, a Transitous plan for
it, and its minutes as words."""

from __future__ import annotations

import datetime
import re

import aiohttp
from speakrail.plugin_api.when import home_tz

from .common import _budget
from .service import current


def _now() -> datetime.datetime:
    return datetime.datetime.now(home_tz())


def _say_hm(h, m, pm):
    return f"{h}{f':{m:02d}' if m else ''} {'PM' if pm else 'AM'}"


def _tod_gap(a, b):
    d = abs(a - b)
    return min(d, 1440 - d)


def _when(text, now=None):  # noqa: C901 -- one reading of a spoken time, kept as moved
    """'leave at 5' / 'arrive by 9am tomorrow' -> (aware datetime | None, arrive_by, note | None).
    note is spoken back by the model: an am/pm assumption, 'no time given...', or (datetime None)
    'couldn't read the time; planned for now'.
    A bare hour with no am/pm/morning/evening word takes the reading closest to the current time
    of day (an AM hour before 6 is never assumed); 13-24 and 17:00 are 24-hour. More than 7 days
    out is rejected."""
    t = (text or "").strip().lower()
    if not t:
        return None, False, None
    now = now or _now()
    unread = (None, False, "couldn't read the time; planned for now")
    from speakrail.plugin_api.when import names_a_day, parse_due

    arrive = bool(
        re.search(r"\b(arrive|arriving|get there|be there|by|before)\b", t)
    ) and not re.search(r"\b(leave|leaving|depart|departing|after)\b", t)
    t = re.sub(r"\b(?:at|by|before|after)\s+(?=\d)", "at ", t)
    t = re.sub(
        r"\b(leave|leaving|depart|departing|arrive|arriving|get there|be there|by|before|after)\b",
        " ",
        t,
    )
    t = re.sub(r"\s+", " ", t).strip()
    m = re.search(r"\bat (\d{1,2})(:\d{2})?(?![\d:]|\s?[ap]\.?m)", t) or re.search(
        r"(?<![\d:])(\d{1,2})(:\d{2})(?![\d:]|\s?[ap]\.?m)", t
    )
    forms, assumed, note = [t], None, None
    if m and 1 <= int(m[1]) <= 12:  # 24-hour forms (13+, 0) go through unchanged
        h, mi_ = int(m[1]), int((m[2] or ":0")[1:])
        morning, evening = (
            re.search(r"\b(morning|early|am|a\.m\.)(?!\w)", t),
            re.search(r"\b(evening|afternoon|tonight|night|pm|p\.m\.)(?!\w)", t),
        )
        rest = (
            re.sub(
                r"\b(morning|early|evening|afternoon|night|am|pm|a\.m\.|p\.m\.)(?!\w)",
                " ",
                t[: m.start()] + "\0" + t[m.end() :],
            )
            if (morning or evening)
            else t[: m.start()] + "\0" + t[m.end() :]
        )
        if morning or evening:
            pm = bool(evening) and not morning
        else:
            tod = now.hour * 60 + now.minute
            am_ok = h != 12 and h >= 6
            pm_gap, am_gap = (
                _tod_gap((h % 12) * 60 + 720 + mi_, tod),
                _tod_gap((h % 12) * 60 + mi_, tod),
            )
            pm = not (am_ok and am_gap < pm_gap)
            if am_ok and not names_a_day(
                t
            ):  # no day named: a reading still ahead today beats rolling to tomorrow
                am_ahead = now.replace(hour=h % 12, minute=mi_, second=0, microsecond=0) > now
                pm_ahead = now.replace(hour=h % 12 + 12, minute=mi_, second=0, microsecond=0) > now
                if am_ahead != pm_ahead:
                    pm = pm_ahead
            assumed = (h, mi_, pm)
        forms = [rest.replace("\0", f"at {h}:{mi_:02d} {'pm' if pm else 'am'}")]
        if assumed:
            note = (
                f"assumed {_say_hm(h, mi_, pm)}; say {'morning' if pm else 'evening'} "
                f"if you meant {_say_hm(h, mi_, not pm)}"
            )
    d = None
    for f in forms:
        try:
            d, has_time, err = parse_due(f, now)
        except Exception:  # unreadable
            d = None
        if d is None or err:
            return unread
        if not has_time:  # a day only: 8 AM that day
            d8 = d.replace(hour=8, minute=0, second=0, microsecond=0)
            day = (
                "today"
                if d8.date() == now.date()
                else "tomorrow"
                if d8.date() == (now + datetime.timedelta(days=1)).date()
                else d8.strftime("%A %B %-d")
            )
            if d8 < now:
                return None, arrive, "no time given; planned for now"
            d, note = d8, f"no time given; planned for 8 AM {day}"
    if d - now > datetime.timedelta(days=7):
        return unread
    return d, arrive, note


def _hm_say(iso):
    d = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(home_tz())
    day = "" if d.date() == _now().astimezone(home_tz()).date() else d.strftime("%A ")
    return day + d.strftime("%-I:%M %p")


async def transit_route(http, origin, dest, when="", budget=None) -> dict | None:
    """Transitous (MOTIS 2) plan -> {leave_at, arrive_at, minutes, transfers, legs (vehicle legs
    only), walk_minutes}; None = no transit connection; raises when the planner is unreachable /
    errors. The origin point only goes into the request."""
    budget = budget or _budget(8.0)
    params = {
        "fromPlace": f"{origin[0]},{origin[1]}",
        "toPlace": f"{dest[0]},{dest[1]}",
        "numItineraries": "3",
        "detailedTransfers": "false",
    }
    dt, arrive_by, wnote = _when(when)
    if dt is not None:
        params["time"] = dt.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        if arrive_by:
            params["arriveBy"] = "true"
    async with http.get(
        current().transitous_url.rstrip("/") + "/api/v6/plan",
        params=params,
        headers={"User-Agent": "speakrail-nova"},
        timeout=aiohttp.ClientTimeout(total=max(1.0, min(budget(), 8.0))),
    ) as r:
        if r.status != 200:
            raise RuntimeError(f"transitous HTTP {r.status}")
        j = await r.json()
    its = j.get("itineraries") or []
    if not its:
        return None
    it = (
        max(its, key=lambda i: (i["startTime"], -i.get("transfers", 0)))
        if params.get("arriveBy")
        else min(its, key=lambda i: (i["endTime"], i.get("transfers", 0)))
    )
    legs, walk = [], 0
    for leg in it["legs"]:
        mins = max(1, round(leg["duration"] / 60))
        mode = (leg.get("mode") or "").lower()
        if mode in ("walk", "foot"):
            walk += mins
            continue  # walking is only walk_minutes (shorter result)
        name = (leg.get("from") or {}).get("name", "")
        legs.append(
            {
                "mode": mode,
                "line": leg.get("routeShortName")
                or leg.get("displayName")
                or leg.get("routeLongName")
                or "",
                "from": "" if name in ("START", "END") else name,
                "minutes": mins,
            }
        )
    return {
        "leave_at": _hm_say(it["startTime"]),
        "arrive_at": _hm_say(it["endTime"]),
        "minutes": max(1, round(it["duration"] / 60)),
        "transfers": it.get("transfers", 0),
        "legs": legs,
        "walk_minutes": walk,
        **({"note": wnote} if wnote else {}),
    }


def spoken_minutes(n) -> str:
    h, m = divmod(int(n), 60)
    return " ".join(
        x
        for x in (
            f"{h} hour{'s' * (h != 1)}" if h else "",
            f"{m} minute{'s' * (m != 1)}" if m else "",
        )
        if x
    )

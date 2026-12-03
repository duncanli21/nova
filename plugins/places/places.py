"""amd-port: places: get_around = nearby businesses (find_places), trips (transit via Transitous,
walking/driving/cycling via OSRM), around the user's home.

Home = latitude/longitude from the home_position slot, fallback settings home_lat / home_lon.
Coordinates and the home address are never logged or returned. Backends:
  * Google Places API (New) Text Search ONLY (places, ratings, hours) when GOOGLE_MAPS_API_KEY is
    set, inside the monthly free caps counted by quota.py (request building / parsing unit-tested
    on hand-written fixtures; NOT tested live: no key yet). No Google geocoding. amd-port: agent
    tools (mapstools.googleapis.com) only for vibe questions (searchText, extended details) and
    traffic-aware driving (computeRoutes), both quota-counted with silent fallbacks (Places /
    OSRM).
  * Transit: Transitous. Free fallback / default: OpenStreetMap: Overpass (POIs), Nominatim
    (geocoding, 1 req/s), OSRM (driving/walking/cycling time).
"""

from __future__ import annotations

import re

import aiohttp

from .common import M_PER_MI, _budget, _err, est_minutes, haversine_m, mi
from .google import agent_places, geocode_g, google_places, is_vibe, route_live
from .home import _no_home, home_bias, home_latlon, home_origin, is_home
from .osm import (
    UA,
    _norm,
    geocode,
    nominatim_places,
    osm_filters,
    overpass,
    parse_overpass,
    photon_places,
)
from .service import current
from .transit import _when, spoken_minutes, transit_route

# amd-port: one tool replaces find_places + travel_time (shorter prompt every turn)
GET_AROUND_TOOL = "get_around"
GET_AROUND_SPEC = {
    "domain": "maps",
    "mode": "sync",
    "args": {
        "what?": "string",
        "to?": "string",
        "from?": "string",
        "mode?": "string",
        "when?": "string",
        "open_now?": "boolean",
    },
    "arg_descriptions": {
        "what": "kind of place: 'ramen', 'pharmacy', 'bar', 'haircut'",
        "to": "destination name or address",
        "from": "leave EMPTY for the user's home; only a start the user names",
        "mode": "transit, walking, driving, cycling; empty = transit if far, else walking",
        "when": "'leave at 5pm' or 'arrive by 9am'; empty = now",
        "open_now": "only places open now",
    },
    "returns": "{places?, trip?: {mode, minutes, leave_at, arrive_at, legs, walk_minutes}} "
    "or {error}",
    "description": "Places and getting around: closest businesses (distance, open now), and trips "
    "by transit (leave time, lines, transfers, walking), walking, driving, cycling. For 'closest "
    "dry cleaner', 'how do I get to Temple Meads', 'how far is X', 'is the pharmacy open'. "
    "Set what and to/mode for 'a ramen place, how do I get there'. Never guess an address. Say "
    "leave time, lines, minutes.",
}

OSRM = {
    "driving": "https://router.project-osrm.org/route/v1/driving",
    "walking": "https://routing.openstreetmap.de/routed-foot/route/v1/driving",
    "cycling": "https://routing.openstreetmap.de/routed-bike/route/v1/driving",
}
RADII_M = (1500, 4000, 10000)


# ---------------------------------------------------------------- tools
async def find_places(  # noqa: C901 -- one provider ladder, kept as moved
    http, what="", near="", open_now_only=False, total_s=11.0, keep_ll=False, utterance=""
):
    what = (what or "").strip()
    if not what:
        return {"error": "say what kind of place"}
    budget = _budget(total_s)
    approx_note = None
    try:
        home = is_home(near)
        if home:
            origin = await home_origin(http)
            if not origin:
                return _no_home()
        else:
            g = await geocode_g(http, near, await home_bias(http), _budget(min(6.0, total_s / 2)))
            if not g:  # amd-port: often an invented address -> home
                origin = await home_latlon(http)
                if not origin:
                    return {"error": f"could not find '{near}'"}
                approx_note = f"'{near}' not found; searched around the user's home instead"
            else:
                origin = g[:2]
            if g and len(g) > 3:  # amd-port: inexact = likely invented -> home
                hl = await home_latlon(http)
                if hl:
                    origin = hl
                    approx_note = f"'{near}' not found; searched around the user's home instead"
                else:
                    approx_note = (
                        f"exact address '{near}' not found; searched around {g[2]} instead"
                    )
        closest = bool(re.search(r"clos|near|walk", what, re.I)) or True
        if current().secret("GOOGLE_MAPS_API_KEY"):
            if not open_now_only and is_vibe(
                what, utterance
            ):  # amd-port: agent-tools vibe search (Pro SKU), else the Places path below
                res = await agent_places(http, what, origin, budget, utterance)
                if res:
                    return _finish(res, "google", home, open_now_only, keep_ll=keep_ll)
            res = await google_places(
                http, what, origin, open_now_only, closest, budget, utterance
            )  # amd-port: tiers + free-cap counter
            if res:
                return _finish(res, "google", home, open_now_only, keep_ll=keep_ll)
        filters = osm_filters(what)
        res, reach = [], 0
        try:
            for r in RADII_M:
                if budget() < 1.5 and res:
                    break
                els = await overpass(
                    http,
                    filters,
                    origin[0],
                    origin[1],
                    r,
                    (lambda: min(budget(), 4.5)) if not res else budget,
                )
                res, reach = parse_overpass(els, origin), r
                if len([p for p in res if not (open_now_only and p.get("open_now") is False)]) >= 3:
                    break
        except Exception:
            if res:
                raise
            # Overpass down/slow: Photon (tag-aware, fast) first, then Nominatim free-text; each
            # gets its own small budget
            res, src = [], ""
            try:
                res, src = (
                    parse_overpass(
                        await photon_places(http, filters, origin, _budget(5.0)), origin
                    ),
                    "openstreetmap (photon; overpass busy)",
                )
            except Exception as e:  # the next provider is tried
                print(f"[places] fallback provider failed: {_err(e)}", flush=True)
            if not res:
                res = parse_overpass(
                    await nominatim_places(http, what, origin, _budget(5.0)), origin
                )
                src = "openstreetmap (nominatim; overpass busy)"
            return _note(_finish(res, src, home, open_now_only, 10000, keep_ll), approx_note)
        return _note(
            _finish(res, "openstreetmap", home, open_now_only, reach, keep_ll), approx_note
        )
    except Exception as e:
        return {"error": f"place search failed: {_err(e)}"}


def _note(r, extra):
    if extra:
        r["note"] = (extra + "; " + r["note"]) if r.get("note") else extra
    return r


def _finish(res, source, home, open_only, reach=0, keep_ll=False):
    if open_only:
        known = [p for p in res if p.get("open_now") is True]
        res = (
            known + [p for p in res if "open_now" not in p]
            if known or any("open_now" not in p for p in res)
            else []
        )
        res.sort(key=lambda p: p["_d"])
    out = []
    for p in res[:3]:
        p = {k: v for k, v in p.items() if not k.startswith("_") or (keep_ll and k == "_ll")}
        out.append(p)
    r = {"places": out, "source": source}
    if not out:
        r["note"] = f"nothing found within {mi(reach * 1.0) if reach else 'the area'} miles" + (
            " that is open" if open_only else ""
        )
    elif open_only and any("open_now" not in p for p in out):
        r["note"] = "places without open_now: opening hours unknown"
    if home:
        r["searched_around"] = "home"
    return r


def norm_mode(mode, default=""):
    m = _norm(mode)
    for rx, v in (
        (
            r"\b(transit|bus|train|rail|subway|metro|tram|streetcar|ferry|public|transport\w*)\b",
            "transit",
        ),
        (r"\b(walk\w*|foot)\b", "walking"),
        (r"\b(bik\w*|bicycl\w*|cycl\w*)\b", "cycling"),
        (r"\b(driv\w*|car|taxi|uber|lyft)\b", "driving"),
    ):
        if re.search(rx, m):
            return v
    return default


async def _route(http, a, b, mode, budget):
    """driving / walking / cycling via OSRM (never Google) -> {distance_mi, minutes, source};
    never raises: ends in an estimate"""
    for url in (
        (
            OSRM[mode],
            OSRM["driving"].replace(
                "router.project-osrm.org/route/v1/driving",
                "routing.openstreetmap.de/routed-car/route/v1/driving",
            ),
        )
        if mode == "driving"
        else (OSRM[mode],)
    ):
        if budget() < 1:
            break
        try:
            u = f"{url}/{a[1]:.6f},{a[0]:.6f};{b[1]:.6f},{b[0]:.6f}?overview=false"
            async with http.get(
                u, headers={"User-Agent": UA}, timeout=aiohttp.ClientTimeout(total=min(budget(), 6))
            ) as r:
                j = await r.json()
            rt = j["routes"][0]
            return {
                "distance_mi": mi(rt["distance"]),
                "minutes": max(1, round(rt["duration"] / 60)),
                "source": "openstreetmap (no live traffic)",
            }
        except Exception as e:  # the next provider is tried
            print(f"[places] route provider failed: {type(e).__name__}", flush=True)
            continue
    d = haversine_m(a, b)
    w, dr = est_minutes(d)
    return {
        "distance_mi": mi(d * 1.3),
        "minutes": {
            "walking": w,
            "driving": dr,
            "cycling": max(1, round(d * 1.3 / M_PER_MI / 10 * 60)),
        }[mode],
        "source": "estimate (routing service unreachable)",
    }


async def travel_time(http, to="", from_="", mode="driving", total_s=12.0):
    """kept for callers/tests; the tool is get_around"""
    to = (to or "").strip()
    if not to:
        return {"error": "say where to"}
    mode = norm_mode(mode, "driving") or "driving"
    budget = _budget(total_s)
    try:
        home = await home_origin(http)
        if is_home(from_):
            if not home:
                return _no_home()
            a, alabel = home, "home"
        else:
            g = await geocode_g(http, from_, home)
            if not g:
                return {"error": f"could not find '{from_}'"}
            a, alabel = g[:2], g[2]
        g = await geocode_g(http, to, a)
        if not g:
            return {"error": f"could not find '{to}'"}
        base = {"to": g[2] or to, "from": alabel, "mode": mode}
        note = None
        if mode == "transit":  # transit trips are get_around's (Transitous)
            mode, note = "driving", "no transit data here; this is the driving time"
            base["mode"] = mode
        out = {**base, **await _route(http, a, g[:2], mode, budget)}
        if note:
            out["note"] = note
        return out
    except Exception as e:
        return {"error": f"travel time failed: {_err(e)}"}


# ---------------------------------------------------------------- get_around
def _speakable(res: dict) -> dict:
    """minutes >= 60 also as words ('duration': '3 hours 4 minutes') so they are not misread;
    place walk/drive minutes over an hour are dropped"""
    t = res.get("trip") if isinstance(res.get("trip"), dict) else res if "minutes" in res else None
    if t is not None:
        if (t.get("minutes") or 0) >= 60:
            t["duration"] = spoken_minutes(t["minutes"])
        if (t.get("drive_minutes") or 0) >= 60:
            t["drive_duration"] = spoken_minutes(t["drive_minutes"])
    for p in res.get("places") or []:
        for k in ("walk_min", "drive_min"):
            if (p.get(k) or 0) > 60:
                p.pop(k, None)
    return res


_CAT_ART = re.compile(
    r"^(?:(?:a|an|the|some|any)\s+)?(?:(?:nearest|closest|good|best|nearby)\s+)*", re.I
)
_NOT_CAT = re.compile(
    r"airport|downtown|station|terminal|ferry|city hall|campus|\bhome\b|\bhouse\b", re.I
)
_TRIP_ASK = re.compile(
    r"get (?:to|there)|how (?:long|far)|directions|take me|how do i (?:get|go)|"
    r"drive|walk|bus|train",
    re.I,
)


def category_of(to: str) -> str:
    """'a pharmacy' / 'the nearest grocery' / 'coffee shop' -> the place type; '' for a name or
    address ('Temple Meads', 'Bristol', '12 Park Street')"""
    t = (to or "").strip()
    if not t or any(c.isdigit() for c in t) or _NOT_CAT.search(t):
        return ""
    c = _CAT_ART.sub("", t, count=1).strip()
    ws = c.split()
    if not c or len(ws) > 4:
        return ""
    if len(t.split()) == 1 and t[0].isupper():
        return ""  # a single capitalised word: a name (Bristol, Starbucks)
    if any(w[0].isupper() for w in ws[1:]):
        return ""  # a capitalised word after the first: a name (Temple Meads, Cabot Circus)
    return c


async def get_around(
    http,
    what="",
    to="",
    from_="",
    mode="",
    when="",
    total_s=11.0,
    open_now_only=False,
    utterance="",
) -> dict:
    return _speakable(
        await _get_around(http, what, to, from_, mode, when, total_s, open_now_only, utterance)
    )


async def _get_around(  # noqa: C901 -- the one tool's places and trip paths, kept as moved
    http,
    what="",
    to="",
    from_="",
    mode="",
    when="",
    total_s=11.0,
    open_now_only=False,
    utterance="",
) -> dict:
    """places when `what`, a trip when `to` (or mode/when with what: the trip goes to the top
    place); the start is the spoken `from_`, else the home address."""
    what, to, from_ = (what or "").strip(), (to or "").strip(), (from_ or "").strip()
    if not what and not to:
        return {"error": "say what kind of place, or where to"}
    trip_ask = False
    if not what and (
        cat := category_of(to)
    ):  # amd-port: a place TYPE as the destination is a place search around the origin
        what, to = cat, ""
        trip_ask = bool(mode or when or _TRIP_ASK.search(utterance or ""))
    budget = _budget(total_s)
    out: dict = {}
    try:
        spoken = bool(from_) and not is_home(from_)
        if what:
            near = to or (from_ if spoken else "")
            wants_trip = bool(to or mode or when or trip_ask)
            res = await find_places(
                http,
                what,
                near,
                open_now_only,
                total_s=min(total_s, 9.0) if wants_trip else total_s,
                keep_ll=wants_trip,
                utterance=utterance,
            )
            if "error" in res:
                return res
            top = (res.get("places") or [None])[0]
            if not wants_trip or not top:
                for p in res.get("places") or []:
                    p.pop("_ll", None)
                return res
            dest_ll, dest_label = top.pop("_ll", None), top.get("name", "")
            for p in res["places"]:
                p.pop("_ll", None)
            out = res
            if not dest_ll:
                g = await geocode(
                    http,
                    f"{top['name']}, {top.get('address', '')}".strip(", "),
                    None,
                    _budget(max(1.0, min(budget(), 5.0))),
                )
                dest_ll = g[:2] if g else None
            if not dest_ll:
                out["note"] = "could not place the top result on the map"
                return out
        else:
            dest_ll = None
        if spoken:
            g = await geocode_g(
                http, from_, await home_bias(http), _budget(min(5.0, max(1.0, budget())))
            )
            if not g:
                return {**out, "error": f"could not find '{from_}'"}
            origin, olabel = g[:2], g[2] or from_
        else:
            origin, olabel = await home_origin(http), "home"
            if not origin:
                return {**out, **_no_home()}
        if dest_ll is None and is_home(to):
            dest_ll, dest_label = await home_origin(http), "home"
            if not dest_ll:
                return _no_home()
        elif dest_ll is None:
            g = await geocode_g(http, to, origin, _budget(min(5.0, max(1.0, budget()))))
            if not g:
                return {"error": f"could not find '{to}'"}
            dest_ll, dest_label = g[:2], g[2] or to
        km = haversine_m(origin, dest_ll) / 1000
        if km > 150 and norm_mode(mode) != "driving":
            return {
                **out,
                "error": "that start and destination are far apart (a different city?); "
                "ask the user which city",
            }
        m = norm_mode(mode) or ("transit" if km > current().transit_walk_max_km else "walking")
        trip = {"to": dest_label, "from": olabel, "mode": m}
        if m == "transit":
            tr, why = None, None
            try:
                tr = await transit_route(http, origin, dest_ll, when, budget)
                if tr is None:
                    why = "no transit connection found"
            except Exception as e:  # down / slow: say so, give the walking time
                print(f"[places] transitous failed: {type(e).__name__}", flush=True)
                why = "transit planner unavailable"
            if tr:
                trip.update(tr)
            else:
                trip["mode"] = "walking"
                trip.update(await _route(http, origin, dest_ll, "walking", budget))
                trip["drive_minutes"] = est_minutes(haversine_m(origin, dest_ll))[1]
                trip["note"] = why
        else:
            live, tnote = None, None
            # amd-port: live traffic (planned departure: departureTime; arrive-by: not for DRIVE)
            if m == "driving":
                try:
                    dt, arrive_by, wnote = _when(when) if when else (None, False, None)
                except Exception:  # planned for now
                    dt, arrive_by, wnote = None, False, None
                tnote = wnote
                if current().secret("GOOGLE_MAPS_API_KEY"):
                    if (
                        arrive_by and dt is not None
                    ):  # computeRoutes takes arrivalTime for TRANSIT only
                        tnote = "; ".join(
                            x
                            for x in (
                                wnote,
                                "arrive-by is not available with live traffic: "
                                "this is the usual driving time",
                            )
                            if x
                        )
                    else:
                        live = await route_live(http, origin, dest_ll, dt, budget)
            trip.update(live or await _route(http, origin, dest_ll, m, budget))
            if tnote:
                trip["note"] = tnote
        if out:
            out["trip"] = trip
            return out
        return trip
    except Exception as e:
        return {**out, "error": f"get_around failed: {_err(e)}"}

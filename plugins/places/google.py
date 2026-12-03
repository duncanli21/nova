"""The places plugin's paid surface: Google Places API (New) Text Search, the Maps agent tools
(vibe search, live-traffic driving) and their two POST helpers. Every call is counted by quota.py
before it is sent and falls back silently to the free OpenStreetMap path."""

from __future__ import annotations

import datetime
import json
import re

import aiohttp

from . import quota  # amd-port: google free-cap counter
from .common import _budget, _err, est_minutes, haversine_m, mi
from .osm import geocode
from .service import current
from .transit import _hm_say, _now

GEO_MASK = "places.displayName,places.formattedAddress,places.location"  # Pro SKU fields only
_g_geo_cache: dict = {}  # in memory only: Google results are never written to disk


async def geocode_g(http, text: str, bias=None, budget=None):
    """destination / start / 'near' text -> (lat, lon, label): Places API (New) searchText first
    (a named business resolves near the bias, not to a same-named place in another city; Pro SKU,
    counted before sending, refunded on HTTP 4xx/5xx), else the OSM geocode (no key / over cap /
    failed / nothing)"""
    budget = budget or _budget(9.0)
    if (
        bias
        and current().secret("GOOGLE_MAPS_API_KEY")
        and budget() >= 1.0
        and quota.allow("text_search_pro")
    ):
        key = (text.lower(), round(bias[0], 2), round(bias[1], 2))
        if key in _g_geo_cache:
            return _g_geo_cache[key]
        quota.record("text_search_pro")
        body = {
            "textQuery": text,
            "maxResultCount": 1,
            "locationBias": {
                "circle": {"center": {"latitude": bias[0], "longitude": bias[1]}, "radius": 50000.0}
            },
        }
        try:
            resp = await _g_post(
                http,
                {
                    "url": "https://places.googleapis.com/v1/places:searchText",
                    "json": body,
                    "headers": {"X-Goog-FieldMask": GEO_MASK, "Content-Type": "application/json"},
                },
                budget,
            )
            pl = (resp.get("places") or [None])[0] or {}
            loc = pl.get("location") or {}
            if loc.get("latitude") is not None and loc.get("longitude") is not None:
                g = (
                    float(loc["latitude"]),
                    float(loc["longitude"]),
                    (pl.get("displayName") or {}).get("text") or text,
                )
                _g_geo_cache[key] = g
                return g
        except Exception as e:  # OSM next (logged, never spoken)
            if isinstance(e, GoogleHTTPError):
                quota.refund("text_search_pro")
            print(f"[places] google geocode (falling back to OSM) failed: {_err(e)}", flush=True)
    return await geocode(http, text, bias, budget)


# ------------------------------------------ Google Places API (New) Text Search only: untested live
# Field -> Text Search SKU
# (https://developers.google.com/maps/documentation/places/web-service/data-fields; the request is
# billed at the highest tier of any field in the mask): displayName/formattedAddress/location =
# Pro; currentOpeningHours, rating, userRatingCount = Enterprise; reviews = Enterprise + Atmosphere.
# primaryType is Pro, same as displayName.
_PRO = "places.displayName,places.formattedAddress,places.location,places.primaryType"
GOOGLE_FIELDS = {
    "text_search_pro": _PRO,  # find
    "text_search_enterprise_hours": _PRO
    + ",places.currentOpeningHours.openNow",  # find + open now (Enterprise SKU, no rating fields)
    "text_search_enterprise": _PRO
    + ",places.currentOpeningHours.openNow,places.rating,places.userRatingCount",
    "text_search_enterprise_atmosphere": _PRO
    + ",places.currentOpeningHours.openNow,places.rating,places.userRatingCount,places.reviews",
}
_SKU_OF = {"text_search_enterprise_hours": "text_search_enterprise"}  # mask key -> counter SKU
_QUALITY_RE = re.compile(r"\b(good|best|top|rated|reviews?|worth|recommend\w*)\b", re.I)
_HOURS_RE = re.compile(r"\b(open|opens|hours|closes|closed|closing)\b", re.I)
_NAME_RE = re.compile(
    r"\b[A-Z][\w'&.-]*(?:\s+[A-Z][\w'&.-]*)+"
)  # a capitalised multi-word name: Best Buy, Top Pot, Open Books


def _words(utterance: str, what: str, rxs=None) -> str:
    """the user's words plus `what`. A capitalised multi-word store name in `what` that contains a
    trigger word ('Best Buy', 'Top Pot') is removed from `what`, and from the utterance only where
    it appears with the same capitals; a lower-case utterance ('the best ramen') is never touched,
    so a real quality word is never deleted."""
    what, utt = what or "", utterance or ""
    for m in _NAME_RE.finditer(what):
        ws = m[0].split()
        for i, w in enumerate(
            ws
        ):  # the trigger word with its neighbour: 'Top Pot' in 'Top Pot Doughnuts'
            if any(rx.fullmatch(w) for rx in (rxs or (_QUALITY_RE, _HOURS_RE))):
                for phrase in (
                    m[0],
                    " ".join(ws[i : i + 2]) if i + 1 < len(ws) else " ".join(ws[i - 1 : i + 1]),
                ):
                    what = what.replace(phrase, " ")
                    utt = utt.replace(phrase, " ")
    return f"{utt} {what}"


def is_quality(what: str, utterance: str = "") -> bool:
    """a question about how good a place is (the only one that asks Google for ratings / a
    review)"""
    return bool(_QUALITY_RE.search(_words(utterance, what)))


def is_hours(what: str, utterance: str = "") -> bool:
    return bool(_HOURS_RE.search(_words(utterance, what)))


def google_search_request(
    what,
    origin,
    open_only=False,
    closest=True,
    radius_m=5000,
    quality=False,
    reviews=True,
    utterance="",
):
    """quality -> rating tier (+ reviews unless reviews=False); open_only / an 'open' question ->
    hours; else the cheap Pro find"""
    key = (
        ("text_search_enterprise_atmosphere" if reviews else "text_search_enterprise")
        if quality
        else "text_search_enterprise_hours"
        if open_only or is_hours(what, utterance)
        else "text_search_pro"
    )
    body = {
        "textQuery": what,
        "maxResultCount": 8,
        "locationBias": {
            "circle": {
                "center": {"latitude": origin[0], "longitude": origin[1]},
                "radius": float(radius_m),
            }
        },
    }
    # never rankPreference: DISTANCE returns the nearest restaurants, not the nearest *ramen*;
    # relevance order + primaryType is applied in google_parse
    if open_only:
        body["openNow"] = True
    return {
        "url": "https://places.googleapis.com/v1/places:searchText",
        "json": body,
        "sku": _SKU_OF.get(key, key),
        "headers": {"X-Goog-FieldMask": GOOGLE_FIELDS[key], "Content-Type": "application/json"},
    }


def _snippet(p) -> str:
    """'Author: text' (Google asks for review attribution), 120 characters at most"""
    r = (p.get("reviews") or [None])[0] or {}
    t = " ".join(str((r.get("text") or {}).get("text", "")).split())
    if not t:
        return ""
    who = " ".join(str((r.get("authorAttribution") or {}).get("displayName", "")).split())[:30]
    t = f"{who}: {t}" if who else t
    return t if len(t) <= 120 else t[:119].rstrip() + "\u2026"


_GENERIC_TYPES = {"restaurant", "food", "store", "point_of_interest", "establishment"}


def _relevant(places):
    """Google's relevance order -> the pool: if the top result has a specific primaryType shared by
    >= 2 results keep only those, else the top 5"""
    top = (places[0].get("primaryType") or "") if places else ""
    if top and top not in _GENERIC_TYPES and sum(p.get("primaryType") == top for p in places) >= 2:
        return [p for p in places if p.get("primaryType") == top]
    return places[:5]


def google_parse(resp, origin, quality=False, by_rating=False):
    out = []
    for p in _relevant(resp.get("places", [])):
        loc = p.get("location") or {}
        d = haversine_m(origin, (loc["latitude"], loc["longitude"])) if loc else None
        w, dr = est_minutes(d) if d is not None else (None, None)
        q = {
            "name": (p.get("displayName") or {}).get("text", ""),
            "address": (p.get("formattedAddress") or "").split(",")[0],
        }
        if d is not None:
            q.update(
                distance_mi=mi(d),
                walk_min=w,
                drive_min=dr,
                _d=d,
                _ll=(loc["latitude"], loc["longitude"]),
            )
        if (p.get("currentOpeningHours") or {}).get("openNow") is not None:
            q["open_now"] = p["currentOpeningHours"]["openNow"]
        if p.get("rating") is not None:
            q["rating"] = p["rating"]
            q["reviews"] = p.get("userRatingCount")
        if quality and _snippet(p):
            q["review"] = _snippet(p)
        out.append(q)
    if by_rating:
        out.sort(
            key=lambda q: (-(q.get("rating") or 0), q.get("_d", 1e12))
        )  # "the best ramen": rating first, then distance
    else:
        out.sort(key=lambda q: q.get("_d", 1e12))
    return out


async def google_places(http, what, origin, open_only, closest, budget, utterance=""):
    """Google Text Search within the monthly free caps -> parsed places, or [] (over cap / failed /
    nothing): the caller falls back to OSM.
    Quality questions try the review tier, then the rating tier (no snippet), then OSM. Each call
    is counted before it is sent and refunded only on an HTTP 4xx/5xx reply."""
    quality = is_quality(what, utterance)
    ladder = (
        [dict(quality=True), dict(quality=True, reviews=False)]
        if quality
        else [dict(quality=False)]
    )
    for kw in ladder:
        req = google_search_request(what, origin, open_only, closest, utterance=utterance, **kw)
        if not quota.allow(req["sku"]):
            continue
        quota.record(
            req["sku"]
        )  # count BEFORE sending: a timeout / unreadable reply may still be billed
        try:
            resp = await _g_post(http, req, budget)
        except Exception as e:  # silent OSM fallback (logged, never spoken)
            if isinstance(e, GoogleHTTPError):
                quota.refund(req["sku"])  # Google said 4xx/5xx: not billed
            print(f"[places] google places (falling back to OSM) failed: {_err(e)}", flush=True)
            return []
        return google_parse(resp, origin, quality and kw.get("reviews", True), by_rating=quality)
    return []


class GoogleHTTPError(RuntimeError):
    """Google answered with a non-200 status: it did not bill the call"""


async def _g_post(http, req, budget):
    h = {**req["headers"], "X-Goog-Api-Key": current().secret("GOOGLE_MAPS_API_KEY")}
    async with http.post(
        req["url"],
        json=req["json"],
        headers=h,
        timeout=aiohttp.ClientTimeout(total=min(budget(), 6)),
    ) as r:
        if r.status != 200:
            raise GoogleHTTPError(f"google HTTP {r.status}")
        return await r.json()


# ------------------------- amd-port: Google Maps agent tools (vibe search, live-traffic driving)
_VIBE_RE = re.compile(
    r"\b(quiet|romantic|co[sz]y|vibes?|atmosphere|ambi[ae]nce|crowded|loud|studying|study|"
    r"laptops?|wi-?fi|outdoor(?: seating)?|patio|views?|"
    r"date night|(?:first |a )date|work(?:ing)? from|to work|place to work|"
    r"(?:kid|family)[- ]friendly|dog[- ]friendly|for (?:the )?kids|with (?:the )?kids|"
    r"bring (?:my|the|our) dog|"
    r"affordable|vegan|vegetarian|gluten[- ]free|chill|relaxed|laid[- ]back|low[- ]key|mellow)\b",
    re.I,
)
_WORK_RE = re.compile(r"work|study|studying|laptop|wi-?fi", re.I)
# essential / errand categories: a plain nearest answer beats a vibe answer, and the vibe call
# would cost a Pro event
_NO_VIBE = re.compile(
    r"hospital|urgent|clinic|doctor|dentist|pharm|drug|\bvet|gas\b|fuel|charg|\batm\b|bank|"
    r"post office|hardware|grocer|supermarket|convenience",
    re.I,
)
# vibe key -> words that say the same in a description (used to pick the note sentences)
_VIBE_SYN = {
    "chill": r"chill|relax\w*|laid[- ]back|low[- ]key|mellow|calm|quiet|cozy|easygoing",
    "quiet": r"quiet|calm|mellow|peaceful|relax\w*|low[- ]key|serene|tranquil",
    "work": r"work\w*|study\w*|laptop\w*|outlets?|wi-?fi|remote",
    "romantic": r"romantic|intimate|date|candle\w*",
    "cozy": r"co[sz]y|warm|snug|homey|inviting",
    "kid friendly": r"kids?|child\w*|famil\w*",
    "dog friendly": r"dogs?|pets?|pup\w*",
    "outdoor": r"outdoor\w*|patio|outside|garden|terrace|deck",
    "view": r"views?|scenic|waterfront|overlook\w*",
    "vibe": r"vibe|atmosphere|ambi[ae]nce|feel",
    "crowded": r"crowd\w*|busy|packed|lively",
    "loud": r"loud|noisy|lively|buzz\w*",
    "affordable": r"affordable|cheap|budget|inexpensive|value",
    "vegan": r"vegan|vegetarian|plant-based|gluten|dietary",
}
MT_URL = "https://mapstools.googleapis.com/v1:"
SKU_PRO = "maps_grounding_pro"
NOTE_MAX = 220
TOTAL_MAX = 900


def _vkey(w: str) -> str:
    w = re.sub(r"\s+", " ", w.lower().replace("-", " "))
    if _WORK_RE.search(w):
        return "work"
    for rx, k in (
        (r"date", "romantic"),
        (r"kid|family", "kid friendly"),
        (r"dog", "dog friendly"),
        (r"outdoor|patio", "outdoor"),
        (r"view", "view"),
        (r"vibe|atmosphere|ambi", "vibe"),
        (r"vegan|vegetarian|gluten", "vegan"),
        (r"co.y", "cozy"),
    ):
        if re.search(rx, w):
            return k
    if re.fullmatch(r"chill|relaxed|laid back|low key|mellow", w):
        return "chill"
    return w


def vibe_words(what: str, utterance: str = "") -> list[str]:
    """vibe keys asked about (store-name guard as is_quality: 'Quiet Man Pub' / 'Cozy Corner' are
    names, not vibes), in order, lower-case; several phrasings of one idea ('for kids', 'kid
    friendly') are one key"""
    out = []
    for m in _VIBE_RE.finditer(_words(utterance, what, (_VIBE_RE,))):
        k = _vkey(m[0])
        if k not in out:
            out.append(k)
    return out


def is_vibe(what: str, utterance: str = "") -> bool:
    """a vibe question about a non-essential place, not an hours question"""
    return (
        bool(vibe_words(what, utterance))
        and not _NO_VIBE.search(what or "")
        and not is_hours(what, utterance)
    )


def vibe_query(what: str, utterance: str = "") -> str:
    """'quiet coffee shop to work from': `what` plus the vibe words; only the user's words, never
    an address"""
    ws, w = vibe_words(what, utterance), (what or "").strip()
    adj = [x for x in ws if x != "work" and x not in w.lower()]
    return " ".join(adj + [w]) + (
        " to work from" if "work" in ws and "work" not in w.lower() else ""
    )


def _paren(s: str, i: int):
    """text of the balanced (...) starting at s[i] == '(' and the index after it"""
    depth = 0
    for j in range(i, len(s)):
        depth += (s[j] == "(") - (s[j] == ")")
        if depth == 0:
            return s[i + 1 : j], j + 1
    return None, i


_DROP_SENT = re.compile(
    r"\b\d+(?:\.\d+)?\s*(?:miles?|mi|km|kilomet\w+|minutes?|min)\b|from your (?:location|home)|"
    r"your location|\b[A-Z]{2}\s+\d{5}\b|"
    r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\w*\b[^.]*\d\s?[AP]M|\b\d{1,2}(?::\d\d)?\s?[AP]M\b|\$\d|"
    r"\bopen 24\b|"
    r"\b\d{2,5}\s+(?:[NSEW]{1,2}\s+)?[A-Z]\w*(?:\s+\w+){0,2}\s+"
    r"(?:St|Street|Ave|Avenue|Way|Blvd|Rd|Road|Dr|Pl|Ln|Hwy)\b|"
    r"https?://|www\.|-?\d{1,3}\.\d{4,}",
    re.I,
)


_LOGISTICS = re.compile(
    r"know before you go|reservations?|parking|dogs? (?:allowed|welcome)|accepts|wheelchair|"
    r"payment|credit card|takeout|delivery",
    re.I,
)
_DESCR = re.compile(r"\b(?:is|are) (?:a|an|the)\b", re.I)


def _trim_note(text: str, limit: int = NOTE_MAX, vibes=()) -> str:
    """whole sentences only (never cut, never an ellipsis): the ones that mention the vibe asked
    about (or a synonym) first, else the first two, kept in their original order and within
    `limit`; no address / hours / price / distance sentences. '' when nothing fits."""
    t = re.sub(r"\[\d+\]", "", text).replace("*", "")
    t = " ".join(t.split())
    sents = [x for x in re.split(r"(?<=[.!?])\s+(?=[A-Z])", t) if x and not _DROP_SENT.search(x)]
    if not sents:
        return ""
    rx = (
        re.compile("|".join(_VIBE_SYN.get(v, re.escape(v)) for v in vibes), re.I) if vibes else None
    )
    hits = [len(rx.findall(x)) if rx else 0 for x in sents]
    if rx and not any(
        hits
    ):  # no vibe word anywhere: a descriptive sentence ('is a ...'), never logistics
        if any(not _LOGISTICS.search(x) for x in sents):
            sents = [x for x in sents if not _LOGISTICS.search(x)]
        hits = [0 if _DESCR.search(x) else -1 for x in sents]
    order = sorted(range(len(sents)), key=lambda i: (-hits[i], i))
    pick: list[int] = []
    for i in order:
        if len(pick) >= 2:
            break
        if len(" ".join(sents[j] for j in sorted(pick + [i]))) <= limit:
            pick.append(i)
    return " ".join(sents[j] for j in sorted(pick))


def agent_parse(resp, origin, vibes=()) -> list[dict]:
    """searchText answer -> [{name, distance_mi, walk_min, drive_min, rating, reviews, note,
    source}] (+ private _d/_ll). Never keeps the raw summary, attribution (its title holds the
    origin point), googleMapsLinks or any url."""
    places, out, seen = resp.get("places") or [], [], set()
    for para in re.split(r"\n\s*\n", resp.get("summary") or ""):
        m = re.match(r"\s*(?:[-*\d.]+\s+)?\*\*(.+?)\*\*\s*((?:\[\d+\]\s*)+)", para)
        if not m:
            continue
        name, idx = m[1].strip(), int(re.search(r"\d+", m[2])[0])
        if idx >= len(places) or name.lower() in seen:
            continue
        header, end = (
            _paren(para, m.end()) if para[m.end() : m.end() + 1] == "(" else (None, m.end())
        )
        q = {"name": name}
        loc = places[idx].get("location") or {}
        if loc.get("latitude") is not None and loc.get("longitude") is not None:
            ll = (float(loc["latitude"]), float(loc["longitude"]))
            d = haversine_m(origin, ll)
            w, dr = est_minutes(d)
            q.update(distance_mi=mi(d), walk_min=w, drive_min=dr, _d=d, _ll=ll)
        r = re.search(r"(\d(?:\.\d)?)\s*\u2605\s*\((\d[\d,]*)\)", header or "")
        if r:
            q["rating"], q["reviews"] = float(r[1]), int(r[2].replace(",", ""))
        q["_note"] = para[end:]
        seen.add(name.lower())
        out.append(q)
        if len(out) == 3:
            break
    out.sort(
        key=lambda q: q.get("_d", float("inf"))
    )  # Google's picks are the relevant set: the nearest one first
    for lim in (NOTE_MAX, 180, 150, 120, 0):
        for q in out:
            n = _trim_note(q["_note"], lim, vibes) if lim else ""
            if n:
                q["note"] = n
            else:
                q.pop("note", None)
        if len(json.dumps([{k: v for k, v in q.items() if k[0] != "_"} for q in out])) <= TOTAL_MAX:
            break
    for q in out:
        q.pop("_note", None)
    return out


async def _mt_post(http, endpoint, body, budget, cap_s):
    async with http.post(
        MT_URL + endpoint,
        json=body,
        headers={
            "X-Goog-Api-Key": current().secret("GOOGLE_MAPS_API_KEY"),
            "Content-Type": "application/json",
        },
        timeout=aiohttp.ClientTimeout(total=max(0.5, min(budget(), cap_s))),
    ) as r:
        if r.status != 200:
            raise GoogleHTTPError(f"google HTTP {r.status}")
        return await r.json()


async def agent_places(http, what, origin, budget, utterance="") -> list[dict]:
    """vibe question -> agent-tools searchText with extended details (Pro SKU, counted before
    sending, refunded on HTTP 4xx/5xx), or [] (over cap / failed / empty): the caller silently
    falls back to the Places API path"""
    if budget() < 1.0 or not quota.allow(SKU_PRO):
        return []
    body = {
        "textQuery": vibe_query(what, utterance),
        "pageSize": 3,
        "includeExtendedDetails": True,
        "regionCode": "US",
        "locationBias": {
            "circle": {
                "center": {"latitude": origin[0], "longitude": origin[1]},
                "radiusMeters": 5000,
            }
        },
    }
    quota.record(SKU_PRO)
    try:
        resp = await _mt_post(http, "searchText", body, budget, 3.0)
        return agent_parse(resp, origin, vibe_words(what, utterance))
    except Exception as e:  # silent fallback (logged, never spoken)
        if isinstance(e, GoogleHTTPError):
            quota.refund(SKU_PRO)
        print(f"[places] google agent search (falling back) failed: {_err(e)}", flush=True)
        return []


async def route_live(http, a, b, dt, budget) -> dict | None:
    """traffic-aware driving via agent-tools computeRoutes (Pro SKU) -> {distance_mi, minutes,
    source[, leave_at]} or None (over cap / failed): OSRM follows. `dt` = a planned departure
    (aware datetime) or None for now; only a future one is sent as departureTime."""
    if budget() < 1.0 or not quota.allow(SKU_PRO):
        return None

    def ll(p):
        return {"latLng": {"latitude": p[0], "longitude": p[1]}}

    body = {
        "origin": ll(a),
        "destination": ll(b),
        "travelMode": "DRIVE",
        "routingPreference": "ROUTING_PREFERENCE_TRAFFIC_AWARE_OPTIMAL",
    }
    leave = None
    if dt is not None and dt - _now() > datetime.timedelta(seconds=60):
        utc = dt.astimezone(datetime.UTC)
        body["departureTime"] = utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        leave = utc.isoformat().replace("+00:00", "Z")
    quota.record(SKU_PRO)
    try:
        rt = (await _mt_post(http, "computeRoutes", body, budget, 2.0))["routes"][0]
        secs = float(re.fullmatch(r"(\d+(?:\.\d+)?)s", str(rt["duration"]))[1])
        out = {
            "distance_mi": mi(rt["distanceMeters"]),
            "minutes": max(1, round(secs / 60)),
            "source": "google live traffic",
        }
        if leave:
            out["leave_at"] = _hm_say(leave)
        return out
    except Exception as e:  # OSRM follows
        if isinstance(e, GoogleHTTPError):
            quota.refund(SKU_PRO)
        print(f"[places] google live traffic (falling back to OSM) failed: {_err(e)}", flush=True)
        return None

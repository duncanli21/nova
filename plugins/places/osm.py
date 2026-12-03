"""The keyless OpenStreetMap side of the places plugin: what-to-tag filters, opening hours,
geocoding (Nominatim, then Photon) and place search (Overpass, then Nominatim, then Photon)."""

from __future__ import annotations

import asyncio
import datetime
import re
import time

import aiohttp
from speakrail.plugin_api.when import home_tz

from .common import _budget, _err, est_minutes, haversine_m, mi

UA = "Nova voice assistant"
OVERPASS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
NOMINATIM = "https://nominatim.openstreetmap.org/search"
PHOTON = "https://photon.komoot.io/api/"  # second OSM provider: geocoding + POI fallback, no key

# word -> list of (key, regex-of-values). First matching entry wins (longest keyword first).
CATS = {
    "dry clean": [("shop", "dry_cleaning|laundry")],
    "laundry": [("shop", "laundry|dry_cleaning")],
    "haircut": [("shop", "hairdresser|barber")],
    "hair": [("shop", "hairdresser|barber")],
    "barber": [("shop", "hairdresser|barber")],
    "salon": [("shop", "hairdresser|beauty")],
    "beer": [("amenity", "bar|pub|biergarten")],
    "brewery": [("craft", "brewery"), ("amenity", "pub")],
    "taproom": [("craft", "brewery"), ("amenity", "pub|bar")],
    "bar": [("amenity", "bar|pub|biergarten")],
    "pub": [("amenity", "pub|bar")],
    "drink": [("amenity", "bar|pub")],
    "cocktail": [("amenity", "bar|pub")],
    "wine": [("shop", "wine|alcohol"), ("amenity", "bar")],
    "liquor": [("shop", "alcohol|wine")],
    "coffee": [("amenity", "cafe")],
    "cafe": [("amenity", "cafe")],
    "pharmacy": [("amenity", "pharmacy")],
    "drugstore": [("amenity", "pharmacy"), ("shop", "chemist")],
    "grocery": [("shop", "supermarket|convenience|greengrocer")],
    "supermarket": [("shop", "supermarket")],
    "convenience": [("shop", "convenience")],
    "gas": [("amenity", "fuel")],
    "fuel": [("amenity", "fuel")],
    "charging": [("amenity", "charging_station")],
    "hardware": [("shop", "hardware|doityourself")],
    "pizza": [("cuisine", "pizza")],
    "restaurant": [("amenity", "restaurant")],
    "food": [("amenity", "restaurant|fast_food|cafe")],
    "bakery": [("shop", "bakery|pastry|confectionery")],
    "pastry": [("shop", "pastry|bakery|confectionery")],
    "patisserie": [("shop", "pastry|bakery")],
    "dessert": [("shop", "pastry|confectionery|bakery"), ("amenity", "ice_cream")],
    "donut": [("cuisine", "donut|doughnut"), ("shop", "bakery")],
    "croissant": [("shop", "bakery|pastry")],
    "bank": [("amenity", "bank")],
    "atm": [("amenity", "atm|bank")],
    "post office": [("amenity", "post_office")],
    "library": [("amenity", "library")],
    "doctor": [("amenity", "doctors|clinic")],
    "urgent care": [("amenity", "clinic|doctors")],
    "hospital": [("amenity", "hospital")],
    "dentist": [("amenity", "dentist")],
    "vet": [("amenity", "veterinary")],
    "gym": [("leisure", "fitness_centre")],
    "bookstore": [("shop", "books")],
    "book": [("shop", "books")],
    "bike": [("shop", "bicycle")],
    "park": [("leisure", "park")],
    "ice cream": [("amenity", "ice_cream")],
    "thai": [("cuisine", "thai")],
    "sushi": [("cuisine", "sushi")],
    "burger": [("cuisine", "burger")],
    "mexican": [("cuisine", "mexican")],
    "tacos": [("cuisine", "mexican|tacos")],
    "ramen": [("cuisine", "ramen|noodle")],
    "pet": [("shop", "pet")],
    "florist": [("shop", "florist")],
    "shoe repair": [("craft", "shoemaker"), ("shop", "shoe_repair")],
    "tailor": [("shop", "tailor")],
    "car wash": [("amenity", "car_wash")],
}
_CAT_KEYS = sorted(CATS, key=len, reverse=True)


def _norm(s):
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).strip()


def osm_filters(what: str):
    """what -> list of Overpass tag filters like '["shop"~"^(hairdresser|barber)$"]'"""
    w = " " + _norm(what) + " "
    for k in _CAT_KEYS:
        if re.search(r"\b" + re.escape(k) + r"(s|es|er|ers)?\b", w):
            return [f'["{a}"~"^({b})$"]' for a, b in CATS[k]]
    words = [
        x
        for x in _norm(what).split()
        if len(x) > 2
        and x not in {"the", "any", "place", "somewhere", "store", "shop", "closest", "nearest"}
    ]
    rx = "|".join(re.escape(x) for x in words) or re.escape(_norm(what))
    return [f'["name"~"{rx}",i]', f'["brand"~"{rx}",i]', f'["shop"~"{rx}",i]']


# ------------------------------------------------------- opening_hours (subset of the OSM syntax)
_DAYS = ["mo", "tu", "we", "th", "fr", "sa", "su"]


def _days(spec):
    out = set()
    for part in spec.split(","):
        part = part.strip().lower()
        m = re.fullmatch(r"([a-z]{2})(?:\s*-\s*([a-z]{2}))?", part)
        if not m or m[1] not in _DAYS or (m[2] and m[2] not in _DAYS):
            return None
        a = _DAYS.index(m[1])
        b = _DAYS.index(m[2]) if m[2] else a
        out.update(range(a, b + 1) if b >= a else list(range(a, 7)) + list(range(0, b + 1)))
    return out


def open_now(oh: str | None, now: datetime.datetime | None = None):  # noqa: C901 -- one pass, kept as moved
    """True/False, or None when the string is not understood (then the field is omitted)"""
    if not oh:
        return None
    now = now or datetime.datetime.now(home_tz())
    oh = oh.strip()
    if oh == "24/7":
        return True
    iv: dict[int, list[tuple[int, int]]] = {}
    for rule in [r.strip() for r in oh.split(";") if r.strip()]:
        if re.search(
            r"\bPH\b|\bSH\b|week|sun(rise|set)|dusk|dawn|\"|\[|<|>|\+|easter|\d{4}|\bJan|\bFeb|\bMar\b|\bApr|\bMay|\bJun|\bJul|\bAug|\bSep|\bOct|\bNov|\bDec",
            rule,
            re.I,
        ):
            return None
        m = re.fullmatch(
            r"(?:([A-Za-z,\- ]+?)\s+)?"
            r"(off|closed|24/7|\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}(?:\s*,\s*\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2})*)",
            rule,
            re.I,
        )
        if not m:
            return None
        days = _days(m[1]) if m[1] else set(range(7))
        if days is None:
            return None
        t = m[2].lower()
        spans = []
        if t in ("off", "closed"):
            pass
        elif t == "24/7":
            spans = [(0, 1440)]
        else:
            for a, b in re.findall(r"(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})", t):

                def f(x):
                    return int(x.split(":")[0]) * 60 + int(x.split(":")[1])

                spans.append((f(a), f(b) if f(b) > f(a) else f(b) + 1440))
        for d in days:
            iv[d] = spans
    wd, minute = now.weekday(), now.hour * 60 + now.minute
    if any(a <= minute < b for a, b in iv.get(wd, [])):
        return True
    if any(b > 1440 and minute < b - 1440 for a, b in iv.get((wd - 1) % 7, [])):
        return True
    return bool(iv) and False


# ---------------------------------------------------------------- HTTP helpers
_nom_lock = None
_nom_last = 0.0
_geo_cache: dict = {}
_op_down: dict = {}


async def _nominatim_geocode(http, text, bias, timeout=5.0):
    """-> list of (lat, lon, label); [] = no match; raises on network/HTTP failure. Nominatim ToS:
    1 req/s"""
    global _nom_lock, _nom_last
    _nom_lock = _nom_lock or asyncio.Lock()
    params = {"q": text, "format": "jsonv2", "limit": "5", "addressdetails": "0"}
    if bias:
        params["viewbox"] = f"{bias[1] - 0.5},{bias[0] + 0.4},{bias[1] + 0.5},{bias[0] - 0.4}"
    async with _nom_lock:
        wait = 1.05 - (time.monotonic() - _nom_last)
        if wait > 0:
            await asyncio.sleep(wait)
        try:
            async with http.get(
                NOMINATIM,
                params=params,
                headers={"User-Agent": UA},
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as r:
                if r.status != 200:
                    raise RuntimeError(f"nominatim HTTP {r.status}")
                rows = await r.json()
        finally:
            _nom_last = time.monotonic()
    return [
        (float(x["lat"]), float(x["lon"]), x.get("display_name", text).split(",")[0])
        for x in rows or []
    ]


async def _photon(http, params, timeout=5.0):
    async with http.get(
        PHOTON,
        params=params,
        headers={"User-Agent": UA},
        timeout=aiohttp.ClientTimeout(total=timeout),
    ) as r:
        if r.status != 200:
            raise RuntimeError(f"photon HTTP {r.status}")
        return (await r.json()).get("features") or []


async def _photon_geocode(http, text, bias, timeout=5.0):
    """Photon (komoot) geocoder. Photon is fuzzy and happily returns '166 NW 67th St' for
    '166 Harbour St', so when the query names a street, a hit is only accepted if it shares a
    distinctive word with that street."""
    params = {"q": text, "limit": "5", "lang": "en"}
    if bias:
        params.update(lat=f"{bias[0]:.4f}", lon=f"{bias[1]:.4f}")
    street = _street_words(text)
    out = []
    for f in await _photon(http, params, timeout):
        pr, (lon, lat) = f.get("properties") or {}, f["geometry"]["coordinates"]
        if street and not (street & set(_norm(pr.get("street") or pr.get("name") or "").split())):
            continue
        label = (
            pr.get("name")
            or " ".join(x for x in (pr.get("housenumber"), pr.get("street")) if x)
            or pr.get("city")
            or text
        )
        out.append((float(lat), float(lon), label))
    return out


_STREET_SFX = (
    r"(?:street|st|avenue|ave|road|rd|way|place|pl|boulevard|blvd|drive|dr|lane|ln|court|ct|"
    r"parkway|pkwy|terrace|ter|highway|hwy)"
)
_GENERIC = {
    "street",
    "st",
    "avenue",
    "ave",
    "road",
    "rd",
    "way",
    "place",
    "pl",
    "boulevard",
    "blvd",
    "drive",
    "dr",
    "lane",
    "ln",
    "court",
    "ct",
    "north",
    "south",
    "east",
    "west",
    "n",
    "s",
    "e",
    "w",
    "nw",
    "ne",
    "sw",
    "se",
    "the",
}


def _street_words(text):
    """distinctive words of the street part of an address ('166 Harbour Street Bristol' ->
    {'harbour'}), or empty set"""
    m = re.search(r"\b\d+[a-z]?\s+((?:[\w']+\s+){0,4}?)" + _STREET_SFX + r"\b", _norm(text))
    if not m:
        return set()
    words = m[1].split()
    return {w for w in words if w not in _GENERIC and not w.isdigit()} or {
        w for w in words if w not in _GENERIC
    }


def geocode_variants(text):
    """progressively looser queries for an address that doesn't resolve as typed:
    full -> no house number -> 'city zip' -> city -> zip. Each variant: (query, approximate?)"""
    t = re.sub(r"\s+", " ", (text or "").strip())
    out = [(t, False)]
    no_num = re.sub(r"^\d+[a-zA-Z]?(?:-\d+)?\s+", "", t)
    if no_num != t:
        out.append((no_num, True))
    zipm = re.search(r"\b(\d{5})(?:-\d{4})?\b", t)
    m = re.search(r"\b" + _STREET_SFX + r"\b\.?,?\s*(.*)$", no_num, re.I) if no_num != t else None
    rest = re.sub(r"\b\d{5}(?:-\d{4})?\b", "", m[1]).strip(" ,") if m else ""
    if rest and zipm:
        out.append((f"{rest} {zipm[1]}", True))
    if rest:
        out.append((rest, True))
    if zipm and m:
        out.append((zipm[1] + ", USA", True))
    seen, res = set(), []
    for q, a in out:
        if q and q.lower() not in seen:
            seen.add(q.lower())
            res.append((q, a))
    return res


async def geocode(http, text: str, bias=None, budget=None):
    """-> (lat, lon, label) or (lat, lon, label, 'approximate') or None (nothing matched anywhere).
    Providers: Nominatim (1 req/s) with one retry on network error, then Photon. If the exact
    address is unknown (or mistyped) the query is relaxed (drop house number, then city + zip,
    city, zip) and the result is flagged approximate.
    Raises RuntimeError only when every provider is unreachable."""
    key = (text.lower(), bool(bias))
    if key in _geo_cache:
        return _geo_cache[key]
    budget = budget or _budget(9.0)
    reached, last_err = False, None
    for q, approx in geocode_variants(text):
        pts, nom_fail = None, 0
        for prov in (_nominatim_geocode, _nominatim_geocode, _photon_geocode):
            if budget() < 1:
                break
            try:
                pts = await prov(http, q, bias, timeout=max(1.0, min(budget(), 4.0)))
                reached = True
                if pts or prov is _nominatim_geocode:
                    break  # nominatim "no match" is authoritative: relax query
            except Exception as e:
                last_err = _err(e)
                if prov is _nominatim_geocode:
                    nom_fail += 1
        if pts:
            if bias:
                pts.sort(key=lambda p: haversine_m(bias, p[:2]))
            g = pts[0] + (("approximate",) if approx else ())
            _geo_cache[key] = g
            return g
        if budget() < 1:
            break
    if not reached and last_err:
        raise RuntimeError(f"geocoder unreachable ({last_err})")
    return None


async def overpass(http, filters, lat, lon, radius, budget):
    if time.time() - _op_down.get("t", 0) < 300:
        raise RuntimeError("overpass recently down")
    body = (
        "[out:json][timeout:8];("
        + "".join(f"nwr{f}(around:{radius},{lat:.6f},{lon:.6f});" for f in filters)
        + ");out center tags 80;"
    )

    async def one(url):
        async with http.post(
            url,
            data={"data": body},
            headers={"User-Agent": UA},
            timeout=aiohttp.ClientTimeout(total=max(1, budget())),
        ) as r:
            if r.status != 200:
                raise RuntimeError(f"overpass HTTP {r.status}")
            return (await r.json())["elements"]

    tasks = [asyncio.ensure_future(one(u)) for u in OVERPASS]  # race the mirrors: first answer wins
    err = None
    try:
        for fut in asyncio.as_completed(tasks, timeout=max(1, budget())):
            try:
                return await fut
            except Exception as e:
                err = type(e).__name__
    except TimeoutError:
        err = "timeout"
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    _op_down["t"] = time.time()  # every mirror failed: skip Overpass for 5 min
    raise RuntimeError(f"overpass unavailable ({err})")


async def nominatim_places(http, what, origin, budget):
    """fallback when every Overpass mirror is down: Nominatim free-text search inside a box
    (~6 mi) around the origin"""
    global _nom_lock, _nom_last
    _nom_lock = _nom_lock or asyncio.Lock()
    terms = []
    for f in osm_filters(what):
        m = re.match(r'\["(?:amenity|shop|craft|cuisine|leisure)"~"\^\(([^)]*)\)\$"\]', f)
        terms += [v.replace("_", " ") for v in (m[1].split("|") if m else [])[:2]]
    terms = list(dict.fromkeys(terms or [what]))[:2]
    rows = []
    for dl, dn in ((0.02, 0.03), (0.09, 0.13)):  # ~1.4 mi box first, then ~6 mi
        if len(rows) >= 3:
            break
        for term in terms:
            params = {
                "q": term,
                "format": "jsonv2",
                "limit": "20",
                "bounded": "1",
                "extratags": "1",
                "addressdetails": "1",
                "viewbox": f"{origin[1] - dn},{origin[0] + dl},{origin[1] + dn},{origin[0] - dl}",
            }
            async with _nom_lock:
                wait = 1.05 - (time.monotonic() - _nom_last)
                if wait > 0:
                    await asyncio.sleep(wait)
                try:
                    async with http.get(
                        NOMINATIM,
                        params=params,
                        headers={"User-Agent": UA},
                        timeout=aiohttp.ClientTimeout(total=max(1, min(budget(), 4))),
                    ) as r:
                        rows += await r.json()
                except Exception as e:  # the next provider is tried
                    print(f"[places] geocode failed: {_err(e)}", flush=True)
                finally:
                    _nom_last = time.monotonic()
    els = []
    for x in rows:
        a = x.get("address") or {}
        t = {
            "name": x.get("name") or x.get("display_name", "").split(",")[0],
            "addr:housenumber": a.get("house_number"),
            "addr:street": a.get("road"),
            "opening_hours": (x.get("extratags") or {}).get("opening_hours"),
        }
        els.append({"lat": float(x["lat"]), "lon": float(x["lon"]), "tags": t})
    return els


async def photon_places(http, filters, origin, budget):
    """second POI fallback (Photon / komoot, OSM data): tag-filtered search biased to the origin,
    kept within ~10 km"""
    tags = []
    for f in filters:
        m = re.match(r'\["(amenity|shop|craft|leisure)"~"\^\(([^)]*)\)\$"\]', f)
        if m:
            tags += [f"{m[1]}:{v}" for v in m[2].split("|")]
    if not tags:
        return []

    async def one(
        tag,
    ):  # Photon needs a text query; the tag value itself ('bakery', 'pastry') matches its own POIs
        params = [
            ("q", tag.split(":")[1].replace("_", " ")),
            ("lat", f"{origin[0]:.5f}"),
            ("lon", f"{origin[1]:.5f}"),
            ("limit", "15"),
            ("location_bias_scale", "0.1"),
            ("lang", "en"),
            ("osm_tag", tag),
        ]
        return await _photon(http, params, timeout=max(1.0, min(budget(), 5.0)))

    got = await asyncio.gather(*(one(t) for t in tags[:4]), return_exceptions=True)
    if all(isinstance(g, Exception) for g in got):
        raise got[0]
    feats = [f for g in got if not isinstance(g, Exception) for f in g]
    els = []
    for f in feats:
        pr, (lon, lat) = f.get("properties") or {}, f["geometry"]["coordinates"]
        if haversine_m(origin, (lat, lon)) > 10000:
            continue
        els.append(
            {
                "lat": lat,
                "lon": lon,
                "tags": {
                    "name": pr.get("name"),
                    "addr:housenumber": pr.get("housenumber"),
                    "addr:street": pr.get("street"),
                    "addr:city": pr.get("city"),
                },
            }
        )
    return els


def short_addr(t):
    s = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x)
    return s or t.get("addr:city") or ""


def parse_overpass(elements, origin, now=None):
    out, seen = [], set()
    for e in elements:
        t = e.get("tags") or {}
        name = t.get("name") or t.get("brand") or t.get("operator")
        if not name:
            continue
        pt = (
            (e.get("lat"), e.get("lon"))
            if "lat" in e
            else ((e.get("center") or {}).get("lat"), (e.get("center") or {}).get("lon"))
        )
        if pt[0] is None:
            continue
        d = haversine_m(origin, pt)
        k = (name.lower(), round(d / 30))
        if k in seen:
            continue
        seen.add(k)
        w, dr = est_minutes(d)
        p = {
            "name": name,
            "address": short_addr(t),
            "distance_mi": mi(d),
            "walk_min": w,
            "drive_min": dr,
            "_d": d,
            "_ll": pt,
        }
        o = open_now(t.get("opening_hours"), now)
        if o is not None:
            p["open_now"] = o
        out.append(p)
    out.sort(key=lambda p: p["_d"])
    return out

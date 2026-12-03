"""The home position, the plugin's private surface: whether a spoken place is the home, the home
point (the home_position slot or the settings), and the home_address geocoded once, cached on disk
and warmed in the background. Neither the address nor the point is ever logged or returned."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from pathlib import Path

import aiohttp

from .common import _budget, _err
from .osm import _norm, _photon_geocode, geocode
from .service import current, home_position

_DIRS = {
    "n": "north",
    "s": "south",
    "e": "east",
    "w": "west",
    "ne": "northeast",
    "nw": "northwest",
    "se": "southeast",
    "sw": "southwest",
}
_SUFFIX = {
    "st": "street",
    "ave": "avenue",
    "av": "avenue",
    "blvd": "boulevard",
    "rd": "road",
    "dr": "drive",
    "ln": "lane",
    "ct": "court",
    "pl": "place",
    "ter": "terrace",
    "pkwy": "parkway",
    "hwy": "highway",
    "cir": "circle",
    "way": "way",
    "street": "street",
    "avenue": "avenue",
    "boulevard": "boulevard",
    "road": "road",
    "drive": "drive",
    "lane": "lane",
    "court": "court",
    "place": "place",
    "terrace": "terrace",
    "parkway": "parkway",
    "circle": "circle",
}


def _street_key(text: str):
    """'100 Example Street, Bristol BS8 1AA' -> frozenset of house number + street words
    (directionals and suffixes canonical; city/state/ZIP dropped); None if no number+street"""
    ws = [_DIRS.get(w, w) for w in _norm(text).split()]
    if not ws or not ws[0].isdigit():
        return None
    for i, w in enumerate(ws[1:], 1):
        if w in _SUFFIX.values() or w in _SUFFIX:
            keep = (
                ws[:i]
                + [_SUFFIX.get(w, w)]
                + (ws[i + 1 : i + 2] if i + 1 < len(ws) and ws[i + 1] in _DIRS.values() else [])
            )
            return frozenset(keep)
    return None


def is_home(near: str) -> bool:
    n = _norm(near)
    if n and any(c.isdigit() for c in n):  # amd-port: the spoken home address is home (no geocode)
        k, h = _street_key(near), _street_key(current().home_address or "")
        if k and h and k == h:
            return True
    return n in (
        "",
        "home",
        "the house",
        "the home",
        "my house",
        "my home",
        "house",
        "here",
        "me",
        "my place",
        "my location",
        "my address",
        "near me",
        "nearby",
    )


_home_cache: dict = {}
# home key -> time of the last failed home_address geocode (retried after 10 min)
_home_fail: dict = {}


async def home_latlon(http) -> tuple[float, float] | None:
    if "ll" in _home_cache and time.time() - _home_cache["t"] < 3600:
        return _home_cache["ll"]
    ll = await home_position(http)
    if ll is None and current().home_lat and current().home_lon:  # the check let only numbers on
        ll = (float(current().home_lat), float(current().home_lon))
    if ll:
        _home_cache.update(ll=ll, t=time.time())
    return ll


# ---------------------------------------------------------------- home address (private)
def _geo_cache_path() -> Path:
    return current().data_dir / "geo-cache.json"


def _home_key() -> str:
    return (
        "home:" + hashlib.sha256(current().home_address.strip().lower().encode()).hexdigest()[:16]
    )  # never the address itself


def _no_home() -> dict:
    return {
        "error": "couldn't place the home address; check home_address in [plugins.places]"
        if (current().home_address or "").strip()
        else "home location is not configured"
    }


def _cached_home() -> tuple[float, float] | None:
    try:
        hit = json.loads(_geo_cache_path().read_text()).get(_home_key())
        return (float(hit[0]), float(hit[1])) if hit else None
    except Exception:  # no / unreadable cache
        return None


WARM_TIMEOUT_S = 12.0
_warm: dict = {"task": None}


def warm_home():
    """start (once at a time) a background geocode of home_address that completes and caches even
    if the turn that triggered it moves on. It opens and closes its own HTTP session (a turn's
    session closes when the turn / session ends); on failure or its own timeout (which cancels the
    lookup) it records a 10-min failure. Spawned from the server's context: none before the server
    starts. Returns the task or None."""
    app = current().app
    if app is None or not (current().home_address or "").strip() or _cached_home():
        return None
    key = _home_key()
    if time.time() - _home_fail.get(key, 0) < 600:
        return None
    t = _warm["task"]
    if t is not None and not t.done():
        return t

    async def run():
        try:
            async with aiohttp.ClientSession() as h:
                await asyncio.wait_for(home_origin(h), WARM_TIMEOUT_S)
        except asyncio.CancelledError:
            raise  # the loop is closing: not a failure
        except Exception as e:  # bias is optional
            _home_fail[key] = time.time()
            print(f"[places] home warm-up failed: {_err(e)}", flush=True)

    _warm["task"] = app.spawn(run())  # None when refused: no running loop, or the server stopped
    return _warm["task"]


async def home_bias(http):
    """a point near the house to bias geocoding: the cached home_address point (no network), else
    the home_position slot / home_lat/lon"""
    if (current().home_address or "").strip():
        hit = _cached_home()
        if hit:
            return hit
        warm_home()  # cold cache: warm it in the background; this turn doesn't wait
    return await home_latlon(http)


async def home_origin(http) -> tuple[float, float] | None:
    """(lat, lon) of the home_address setting: geocoded once and cached in the data folder's
    geo-cache.json (keyed by a hash); falls back to the home position slot. Neither the address
    nor the point is ever logged or returned to the model."""
    addr = (current().home_address or "").strip()
    if addr:
        key, path = _home_key(), _geo_cache_path()
        hit = _cached_home()
        if hit:
            return hit
        if time.time() - _home_fail.get(key, 0) < 600:
            return await home_latlon(
                http
            )  # failed recently: don't pay the geocoders every question
        g, bud = None, _budget(8.0)
        try:
            g = await geocode(http, addr, await home_latlon(http), bud)
        except Exception as e:  # falls back to the home_position slot's point
            print(f"[places] home address geocode failed: {_err(e)}", flush=True)
        if (
            g is None or len(g) > 3
        ):  # not found / only approximately: Photon on the full address (street-level match)
            try:
                pts = await _photon_geocode(
                    http, addr, await home_latlon(http), timeout=max(1.0, min(bud(), 4.0))
                )
                if pts:
                    g = pts[0]
            except Exception as e:
                print(f"[places] home address photon failed: {_err(e)}", flush=True)
        if g and len(g) == 3:  # exact / street-level only; an approximate one is a city centre
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    cache = json.loads(path.read_text())
                except Exception:
                    cache = {}
                cache[key] = [g[0], g[1]]
                tmp = path.with_suffix(".tmp")
                fd = os.open(
                    tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
                )  # holds the home point: private
                with os.fdopen(fd, "w") as f:
                    f.write(json.dumps(cache))
                os.replace(tmp, path)
            except Exception as e:  # the cache is an optimisation
                print(f"[places] geo cache write failed: {type(e).__name__}", flush=True)
            return g[0], g[1]
        _home_fail[key] = time.time()
        print("[places] home_address could not be placed (check the setting)", flush=True)
    return await home_latlon(http)

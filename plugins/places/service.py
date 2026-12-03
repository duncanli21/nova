"""The one service of this load of the plugin (the module is imported afresh at each load): the
settings, the data folder and the context's secrets and slots, kept from the first context that
asks. The places and quota modules read it where the core code read CFG and the environment."""

from __future__ import annotations

import asyncio
import inspect
import math

# A provider slower than this is given up on and the home settings are used instead. A cold
# home_origin can ask up to three times, so at worst the slot alone takes 3 x this (12 s), more
# than get_around's 11 s budget (the tool's 13 s limit still ends the call); before the move it
# was 3 x 8 s (plugin_slot_timeout_s).
HOME_POSITION_TIMEOUT_S = 4.0
LAT_MAX, LON_MAX = 90.0, 180.0

_shared: dict[str, Service] = {}


class Service:
    def __init__(self, ctx):
        c = ctx.config
        self.home_address = c["home_address"]
        self.home_lat = c["home_lat"]
        self.home_lon = c["home_lon"]
        self.transitous_url = c["transitous_url"]
        self.transit_walk_max_km = c["transit_walk_max_km"]
        self.data_dir = ctx.data_dir
        self.log = ctx.log
        # Methods, not values: the key is read at each request and never kept, and the slot's
        # provider is the one on at the time of the call.
        self.secret = ctx.secret
        self.slot = ctx.slot
        # The AppContext of server_start: the home warm-up is spawned from it so that it outlives
        # the turn that asked. None before the server starts and after it stops.
        self.app = None


def get(ctx) -> Service:
    """The service, made from `ctx` on first use."""
    if "service" not in _shared:
        _shared["service"] = Service(ctx)
    return _shared["service"]


def current() -> Service:
    """The service the plugin's entry points made; they all make it before calling in here."""
    return _shared["service"]


def point(value) -> tuple[float, float] | None:
    """`value` as (lat, lon) when it is a tuple or list of exactly two finite numbers (not
    booleans) on the globe, else None."""
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        return None
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in value):
        return None
    lat, lon = float(value[0]), float(value[1])
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    if abs(lat) > LAT_MAX or abs(lon) > LON_MAX:
        return None
    return lat, lon


def _number(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def home_setting_problem(lat: str, lon: str) -> str | None:
    """Why the home_lat / home_lon settings cannot be used, else None. Never quotes them: they
    are where the house is."""
    if bool(lat.strip()) != bool(lon.strip()):
        return "home_lat and home_lon must be set together"
    if not lat.strip():
        return None
    if point((_number(lat), _number(lon))) is None:
        return "home_lat and home_lon must be a latitude and a longitude in degrees"
    return None


async def home_position(http) -> tuple[float, float] | None:
    """The point the home_position slot gives, when one is on and it answers in time with a
    point (see point()); else None. A failure is logged by its kind only."""
    provider = current().slot("home_position")
    if provider is None:
        return None
    try:
        answer = provider.home_position(http)
        if inspect.isawaitable(answer):
            answer = await asyncio.wait_for(answer, HOME_POSITION_TIMEOUT_S)
    except Exception as e:  # any provider fault: the settings are used instead
        current().log.warning("home_position slot failed: %s", type(e).__name__)
        return None
    return point(answer)

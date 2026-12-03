"""The Open-Meteo side of the weather plugin: geocoding a place once, fetching the forecast, and
turning Open-Meteo's numbers into one or two short spoken sentences. Keyless; the two hosts are in
the manifest. The API shapes and parameter names are the ones in the Open-Meteo docs:
https://open-meteo.com/en/docs#api_documentation and
https://open-meteo.com/en/docs/geocoding-api#api_documentation.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import math
from pathlib import Path

import aiohttp

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
# Chosen place names survive a restart, so the configured location is geocoded once in its life.
GEO_CACHE_FILE = "geocode.json"
# What the API calls its units; the README gives the spoken meaning.
UNITS = {"metric": "celsius", "imperial": "fahrenheit"}

# WMO weather interpretation codes as the API returns them, each one plain phrase. A code the table
# does not know is still spoken as weather, never shown as a number.
CONDITIONS = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "fog",
    51: "drizzle",
    53: "drizzle",
    55: "drizzle",
    56: "freezing drizzle",
    57: "freezing drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    66: "freezing rain",
    67: "freezing rain",
    71: "light snow",
    73: "snow",
    75: "heavy snow",
    77: "snow grains",
    80: "light showers",
    81: "showers",
    82: "heavy showers",
    85: "light snow showers",
    86: "snow showers",
    95: "thunderstorms",
    96: "thunderstorms",
    97: "thunderstorms",
    99: "thunderstorms",
}
UNKNOWN_CONDITION = "unsettled weather"
# Said with "and <adjective>" after the temperature; every other code is said with "with
# <condition>".
SKY_ADJECTIVES = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "foggy",
}
# The hours "this afternoon" covers, local to the place: the API returns local times with
# timezone=auto, so no clock of this machine takes part.
AFTERNOON_START = 12
AFTERNOON_END = 18  # exclusive

SAY_REPORT = "Read the weather report aloud as it is."
NO_LOCATION = {
    "error": "no weather location set",
    "say": 'Ask the user to set it in nova.toml: [plugins.weather] location = "Berlin".',
}
NOT_FOUND = {
    "error": "place not found",
    "say": "Ask for the city name again, with the country if there are several.",
}
UNAVAILABLE = {
    "error": "weather unavailable",
    "say": "Say the weather is unavailable right now.",
}


class LookupFailed(Exception):
    """A request that did not answer, or did not answer with the shape the docs promise."""


# The place cache lives for one loaded plugin; the file is read on the first lookup and added to
# after each new place.
_places: dict[str, dict] = {}
_places_loaded = False


# ------------------------------------------------------------------------------- spoken wording
def condition(code) -> str:
    """A WMO code as one plain phrase, without symbols or numbers."""
    return CONDITIONS.get(_code(code), UNKNOWN_CONDITION)


def degrees(value) -> str:
    """A temperature as a whole number of degrees, with "minus" rather than a sign."""
    return f"{_number(value)} degrees"


def span(low, high) -> str:
    """A low and a high as "2 to 7 degrees"; one number when they round together."""
    first, last = _whole(low), _whole(high)
    if first == last:
        return degrees(first)
    return f"{_number(first)} to {degrees(last)}"


def chance(percent) -> str:
    """A rain chance as a round percentage, or "" below the point worth saying."""
    if percent is None:
        return ""
    value = float(percent)
    if value < 40:  # below this the sky phrase already says everything useful
        return ""
    rounded = int(round(value / 10.0) * 10)
    article = "an" if rounded == 80 else "a"
    return f"{article} {rounded} percent chance of rain"


def report(data: dict, label: str, when: str, days: int) -> str:
    """One or two spoken sentences: the current weather, then the window that was asked for."""
    first = current_sentence(data, label)
    if when == "tomorrow":
        second = tomorrow_text(data)
    elif when == "afternoon":
        second = afternoon_text(data)
    elif when == "week":
        second = week_text(data, days)
    else:
        second = today_text(data)
    return f"{first} {second}".strip()


def current_sentence(data: dict, label: str) -> str:
    current = data.get("current")
    if not isinstance(current, dict):
        current = {}
    temperature = _value(current.get("temperature_2m"))
    if temperature is None:
        text = "The current temperature is unavailable"
    else:
        text = f"It is {degrees(temperature)} {_current_phrase(current.get('weather_code'))}"
    if label and label != "your location":
        text += f" in {label}"
    return text + "."


def today_text(data: dict) -> str:
    daily = _daily(data)
    afternoon_chance, _ = afternoon(data)
    daily_chance = _entry(daily, "precipitation_probability_max", 0)
    best = max((v for v in (afternoon_chance, daily_chance) if v is not None), default=None)
    return _day_line(data, 0, "Today", best)


def tomorrow_text(data: dict) -> str:
    line = _day_line(data, 1, "Tomorrow")
    return line or "There is no forecast for tomorrow."


def afternoon_text(data: dict) -> str:
    rain, temperature = afternoon(data)
    if rain is None and temperature is None:
        return "There is no forecast for this afternoon."
    if rain is not None and rain >= 40:
        text = f"This afternoon: {chance(rain)}"
        if temperature is not None:
            text += f", around {degrees(temperature)}"
        return text + "."
    if temperature is not None:
        return f"This afternoon should stay dry, around {degrees(temperature)}."
    return "This afternoon should stay dry."


def week_text(data: dict, days: int) -> str:
    daily = _daily(data)
    parts = []
    for index in range(max(1, min(int(days), 7))):
        stamp = _entry(daily, "time", index, text=True)
        if stamp is None:
            break
        code = condition(_entry(daily, "weather_code", index))
        parts.append(f"{code} {_day_label(index, str(stamp))}")
    if not parts:
        return "There is no forecast."
    highs = [_entry(daily, "temperature_2m_max", index) for index in range(len(parts))]
    highs = [value for value in highs if value is not None]
    text = _capitalise(_join(parts))
    if highs:
        return f"{text}, with highs {span(min(highs), max(highs))}."
    return text + "."


def afternoon(data: dict):
    """The highest rain chance and the mean temperature of today's noon to six, or (None, None)."""
    daily = _daily(data)
    if not daily:
        return None, None
    today = _entry(daily, "time", 0, text=True)
    hourly = data.get("hourly")
    if not isinstance(hourly, dict):
        hourly = {}
    times = hourly.get("time") or []
    chances, temperatures = [], []
    for index, stamp in enumerate(times):
        if not str(stamp).startswith(str(today)):
            continue
        try:
            hour = int(str(stamp)[11:13])
        except ValueError:
            continue
        if not AFTERNOON_START <= hour < AFTERNOON_END:
            continue
        rain = _at(hourly.get("precipitation_probability"), index)
        temperature = _at(hourly.get("temperature_2m"), index)
        if rain is not None:
            chances.append(rain)
        if temperature is not None:
            temperatures.append(temperature)
    rain = max(chances) if chances else None
    mean = sum(temperatures) / len(temperatures) if temperatures else None
    return rain, mean


def _day_line(data: dict, index: int, prefix: str, rain=None) -> str:
    daily = _daily(data)
    if _entry(daily, "time", index, text=True) is None:
        return ""
    low = _entry(daily, "temperature_2m_min", index)
    high = _entry(daily, "temperature_2m_max", index)
    text = f"{prefix}: {condition(_entry(daily, 'weather_code', index))}"
    if low is not None and high is not None:
        text += f", {span(low, high)}"
    if rain is None:
        rain = _entry(daily, "precipitation_probability_max", index)
    tail = chance(rain)
    if tail:
        text += f", with {tail}"
    return text + "."


def _current_phrase(code) -> str:
    number = _code(code)
    if number in SKY_ADJECTIVES:
        return "and " + SKY_ADJECTIVES[number]
    return "with " + CONDITIONS.get(number, UNKNOWN_CONDITION)


def _day_label(index: int, stamp: str) -> str:
    if index == 0:
        return "today"
    if index == 1:
        return "tomorrow"
    try:
        return f"on {datetime.date.fromisoformat(str(stamp)).strftime('%A')}"
    except ValueError:
        return "later"


def _join(parts: list[str]) -> str:
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def _capitalise(text: str) -> str:
    return text[:1].upper() + text[1:]


def _code(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _whole(value) -> int:
    number = float(value)
    sign = 1 if number >= 0 else -1
    rounded = sign * int(math.floor(abs(number) + 0.5))
    return 0 if rounded == 0 else rounded


def _number(value) -> str:
    whole = _whole(value)
    return f"minus {-whole}" if whole < 0 else str(whole)


def _value(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _at(values, index: int):
    if not isinstance(values, list) or index >= len(values):
        return None
    return _value(values[index])


def _entry(daily: dict, key: str, index: int, *, text: bool = False):
    values = daily.get(key)
    if not isinstance(values, list) or index >= len(values):
        return None
    value = values[index]
    if text:
        return None if value is None else str(value)
    return _value(value)


def _daily(data: dict) -> dict:
    daily = data.get("daily")
    if isinstance(daily, dict) and isinstance(daily.get("time"), list) and daily["time"]:
        return daily
    return {}


# ------------------------------------------------------------------------------------ lookups
async def geocode(ctx, query: str):
    """The first Open-Meteo match for a place name, cached; None when the service knows no match."""
    key = _key(query)
    if not key:
        return None
    await _load_places(ctx)
    if key in _places:
        return dict(_places[key])
    data = await _get_json(
        ctx,
        GEOCODE_URL,
        {"name": query.strip(), "count": 1, "language": "en", "format": "json"},
    )
    results = data.get("results")
    if not isinstance(results, list) or not results:
        return None
    point = _place(results[0])
    if point is None:
        raise LookupFailed("the place answer had no point")
    _places[key] = point
    await _save_places(ctx)
    return dict(point)


async def get_forecast(ctx, latitude: float, longitude: float, units: str, days: int) -> dict:
    """The forecast for a point: current, today's hours for the afternoon, and the daily lines."""
    data = await _get_json(
        ctx,
        FORECAST_URL,
        {
            "latitude": f"{latitude:.4f}",
            "longitude": f"{longitude:.4f}",
            "current": "temperature_2m,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max",
            "hourly": "precipitation_probability,temperature_2m",
            "timezone": "auto",
            "forecast_days": max(int(days), 2),
            "temperature_unit": UNITS[units],
        },
    )
    if not _daily(data):
        raise LookupFailed("the forecast answer had no daily lines")
    return data


async def answer(ctx, location: str, when: str) -> dict:
    """The tool's answer: one fixed shape for a report, and one fixed short shape per failure."""
    units = str(ctx.config["units"])
    days = int(ctx.config["days"])
    try:
        if location:
            point = await geocode(ctx, location)
            if point is None:
                return dict(NOT_FOUND)
        else:
            point = await _configured(ctx)
            if point is None:
                return dict(NO_LOCATION)
        data = await get_forecast(ctx, point["latitude"], point["longitude"], units, days)
    except LookupFailed as error:
        ctx.log.warning("weather lookup failed (%s)", type(error).__name__)
        return dict(UNAVAILABLE)
    try:
        text = report(data, point["name"], when, days)
    except (AttributeError, KeyError, TypeError, ValueError):
        ctx.log.warning("weather answer could not be read")
        return dict(UNAVAILABLE)
    return {"location": point["name"], "report": text, "say": SAY_REPORT}


async def warm(ctx) -> None:
    """Resolve the configured place before the first question, so a turn never waits for it."""
    name = _place_name(ctx)
    if _coordinates(ctx) or not name:
        return
    try:
        await geocode(ctx, name)
    except LookupFailed as error:
        ctx.log.info("weather place not resolved at start (%s)", type(error).__name__)


async def _configured(ctx):
    coordinates = _coordinates(ctx)
    if coordinates:
        return {
            "name": _setting(ctx, "location") or "your location",
            "latitude": coordinates[0],
            "longitude": coordinates[1],
        }
    name = _place_name(ctx)
    if not name:
        return None
    return await geocode(ctx, name)


def _place_name(ctx) -> str:
    """The plugin's own place, or the assistant's home city when none is set here."""
    return _setting(ctx, "location") or str(getattr(ctx.home, "city", "") or "").strip()


def _setting(ctx, key: str) -> str:
    return str(ctx.config.get(key) or "").strip()


def _coordinates(ctx):
    latitude, longitude = _setting(ctx, "latitude"), _setting(ctx, "longitude")
    if latitude and longitude:
        return float(latitude), float(longitude)
    return None


def _new_session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession()


async def _get_json(ctx, url: str, params: dict) -> dict:
    # A tool call carries the server's client; the start-up warm-up's context has no `http`
    # attribute at all, so it opens its own for the one lookup.
    if hasattr(ctx, "http"):
        if ctx.http is None:
            raise LookupFailed("no client")
        return await _fetch(ctx, ctx.http, url, params)
    async with _new_session() as own:
        return await _fetch(ctx, own, url, params)


async def _fetch(ctx, http, url: str, params: dict) -> dict:
    timeout = aiohttp.ClientTimeout(total=float(ctx.config["timeout_s"]))
    try:
        async with http.get(url, params=params, timeout=timeout) as response:
            if response.status != 200:
                raise LookupFailed(f"http {response.status}")
            data = await response.json(content_type=None)
    except (TimeoutError, aiohttp.ClientError, OSError, ValueError) as error:
        raise LookupFailed(type(error).__name__) from None
    if not isinstance(data, dict) or data.get("error"):
        raise LookupFailed("the service reported an error")
    return data


def _key(query: str) -> str:
    return " ".join(str(query).lower().split())


def _place(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    try:
        return {
            "name": str(value["name"]),
            "latitude": float(value["latitude"]),
            "longitude": float(value["longitude"]),
        }
    except (KeyError, TypeError, ValueError):
        return None


async def _load_places(ctx) -> None:
    global _places_loaded
    if _places_loaded:
        return
    _places_loaded = True
    path = Path(ctx.data_dir) / GEO_CACHE_FILE
    for key, point in (await asyncio.to_thread(_read_places, path)).items():
        _places.setdefault(key, point)


def _read_places(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): point for key, value in data.items() if (point := _place(value))}


async def _save_places(ctx) -> None:
    path = Path(ctx.data_dir) / GEO_CACHE_FILE
    try:
        await asyncio.to_thread(_write_places, path, dict(_places))
    except OSError:
        ctx.log.info("could not save the place cache")


def _write_places(path: Path, places: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(places, sort_keys=True), encoding="utf-8")

"""Weather: one tool, `weather`, that gives the current weather and a short forecast for the
configured place or a city the user names. The Open-Meteo work and the spoken wording are in
weather.py; this module holds the declaration, the settings checks and the start-up warm-up."""

from __future__ import annotations

from speakrail.plugin_api import Plugin

from . import weather

plugin = Plugin()

TOOL = "weather"
# A lookup may geocode and then fetch the forecast, each within timeout_s (at most 10 s), so this
# is only the stop for a service that keeps the connection open past its own limit.
TOOL_TIMEOUT_S = 25.0

WEATHER_TOOL_SPEC = {
    "description": "Check the weather and the forecast for the configured place, or for a city.",
    "args": {
        "location?": "string",
        "when?": "enum:now|today|tomorrow|afternoon|week",
    },
    "arg_descriptions": {
        "location": "A city, such as Berlin; leave it out for the configured place.",
        "when": "now or today, tomorrow, this afternoon, or the next few days.",
    },
}

WHEN_WORDS = frozenset({"now", "today", "tomorrow", "afternoon", "week"})


@plugin.tool(TOOL, WEATHER_TOOL_SPEC, timeout_s=TOOL_TIMEOUT_S)
async def weather_tool(ctx, location="", when="now"):
    return await weather.answer(ctx, str(location or "").strip(), when_word(when))


def when_word(value) -> str:
    """The model may misspell a word; an unknown one is the plain "what is it now" answer."""
    word = str(value or "").strip().lower()
    return word if word in WHEN_WORDS else "now"


@plugin.check
def units_known(ctx):
    if str(ctx.config["units"]) not in weather.UNITS:
        return "units must be metric or imperial"
    return None


@plugin.check
def coordinates_valid(ctx):
    latitude = str(ctx.config["latitude"] or "").strip()
    longitude = str(ctx.config["longitude"] or "").strip()
    if bool(latitude) != bool(longitude):
        return "latitude and longitude must be set together"
    if not latitude:
        return None
    if not _is_number(latitude):
        return "latitude must be a number between -90 and 90"
    if not _point(latitude, 90):
        return "latitude must be between -90 and 90"
    if not _is_number(longitude):
        return "longitude must be a number between -180 and 180"
    if not _point(longitude, 180):
        return "longitude must be between -180 and 180"
    return None


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def _point(text: str, limit: int) -> bool:
    return -limit <= float(text) <= limit


@plugin.check
def days_in_range(ctx):
    if not 1 <= ctx.config["days"] <= 7:
        return "days must be between 1 and 7"
    return None


@plugin.check
def timeout_in_range(ctx):
    if not 1 <= ctx.config["timeout_s"] <= 10:
        return "timeout_s must be between 1 and 10 seconds"
    return None


@plugin.on("server_start")
def warm_place(ctx):
    # The configured place is geocoded once, off the first question's path; a turn then answers
    # from the cache, and a failure here is only logged.
    ctx.spawn(weather.warm(ctx))

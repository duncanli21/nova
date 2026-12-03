"""The weather plugin as core sees it: the plugin's one tool, its results in a fixed key order, the
Open-Meteo request parameters, and a short spoken apology for every way a lookup can fail. Fake
clients serve the stubbed Open-Meteo answers in tests/fixtures; nothing leaves the machine."""

import asyncio
import json
import tomllib
from pathlib import Path

import aiohttp
import pytest
from speakrail.plugin_api import Home, PluginError
from speakrail.plugin_api.testing import FakeContext, call_tool, load_plugin

MS = W = None  # plugin.py and weather.py (set by conftest.py)

FOLDER = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"
FORECAST = json.loads((FIX / "forecast_berlin.json").read_text(encoding="utf-8"))
GEOCODE = json.loads((FIX / "geocode_berlin.json").read_text(encoding="utf-8"))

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


class FakeResponse:
    def __init__(self, status=200, body=None, error=None):
        self.status = status
        self._body = body
        self._error = error

    async def __aenter__(self):
        if self._error is not None:
            raise self._error
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, content_type=None):
        return self._body


class FakeHttp:
    """An aiohttp session for the two Open-Meteo hosts; a route is (status, body) or an error."""

    def __init__(self, forecast=None, geocode=None):
        self.routes = {
            W.FORECAST_URL: (200, FORECAST) if forecast is None else forecast,
            W.GEOCODE_URL: (200, GEOCODE) if geocode is None else geocode,
        }
        self.calls = []
        self.timeouts = []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        self.timeouts.append(timeout)
        entry = self.routes[url]
        if isinstance(entry, Exception):
            return FakeResponse(error=entry)
        status, body = entry
        return FakeResponse(status, body)

    def calls_to(self, url):
        return [params for called, params in self.calls if called == url]


def run(coroutine):
    return asyncio.run(coroutine)


def with_place(tmp_path, http, **config):
    return FakeContext.for_plugin(
        FOLDER,
        config={"location": "Berlin", **config},
        data_dir=tmp_path,
        http=http,
    )


def test_the_manifest_declares_the_tool_contacts_and_ability():
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    assert manifest["name"] == "weather"
    assert manifest["ability"] == "check the weather and the forecast"
    assert manifest["contacts"] == [
        "api.open-meteo.com (forecast)",
        "geocoding-api.open-meteo.com (place names)",
    ]
    assert manifest["hosted_model"] is False
    assert manifest["secrets"] == []
    assert manifest["python_requires"] == ["aiohttp"]
    assert manifest["config"] == {
        "location": "",
        "latitude": "",
        "longitude": "",
        "units": "metric",
        "days": 3,
        "timeout_s": 5.0,
    }


def test_the_tool_declares_where_and_when():
    assert MS.WEATHER_TOOL_SPEC["args"] == {
        "location?": "string",
        "when?": "enum:now|today|tomorrow|afternoon|week",
    }


def test_the_configured_place_gives_current_weather_and_today(tmp_path):
    http = FakeHttp()
    result = run(call_tool(MS.plugin, "weather", with_place(tmp_path, http)))
    assert list(result.items()) == [
        ("location", "Berlin"),
        (
            "report",
            "It is 5 degrees and overcast in Berlin. Today: light rain, 2 to 7 degrees, "
            "with a 70 percent chance of rain.",
        ),
        ("say", "Read the weather report aloud as it is."),
    ]
    assert http.calls_to(W.GEOCODE_URL) == [
        {"name": "Berlin", "count": 1, "language": "en", "format": "json"}
    ]
    assert http.calls_to(W.FORECAST_URL) == [
        {
            "latitude": "52.5244",
            "longitude": "13.4105",
            "current": "temperature_2m,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max",
            "hourly": "precipitation_probability,temperature_2m",
            "timezone": "auto",
            "forecast_days": 3,
            "temperature_unit": "celsius",
        }
    ]
    assert http.timeouts[0].total == 5.0


def test_weather_in_a_named_city_geocodes_that_city(tmp_path):
    http = FakeHttp()
    ctx = FakeContext.for_plugin(FOLDER, data_dir=tmp_path, http=http)
    result = run(call_tool(MS.plugin, "weather", ctx, location="Berlin"))
    assert result["location"] == "Berlin"
    assert result["report"].startswith("It is 5 degrees and overcast in Berlin.")
    assert http.calls_to(W.GEOCODE_URL) == [
        {"name": "Berlin", "count": 1, "language": "en", "format": "json"}
    ]


def test_a_place_is_geocoded_once_and_cached_in_the_data_folder(tmp_path):
    http = FakeHttp()
    ctx = with_place(tmp_path, http)
    first = run(call_tool(MS.plugin, "weather", ctx))
    second = run(call_tool(MS.plugin, "weather", ctx))
    assert first == second
    assert len(http.calls_to(W.GEOCODE_URL)) == 1
    cached = json.loads((tmp_path / "geocode.json").read_text(encoding="utf-8"))
    assert cached == {
        "berlin": {
            "name": "Berlin",
            "latitude": 52.52437,
            "longitude": 13.41053,
        }
    }


def test_start_up_warms_the_configured_place(tmp_path):
    http = FakeHttp()
    ctx = with_place(tmp_path, http)

    async def start():
        MS.plugin.events["server_start"][0](ctx)
        for task in ctx.spawned:
            await task

    asyncio.run(start())
    assert len(http.calls_to(W.GEOCODE_URL)) == 1
    assert (tmp_path / "geocode.json").exists()


def test_start_up_without_a_server_client_opens_its_own(tmp_path, monkeypatch):
    # The server's start-up context has no `http` (only a tool call's has); the warm-up must
    # not fail with AttributeError there.
    http = FakeHttp()
    ctx = with_place(tmp_path, http)
    del ctx.http

    class Own:
        async def __aenter__(self):
            return http

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(W, "_new_session", Own)

    async def start():
        MS.plugin.events["server_start"][0](ctx)
        for task in ctx.spawned:
            await task

    asyncio.run(start())
    assert len(http.calls_to(W.GEOCODE_URL)) == 1


def test_tomorrow_uses_the_second_daily_entry(tmp_path):
    result = run(call_tool(MS.plugin, "weather", with_place(tmp_path, FakeHttp()), when="tomorrow"))
    assert result["report"] == (
        "It is 5 degrees and overcast in Berlin. Tomorrow: overcast, 2 to 8 degrees, "
        "with a 60 percent chance of rain."
    )


def test_afternoon_reads_the_rain_chance_from_the_hourly_forecast(tmp_path):
    ctx = with_place(tmp_path, FakeHttp())
    result = run(call_tool(MS.plugin, "weather", ctx, when="afternoon"))
    assert result["report"] == (
        "It is 5 degrees and overcast in Berlin. "
        "This afternoon: a 70 percent chance of rain, around 6 degrees."
    )


def test_week_summarises_the_configured_days(tmp_path):
    result = run(call_tool(MS.plugin, "weather", with_place(tmp_path, FakeHttp()), when="week"))
    assert result["report"] == (
        "It is 5 degrees and overcast in Berlin. "
        "Light rain today, overcast tomorrow and clear on Saturday, with highs 5 to 8 degrees."
    )


def test_imperial_units_ask_for_fahrenheit(tmp_path):
    forecast = json.loads(json.dumps(FORECAST))
    forecast["current"]["temperature_2m"] = 41.0
    forecast["daily"]["temperature_2m_max"] = [43.0, 47.0, 41.0]
    forecast["daily"]["temperature_2m_min"] = [35.0, 36.0, 31.0]
    http = FakeHttp(forecast=(200, forecast))
    result = run(call_tool(MS.plugin, "weather", with_place(tmp_path, http, units="imperial")))
    assert http.calls_to(W.FORECAST_URL)[0]["temperature_unit"] == "fahrenheit"
    assert result["report"] == (
        "It is 41 degrees and overcast in Berlin. Today: light rain, 35 to 43 degrees, "
        "with a 70 percent chance of rain."
    )


def test_coordinates_skip_geocoding_and_need_no_place_name(tmp_path):
    http = FakeHttp()
    ctx = FakeContext.for_plugin(
        FOLDER,
        config={"latitude": "52.52", "longitude": "13.41"},
        data_dir=tmp_path,
        http=http,
    )
    result = run(call_tool(MS.plugin, "weather", ctx))
    assert http.calls_to(W.GEOCODE_URL) == []
    assert result["location"] == "your location"
    assert result["report"].startswith(
        "It is 5 degrees and overcast. Today: light rain, 2 to 7 degrees,"
    )


def test_with_no_place_and_no_home_city_the_tool_asks_the_user_to_set_one():
    ctx = FakeContext.for_plugin(FOLDER)
    result = run(call_tool(MS.plugin, "weather", ctx))
    assert list(result.items()) == list(NO_LOCATION.items())


def test_with_no_plugin_location_the_home_city_is_used(tmp_path):
    http = FakeHttp()
    W._places.clear()  # the cache outlives a context; this test counts the lookup
    ctx = FakeContext.for_plugin(
        FOLDER, data_dir=tmp_path, http=http, home=Home(city="Bremen", timezone="Europe/Berlin")
    )
    result = run(call_tool(MS.plugin, "weather", ctx))
    assert http.calls_to(W.GEOCODE_URL)[0]["name"] == "Bremen"
    assert result["location"] == "Berlin"  # the stubbed answer's own name for the match


def test_start_up_warms_the_home_city_when_no_place_is_set(tmp_path):
    http = FakeHttp()
    W._places.clear()
    ctx = FakeContext.for_plugin(
        FOLDER, data_dir=tmp_path, http=http, home=Home(city="Bremen", timezone="Europe/Berlin")
    )

    async def start():
        MS.plugin.events["server_start"][0](ctx)
        for task in ctx.spawned:
            await task

    asyncio.run(start())
    assert [params["name"] for params in http.calls_to(W.GEOCODE_URL)] == ["Bremen"]


def test_an_unknown_place_is_a_fixed_error(tmp_path):
    http = FakeHttp(geocode=(200, {"generationtime_ms": 0.1}))
    ctx = FakeContext.for_plugin(FOLDER, data_dir=tmp_path, http=http)
    result = run(call_tool(MS.plugin, "weather", ctx, location="Nowhere"))
    assert list(result.items()) == list(NOT_FOUND.items())


def test_a_connection_error_is_a_short_apology(tmp_path):
    http = FakeHttp(forecast=aiohttp.ClientConnectionError("the host did not answer"))
    result = run(call_tool(MS.plugin, "weather", with_place(tmp_path, http)))
    assert list(result.items()) == list(UNAVAILABLE.items())


def test_an_error_answer_from_the_service_is_a_short_apology(tmp_path):
    http = FakeHttp(forecast=(200, {"error": True, "reason": "bad parameter"}))
    result = run(call_tool(MS.plugin, "weather", with_place(tmp_path, http)))
    assert list(result.items()) == list(UNAVAILABLE.items())


def test_an_answer_without_a_daily_forecast_is_a_short_apology(tmp_path):
    http = FakeHttp(forecast=(200, {"current": {"temperature_2m": 5.0}}))
    result = run(call_tool(MS.plugin, "weather", with_place(tmp_path, http)))
    assert list(result.items()) == list(UNAVAILABLE.items())


def test_without_an_http_client_the_answer_is_a_short_apology(tmp_path):
    result = run(call_tool(MS.plugin, "weather", with_place(tmp_path, None)))
    assert list(result.items()) == list(UNAVAILABLE.items())


@pytest.mark.parametrize(
    "config, reason",
    [
        ({"units": "kelvin"}, "units must be metric or imperial"),
        ({"latitude": "52.5"}, "latitude and longitude must be set together"),
        ({"latitude": "91", "longitude": "13"}, "latitude must be between -90 and 90"),
        ({"latitude": "52", "longitude": "181"}, "longitude must be between -180 and 180"),
        ({"latitude": "north", "longitude": "13"}, "latitude must be a number between -90 and 90"),
        ({"days": 0}, "days must be between 1 and 7"),
        ({"days": 8}, "days must be between 1 and 7"),
        ({"timeout_s": 0.5}, "timeout_s must be between 1 and 10 seconds"),
        ({"timeout_s": 31.0}, "timeout_s must be between 1 and 10 seconds"),
    ],
)
def test_a_setting_the_plugin_cannot_use_skips_it(config, reason):
    with pytest.raises(PluginError) as error:
        load_plugin(FOLDER, config=config)
    assert reason in str(error.value)

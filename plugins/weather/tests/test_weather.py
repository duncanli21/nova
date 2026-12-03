"""The wording half of the weather plugin, on its own: Open-Meteo's numeric weather codes become
plain spoken phrases, temperatures are rounded and said without symbols, and a rain chance is a
round percentage. No client, no network."""

import re

W = None  # weather.py (set by conftest.py)

FORECAST = {
    "current": {"temperature_2m": 5.4, "weather_code": 3},
    "daily": {
        "time": ["2026-12-03", "2026-12-04"],
        "weather_code": [61, 0],
        "temperature_2m_max": [6.9, 8.2],
        "temperature_2m_min": [1.9, -0.4],
        "precipitation_probability_max": [30, 5],
    },
    "hourly": {
        "time": ["2026-12-03T12:00", "2026-12-03T15:00", "2026-12-03T18:00"],
        "precipitation_probability": [60, 80, 70],
        "temperature_2m": [5.0, 6.0, 4.0],
    },
}


def test_weather_codes_become_plain_spoken_words():
    assert W.condition(0) == "clear"
    assert W.condition(3) == "overcast"
    assert W.condition(45) == "fog"
    assert W.condition(61) == "light rain"
    assert W.condition(95) == "thunderstorms"
    assert W.condition(1234) == "unsettled weather"


def test_degrees_are_whole_numbers_and_minus_is_a_word():
    assert W.degrees(5.4) == "5 degrees"
    assert W.degrees(5.5) == "6 degrees"
    assert W.degrees(-3.4) == "minus 3 degrees"
    assert W.degrees(-0.4) == "0 degrees"


def test_a_range_is_said_with_to():
    assert W.span(1.9, 6.9) == "2 to 7 degrees"
    assert W.span(0.1, 0.4) == "0 degrees"


def test_a_rain_chance_is_a_round_percentage_or_silence():
    assert W.chance(74) == "a 70 percent chance of rain"
    assert W.chance(82) == "an 80 percent chance of rain"
    assert W.chance(100) == "a 100 percent chance of rain"
    assert W.chance(39) == ""


def test_the_report_has_no_symbols():
    report = W.report(FORECAST, "Berlin", "today", 2)
    assert not re.search(r"[%°]", report)
    assert report == (
        "It is 5 degrees and overcast in Berlin. "
        "Today: light rain, 2 to 7 degrees, with an 80 percent chance of rain."
    )

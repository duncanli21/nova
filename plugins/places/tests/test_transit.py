"""get_around: Transitous parsing, default mode, spoken origin, home address privacy, fallback,
spec size (no network)."""

import asyncio
import datetime
import json
import time
from pathlib import Path

import pytest

P = None  # the plugin's places module, loaded for each test by conftest.py
google_py = home_py = osm_py = transit_py = None  # its other modules, set the same way

FIX = Path(__file__).parent / "fixtures" / "transitous" / "plan_temple_meads_clifton.json"
HOME_ADDR = "1 Test Street, Bristol"
HOME = (51.4501, -2.6001)  # synthetic, nowhere near a real house
NEAR = (51.4551, -2.6101)  # synthetic 'home' in the same city as the landmarks
BRIDGE, CIRCUS = (51.4549, -2.6279), (51.4590, -2.5853)
OLD_FIND_SPEC_LEN = (
    1048  # description + arg descriptions + returns + args of the pre-merge FIND_SPEC
)


def _run(c):
    return asyncio.run(c)


def spec_len(s):
    return (
        len(s["description"])
        + sum(map(len, s["arg_descriptions"].values()))
        + len(s["returns"])
        + len(str(s["args"]))
    )


class FakeResp:
    def __init__(self, body, status=200):
        self.body, self.status = body, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self.body


class FakeHttp:
    """records GET urls/params; Transitous returns the recorded plan, anything else raises
    (-> estimate fallbacks)"""

    def __init__(self, plan=None, down=False):
        self.plan, self.down, self.calls = plan, down, []

    def get(self, url, **kw):
        self.calls.append((url, kw.get("params"), kw.get("headers")))
        if "/plan" in url and not self.down:
            return FakeResp(self.plan)
        raise TimeoutError("down")


@pytest.fixture
def plan():
    return json.loads(FIX.read_text())


@pytest.fixture
def env(monkeypatch, cfg, tmp_path):
    cfg(
        home=str(tmp_path),
        home_timezone="Europe/London",
        home_address=HOME_ADDR,
        home_lat="",
        home_lon="",
        transitous_url="https://transit.example",
    )
    cfg(key="")
    osm_py._geo_cache.clear()
    home_py._home_cache.clear()
    home_py._home_fail.clear()
    return tmp_path


GMT = datetime.UTC  # London is on GMT (UTC) on the fixture's November day
SUN = datetime.datetime(2026, 11, 22, 16, 0, tzinfo=GMT)  # the fixture's trip is Sunday 5:51 PM


@pytest.fixture
def today(monkeypatch):
    for module in (google_py, transit_py):
        monkeypatch.setattr(module, "_now", lambda: SUN)


def test_transit_parse_legs(plan, env, today):
    http = FakeHttp(plan)
    r = _run(P.transit_route(http, BRIDGE, CIRCUS, "", P._budget(10)))
    assert r["minutes"] == 38 and r["transfers"] == 2
    assert [(leg["mode"], leg["line"]) for leg in r["legs"]] == [
        ("bus", "21"),
        ("tram", "1 Line"),
        ("bus", "62"),
    ]
    # walking only as walk_minutes
    assert all(leg["mode"] != "walk" for leg in r["legs"]) and [
        leg["minutes"] for leg in r["legs"]
    ] == [5, 11, 3]
    assert r["legs"][0]["from"] == "Park Row & College Green"
    assert r["walk_minutes"] == 8 + 3 + 2 + 6
    assert (
        r["leave_at"] == "5:51 PM" and r["arrive_at"] == "6:29 PM"
    )  # fixture is 17:51Z..18:29Z = GMT, same day
    assert "START" not in json.dumps(r) and "END" not in json.dumps(r)
    url, params, headers = http.calls[0]
    assert url == "https://transit.example/api/v6/plan"
    assert params["fromPlace"] == f"{BRIDGE[0]},{BRIDGE[1]}" and "time" not in params
    assert headers["User-Agent"] == "speakrail-nova"


def test_transit_when_arrive_by(plan, env):
    http = FakeHttp(plan)
    _run(P.transit_route(http, BRIDGE, CIRCUS, "arrive by 9 pm tomorrow", P._budget(10)))
    p = http.calls[0][1]
    assert p["arriveBy"] == "true" and p["time"].endswith("Z")


def test_transit_none_when_no_itineraries(env):
    assert (
        _run(P.transit_route(FakeHttp({"itineraries": []}), BRIDGE, CIRCUS, "", P._budget(10)))
        is None
    )


def _patch_geo(monkeypatch, places):
    async def geo(http, text, bias=None, budget=None):
        return places[text]

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)


def test_default_mode(monkeypatch, env, plan):
    async def home(http):
        return BRIDGE

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_origin", home)
    _patch_geo(
        monkeypatch,
        {
            "Cabot Circus": (*CIRCUS, "Cabot Circus"),
            "Clifton Down": (51.4640, -2.6180, "Clifton Down"),
        },
    )
    far = _run(P.get_around(FakeHttp(plan), to="Cabot Circus"))
    assert far["mode"] == "transit" and far["legs"]
    near = _run(P.get_around(FakeHttp(plan), to="Clifton Down"))  # ~1.3 km straight line
    assert near["mode"] == "walking" and "legs" not in near and near["minutes"] >= 1
    assert P.haversine_m(BRIDGE, (51.4640, -2.6180)) < 1500


def test_spoken_origin_overrides_home(monkeypatch, env, plan):
    async def home(http):
        return HOME  # may warm the bias; must never become the origin

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_origin", home)
    _patch_geo(
        monkeypatch,
        {
            "Clifton Suspension Bridge": (*BRIDGE, "Clifton Suspension Bridge"),
            "Cabot Circus": (*CIRCUS, "Cabot Circus"),
        },
    )
    http = FakeHttp(plan)
    r = _run(P.get_around(http, to="Cabot Circus", from_="Clifton Suspension Bridge"))
    assert r["from"] == "Clifton Suspension Bridge" and r["mode"] == "transit"
    assert http.calls[0][1]["fromPlace"] == f"{BRIDGE[0]},{BRIDGE[1]}"


def test_home_address_never_in_result(monkeypatch, env, plan, capsys):
    seen = {}

    async def geo(http, text, bias=None, budget=None):
        if text == HOME_ADDR:
            return (*NEAR, "1 Test Street")
        seen["dest"] = text
        return (*CIRCUS, "Cabot Circus")

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    r = _run(P.get_around(FakeHttp(plan), to="Cabot Circus"))
    out = json.dumps(r) + capsys.readouterr().out + capsys.readouterr().err
    for part in ("1 Test Street", "Bristol", "Test Street", str(NEAR[0]), str(NEAR[1])):
        assert part not in out
    assert r.get("from") == "home", r
    # the geocode result is cached under a hash, not the address
    cache = (env / "geo-cache.json").read_text()
    assert "Test Street" not in cache and "Bristol" not in cache


def test_home_origin_caches_and_falls_back(monkeypatch, env):
    n = {"c": 0}

    async def geo(http, text, bias=None, budget=None):
        n["c"] += 1
        return (*HOME, "x")

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    assert _run(P.home_origin(None)) == HOME and _run(P.home_origin(None)) == HOME and n["c"] == 1
    osm_py._geo_cache.clear()
    home_py._home_cache.clear()
    (env / "geo-cache.json").unlink()

    async def boom(*a, **k):
        raise RuntimeError("geocoder unreachable")

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", boom)

    async def ha(http):
        return (1.5, 2.5)

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_latlon", ha)
    assert _run(P.home_origin(None)) == (1.5, 2.5)


def test_transitous_down_falls_back(monkeypatch, env, plan):
    async def home(http):
        return BRIDGE

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_origin", home)
    _patch_geo(monkeypatch, {"Cabot Circus": (*CIRCUS, "Cabot Circus")})
    t0 = time.monotonic()
    r = _run(P.get_around(FakeHttp(plan, down=True), to="Cabot Circus", total_s=4.0))
    assert time.monotonic() - t0 < 4.0
    assert (
        r["note"].startswith("transit planner unavailable")
        and r["mode"] == "walking"
        and r["minutes"] > 30
    )


def test_places_and_trip_in_one_call(monkeypatch, env, plan):
    async def home(http):
        return BRIDGE

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_origin", home)

    async def fp(http, what, near, open_now_only=False, total_s=11.0, **k):
        return {
            "places": [
                {"name": "Ramen Hut", "address": "1 Noodle Way", "distance_mi": 2.5, "walk_min": 50}
            ],
            "source": "openstreetmap",
        }

    monkeypatch.setattr(P, "find_places", fp)
    _patch_geo(monkeypatch, {"Ramen Hut, 1 Noodle Way": (*CIRCUS, "Ramen Hut")})
    r = _run(P.get_around(FakeHttp(plan), what="ramen", mode="transit"))
    assert (
        r["places"][0]["name"] == "Ramen Hut"
        and r["trip"]["mode"] == "transit"
        and r["trip"]["legs"]
    )
    only = _run(P.get_around(FakeHttp(plan), what="ramen"))
    assert "trip" not in only and only["places"]


def test_nothing_asked(env):
    assert "error" in _run(
        P.get_around(
            FakeHttp(),
        )
    )


def test_merged_spec_not_longer():
    assert spec_len(P.GET_AROUND_SPEC) <= OLD_FIND_SPEC_LEN, (
        spec_len(P.GET_AROUND_SPEC),
        OLD_FIND_SPEC_LEN,
    )


def test_registry_has_only_get_around(places_plugin):
    tools = places_plugin.plugin.tools
    assert "get_around" in tools and "find_places" not in tools and "travel_time" not in tools
    assert list(tools) == ["get_around"]


def test_spoken_origin_is_biased_to_home_area(monkeypatch, env, plan, cfg):
    """'Cabot Circus' must resolve near the house, not to a same-named place across the
    country"""

    async def ha(http):
        return HOME

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_latlon", ha)
    cfg(home_address="")  # HA-only house
    biases = []

    async def geo(http, text, bias=None, budget=None):
        biases.append((text, bias))
        return (*BRIDGE, text)

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    _run(P.get_around(FakeHttp(plan), to="Cabot Circus", from_="Clifton Suspension Bridge"))
    assert biases[0] == ("Clifton Suspension Bridge", HOME)


def test_leave_at_includes_day_when_not_today(plan, env, monkeypatch):
    for module in (google_py, transit_py):
        monkeypatch.setattr(module, "_now", lambda: SUN - datetime.timedelta(days=1))
    r = _run(P.transit_route(FakeHttp(plan), BRIDGE, CIRCUS, "", P._budget(10)))
    assert r["leave_at"] == "Sunday 5:51 PM"


def test_arrive_by_picks_latest_departure(plan, env, today):
    plan["itineraries"][1]["startTime"] = "2026-11-22T18:10:00Z"
    plan["itineraries"][1]["endTime"] = "2026-11-22T18:50:00Z"
    r = _run(P.transit_route(FakeHttp(plan), BRIDGE, CIRCUS, "arrive by 9 pm", P._budget(10)))
    assert r["leave_at"] == "6:10 PM"
    r = _run(P.transit_route(FakeHttp(plan), BRIDGE, CIRCUS, "", P._budget(10)))
    assert r["leave_at"] == "5:51 PM"


def at(h, m=0, day=22):
    return datetime.datetime(2026, 11, day, h, m, tzinfo=GMT)


EVENING, MORNING = at(18), at(8)


@pytest.mark.parametrize(
    "text,now,arrive,want,note",
    [
        (
            "leave at 5",
            EVENING,
            False,
            at(17, 0, 23),
            "assumed 5 PM; say morning if you meant 5 AM",
        ),
        ("leave at 5", MORNING, False, at(17), "assumed 5 PM; say morning if you meant 5 AM"),
        ("arrive by 9", at(16), True, at(21), "assumed 9 PM; say morning if you meant 9 AM"),
        ("arrive by 9", MORNING, True, at(9), "assumed 9 AM; say evening if you meant 9 PM"),
        ("leave by 5pm", EVENING, False, at(17, 0, 23), None),
        (
            "at 6:30 tomorrow",
            EVENING,
            False,
            at(18, 30, 23),
            "assumed 6:30 PM; say morning if you meant 6:30 AM",
        ),
        ("at 6:30 tomorrow morning", EVENING, False, at(6, 30, 23), None),
        ("at 6:30 tomorrow am", EVENING, False, at(6, 30, 23), None),
        ("leave at 5 early", EVENING, False, at(5, 0, 23), None),
        ("leave at 17:00", MORNING, False, at(17), None),
        ("at 17", MORNING, False, at(17), None),
        ("17:00", EVENING, False, at(17, 0, 23), None),
    ],
)
def test_when_bare_hours(text, now, arrive, want, note, env):
    d, ab, n = P._when(text, now)
    assert d == want and ab is arrive and n == note


def test_when_day_only_and_unreadable(env):
    d, _, n = P._when("tomorrow", EVENING)
    assert d == at(8, 0, 23) and n == "no time given; planned for 8 AM tomorrow"
    assert P._when("tomorrow", MORNING)[2] == "no time given; planned for 8 AM tomorrow"
    for bad in ("whenever", "leave at 5 on March 3rd 2027"):
        d, _, n = P._when(bad, EVENING)
        assert d is None and n == "couldn't read the time; planned for now", bad


def test_when_notes_reach_the_trip(plan, env, today):
    for text, note in (
        ("whenever", "couldn't read the time; planned for now"),
        ("tomorrow", "no time given; planned for 8 AM tomorrow"),
    ):
        http = FakeHttp(plan)
        r = _run(P.transit_route(http, BRIDGE, CIRCUS, text, P._budget(10)))
        assert r["note"] == note and ("time" in http.calls[0][1]) == (text == "tomorrow")


def test_spoken_start_biased_by_cached_home_without_ha(monkeypatch, env, plan):
    """HOME_ADDRESS-only house: no HA, no HOME_LAT/LON; the geocoded+cached home point is the bias
    (and not the origin)"""

    async def geo(http, text, bias=None, budget=None):
        if text == HOME_ADDR:
            return (*HOME, "x")
        seen.append((text, bias))
        return (*BRIDGE, text)

    seen = []
    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    _run(P.home_origin(None))  # first use caches it
    _run(P.get_around(FakeHttp(plan), to="Cabot Circus", from_="Clifton Suspension Bridge"))
    assert seen[0] == ("Clifton Suspension Bridge", HOME)


def test_far_apart_is_an_error_not_a_multiday_walk(monkeypatch, env, plan):
    async def home(http):
        return BRIDGE

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_origin", home)
    _patch_geo(
        monkeypatch, {"Cabot Circus": (43.8, -88.9, "Cabot Circus")}
    )  # a same-named place far away
    r = _run(P.get_around(FakeHttp(plan), to="Cabot Circus"))
    assert "error" in r and "far" in r["error"] and "minutes" not in r
    r = _run(
        P.get_around(FakeHttp(plan), to="Cabot Circus", mode="driving")
    )  # a long drive is legitimate
    assert "error" not in r


def test_get_home_from_somewhere(monkeypatch, env, plan):
    async def home(http):
        return CIRCUS

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_origin", home)
    asked = []

    async def geo(http, text, bias=None, budget=None):
        asked.append(text)
        return (*BRIDGE, text)

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    http = FakeHttp(plan)
    r = _run(P.get_around(http, to="home", from_="Cabot Circus"))
    assert asked == ["Cabot Circus"] and r["to"] == "home" and r["mode"] == "transit"
    assert http.calls[0][1]["toPlace"] == f"{CIRCUS[0]},{CIRCUS[1]}"


def test_home_address_approximate_tries_photon(monkeypatch, env):
    async def geo(http, text, bias=None, budget=None):
        return (51.45, -2.60, "Bristol", "approximate")

    async def pho(http, text, bias, timeout=5):
        return [(*HOME, "1 Test Street")]

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    for module in (home_py, osm_py):
        monkeypatch.setattr(module, "_photon_geocode", pho)
    assert _run(P.home_origin(None)) == HOME


def test_home_address_unplaceable_error_names_setting_not_value(monkeypatch, env, plan, capsys):
    async def geo(http, text, bias=None, budget=None):
        return (51.45, -2.60, "Bristol", "approximate")

    async def pho(http, text, bias, timeout=5):
        return []

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    for module in (home_py, osm_py):
        monkeypatch.setattr(module, "_photon_geocode", pho)
    _patch = {"Cabot Circus": (*CIRCUS, "Cabot Circus")}
    r = _run(P.get_around(FakeHttp(plan), to="Cabot Circus"))
    out = json.dumps(r) + capsys.readouterr().out
    assert "home_address" in r["error"] and "Test Street" not in out and "Bristol" not in out


def test_geo_cache_is_private(monkeypatch, env):
    async def geo(http, text, bias=None, budget=None):
        return (*HOME, "x")

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    _run(P.home_origin(None))
    assert ((env / "geo-cache.json").stat().st_mode & 0o777) == 0o600


def test_errors_carry_type_and_status_only(monkeypatch, env, plan):
    async def home(http):
        return BRIDGE

    async def geo(http, text, bias=None, budget=None):
        raise RuntimeError(
            "geocoder unreachable (ContentTypeError url='https://x/?q=a&viewbox=-100.5,40.4')"
        )

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_origin", home)
    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    r = _run(P.get_around(FakeHttp(plan), to="Cabot Circus"))
    assert r["error"] == "get_around failed: map lookup unreachable"


def test_places_capped_at_three(monkeypatch, env):
    els = [
        {"lat": BRIDGE[0] + i * 1e-3, "lon": BRIDGE[1], "tags": {"name": f"P{i}"}} for i in range(6)
    ]
    res = P._finish(P.parse_overpass(els, BRIDGE), "osm", False, False)
    assert len(res["places"]) == 3


@pytest.mark.parametrize(
    "word,mode",
    [
        ("light rail", "transit"),
        ("train", "transit"),
        ("subway", "transit"),
        ("by bus", "transit"),
        ("on foot", "walking"),
        ("bike", "cycling"),
        ("by car", "driving"),
        ("", ""),
    ],
)
def test_mode_synonyms(word, mode):
    assert P.norm_mode(word) == mode


def test_err_phrases():
    assert (
        P._err(RuntimeError("geocoder unreachable (ContentTypeError url='https://x/?lat=1&lon=2')"))
        == "map lookup unreachable"
    )
    assert P._err(TimeoutError()) == "timed out" and P._err(asyncio.TimeoutError()) == "timed out"  # noqa: UP041 -- both spellings on purpose
    assert P._err(RuntimeError("transitous HTTP 503")) == "transit planner unavailable 503"
    assert P._err(RuntimeError("nominatim HTTP 429")) == "RuntimeError 429"
    assert P._err(ValueError("https://x/?lat=51.45&lon=-2.6")) == "ValueError"


def test_cold_cache_spoken_start_warms_home_in_background(monkeypatch, env, plan):
    calls = []

    async def geo(http, text, bias=None, budget=None):
        calls.append((text, bias))
        return (
            (*HOME, "home")
            if text == HOME_ADDR
            else ((*CIRCUS, text) if text == "Cabot Circus" else (*BRIDGE, text))
        )

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    http = FakeHttp(plan)

    async def go():
        r = await P.get_around(http, to="Cabot Circus", from_="Clifton Suspension Bridge")
        await home_py._warm["task"]
        return r

    r = _run(go())
    assert ("Clifton Suspension Bridge", None) in calls and (
        HOME_ADDR,
        None,
    ) in calls  # this turn had no bias to wait for; the warm-up ran
    assert http.calls[0][1]["fromPlace"] == f"{BRIDGE[0]},{BRIDGE[1]}"  # home never the origin
    assert (env / "geo-cache.json").exists() and r["from"] == "Clifton Suspension Bridge"


def test_home_geocode_failure_is_remembered_for_ten_minutes(monkeypatch, env):
    n = {"geo": 0, "pho": 0}

    async def geo(http, text, bias=None, budget=None):
        n["geo"] += 1
        return None

    async def pho(http, text, bias, timeout=5):
        n["pho"] += 1
        return []

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    for module in (home_py, osm_py):
        monkeypatch.setattr(module, "_photon_geocode", pho)
    assert (
        _run(P.home_origin(None)) is None
        and _run(P.home_origin(None)) is None
        and _run(P.home_bias(None)) is None
    )
    assert n == {"geo": 1, "pho": 1}
    real = time.time
    monkeypatch.setattr(home_py.time, "time", lambda: real() + 601)
    _run(P.home_origin(None))
    assert n == {"geo": 2, "pho": 2}


def test_slow_home_geocode_never_blocks_the_turn_and_still_caches(monkeypatch, env, plan):
    gate, n = None, {"geo": 0}

    async def geo(http, text, bias=None, budget=None):
        if text == HOME_ADDR:
            n["geo"] += 1
            await gate.wait()
            return (*HOME, "x")  # slower than any turn budget
        return (*CIRCUS, text) if text == "Cabot Circus" else (*BRIDGE, text)

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)

    async def go():
        nonlocal gate
        gate = asyncio.Event()
        t0 = time.monotonic()
        r1, r2 = await asyncio.gather(
            P.get_around(FakeHttp(plan), to="Cabot Circus", from_="Clifton Suspension Bridge"),
            P.get_around(FakeHttp(plan), to="Cabot Circus", from_="Clifton Suspension Bridge"),
        )
        assert (
            time.monotonic() - t0 < 2.0 and r1["mode"] == "transit" and r2["mode"] == "transit"
        )  # did not wait for the geocode
        assert (
            not (env / "geo-cache.json").exists() and n["geo"] == 1
        )  # one warm-up for two concurrent turns
        gate.set()
        await home_py._warm["task"]
        assert home_py._cached_home() == HOME

    _run(go())


def test_warm_up_failure_and_timeout_are_remembered(monkeypatch, env):
    async def geo(http, text, bias=None, budget=None):
        await asyncio.sleep(60)

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    monkeypatch.setattr(home_py, "WARM_TIMEOUT_S", 0.05)

    async def go():
        home_py.warm_home()
        await home_py._warm["task"]

    _run(go())
    assert home_py._home_fail.get(home_py._home_key()) and home_py._cached_home() is None


def test_err_status_only_in_explicit_forms():
    assert P._err(ValueError("bad point 51.454,-2.628 and 404040")) == "ValueError"
    assert P._err(RuntimeError("nominatim HTTP 429")) == "RuntimeError 429"
    assert P._err(RuntimeError("transitous HTTP 503")) == "transit planner unavailable 503"
    assert P._err(RuntimeError("x status=502")) == "RuntimeError 502"


def test_leave_at_12_is_noon_and_never_past(env):
    d, _, n = P._when("leave at 12", MORNING)
    assert d == at(12) and n == "assumed 12 PM; say morning if you meant 12 AM"
    d, _, _ = P._when("leave at 12", at(13))
    assert d > at(13) and d == at(12, 0, 23)


def test_leave_at_7_at_eight_am_prefers_the_reading_still_ahead_today(env):
    d, _, n = P._when("leave at 7", MORNING)
    assert d == at(19) and d > MORNING and n == "assumed 7 PM; say morning if you meant 7 AM"
    d, _, n = P._when(
        "leave at 7 tomorrow", MORNING
    )  # a named day: closest time of day decides (7 AM)
    assert d == at(7, 0, 23) and n == "assumed 7 AM; say evening if you meant 7 PM"
    assert P._when("leave at 5", EVENING)[0] == at(17, 0, 23) and P._when("leave at 5", MORNING)[
        0
    ] == at(17)
    assert P._when("arrive by 9", MORNING)[0] == at(9)  # both readings ahead today: closest wins


class FakeSession:
    made = []

    def __init__(self, *a, **k):
        self.closed = False
        FakeSession.made.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        self.closed = True
        return False


@pytest.fixture
def fake_session(monkeypatch):
    FakeSession.made = []
    monkeypatch.setattr(P.aiohttp, "ClientSession", FakeSession)
    return FakeSession


def test_warm_up_uses_its_own_session_not_the_turns(monkeypatch, env, plan, fake_session):
    gate, used = None, []

    async def geo(http, text, bias=None, budget=None):
        if text == HOME_ADDR:
            await gate.wait()  # the turn's session is closed by now
            used.append(http)
            assert not http.closed
            return (*HOME, "x")
        return (*CIRCUS, text) if text == "Cabot Circus" else (*BRIDGE, text)

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)

    async def go():
        nonlocal gate
        gate = asyncio.Event()
        turn = FakeHttp(plan)
        turn.closed = False
        await P.get_around(turn, to="Cabot Circus", from_="Clifton Suspension Bridge")
        turn.closed = True  # the turn / session ended
        gate.set()
        await home_py._warm["task"]
        return turn

    turn = _run(go())
    assert home_py._cached_home() == HOME and not home_py._home_fail
    assert (
        used and used[0] is not turn and used[0] is fake_session.made[0] and used[0].closed
    )  # own session, closed after

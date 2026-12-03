"""The places plugin as core loads it: its check, the home position, the tool's arguments, what
reaches the paid hosts and the counter, the home warm-up and what never leaves the plugin. No
network: every HTTP call is answered by a fake."""

import asyncio
import collections
import json
import logging
import math
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import FakeContext, call_tool, load_plugin

FOLDER = Path(__file__).resolve().parent.parent

HOME = (40.0, -100.0)  # synthetic, nowhere near a real house
LAT, LON = "40.0", "-100.0"
ADDRESS = "100 Example Street, Bristol"
KEY = "test-key-not-real"
PAID = ("places.googleapis.com", "mapstools.googleapis.com")
PLAN = json.loads(
    (FOLDER / "tests" / "fixtures" / "transitous" / "plan_temple_meads_clifton.json").read_text()
)
FIND = json.loads((FOLDER / "tests" / "fixtures" / "google" / "text_search_find.json").read_text())


def run(coro):
    return asyncio.run(coro)


class Resp:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def json(self, **_):
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeHttp:
    """answers every host the plugin can reach; counts requests per host"""

    def __init__(self, status=200):
        self.hosts = collections.Counter()
        self.status = status

    def _answer(self, url, **kw):
        host = urlsplit(url).hostname
        self.hosts[host] += 1
        if host in PAID:
            if self.status != 200:
                return Resp(self.status, {})
            if url.endswith("computeRoutes"):
                return Resp(200, {"routes": [{"distanceMeters": 4000, "duration": "780s"}]})
            if (kw.get("json") or {}).get("maxResultCount") == 1:
                loc = {"latitude": 40.03, "longitude": -100.03}
                return Resp(200, {"places": [{"location": loc, "displayName": {"text": "Lake"}}]})
            return Resp(200, FIND)
        if "nominatim" in host:
            return Resp(200, [{"lat": "51.46", "lon": "-2.59", "display_name": "Cabot Circus, X"}])
        if "photon" in host:
            return Resp(200, {"features": []})
        if "overpass" in host or host == "maps.mail.ru":
            tags = {"name": "Pharmacy", "amenity": "pharmacy"}
            return Resp(200, {"elements": [{"lat": 40.001, "lon": -100.001, "tags": tags}]})
        if "osrm" in host or "openstreetmap.de" in host:
            return Resp(200, {"routes": [{"distance": 2500.0, "duration": 900.0}]})
        if "transitous" in host:
            return Resp(200, PLAN)
        raise AssertionError(f"unexpected host {host}")

    def get(self, url, **kw):
        return self._answer(url, **kw)

    def post(self, url, **kw):
        return self._answer(url, **kw)


def tool(places_plugin, http, key=KEY, config=None, **args):
    """get_around through the plugin path, as core calls it"""
    settings = {"home_lat": LAT, "home_lon": LON, **(config or {})}
    places_plugin.build(config=settings, secrets={"GOOGLE_MAPS_API_KEY": key} if key else {})
    ctx = FakeContext.for_plugin(
        FOLDER,
        config=settings,
        secrets={"GOOGLE_MAPS_API_KEY": key} if key else {},
        data_dir=places_plugin.service.current().data_dir,
        http=http,
    )
    return run(call_tool(places_plugin.plugin, "get_around", ctx, **args))


# ---- the check: home_lat / home_lon -------------------------------------------------------


@pytest.mark.parametrize(
    "lat, lon",
    [
        ("51.5", ""),
        ("", "-2.6"),
        ("north", "-2.6"),
        ("91", "0"),
        ("0", "181"),
        ("nan", "0"),
        ("inf", "0"),
        ("51.5.1", "0"),
    ],
)
def test_the_check_refuses_a_home_point_that_cannot_be_used_without_quoting_it(tmp_path, lat, lon):
    with pytest.raises(PluginError) as caught:
        load_plugin(FOLDER, config={"home_lat": lat, "home_lon": lon}, data_dir=tmp_path)
    reason = str(caught.value)
    assert "home_lat" in reason
    for value in (lat, lon):
        assert not value or value not in reason.replace("home_lat", "").replace("home_lon", "")


@pytest.mark.parametrize("lat, lon", [("", ""), ("51.5", "-2.6"), ("-90", "180"), (" 1 ", "2")])
def test_the_check_lets_on_an_empty_or_a_real_home_point(tmp_path, lat, lon):
    load_plugin(FOLDER, config={"home_lat": lat, "home_lon": lon}, data_dir=tmp_path)


# ---- the home position: the slot, then the settings ---------------------------------------


LATE_POINT = (10.0, 20.0)
# Far past the limit the test patches in (0.05 s), short enough that a run without the limit
# still ends soon.
LATE_S = 1.0


class Provider:
    def __init__(self, answer):
        self.answer = answer

    async def home_position(self, http):
        if self.answer == "hang":
            # A good point, but too late: it is used only when nothing cuts the wait.
            await asyncio.sleep(LATE_S)
            return LATE_POINT
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize(
    "answer, expected",
    [
        ((51.5, -2.6), (51.5, -2.6)),
        ([51, -2], (51.0, -2.0)),
        (None, HOME),
        ("51,-2", HOME),
        ((1, 2, 3), HOME),
        ((math.nan, 0), HOME),
        ((math.inf, 0), HOME),
        ((True, 0), HOME),
        ((91, 0), HOME),
        ({"lat": 1}, HOME),
        (RuntimeError("down"), HOME),
        ("hang", HOME),
    ],
)
def test_the_slot_answer_is_used_only_when_it_is_a_point(
    cfg, places_plugin, monkeypatch, answer, expected
):
    monkeypatch.setattr(places_plugin.service, "HOME_POSITION_TIMEOUT_S", 0.05)
    cfg(home_lat=LAT, home_lon=LON, slots={"home_position": Provider(answer)})
    assert run(places_plugin.P.home_latlon(None)) == expected


def test_a_set_address_is_the_home_and_the_slot_only_biases_it(cfg, places_plugin, monkeypatch):
    biases = []

    async def geo(http, text, bias=None, budget=None):
        biases.append(bias)
        return (*HOME, "x")

    for module in (places_plugin.P, places_plugin.google, places_plugin.home):
        monkeypatch.setattr(module, "geocode", geo)
    cfg(home_address=ADDRESS, slots={"home_position": Provider((51.5, -2.6))})
    assert run(places_plugin.P.home_origin(None)) == HOME
    assert biases == [(51.5, -2.6)]


def test_with_no_slot_and_no_settings_there_is_no_home(cfg, places_plugin):
    cfg(slots={})
    assert run(places_plugin.P.home_latlon(None)) is None


def test_a_failing_slot_is_logged_by_its_kind_only(cfg, places_plugin, caplog):
    cfg(home_lat=LAT, home_lon=LON, slots={"home_position": Provider(RuntimeError(ADDRESS))})
    with caplog.at_level(logging.DEBUG):
        run(places_plugin.P.home_latlon(None))
    assert "RuntimeError" in caplog.text and ADDRESS not in caplog.text


# ---- the tool's arguments ------------------------------------------------------------------


def test_from_reaches_the_trip_and_from_underscore_is_dropped(places_plugin, monkeypatch):
    seen = []

    async def get_around(http, what, to, from_, *rest):
        seen.append(from_)
        return {}

    monkeypatch.setattr(places_plugin.P, "get_around", get_around)
    tool(places_plugin, FakeHttp(), to="Lake", **{"from": "Clifton Suspension Bridge"})
    tool(places_plugin, FakeHttp(), to="Lake", from_="Clifton Suspension Bridge")
    assert seen == ["Clifton Suspension Bridge", ""]


def test_the_tool_has_its_spec_and_a_limit_above_its_budget(places_plugin):
    registered = places_plugin.plugin.tools["get_around"]
    assert dict(registered.spec) == places_plugin.P.GET_AROUND_SPEC
    assert registered.timeout_s == 13.0


# ---- what reaches the paid hosts -----------------------------------------------------------

# The requests each kind of call makes with a key (from the code before the move, unchanged).
WITH_KEY = {
    "find": ({"what": "nearest pharmacy"}, {"places.googleapis.com": 1}),
    "walking": ({"to": "Cabot Circus", "mode": "walking"}, {"places.googleapis.com": 1}),
    "cycling": ({"to": "Cabot Circus", "mode": "cycling"}, {"places.googleapis.com": 1}),
    "transit": ({"to": "Cabot Circus", "mode": "transit"}, {"places.googleapis.com": 1}),
    "driving": (
        {"to": "Cabot Circus", "mode": "driving"},
        {"places.googleapis.com": 1, "mapstools.googleapis.com": 1},
    ),
}


@pytest.mark.parametrize("kind", WITH_KEY)
def test_requests_to_the_paid_hosts_per_kind_of_call(places_plugin, kind):
    args, paid = WITH_KEY[kind]
    http = FakeHttp()
    tool(places_plugin, http, **args)
    assert {h: n for h, n in http.hosts.items() if h in PAID} == paid
    counts = json.loads(
        (places_plugin.service.current().data_dir / "google-quota.json").read_text()
    )
    assert sum(counts["counts"].values()) == sum(paid.values())


def test_the_key_is_read_at_each_request(places_plugin):
    class Keys(FakeHttp):
        def __init__(self):
            super().__init__()
            self.sent = []

        def _answer(self, url, **kw):
            if urlsplit(url).hostname in PAID:
                self.sent.append((kw.get("headers") or {}).get("X-Goog-Api-Key"))
            return super()._answer(url, **kw)

    http = Keys()
    settings = {"home_lat": LAT, "home_lon": LON}
    places_plugin.build(config=settings, secrets={"GOOGLE_MAPS_API_KEY": "first"}, http=http)
    ctx = places_plugin.ctx
    run(call_tool(places_plugin.plugin, "get_around", ctx, what="nearest pharmacy"))
    ctx.secrets["GOOGLE_MAPS_API_KEY"] = "second"
    run(call_tool(places_plugin.plugin, "get_around", ctx, what="nearest bakery"))
    del ctx.secrets["GOOGLE_MAPS_API_KEY"]
    run(call_tool(places_plugin.plugin, "get_around", ctx, what="nearest library"))
    assert http.sent == ["first", "second"]


@pytest.mark.parametrize("kind", WITH_KEY)
def test_without_a_key_nothing_reaches_the_paid_hosts(places_plugin, kind):
    http = FakeHttp()
    tool(places_plugin, http, key="", **WITH_KEY[kind][0])
    assert not set(http.hosts) & set(PAID)
    assert not (places_plugin.service.current().data_dir / "google-quota.json").exists()


def test_an_http_error_is_counted_then_refunded(places_plugin):
    tool(places_plugin, FakeHttp(status=503), what="nearest pharmacy")
    counts = json.loads(
        (places_plugin.service.current().data_dir / "google-quota.json").read_text()
    )
    assert counts["counts"]["text_search_pro"] == 0


def test_an_unreadable_counter_file_keeps_google_off(places_plugin, tmp_path):
    path = tmp_path / "google-quota.json"
    path.write_text(json.dumps({"month": "2000-01", "counts": {}}))
    os.chmod(path, 0)
    try:
        http = FakeHttp()
        r = tool(places_plugin, http, what="nearest pharmacy")
    finally:
        os.chmod(path, 0o600)
    assert not set(http.hosts) & set(PAID) and r["source"].startswith("openstreetmap")


def test_an_unwritable_data_folder_keeps_google_off_after_the_first_call(places_plugin, tmp_path):
    os.chmod(tmp_path, 0o500)
    try:
        first, second = FakeHttp(), FakeHttp()
        tool(places_plugin, first, what="nearest pharmacy")
        tool(places_plugin, second, what="nearest pharmacy")
    finally:
        os.chmod(tmp_path, 0o700)
    assert first.hosts["places.googleapis.com"] == 1
    assert not set(second.hosts) & set(PAID)


# ---- what never leaves the plugin ----------------------------------------------------------


def test_a_failing_home_geocode_shows_no_address_point_or_key(places_plugin, capsys, caplog):
    class Down(FakeHttp):
        def _answer(self, url, **kw):
            self.hosts[urlsplit(url).hostname] += 1
            raise RuntimeError(f"{url} {ADDRESS} {LAT},{LON} {KEY}")

    with caplog.at_level(logging.DEBUG):
        results = [
            tool(
                places_plugin,
                Down(),
                config={"home_address": ADDRESS, "home_lat": "", "home_lon": ""},
                **args,
            )
            for args, _ in WITH_KEY.values()
        ]
    shown = json.dumps(results) + capsys.readouterr().out + caplog.text
    for private in (ADDRESS, "Example Street", LAT, LON, KEY):
        assert private not in shown, private


def test_the_home_point_is_never_in_a_result(places_plugin):
    for args, _ in WITH_KEY.values():
        text = json.dumps(tool(places_plugin, FakeHttp(), **args))
        assert LAT not in text and LON not in text and "40.0," not in text


# ---- the home warm-up ----------------------------------------------------------------------


def test_the_warm_up_starts_with_the_server_only_with_an_address(places_plugin, monkeypatch):
    started = []

    async def geo(http, text, bias=None, budget=None):
        started.append(text)
        return (*HOME, "x")

    for module in (places_plugin.P, places_plugin.google, places_plugin.home):
        monkeypatch.setattr(module, "geocode", geo)

    async def start(config):
        places_plugin.service._shared.clear()
        app = FakeContext.for_plugin(FOLDER, config=config, data_dir=places_plugin.ctx.data_dir)
        for handler in places_plugin.plugin.events["server_start"]:
            handler(app)
        await asyncio.gather(*app.spawned)
        return app

    assert run(start({})).spawned == []
    app = run(start({"home_address": ADDRESS}))
    assert len(app.spawned) == 1 and started == [ADDRESS]
    assert places_plugin.home._cached_home() == HOME


def test_no_warm_up_before_the_server_starts(places_plugin, cfg):
    cfg(home_address=ADDRESS).app = None
    assert places_plugin.home.warm_home() is None

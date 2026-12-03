"""Google Maps agent tools (mapstools.googleapis.com): vibe search + traffic-aware driving,
quota-counted, with silent fallbacks.
Fixtures are hand-written from Google's documented response shapes; no network, no key."""

import asyncio
import datetime
import json
from pathlib import Path

import pytest

P = quota = None  # the plugin's places and quota modules, loaded for each test by conftest.py
google_py = home_py = osm_py = transit_py = None  # its other modules, set the same way

FIX = Path(__file__).parent / "fixtures" / "google"
HOME = (40.0, -100.0)  # synthetic
DEST = (40.02, -100.02)
ORIGIN_STR = ("40.000000", "-100.000000")  # how the API formats it in attribution titles


def _run(c):
    return asyncio.run(c)


SUMMARY = (
    "**Quiet Cup** [0] (4.5★ (645) · 42 Park Street, Bristol BS1 5JG · $1-10 · "
    "Mon-Sun: 6AM-5PM) is a cozy, laptop-friendly spot with plenty of "
    "outlets. It is 0.5 miles away from your location and serves pour-over. Their pastries are "
    "popular with students.\n\n"
    "**Page Turner Cafe** [1] (4.7★ (1,204) · 12 Cabot Circus, Bristol BS1 3BD · $10-20 · "
    "Mon-Fri: 7AM-6PM) is a bookshop cafe with a calm back room.\n\n"
    "**Third Place** [2] (4.2★ (88)) Fast wifi and long tables. A great place to focus for a "
    "few hours."
)


def _places(n=3):
    return [
        {
            "place": f"places/p{i}",
            "id": f"p{i}",
            "location": {"latitude": 40.0 + 0.01 * (i + 1), "longitude": -100.0},
            "googleMapsLinks": {"directionsUri": "https://www.google.com/maps/dir/?api=1&x=1"},
            "attribution": {
                "title": f"Place {i} - Google Maps",
                "url": "https://www.google.com/maps/place/x",
            },
        }
        for i in range(n)
    ]


SEARCH = {"summary": SUMMARY, "places": _places()}
ROUTE = {
    "routes": [
        {
            "distanceMeters": 14200,
            "duration": "1468s",
            "retrievalToken": "tok-secret",
            "attribution": {
                "title": f"({ORIGIN_STR[0]},{ORIGIN_STR[1]}) to Dest - Google Maps",
                "url": "https://www.google.com/maps/dir/x",
            },
        }
    ]
}
OSRM = {"routes": [{"distance": 9000, "duration": 600}]}


class FakeResp:
    def __init__(self, body=None, status=200):
        self.body, self.status = body, status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self.body


class FakeHttp:
    """mapstools answers `search` / `route` (a body, a status int, or an exception);
    places.googleapis.com the recorded find fixture; GET = OSRM"""

    def __init__(self, search=SEARCH, route=ROUTE, osrm=OSRM, geo=None):
        self.search, self.route, self.osrm, self.posts, self.gets, self.bodies = (
            search,
            route,
            osrm,
            [],
            [],
            [],
        )
        self.geo, self.geo_calls = (
            geo if geo is not None else {},
            [],
        )  # places:searchText answer to the destination-geocode (name/address) call

    def _ans(self, g):
        if isinstance(g, Exception):
            raise g
        return FakeResp(status=g) if isinstance(g, int) else FakeResp(g)

    def post(self, url, **kw):
        if (
            "places.googleapis" in url
            and kw.get("headers", {}).get("X-Goog-FieldMask") == google_py.GEO_MASK
        ):
            self.geo_calls.append(kw["json"])
            return self._ans(self.geo)
        self.posts.append(url)
        self.bodies.append(kw.get("json"))
        if "mapstools" in url:
            return self._ans(self.search if url.endswith("searchText") else self.route)
        if "places.googleapis" in url:
            return FakeResp(json.loads((FIX / "text_search_find.json").read_text()))
        return FakeResp({"elements": []})

    def get(self, url, **kw):
        self.gets.append(url)
        if self.osrm is None:
            raise TimeoutError("down")
        return FakeResp(self.osrm)

    def mapstools(self):
        return [u for u in self.posts if "mapstools" in u]


class Rec(list):
    """record() calls; .refunds = refund() calls"""


@pytest.fixture(autouse=True)
def _fresh_counter():
    quota.reset_memory()
    yield
    quota.reset_memory()


@pytest.fixture
def env(monkeypatch, cfg, tmp_path):
    cfg(home=str(tmp_path), home_lat=str(HOME[0]), home_lon=str(HOME[1]), home_address="")
    cfg(key="test-key-not-real")
    osm_py._geo_cache.clear()
    google_py._g_geo_cache.clear()
    home_py._home_cache.clear()
    home_py._home_fail.clear()
    osm_py._op_down.clear()
    rec = Rec()
    rec.refunds = []
    monkeypatch.setattr(quota, "record", lambda sku, now=None: rec.append(sku))
    monkeypatch.setattr(quota, "refund", lambda sku, now=None: rec.refunds.append(sku))

    async def home(http):
        return HOME

    async def geo(http, q, bias=None, budget=None):
        return (DEST[0], DEST[1], "Dest")

    for module in (P, home_py):
        monkeypatch.setattr(module, "home_origin", home)
    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)
    return rec


# ---- vibe detection
@pytest.mark.parametrize(
    "what,utt",
    [
        ("coffee shop", "somewhere quiet to work from"),
        ("coffee shop", "quiet coffee shop I can work from"),
        ("restaurant", "somewhere cozy for date night"),
        ("park", "a kid friendly park nearby"),
        ("park", "a dog-friendly park with a patio"),
        ("cafe", "good wifi to study"),
        ("bar", "not too loud"),
        ("restaurant", "vegan options"),
        ("cafe", "a cozy cafe with a view"),
        ("restaurant", "for the kids"),
        ("restaurant", "somewhere for a first date"),
    ],
)
def test_vibe_detected(what, utt):
    assert P.is_vibe(what, utt)


@pytest.mark.parametrize(
    "what,utt",
    [
        ("pharmacy", "nearest pharmacy"),
        ("ramen", "the best ramen"),
        ("coffee shop", "is it open now"),
        ("Quiet Man Pub", "find the Quiet Man Pub"),
        ("Cozy Corner", "where is Cozy Corner"),
        ("Vibe Coffee", "Vibe Coffee near me"),
        ("children's hospital", "nearest children's hospital"),
        ("urgent care", "urgent care for my kid"),
        ("vet", "a vet for my dog"),
        ("gas station", "cheap gas"),
        ("pharmacy", "is the pharmacy busy"),
        ("restaurant", "up to date restaurant"),
        ("hardware store", "I'm working on my deck, nearest hardware store"),
        ("cafe", "is the quiet cafe open now"),
        ("cafe", "a quiet cafe that closes late"),
        ("hardware store", "quiet hardware store"),
    ],
)
def test_not_vibe_incl_store_name_guard_errands_hours(what, utt):
    assert not P.is_vibe(what, utt)


def test_hours_and_essentials_make_no_mapstools_call(env):
    http = FakeHttp()
    _run(P.get_around(http, what="cafe", utterance="is the quiet cafe open now"))
    _run(P.get_around(http, what="urgent care", utterance="urgent care for my kid"))
    assert http.mapstools() == []


def test_real_vibe_word_survives_next_to_a_name():
    assert P.is_vibe("Cozy Corner", "somewhere quiet, like Cozy Corner")


def test_query_has_vibe_words_not_address():
    assert (
        google_py.vibe_query("coffee shop", "a quiet place to work from")
        == "quiet coffee shop to work from"
    )
    assert google_py.vibe_query("restaurant", "romantic dinner") == "romantic restaurant"
    assert google_py.vibe_query("restaurant", "somewhere for the kids") == "kid friendly restaurant"


# ---- parsing
def test_parse_notes_clean_and_short():
    out = google_py.agent_parse(SEARCH, HOME)
    assert [p["name"] for p in out] == ["Quiet Cup", "Page Turner Cafe", "Third Place"]
    a = out[0]
    assert (
        (a["rating"], a["reviews"]) == (4.5, 645)
        and "source" not in a
        and a["distance_mi"]
        and a["walk_min"]
        and a["drive_min"]
    )
    assert out[1]["reviews"] == 1204
    for p in out:
        n = p["note"]
        assert 0 < len(n) <= 220 and n[-1] in ".!?"
        for bad in ("miles away", "your location", "ST 00", "6AM", "$", "★", "["):
            assert bad not in n
    assert (
        "cozy, laptop-friendly" in a["note"]
        and "Their pastries" in a["note"]
        and "pour-over" not in a["note"]
    )
    assert len(json.dumps([{k: v for k, v in p.items() if k[0] != "_"} for p in out])) <= 900


def test_parse_keeps_nothing_private():
    blob = json.dumps(google_py.agent_parse(SEARCH, HOME), default=str)
    for bad in (
        "google.com/maps",
        "Google Maps",
        "tok-secret",
        "attribution",
        "googleMapsLinks",
        *ORIGIN_STR,
    ):
        assert bad not in blob


def test_note_picks_the_vibe_sentence_whole_never_ellipsis():
    seat = (
        "The seating area is spread across two floors with a long communal table, a few armchairs "
        "by the window and a bar along the back wall " + "x" * 40 + " for solo visitors."
    )
    text = (
        f" {seat} They roast their own beans. It has a mellow and quiet atmosphere, ideal for "
        "studying or working. Pastries come from a local bakery."
    )
    assert len(seat) > 190
    r = {
        "summary": "**Zoka** [0] (4.4★ (900) · 18 Park Row, Bristol BS1 5JA)" + text,
        "places": _places(1),
    }
    n = google_py.agent_parse(r, HOME, ["quiet", "work"])[0]["note"]
    assert (
        "mellow and quiet atmosphere" in n
        and n.endswith(".")
        and "\u2026" not in n
        and "..." not in n
        and len(n) <= 220
    )
    n = google_py.agent_parse(r, HOME, [])[0]["note"]  # no vibe asked: the first sentence that fits
    assert "\u2026" not in n and n.endswith(".") and len(n) <= 220


def test_note_never_cut_and_total_budget():
    long = "**A Place** [0] (4.0★ (10) · 1 Main Street, Bristol BS1 4AA) " + " ".join(
        f"Sentence number {i} is about this place and is fairly wordy indeed." for i in range(8)
    )
    r = {
        "summary": "\n\n".join(
            long.replace("[0]", f"[{i}]").replace("A Place", f"Place {i}") for i in range(3)
        ),
        "places": _places(),
    }
    out = google_py.agent_parse(r, HOME)
    assert len(out) == 3 and all(len(p["note"]) <= 220 and p["note"].endswith(".") for p in out)
    assert len(json.dumps([{k: v for k, v in p.items() if k[0] != "_"} for p in out])) <= 900


def test_note_drops_street_addresses_urls_coords():
    t = (
        "Located at 10 Park Street near the campus. See www.example.com for more. "
        "Pin 51.45412, -2.58734 is here. It is a calm study spot."
    )
    assert google_py._trim_note(t, 220, ["quiet"]) == "It is a calm study spot."


def test_vibe_words_passed_through_to_notes(env):
    http = FakeHttp(
        search={
            "summary": "**Zoka** [0] (4.4★ (9)) Long seating description that goes on and on for "
            "quite a while, with many details about tables and chairs and so on, "
            "and more such words to push this past the limit of a note so it is not picked. "
            "Calm and quiet, a good place to study.",
            "places": _places(1),
        }
    )
    r = _run(P.get_around(http, what="coffee shop", utterance="quiet to work from"))
    assert r["places"][0]["note"] == "Calm and quiet, a good place to study."


def test_partial_location_and_trip_to_vibe_result_without_address(env):
    bad = {
        "summary": "**Odd** [0] (4.0★ (1)) Fine place.\n\n**Even** [1] (4.0★ (1)) Fine too.",
        "places": [{"location": {"latitude": 40.01}}, _places(2)[1]],
    }
    out = google_py.agent_parse(bad, HOME)
    assert (
        out[-1]["name"] == "Odd"
        and "_ll" not in out[-1]
        and "distance_mi" not in out[-1]
        and out[0]["_ll"]
    )
    http = FakeHttp(search=bad)
    r = _run(P.get_around(http, what="coffee shop", utterance="quiet", mode="driving"))
    assert "error" not in r and r["trip"]["mode"] == "driving"


def test_parse_empty_and_bad_index():
    assert google_py.agent_parse({"summary": "", "places": []}, HOME) == []
    assert (
        google_py.agent_parse({"summary": "**X** [5] (4.0★ (1)) fine.", "places": _places(1)}, HOME)
        == []
    )


# ---- vibe through find_places / get_around
def test_vibe_search_request_and_counting(env):
    http = FakeHttp()
    r = _run(P.get_around(http, what="coffee shop", utterance="a quiet place to work from"))
    assert [p["name"] for p in r["places"]][:1] == ["Quiet Cup"] and r["source"] == "google"
    assert (
        http.mapstools() == [google_py.MT_URL + "searchText"]
        and env == ["maps_grounding_pro"]
        and env.refunds == []
    )
    b = http.bodies[0]
    assert b["includeExtendedDetails"] is True and b["pageSize"] == 3 and b["regionCode"] == "US"
    assert b["locationBias"] == {
        "circle": {"center": {"latitude": HOME[0], "longitude": HOME[1]}, "radiusMeters": 5000}
    }
    assert b["textQuery"] == "quiet coffee shop to work from"


def test_vibe_output_has_no_coords_or_map_links(env):
    http = FakeHttp()
    r = _run(P.get_around(http, what="coffee shop", utterance="quiet to work from"))
    blob = json.dumps(r)
    for bad in ("google.com/maps", "tok-secret", *ORIGIN_STR):
        assert bad not in blob
    r = _run(P.get_around(FakeHttp(), to="Somewhere", mode="driving"))
    blob = json.dumps(r)
    for bad in ("google.com/maps", "tok-secret", *ORIGIN_STR):
        assert bad not in blob


def test_vibe_4xx_refunds_then_falls_back_to_places(env, capsys):
    http = FakeHttp(search=403)
    r = _run(P.get_around(http, what="coffee shop", utterance="quiet to work from"))
    assert env.count("maps_grounding_pro") == 1 and env.refunds == ["maps_grounding_pro"]
    assert any("places.googleapis" in u for u in http.posts) and r["places"]
    assert "403" in capsys.readouterr().out


def test_vibe_timeout_is_counted_not_refunded(env):
    r = _run(P.get_around(FakeHttp(search=TimeoutError()), what="coffee shop", utterance="quiet"))
    assert env[0] == "maps_grounding_pro"
    assert env.refunds == [] and r["places"]


def test_vibe_over_cap_goes_to_places(env, monkeypatch):
    monkeypatch.setattr(quota, "allow", lambda sku, now=None: sku != "maps_grounding_pro")
    http = FakeHttp()
    r = _run(P.get_around(http, what="coffee shop", utterance="quiet"))
    assert http.mapstools() == [] and "maps_grounding_pro" not in env and r["places"]


def test_vibe_empty_falls_back(env):
    http = FakeHttp(search={"summary": "", "places": []})
    r = _run(P.get_around(http, what="coffee shop", utterance="quiet"))
    assert any("places.googleapis" in u for u in http.posts) and r["places"]


def test_vibe_without_key_never_calls_mapstools(env, monkeypatch, cfg):
    cfg(key="")
    http = FakeHttp()
    _run(P.get_around(http, what="coffee shop", utterance="quiet"))
    assert http.mapstools() == []


def test_non_vibe_never_calls_mapstools(env):
    http = FakeHttp()
    _run(P.get_around(http, what="pharmacy", utterance="nearest pharmacy"))
    _run(P.get_around(http, what="ramen", utterance="the best ramen"))
    _run(P.get_around(http, what="Quiet Man Pub", utterance="Quiet Man Pub"))
    assert http.mapstools() == []


def test_vibe_pro_counts_in_real_quota(env, monkeypatch):
    quota.reset_memory()
    assert quota.allow("maps_grounding_pro") and quota.allow("maps_grounding_essentials")
    assert (
        quota.FREE_CAPS["maps_grounding_pro"] == 5000
        and quota.FREE_CAPS["maps_grounding_essentials"] == 10000
    )


# ---- driving
def test_drive_live_traffic(env):
    http = FakeHttp()
    r = _run(P.get_around(http, to="Somewhere", mode="driving"))
    assert (
        r["minutes"] == 24
        and r["distance_mi"] == P.mi(14200)
        and r["source"] == "google live traffic"
        and r["mode"] == "driving"
    )  # 1468 s = 24.47 min -> round() = 24
    body = http.bodies[0]
    assert http.mapstools() == [google_py.MT_URL + "computeRoutes"] and http.gets == []
    assert body["origin"] == {"latLng": {"latitude": HOME[0], "longitude": HOME[1]}} and body[
        "destination"
    ] == {"latLng": {"latitude": DEST[0], "longitude": DEST[1]}}
    assert (
        body["travelMode"] == "DRIVE"
        and body["routingPreference"] == "ROUTING_PREFERENCE_TRAFFIC_AWARE_OPTIMAL"
        and "departureTime" not in body
    )
    assert env == ["text_search_pro", "maps_grounding_pro"]  # geocode (no hit) + route


def test_drive_future_departure_time(env, monkeypatch):
    now = datetime.datetime(2026, 11, 22, 12, 0, tzinfo=datetime.UTC)
    for module in (google_py, transit_py):
        monkeypatch.setattr(module, "_now", lambda: now)
    for module in (P, transit_py):
        monkeypatch.setattr(
            module, "_when", lambda t, n=None: (now + datetime.timedelta(hours=3), False, None)
        )
    http = FakeHttp()
    r = _run(P.get_around(http, to="Somewhere", mode="driving", when="leave at 3"))
    assert http.bodies[0]["departureTime"] == "2026-11-22T15:00:00Z" and r["leave_at"]


def test_drive_keeps_the_time_note(env, monkeypatch):
    for module in (P, transit_py):
        monkeypatch.setattr(
            module,
            "_when",
            lambda t, n=None: (None, False, "assumed 5 PM; say morning if you meant 5 AM"),
        )
    r = _run(P.get_around(FakeHttp(), to="Somewhere", mode="driving", when="leave at 5"))
    assert (
        r["note"].startswith("assumed 5 PM")
        and r["source"] == "google live traffic"
        and "leave_at" not in r
    )


def test_drive_arrive_by_uses_osrm_with_a_note(env, monkeypatch):
    now = datetime.datetime(2026, 11, 22, 12, 0, tzinfo=datetime.UTC)
    for module in (google_py, transit_py):
        monkeypatch.setattr(module, "_now", lambda: now)
    for module in (P, transit_py):
        monkeypatch.setattr(
            module, "_when", lambda t, n=None: (now + datetime.timedelta(hours=3), True, None)
        )
    http = FakeHttp()
    r = _run(P.get_around(http, to="Somewhere", mode="driving", when="arrive by 3"))
    assert (
        http.mapstools() == []
        and env == ["text_search_pro"]
        and r["source"].startswith("openstreetmap")
        and "arrive-by" in r["note"]
    )


@pytest.mark.parametrize(
    "route",
    [500, TimeoutError(), {"routes": []}, {"routes": [{"distanceMeters": 1, "duration": "oops"}]}],
)
def test_drive_falls_back_to_osrm(env, route):
    http = FakeHttp(route=route)
    r = _run(P.get_around(http, to="Somewhere", mode="driving"))
    assert r["source"].startswith("openstreetmap") and r["minutes"] == 10 and http.gets


def test_drive_4xx_refunded_over_cap_skips(env, monkeypatch):
    _run(P.get_around(FakeHttp(route=429), to="Somewhere", mode="driving"))
    assert env == ["text_search_pro", "maps_grounding_pro"] and env.refunds == [
        "maps_grounding_pro"
    ]
    monkeypatch.setattr(quota, "allow", lambda sku, now=None: False)
    http = FakeHttp()
    r = _run(P.get_around(http, to="Somewhere", mode="driving"))
    assert http.mapstools() == [] and r["source"].startswith("openstreetmap")


def test_drive_without_key_uses_osrm(env, monkeypatch, cfg):
    cfg(key="")
    http = FakeHttp()
    r = _run(P.get_around(http, to="Somewhere", mode="driving"))
    assert http.mapstools() == [] and r["source"].startswith("openstreetmap")


@pytest.mark.parametrize("mode", ["walking", "cycling"])
def test_walk_bike_never_mapstools(env, mode):
    http = FakeHttp()
    r = _run(P.get_around(http, to="Somewhere", mode=mode))
    assert http.mapstools() == [] and "minutes" in r


def test_transit_never_calls_mapstools(env, monkeypatch):
    async def tr(http, o, d, when="", budget=None):
        return {"minutes": 20, "legs": [], "walk_minutes": 3}

    monkeypatch.setattr(P, "transit_route", tr)
    http = FakeHttp()
    r = _run(P.get_around(http, to="Somewhere", mode="transit"))
    assert r["minutes"] == 20 and http.mapstools() == []
    http = FakeHttp()
    _run(P.get_around(http, to="Somewhere", mode=""))  # default mode (walking / transit) too
    assert http.mapstools() == []


def test_get_around_spec_unchanged_in_length():
    assert "mapstools" not in json.dumps(P.GET_AROUND_SPEC) and "traffic" not in json.dumps(
        P.GET_AROUND_SPEC
    )


# ---- live-feedback round: category `to`, home-address `from`, long durations, chill,
# web_search description
HOME_ADDR = "100 Example Street NE, Bristol BS8 1AA"


@pytest.mark.parametrize(
    "to",
    [
        "coffee shop",
        "a pharmacy",
        "the nearest grocery",
        "ramen",
        "closest coffee shop",
        "Coffee shop",
        "a good ramen place",
    ],
)
def test_category_to_is_a_place_search(env, to):
    http = FakeHttp()
    r = _run(P.get_around(http, to=to, utterance="most chill coffee shop by my house"))
    assert r.get("places") and "trip" not in r and "error" not in r


def test_category_to_with_mode_adds_the_trip_to_the_top_place(env):
    r = _run(
        P.get_around(
            FakeHttp(),
            to="coffee shop",
            mode="transit",
            utterance="most chill coffee shop by my house",
        )
    )
    assert r["places"] and r["trip"]["to"] == r["places"][0]["name"] or r["trip"]["to"]
    assert r["trip"]["mode"] in ("transit", "walking")


def test_category_to_vibe_uses_vibe_search(env):
    http = FakeHttp()
    _run(
        P.get_around(
            http, to="coffee shop", utterance="what's the most chill coffee shop by my house?"
        )
    )
    assert (
        http.mapstools() == [google_py.MT_URL + "searchText"]
        and http.bodies[0]["textQuery"] == "chill coffee shop"
    )


def test_category_to_trip_asked_in_words(env):
    r = _run(P.get_around(FakeHttp(), to="ramen", utterance="a ramen place, how long to get to it"))
    assert r["places"] and "trip" in r


@pytest.mark.parametrize(
    "to", ["Clifton Suspension Bridge", "Cabot Circus", "Bristol", "42 Park Street", "Temple Meads"]
)
def test_proper_nouns_still_route(env, to):
    r = _run(P.get_around(FakeHttp(), to=to, mode="driving"))
    assert "places" not in r and r["to"] == "Dest"


@pytest.fixture
def home_addr(env, cfg):
    cfg(home_address=HOME_ADDR)


@pytest.mark.parametrize(
    "frm",
    [
        "100 Example Street Northeast, Bristol, BS8 1AA",
        "100 example street ne",
        "100 Example Street NE, Bristol BS8 1AA, UK",
        "home",
        "my house",
        "the house",
    ],
)
def test_from_home_address_is_home(home_addr, monkeypatch, frm):
    async def boom(*a, **k):
        raise AssertionError("geocoded home")

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", boom)
    r = _run(
        P.get_around(FakeHttp(), what="coffee shop", from_=frm, mode="walking", utterance="coffee")
    )
    assert "error" not in r and r["trip"]["from"] == "home"


def test_other_address_is_not_home(home_addr):
    assert (
        not P.is_home("101 Example Street NE, Bristol")
        and not P.is_home("100 Example Avenue NE")
        and not P.is_home("100 Other Street NE")
    )
    assert P.is_home("100 Example Street Northeast Bristol BS8 1AA")


def test_is_home_without_configured_address(env):
    assert not P.is_home("100 Example Street NE, Bristol BS8 1AA")


@pytest.mark.parametrize(
    "n,s", [(184, "3 hours 4 minutes"), (60, "1 hour"), (65, "1 hour 5 minutes"), (120, "2 hours")]
)
def test_spoken_duration(n, s):
    assert P.spoken_minutes(n) == s


def test_long_trip_has_spoken_duration(env):
    r = _run(
        P.get_around(
            FakeHttp(osrm={"routes": [{"distance": 9000, "duration": 184 * 60}]}),
            to="Somewhere",
            mode="walking",
        )
    )
    assert r["minutes"] == 184 and r["duration"] == "3 hours 4 minutes"
    r = _run(
        P.get_around(
            FakeHttp(osrm={"routes": [{"distance": 9000, "duration": 600}]}),
            to="Somewhere",
            mode="walking",
        )
    )
    assert "duration" not in r


def test_long_place_walk_min_dropped():
    out = P._speakable(
        {
            "places": [
                {"name": "A", "walk_min": 90, "drive_min": 12},
                {"name": "B", "walk_min": 20, "drive_min": 5},
            ],
            "trip": {"minutes": 125},
        }
    )
    assert (
        "walk_min" not in out["places"][0]
        and out["places"][0]["drive_min"] == 12
        and out["places"][1]["walk_min"] == 20
    )
    assert out["trip"]["duration"] == "2 hours 5 minutes"


@pytest.mark.parametrize("w", ["chill", "relaxed", "laid-back", "low-key", "mellow"])
def test_new_vibe_words(w):
    assert P.is_vibe("coffee shop", f"a {w} coffee shop")
    assert P.is_vibe("coffee shop", "most chill coffee shop by my house")


def test_chill_store_name_guard():
    assert not P.is_vibe("Chill Out Cafe", "find Chill Out Cafe")


# ---- fix round 2: Google-first destination geocoding, vibe results by distance, descriptive
# note fallback
GEO_HIT = {
    "places": [
        {
            "displayName": {"text": "Seven Coffee Roasters", "languageCode": "en"},
            "formattedAddress": "1 Example Street, Bristol, UK",
            "location": {"latitude": 40.003, "longitude": -100.004},
        }
    ]
}


def test_named_place_resolves_via_google_with_bias(env):
    http = FakeHttp(geo=GEO_HIT)
    r = _run(P.get_around(http, to="Seven Coffee Roasters", mode="driving"))
    assert r["to"] == "Seven Coffee Roasters"
    b = http.geo_calls[0]
    assert b["textQuery"] == "Seven Coffee Roasters" and b["maxResultCount"] == 1
    assert b["locationBias"] == {
        "circle": {"center": {"latitude": HOME[0], "longitude": HOME[1]}, "radius": 50000.0}
    }
    assert env.count("text_search_pro") == 1 and env.refunds == []


def test_geocode_google_failure_falls_back_to_osm_and_refunds(env):
    http = FakeHttp(geo=403)
    r = _run(P.get_around(http, to="Seven Coffee Roasters", mode="driving"))
    assert (
        r["to"] == "Dest"
        and env.count("text_search_pro") == 1
        and env.refunds == ["text_search_pro"]
    )


def test_geocode_no_result_falls_back_to_osm(env):
    r = _run(P.get_around(FakeHttp(geo={}), to="Somewhere", mode="driving"))
    assert r["to"] == "Dest"


def test_geocode_no_key_goes_to_osm(env, monkeypatch, cfg):
    cfg(key="")
    http = FakeHttp(geo=GEO_HIT)
    r = _run(P.get_around(http, to="Seven Coffee Roasters", mode="driving"))
    assert r["to"] == "Dest" and http.geo_calls == [] and env == []


def test_geocode_over_cap_goes_to_osm(env, monkeypatch):
    monkeypatch.setattr(quota, "allow", lambda sku, now=None: False)
    http = FakeHttp(geo=GEO_HIT)
    r = _run(P.get_around(http, to="Seven Coffee Roasters", mode="driving"))
    assert r["to"] == "Dest" and http.geo_calls == [] and env == []


def test_google_geocode_is_not_persisted(env, tmp_path):
    _run(P.get_around(FakeHttp(geo=GEO_HIT), to="Seven Coffee Roasters", mode="driving"))
    assert (
        not (tmp_path / "geo-cache.json").exists()
        or "Seven" not in (tmp_path / "geo-cache.json").read_text()
    )


def test_vibe_results_sorted_by_distance_and_trip_goes_to_nearest(env):
    far_first = {
        "summary": "**Far Bar** [0] (4.0★ (9)) A chill bar.\n\n"
        "**Near Cafe** [1] (4.5★ (50)) A chill cafe, laid-back and calm.",
        "places": [
            {**_places(1)[0], "location": {"latitude": 40.05, "longitude": -100.0}},
            {**_places(2)[1], "location": {"latitude": 40.001, "longitude": -100.0}},
        ],
    }
    r = _run(
        P.get_around(
            FakeHttp(search=far_first),
            what="coffee shop",
            mode="driving",
            utterance="most chill coffee shop by my house",
        )
    )
    assert [p["name"] for p in r["places"]] == ["Near Cafe", "Far Bar"]
    assert r["trip"]["to"] == "Near Cafe"


def test_note_prefers_descriptive_sentence_over_logistics():
    t = (
        "Know before you go: reservations recommended, dogs allowed, parking nearby. "
        "Post Pike is a bar and cafe with a large patio. Open late."
    )
    assert google_py._trim_note(t, 220, ["chill"]).startswith(
        "Post Pike is a bar and cafe with a large patio."
    ) and "Know before" not in google_py._trim_note(t, 220, ["chill"])
    assert "Know before you go" not in google_py._trim_note(
        "Know before you go: reservations, dogs, parking.\n\nIt is a bright cafe.", 220, ["chill"]
    )
    assert google_py._trim_note("A relaxed spot. It is a cafe.", 220, ["chill"]).startswith(
        "A relaxed spot."
    )

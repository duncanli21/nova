"""Google Places (New) tiers + monthly free-cap counter, OSM fallback. Fixtures are hand-written
from Google's documented Text Search response shape; no network, no key."""

import asyncio
import datetime
import json
import os
import stat
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

P = quota = None  # the plugin's places and quota modules, loaded for each test by conftest.py
google_py = home_py = osm_py = None  # its google.py, home.py and osm.py, set the same way

FIX = Path(__file__).parent / "fixtures" / "google"
HOME = (40.0, -100.0)  # synthetic, nowhere near a real house
LA = ZoneInfo("America/Los_Angeles")
RATING_FIELDS = ("rating", "userRatingCount", "reviews")


def _run(c):
    return asyncio.run(c)


def fx(name):
    return json.loads((FIX / name).read_text())


def fields(req):
    return req["headers"]["X-Goog-FieldMask"].split(",")


def has_rating(req):
    return any(f.split(".")[1].split(".")[0] in RATING_FIELDS for f in fields(req))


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
    """Google answers `google` (a body, a status int, or an exception); every other POST is an
    Overpass mirror -> one OSM pharmacy"""

    def __init__(self, google=None):
        self.google, self.urls = google, []

    def post(self, url, **kw):
        self.urls.append(url)
        if "googleapis" in url:
            g = self.google
            if isinstance(g, Exception):
                raise g
            if isinstance(g, int):
                return FakeResp(status=g)
            return FakeResp(g)
        return FakeResp(
            {
                "elements": [
                    {
                        "type": "node",
                        "id": 1,
                        "lat": 40.005,
                        "lon": -100.0,
                        "tags": {"name": "OSM Pharmacy", "amenity": "pharmacy"},
                    }
                ]
            }
        )

    def google_calls(self):
        return [u for u in self.urls if "googleapis" in u]


@pytest.fixture(autouse=True)
def _fresh_counter():
    quota.reset_memory()
    yield
    quota.reset_memory()


class Rec(list):
    """record() calls; .refunds = refund() calls"""

    refunds: list


@pytest.fixture
def env(monkeypatch, cfg, tmp_path):
    cfg(home=str(tmp_path), home_lat=str(HOME[0]), home_lon=str(HOME[1]), home_address="")
    cfg(key="test-key-not-real")
    osm_py._geo_cache.clear()
    home_py._home_cache.clear()
    home_py._home_fail.clear()
    osm_py._op_down.clear()
    rec = Rec()
    rec.refunds = []
    monkeypatch.setattr(quota, "record", lambda sku, now=None: rec.append(sku))
    monkeypatch.setattr(quota, "refund", lambda sku, now=None: rec.refunds.append(sku))
    return rec


# ---- masks
def test_cheap_mask_has_no_rating_fields():
    req = google_py.google_search_request("nearest pharmacy", HOME)
    assert not has_rating(req)
    assert not any("OpeningHours" in f for f in fields(req))  # hours are Enterprise-tier too
    assert req["sku"] == "text_search_pro"
    hours = google_py.google_search_request(
        "pharmacy", HOME, open_only=True
    )  # find/hours: hours, still no rating tier fields
    assert any("currentOpeningHours" in f for f in fields(hours)) and not has_rating(hours)


@pytest.mark.parametrize(
    "q",
    [
        "a good ramen place",
        "is Noodle House any good",
        "Noodle House reviews",
        "best tacos",
        "top rated pizza",
        "is it worth it, ramen",
        "recommend a bakery",
    ],
)
def test_quality_question_uses_rating_mask(q):
    assert google_py.is_quality(q)
    quality = google_py.google_search_request(q, HOME, quality=google_py.is_quality(q))
    assert {"places.rating", "places.userRatingCount", "places.reviews"} <= set(fields(quality))
    assert quality["sku"] == "text_search_enterprise_atmosphere"


@pytest.mark.parametrize(
    "q", ["nearest pharmacy", "closest dry cleaner", "the pharmacy that is open", "a ramen place"]
)
def test_plain_questions_are_not_quality(q):
    assert not google_py.is_quality(q)


def test_plain_find_is_pro_and_open_is_enterprise_not_atmosphere():
    assert google_py.google_search_request("closest dry cleaner", HOME)["sku"] == "text_search_pro"
    assert (
        google_py.google_search_request("the pharmacy that is open", HOME)["sku"]
        == "text_search_enterprise"
    )
    assert (
        google_py.google_search_request("pharmacy", HOME, utterance="is the pharmacy open")["sku"]
        == "text_search_enterprise"
    )


def test_the_users_words_decide_the_tier_not_just_what():
    assert google_py.google_search_request("ramen", HOME)["sku"] == "text_search_pro"
    r = google_py.google_search_request(
        "ramen", HOME, quality=google_py.is_quality("ramen", "a good ramen place nearby")
    )
    assert r["sku"] == "text_search_enterprise_atmosphere"


@pytest.mark.parametrize(
    "what,utt",
    [
        ("Best Buy", "where is the Best Buy"),
        ("Top Pot Doughnuts", "closest Top Pot"),
        ("Open Books", "is Open Books close by"),
        ("Best Buy", ""),
    ],
)
def test_store_names_do_not_trigger_tiers(what, utt):
    assert not google_py.is_quality(what, utt) and not google_py.is_hours(what, utt)
    assert google_py.google_search_request(what, HOME, utterance=utt)["sku"] == "text_search_pro"
    assert (
        google_py.is_quality("Best Buy", "what is the best place to buy a laptop") is True
    )  # a real 'best' next to the name still counts


def test_find_places_uses_utterance(env):
    http = FakeHttp(fx("text_search_quality.json"))
    r = _run(P.find_places(http, "ramen", utterance="a good ramen place nearby"))
    assert env == ["text_search_enterprise_atmosphere"] and r["places"][0]["rating"] == 4.6


def test_parse_rating_and_one_short_snippet_only_for_quality():
    r = fx("text_search_quality.json")
    q = google_py.google_parse(r, HOME, quality=True)
    assert q[0]["name"] == "Noodle House" and q[0]["rating"] == 4.6 and q[0]["reviews"] == 812
    assert 0 < len(q[0]["review"]) <= 120 and "review" not in q[1]
    assert q[0]["review"].startswith("Sam R.: Rich broth")  # Google's author attribution
    plain = google_py.google_parse(r, HOME)
    assert all("review" not in p for p in plain)
    cheap = google_py.google_parse(fx("text_search_find.json"), HOME)
    assert [p["name"] for p in cheap] == ["Corner Pharmacy", "Far Drugs"] and all(
        "rating" not in p for p in cheap
    )


# ---- end to end through find_places
def test_cheap_question_hits_google_pro_and_records_it(env):
    http = FakeHttp(fx("text_search_find.json"))
    r = _run(P.find_places(http, "nearest pharmacy"))
    assert (
        r["source"] == "google"
        and r["places"][0]["name"] == "Corner Pharmacy"
        and env == ["text_search_pro"]
    )


def test_quality_question_records_atmosphere_and_returns_rating(env):
    http = FakeHttp(fx("text_search_quality.json"))
    r = _run(P.find_places(http, "a good ramen place"))
    assert (
        r["places"][0]["rating"] == 4.6
        and r["places"][0]["review"]
        and env == ["text_search_enterprise_atmosphere"]
    )


def test_stop_at_90_percent(env, monkeypatch, tmp_path):
    cap = quota.FREE_CAPS["text_search_pro"]
    now = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=LA)
    p = quota._path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps({"month": "2026-11", "counts": {"text_search_pro": int(cap * 0.9) - 1}})
    )
    assert quota.allow("text_search_pro", now)
    p.write_text(json.dumps({"month": "2026-11", "counts": {"text_search_pro": int(cap * 0.9)}}))
    assert not quota.allow("text_search_pro", now)
    http = FakeHttp(fx("text_search_find.json"))
    monkeypatch.setattr(quota, "allow", lambda sku, now=None: False)
    r = _run(P.find_places(http, "nearest pharmacy"))
    assert (
        http.google_calls() == []
        and r["source"].startswith("openstreetmap")
        and r["places"][0]["name"] == "OSM Pharmacy"
    )


def test_quality_degrades_to_rating_without_reviews_then_osm(env, monkeypatch):
    http = FakeHttp(fx("text_search_quality.json"))
    monkeypatch.setattr(
        quota, "allow", lambda sku, now=None: sku != "text_search_enterprise_atmosphere"
    )
    r = _run(P.find_places(http, "a good ramen place"))
    assert (
        env == ["text_search_enterprise"]
        and r["places"][0]["rating"] == 4.6
        and "review" not in r["places"][0]
    )


def _assert_osm_silent(r):
    assert r["places"][0]["name"] == "OSM Pharmacy" and r["source"].startswith("openstreetmap")
    assert (
        "error" not in r and "google" not in json.dumps(r).lower()
    )  # nothing spoken about the failure


@pytest.mark.parametrize("g", [403, 429, 500, 503])
def test_http_errors_are_counted_before_and_refunded(env, g):
    r = _run(P.find_places(FakeHttp(g), "nearest pharmacy"))
    # reserved, then given back: Google did not bill it
    assert env == ["text_search_pro"] and env.refunds == ["text_search_pro"]
    _assert_osm_silent(r)


@pytest.mark.parametrize("g", [TimeoutError("slow"), TimeoutError(), ConnectionResetError("reset")])
def test_timeouts_stay_counted(env, g):
    r = _run(P.find_places(FakeHttp(g), "nearest pharmacy"))
    assert env == ["text_search_pro"] and env.refunds == []  # Google may have billed it
    _assert_osm_silent(r)


def test_unreadable_reply_stays_counted(env):
    class Bad(FakeHttp):
        def post(self, url, **kw):
            if "googleapis" in url:
                r = FakeResp()
                r.json = lambda: (_ for _ in ()).throw(ValueError("not json"))
                return r
            return super().post(url, **kw)

    r = _run(P.find_places(Bad(), "nearest pharmacy"))
    assert env == ["text_search_pro"] and env.refunds == []
    _assert_osm_silent(r)


def test_real_counter_nets_out_http_errors_but_not_timeouts(monkeypatch, cfg, tmp_path):
    cfg(home=str(tmp_path), home_lat=str(HOME[0]), home_lon=str(HOME[1]), home_address="")
    cfg(key="test-key-not-real")
    osm_py._geo_cache.clear()
    home_py._home_cache.clear()
    osm_py._op_down.clear()
    _run(P.find_places(FakeHttp(503), "nearest pharmacy"))
    assert quota.used("text_search_pro") == 0
    _run(P.find_places(FakeHttp(TimeoutError()), "nearest pharmacy"))
    assert quota.used("text_search_pro") == 1
    _run(P.find_places(FakeHttp(fx("text_search_find.json")), "nearest pharmacy"))
    assert quota.used("text_search_pro") == 2


def test_no_google_routes_calls_ever(env, monkeypatch):
    async def geo(http, text, bias=None, budget=None):
        return (40.01, -100.0, text)

    for module in (P, google_py, home_py):
        monkeypatch.setattr(module, "geocode", geo)

    class Spy(FakeHttp):
        def get(self, url, **kw):
            self.urls.append(url)
            if "transit" in url or "/plan" in url:
                return FakeResp({"itineraries": []})
            return FakeResp({"routes": [{"distance": 5000, "duration": 600}]})

    osm_py._geo_cache["x"] = None
    for mode in ("driving", "walking", "cycling", "transit"):
        http = Spy()
        _run(P.get_around(http, to="Somewhere", mode=mode))
        _run(P.travel_time(http, to="Somewhere", mode=mode))
        assert http.urls, mode
    assert not [
        u for u in http.urls if "googleapis" in u and "searchText" not in u
    ]  # only the Places destination lookup, never a routes API
    assert not hasattr(P, "google_route_request")


def test_no_key_uses_osm(env, monkeypatch, cfg):
    cfg(key="")
    http = FakeHttp(fx("text_search_find.json"))
    r = _run(P.find_places(http, "nearest pharmacy"))
    assert http.google_calls() == [] and env == [] and r["source"].startswith("openstreetmap")


def test_get_around_places_still_capped_at_three_with_google(env):
    body = fx("text_search_quality.json")
    body["places"] = body["places"] * 3
    r = _run(P.get_around(FakeHttp(body), what="a good ramen place"))
    assert len(r["places"]) == 3


# ---- quota module
def test_month_rollover_la_time(tmp_path, cfg):
    cfg(home=str(tmp_path))
    end = datetime.datetime(2026, 11, 30, 23, 59, tzinfo=LA)
    for _ in range(3):
        quota.record("text_search_enterprise", end)
    assert quota.used("text_search_enterprise", end) == 3
    # 00:30 UTC on Dec 1 is still Nov 30 in Los Angeles: same month
    still = datetime.datetime(2026, 12, 1, 0, 30, tzinfo=datetime.UTC)
    assert quota.used("text_search_enterprise", still) == 3
    # 08:30 UTC on Dec 1 is 00:30 PST Dec 1: a new month, counter starts at zero
    new = datetime.datetime(2026, 12, 1, 8, 30, tzinfo=datetime.UTC)
    assert quota.used("text_search_enterprise", new) == 0
    quota.record("text_search_enterprise", new)
    assert json.loads(quota._path().read_text()) == {
        "month": "2026-12",
        "counts": {"text_search_enterprise": 1},
    }


def test_counter_file_is_private_atomic_and_robust(tmp_path, cfg):
    cfg(home=str(tmp_path))
    quota.record("text_search_pro")
    p = quota._path()
    assert p == tmp_path / "google-quota.json" and stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert not list(tmp_path.glob("*.tmp"))
    p.write_text("not json")
    assert not quota.allow(
        "text_search_pro"
    )  # a corrupt file fails closed (Google off), never raises
    assert not quota.allow("no_such_sku")


def test_caps_are_the_verified_free_tiers():
    assert quota.FREE_CAPS == {
        "text_search_pro": 5000,
        "text_search_enterprise": 1000,
        "text_search_enterprise_atmosphere": 1000,
        "maps_grounding_essentials": 10000,
        "maps_grounding_pro": 5000,
    }
    assert quota.STOP_FRACTION == 0.9


def test_corrupt_file_blocks_google_for_the_month(env, monkeypatch, tmp_path):
    p = quota._path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json")
    assert not quota.allow("text_search_pro")
    http = FakeHttp(fx("text_search_find.json"))
    r = _run(P.find_places(http, "nearest pharmacy"))
    assert http.google_calls() == [] and r["source"].startswith("openstreetmap")
    assert p.read_text() == "{not json"  # kept for a human to look at
    # a corrupt file left from an earlier month is moot
    quota.reset_memory()
    old = datetime.datetime(2026, 10, 5, tzinfo=LA).timestamp()
    os.utime(p, (old, old))
    assert quota.allow("text_search_pro", datetime.datetime(2026, 11, 22, tzinfo=LA))


def test_corrupt_file_with_real_quota_blocks_the_call(monkeypatch, cfg, tmp_path):
    cfg(home=str(tmp_path), home_lat=str(HOME[0]), home_lon=str(HOME[1]), home_address="")
    cfg(key="test-key-not-real")
    osm_py._geo_cache.clear()
    home_py._home_cache.clear()
    osm_py._op_down.clear()
    (tmp_path / "google-quota.json").write_text("")  # a zero-length file (power loss)
    http = FakeHttp(fx("text_search_find.json"))
    r = _run(P.find_places(http, "nearest pharmacy"))
    assert http.google_calls() == [] and r["source"].startswith("openstreetmap")


def test_missing_file_is_zero_and_unreadable_dir_write_failure_keeps_memory(
    monkeypatch, cfg, tmp_path
):
    cfg(home=str(tmp_path / "nodir"))
    assert quota.used("text_search_enterprise") == 0 and quota.allow("text_search_enterprise")

    def boom(*a, **k):
        raise OSError("read-only file system")

    monkeypatch.setattr(os, "replace", boom)  # every write fails
    monkeypatch.setitem(quota.FREE_CAPS, "text_search_enterprise", 10)
    for _ in range(9):
        quota.record("text_search_enterprise")
    assert not (tmp_path / "nodir" / "google-quota.json").exists()
    assert quota.used("text_search_enterprise") == 9 and not quota.allow(
        "text_search_enterprise"
    )  # memory still enforces
    assert not quota.allow(
        "text_search_pro"
    )  # a counter write that failed blocks Google for the month


def test_file_and_memory_the_larger_wins(cfg, tmp_path):
    cfg(home=str(tmp_path))
    now = datetime.datetime(2026, 11, 10, tzinfo=LA)
    quota.record("text_search_pro", now)
    quota.record("text_search_pro", now)
    quota._path().write_text(json.dumps({"month": "2026-11", "counts": {"text_search_pro": 7}}))
    assert quota.used("text_search_pro", now) == 7
    quota._path().write_text(json.dumps({"month": "2026-11", "counts": {"text_search_pro": 1}}))
    assert quota.used("text_search_pro", now) == 2  # someone zeroed the file: memory still holds


def test_close_by_is_not_an_hours_question():
    assert not google_py.is_hours("a pharmacy close by")


def test_a_capitalised_what_never_deletes_a_real_quality_word():
    assert google_py.is_quality(
        "Best Ramen", "where is the best ramen near me"
    )  # lower-case utterance is left intact
    assert not google_py.is_quality(
        "Best Buy", "where is the Best Buy"
    )  # the same name with the same capitals is a store
    assert google_py.is_quality("Best Buy", "what is the best place to buy a laptop")


# ---- final-review fixes
def test_failed_counter_write_blocks_google_for_the_month(monkeypatch):
    import os

    now = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=LA)
    assert quota.allow("text_search_pro", now)
    monkeypatch.setattr(os, "replace", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    quota.record("text_search_pro", now)
    assert not quota.allow("text_search_pro", now) and not quota.allow(
        "text_search_enterprise", now
    )
    quota.reset_memory()
    assert quota.allow("text_search_pro", now)


def test_unwritable_counter_file_blocks_after_restart(tmp_path):
    import os

    now = datetime.datetime(2026, 11, 10, 12, 0, tzinfo=LA)
    p = quota._path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"month": "2026-11", "counts": {}}))
    os.chmod(p, 0o400)
    try:
        quota.reset_memory()
        assert not quota.allow("text_search_pro", now)
    finally:
        os.chmod(p, 0o600)


def test_quality_questions_rank_by_rating_then_distance():
    resp = {
        "places": [
            {
                "displayName": {"text": "Near"},
                "location": {"latitude": HOME[0] + 0.001, "longitude": HOME[1]},
                "rating": 3.9,
            },
            {
                "displayName": {"text": "Far"},
                "location": {"latitude": HOME[0] + 0.02, "longitude": HOME[1]},
                "rating": 4.8,
            },
        ]
    }
    assert [q["name"] for q in google_py.google_parse(resp, HOME)] == ["Near", "Far"]
    assert [q["name"] for q in google_py.google_parse(resp, HOME, by_rating=True)] == [
        "Far",
        "Near",
    ]
    assert "rankPreference" not in google_py.google_search_request("best ramen", HOME)["json"]
    assert "rankPreference" not in google_py.google_search_request("nearest pharmacy", HOME)["json"]


def test_masks_drop_primary_type():
    assert all("primaryTypeDisplayName" not in m for m in google_py.GOOGLE_FIELDS.values())


# ---- relevance + primaryType (shapes taken from live Google results, synthetic coordinates)
def _res(rows):
    """rows: (miles, primaryType, name, rating) in Google's order"""
    return {
        "places": [
            {
                "displayName": {"text": n},
                "primaryType": t,
                "rating": r,
                "location": {"latitude": HOME[0] + mi_ / 69.0, "longitude": HOME[1]},
            }
            for mi_, t, n, r in rows
        ]
    }


RAMEN = _res(
    [
        (0.7, "ramen_restaurant", "Santouka", 4.3),
        (2.4, "ramen_restaurant", "Kizuki", 4.6),
        (1.2, "japanese_restaurant", "Akebono", 4.4),
        (0.6, "restaurant", "Slurp Station", 4.9),
        (2.41, "ramen_restaurant", "KAYAVA", 4.5),
        (0.4, "japanese_restaurant", "Sumo Sushi Grill Ramen", 4.7),
        (0.6, "japanese_restaurant", "U:Don", 4.8),
        (3.5, "ramen_restaurant", "Arashi", 4.2),
    ]
)
PHARM = _res([(m, "pharmacy", f"P{m}", 4.0) for m in (1.5, 1.2, 0.7, 0.9, 3.5, 1.4, 4.5, 1.7)])


def names(r):
    return [q["name"] for q in r]


def test_ramen_closest_keeps_only_ramen_type_by_distance():
    assert names(google_py.google_parse(RAMEN, HOME)) == ["Santouka", "Kizuki", "KAYAVA", "Arashi"]


def test_ramen_quality_keeps_only_ramen_type_by_rating():
    assert names(google_py.google_parse(RAMEN, HOME, by_rating=True)) == [
        "Kizuki",
        "KAYAVA",
        "Santouka",
        "Arashi",
    ]


def test_pharmacy_closest_by_distance():
    assert names(google_py.google_parse(PHARM, HOME))[:3] == ["P0.7", "P0.9", "P1.2"]


def test_generic_top_type_keeps_googles_top_five_by_distance():
    r = _res(
        [
            (3.0, "restaurant", "A", 4),
            (0.5, "restaurant", "B", 4),
            (2.0, "japanese_restaurant", "C", 4),
            (1.0, "restaurant", "D", 4),
            (4.0, "food", "E", 4),
            (0.1, "cafe", "F", 4),
            (0.2, "restaurant", "G", 4),
        ]
    )
    assert names(google_py.google_parse(r, HOME)) == ["B", "D", "C", "A", "E"]


def test_lone_specific_top_type_falls_back_to_top_five():
    r = _res([(3.0, "ramen_restaurant", "A", 4), (0.5, "restaurant", "B", 4)])
    assert names(google_py.google_parse(r, HOME)) == ["B", "A"]


def test_cafe_is_specific():
    r = _res([(3.0, "cafe", "A", 4), (1.0, "cafe", "B", 4), (0.5, "bakery", "C", 4)])
    assert names(google_py.google_parse(r, HOME)) == ["B", "A"]


def test_primary_type_not_in_output_and_in_every_mask():
    assert all("primaryType" not in q for q in google_py.google_parse(RAMEN, HOME))
    assert all("places.primaryType" in m.split(",") for m in google_py.GOOGLE_FIELDS.values())
    for kw in ({}, {"quality": True}, {"open_only": True}):
        assert (
            "rankPreference"
            not in google_py.google_search_request("ramen", HOME, closest=True, **kw)["json"]
        )


def test_primary_type_stays_in_pro_sku():
    assert google_py.google_search_request("ramen", HOME)["sku"] == "text_search_pro"

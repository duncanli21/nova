"""places_tool (request building / parsing on a recorded fake Google response, OSM parsing,
opening_hours)."""

import datetime
import zoneinfo

P = None  # the plugin's places module, loaded for each test by conftest.py
google_py = osm_py = None  # its google.py and osm.py, set the same way

HOME = (51.46, -2.59)
FAKE_GOOGLE = {
    "places": [
        {
            "displayName": {"text": "Far Pub"},
            "formattedAddress": "9 Far Street, Bristol",
            "location": {"latitude": 51.48, "longitude": -2.59},
            "rating": 4.1,
            "userRatingCount": 80,
            "currentOpeningHours": {"openNow": False},
        },
        {
            "displayName": {"text": "Near Bar"},
            "formattedAddress": "1 Near Avenue, Bristol",
            "location": {"latitude": 51.461, "longitude": -2.59},
            "rating": 4.6,
            "userRatingCount": 200,
            "currentOpeningHours": {"openNow": True},
            "primaryTypeDisplayName": {"text": "Bar"},
        },
    ]
}


def test_google_request_and_parse():
    r = google_py.google_search_request("bar", HOME, open_only=True)
    assert (
        "rankPreference" not in r["json"]
        and r["json"]["openNow"]
        and "places.currentOpeningHours.openNow" in r["headers"]["X-Goog-FieldMask"]
        and "places.rating" not in r["headers"]["X-Goog-FieldMask"]
    )  # hours tier, not the rating tier
    out = google_py.google_parse(FAKE_GOOGLE, HOME)
    assert (
        [p["name"] for p in out] == ["Near Bar", "Far Pub"]
        and out[0]["open_now"] is True
        and out[0]["rating"] == 4.6
    )


def test_osm_filters_and_parse():
    assert "hairdresser" in P.osm_filters("find somewhere to get a haircut")[0]
    assert "dry_cleaning" in P.osm_filters("dry cleaner")[0]
    assert "pub" in P.osm_filters("beer")[0] and "name" in P.osm_filters("axe throwing")[0]
    els = [
        {"lat": 51.461, "lon": -2.59, "tags": {"name": "A", "opening_hours": "Mo-Su 00:00-23:59"}},
        {
            "center": {"lat": 51.47, "lon": -2.59},
            "tags": {"name": "B", "addr:housenumber": "5", "addr:street": "Park Street"},
        },
        {"lat": 1, "lon": 1, "tags": {}},
    ]
    out = P.parse_overpass(
        els,
        HOME,
        datetime.datetime(2026, 11, 21, 12, 0, tzinfo=zoneinfo.ZoneInfo("America/Los_Angeles")),
    )
    assert (
        [p["name"] for p in out] == ["A", "B"]
        and out[0]["open_now"] is True
        and "open_now" not in out[1]
        and out[1]["address"] == "5 Park Street"
    )


def test_open_now():
    sat = datetime.datetime(2026, 11, 21, 23, 30)  # Saturday
    assert osm_py.open_now("Mo-Fr 09:00-17:00", sat) is False
    assert (
        osm_py.open_now("Mo-Fr 09:00-17:00; Sa 10:00-14:00", datetime.datetime(2026, 11, 21, 11, 0))
        is True
    )
    assert osm_py.open_now("Sa 17:00-02:00", sat) is True
    assert osm_py.open_now("Fr 17:00-02:00", datetime.datetime(2026, 11, 21, 1, 0)) is True
    assert (
        osm_py.open_now("24/7") is True
        and osm_py.open_now("Mo-Su 08:00-20:00; PH off", sat) is None
        and osm_py.open_now("") is None
    )

"""places_tool fallbacks: geocode relaxation, Nominatim retry -> Photon, Overpass down -> Photon
POIs (no network)."""

import asyncio

P = None  # the plugin's places module, loaded for each test by conftest.py
home_py = osm_py = None  # its home.py and osm.py, set the same way

HOME = (51.4545, -2.5879)


def test_geocode_variants_relax_bad_address():
    v = [q for q, _ in osm_py.geocode_variants("166 Harbour Street Bristol BS1 4RN")]
    assert v == [
        "166 Harbour Street Bristol BS1 4RN",
        "Harbour Street Bristol BS1 4RN",
        "Bristol BS1 4RN",
    ]
    assert osm_py.geocode_variants("downtown Bristol") == [("downtown Bristol", False)]


def test_geocode_variants_relax_a_numbered_postcode():
    v = [q for q, _ in osm_py.geocode_variants("166 Example Street, Exampletown 12345")]
    assert v == [
        "166 Example Street, Exampletown 12345",
        "Example Street, Exampletown 12345",
        "Exampletown 12345",
        "Exampletown",
        "12345, USA",
    ]


def test_street_words():
    assert osm_py._street_words("166 Harbour Street Bristol") == {"harbour"}
    assert osm_py._street_words("2004 SW Jefferson St, Portland") == {"jefferson"}
    assert osm_py._street_words("Clifton Suspension Bridge") == set()


def _run(c):
    return asyncio.run(c)


def test_geocode_nominatim_timeout_then_photon(monkeypatch):
    osm_py._geo_cache.clear()
    calls = []

    async def nom(http, q, bias, timeout=5):
        calls.append(("nom", q))
        raise TimeoutError()

    async def pho(http, q, bias, timeout=5):
        calls.append(("pho", q))
        return [(51.4549, -2.6279, "Clifton Suspension Bridge")]

    monkeypatch.setattr(osm_py, "_nominatim_geocode", nom)
    for module in (home_py, osm_py):
        monkeypatch.setattr(module, "_photon_geocode", pho)
    assert _run(P.geocode(None, "Clifton Suspension Bridge", HOME)) == (
        51.4549,
        -2.6279,
        "Clifton Suspension Bridge",
    )
    assert calls == [
        ("nom", "Clifton Suspension Bridge"),
        ("nom", "Clifton Suspension Bridge"),
        ("pho", "Clifton Suspension Bridge"),
    ]


def test_geocode_unknown_street_falls_back_to_city_approximate(monkeypatch):
    osm_py._geo_cache.clear()

    async def nom(http, q, bias, timeout=5):
        return [(51.4545, -2.5879, "Bristol")] if q == "Bristol BS1 4RN" else []

    async def pho(http, q, bias, timeout=5):
        raise AssertionError("nominatim answered; photon must not be used")

    monkeypatch.setattr(osm_py, "_nominatim_geocode", nom)
    for module in (home_py, osm_py):
        monkeypatch.setattr(module, "_photon_geocode", pho)
    assert _run(P.geocode(None, "166 Harbour Street Bristol BS1 4RN", HOME)) == (
        51.4545,
        -2.5879,
        "Bristol",
        "approximate",
    )


def test_geocode_all_down_raises(monkeypatch):
    osm_py._geo_cache.clear()

    async def bad(http, q, bias, timeout=5):
        raise TimeoutError()

    monkeypatch.setattr(osm_py, "_nominatim_geocode", bad)
    for module in (home_py, osm_py):
        monkeypatch.setattr(module, "_photon_geocode", bad)
    try:
        _run(P.geocode(None, "Somewhere", HOME, P._budget(3)))
    except RuntimeError as e:
        assert "unreachable" in str(e)
    else:
        raise AssertionError("expected RuntimeError")


def test_find_places_overpass_down_uses_photon(monkeypatch, cfg):
    osm_py._geo_cache.clear()
    cfg(home_lat=str(HOME[0]), home_lon=str(HOME[1]))
    home_py._home_cache.clear()
    cfg(key="", slots={})  # no Google key, no home_position slot

    async def op(*a, **k):
        raise RuntimeError("overpass unavailable (TimeoutError)")

    seen = {"tags": []}

    async def photon(http, params, timeout=5):
        seen["tags"] += [v for k, v in params if k == "osm_tag"]
        if dict(params)["osm_tag"] != "shop:pastry":
            return []
        return [
            {
                "properties": {
                    "name": "Hart's Bakery",
                    "housenumber": "10",
                    "street": "Temple Street",
                },
                "geometry": {"coordinates": [-2.5813, 51.4490]},
            },
            {
                "properties": {"name": "Far Away Bakery"},
                "geometry": {"coordinates": [-2.50, 51.60]},
            },
        ]

    monkeypatch.setattr(P, "overpass", op)
    monkeypatch.setattr(osm_py, "_photon", photon)
    r = _run(P.find_places(None, "pastry shop", ""))
    assert r["source"].startswith("openstreetmap (photon") and [p["name"] for p in r["places"]] == [
        "Hart's Bakery"
    ]
    assert "shop:pastry" in seen["tags"] and "shop:bakery" in seen["tags"]

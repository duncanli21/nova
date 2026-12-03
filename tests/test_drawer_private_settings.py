"""The drawer's tool events hide every plugin setting whose key says it is private (a latitude, a
longitude, an address, a token...), wherever its value shows up in the text of an event."""

import asyncio
import json

import pytest
from speakrail.harness import drawer

LAT, LON = "40.01234", "-100.05678"  # invented, nowhere near a real house
ADDRESS = "100 Example Street"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """a temp home read for the plugin settings, with no nova.toml yet"""
    monkeypatch.setenv("NOVA_HOME", str(tmp_path))
    monkeypatch.setattr(drawer, "_last_private", [])
    drawer._tools.clear()
    yield tmp_path
    drawer._tools.clear()


def shown(event: dict) -> str:
    drawer.observe({"type": "tool", "name": "get_around", "ms": 3, **event})
    return json.dumps(list(drawer._tools)[-1])


def test_a_configured_latitude_in_a_tool_event_is_hidden(home):
    (home / "nova.toml").write_text(
        f'[plugins.places]\nhome_lat = "{LAT}"\nhome_lon = "{LON}"\n', encoding="utf-8"
    )
    text = shown(
        {"args": {"q": f"near {LAT}"}, "result": {"note": f"from {LAT},{LON} to the park"}}
    )
    assert LAT not in text and LON not in text
    assert "[hidden]" in text and "the park" in text


def test_a_value_set_through_a_variable_is_hidden(home, monkeypatch):
    monkeypatch.setenv("NOVA_PLUGIN_PLACES_HOME_ADDRESS", ADDRESS)
    text = shown({"args": {"to": f"{ADDRESS}, Bristol"}, "result": {"ok": True}})
    assert ADDRESS not in text and "[hidden]" in text and "Bristol" in text


def test_with_no_such_setting_nothing_raises_and_nothing_is_hidden(home):
    text = shown({"args": {"what": "ramen"}, "result": {"places": [{"name": "Ramen 47"}]}})
    assert "[hidden]" not in text and "Ramen 47" in text


def test_a_setting_that_is_not_private_is_shown(home):
    (home / "nova.toml").write_text('[plugins.places]\ntransitous_url = "ramen"\n')
    assert "ramen" in shown({"args": {"what": "ramen"}, "result": {"ok": True}})


def shown_texts(event: dict) -> str:
    """the args and result as the drawer shows them, without the timestamp and duration"""
    entry = json.loads(shown(event))
    return entry["args"] + entry["result"]


def test_a_very_short_value_is_hidden_where_it_stands_as_a_number(home):
    (home / "nova.toml").write_text('[plugins.places]\nhome_lat = "47"\nhome_lon = "-1"\n')
    text = shown_texts({"args": {"q": "near 47"}, "result": {"from": "47.6,-1.2", "to": "47, -1"}})
    assert "47" not in text and "-1" not in text
    assert text.count("[hidden]") == 5 and "[hidden].6,[hidden].2" in text


def test_a_very_short_value_does_not_blank_other_numbers_or_words(home):
    (home / "nova.toml").write_text('[plugins.places]\nhome_lat = "47"\nhome_lon = "4"\n')
    ordinary = "1470 m on route B47 or 0.47 km, a4 sheet, 2-47x, 147.5"
    text = shown_texts({"args": {"what": ordinary}, "result": {"ok": True}})
    assert ordinary in text and "[hidden]" not in text


def test_an_unreadable_nova_toml_hides_nothing_and_never_raises(home):
    (home / "nova.toml").write_text("[plugins.places\n")
    assert "ramen" in shown({"args": {"what": "ramen"}, "result": {"ok": True}})


def test_a_nova_toml_that_stops_reading_mid_run_still_hides_what_it_last_named(home):
    (home / "nova.toml").write_text(f'[plugins.places]\nhome_lat = "{LAT}"\n', encoding="utf-8")
    assert LAT not in shown({"args": {"q": f"near {LAT}"}, "result": {"ok": True}})
    (home / "nova.toml").write_text(f'[plugins.places\nhome_lat = "{LAT}"\n', encoding="utf-8")
    text = shown({"args": {"q": f"near {LAT}"}, "result": {"ok": True}})
    assert LAT not in text and "[hidden]" in text


def test_a_nova_toml_that_stops_reading_after_start_up_still_hides_what_start_up_saw(
    home, monkeypatch, request
):
    from types import SimpleNamespace

    from speakrail import plugins
    from speakrail.harness import server

    request.addfinalizer(lambda: plugins.activate(plugins.Registry()))
    # the old hand-off flags as parsed when none is given: the start-up notice reads them
    flags = {"claude": False, "claude_model": None, "claude_mode": None, "claude_cwd": None}
    flags["frontier"] = None
    monkeypatch.setattr(server, "ARGS", SimpleNamespace(stub=True, host="h", port=0, **flags))
    (home / "nova.toml").write_text(f'[plugins.places]\nhome_lat = "{LAT}"\n', encoding="utf-8")
    asyncio.run(server.on_startup(None))
    (home / "nova.toml").write_text(f'[plugins.places\nhome_lat = "{LAT}"\n', encoding="utf-8")
    text = shown({"args": {"q": f"near {LAT}"}, "result": {"ok": True}})
    assert LAT not in text and "[hidden]" in text

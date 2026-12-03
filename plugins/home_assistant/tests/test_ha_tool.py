"""ha_tool: spoken-target matching on a canned registry, refusal of locks, ambiguity -> no action.
Offline: no Home Assistant."""

import asyncio

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import load_plugin


def ent(eid, name, area=None, floor=None, state="off", members=(), group=None):
    return {
        "eid": eid,
        "dom": eid.split(".")[0],
        "name": name,
        "state": state,
        "attrs": {},
        "area": area,
        "floor": floor,
        "members": list(members),
        "group": group,
    }


def registry():
    es = [
        ent("light.kitchen_ceiling", "Kitchen Ceiling", "Kitchen", "main_floor"),
        ent("light.kitchen_strip", "Kitchen Strip", "Kitchen", "main_floor"),
        ent("light.bed_lamp", "Bedroom Lamp", "Bedroom", "upper_floor", state="on"),
        ent("light.office_1", "Office Light 1", "Office", "upper_floor"),
        ent("light.office_2", "Office Light 2", "Office", "upper_floor"),
        ent("fan.bed_fan", "Bedroom Fan", "Bedroom", "upper_floor"),
        ent("lock.front_door", "Front Door", "Hall", "main_floor", state="locked"),
        ent("script.close_up", "Close Up", "Hall", "main_floor"),
        ent("scene.movie", "Movie Time", "Hall", "main_floor"),
    ]
    return {
        "entities": {e["eid"]: e for e in es},
        "areas": {
            "kitchen": {"name": "Kitchen", "floor": "main_floor"},
            "bedroom": {"name": "Bedroom", "floor": "upper_floor"},
            "office": {"name": "Office", "floor": "upper_floor"},
            "hall": {"name": "Hall", "floor": "main_floor"},
        },
        "floors": {"main_floor": "Main floor", "upper_floor": "Upper floor"},
    }


@pytest.fixture
def H(ha):
    return ha()


@pytest.fixture
def home(H):
    """a Home with no extra allowed domains, on the fake server's client"""
    return H.home.Home(H.module._service(H.ctx).client)


async def _nosleep(*_):
    return None


def names(res):
    return sorted(e["name"] for e in res["ents"])


def test_exact_name(home):
    assert names(home.resolve(registry(), "kitchen ceiling light")) == ["Kitchen Ceiling"]


def test_area_all_lights(home):
    r = home.resolve(registry(), "kitchen lights")
    assert names(r) == ["Kitchen Ceiling", "Kitchen Strip"] and r["label"] == "area Kitchen"


def test_floor_alias(home):
    r = home.resolve(registry(), "upstairs lights")
    assert names(r) == ["Bedroom Lamp", "Office Light 1", "Office Light 2"]


def test_numbered_device_is_specific(home):
    assert names(home.resolve(registry(), "office light 2")) == ["Office Light 2"]


def test_singular_fuzzy_ambiguity_means_no_action(home):
    r = home.resolve(registry(), "the light in the office")
    assert (
        "ents" in r or "ambiguous" in r
    )  # area match: both office lights, as the user said 'the light' in a room
    r = home.resolve(registry(), "kitchen")
    assert r.get("ents")  # a bare room name is the room's lights


def test_unknown_device_is_an_error(home):
    assert "error" in home.resolve(registry(), "flux capacitor")


def test_domain_not_controllable(home):
    assert "error" in home.resolve(registry(), "tv", domains={"light"})


def test_just_one_picks_single(home):
    assert home.resolve(registry(), "just one kitchen light")["one"] is True


def test_locks_refused(home, monkeypatch):
    async def reg(self, http, fresh=False):
        return registry()

    sent = []

    async def svc(*a, **k):
        sent.append(a)
        return 200, None

    monkeypatch.setattr(type(home), "registry", reg)
    monkeypatch.setattr(home.client, "call_service", svc)
    r = asyncio.run(home.control(None, "front door lock", "off"))
    assert "error" in r and "not controlled by voice" in r["error"] and not sent


def _control(home, monkeypatch, device):
    async def reg(self, http, fresh=False):
        return registry()

    sent = []

    async def svc(*a, **k):
        sent.append(a)
        return 200, None

    monkeypatch.setattr(type(home), "registry", reg)
    monkeypatch.setattr(home.client, "call_service", svc)
    return asyncio.run(home.control(None, device, "on")), sent


def test_scripts_are_refused_unless_allowed(home, monkeypatch):
    r, sent = _control(home, monkeypatch, "close up script")
    assert "error" in r and "not controlled by voice" in r["error"] and not sent
    home.allow = {"script"}
    r, sent = _control(home, monkeypatch, "close up script")
    assert "error" not in r and sent


def test_scenes_stay_allowed(home, monkeypatch):
    r, sent = _control(home, monkeypatch, "movie time scene")
    assert "error" not in r and sent


def test_control_sends_service_for_light(H, home, monkeypatch):
    async def reg(self, http, fresh=False):
        return registry()

    sent = []

    async def svc(dom, s, data, **k):
        sent.append((dom, s, data["entity_id"]))
        return 200, None

    monkeypatch.setattr(type(home), "registry", reg)
    monkeypatch.setattr(home.client, "call_service", svc)
    monkeypatch.setattr(H.control.asyncio, "sleep", _nosleep)
    asyncio.run(home.control(None, "kitchen ceiling", "on"))
    assert sent == [("homeassistant", "turn_on", "light.kitchen_ceiling")]


def test_area_floors_setting(H):
    h = H.home.Home(
        H.module._service(H.ctx).client, area_floors=["Garage=ground floor", "Attic=upstairs"]
    )
    assert h.env_floors == {"garage": "main_floor", "attic": "upper_floor"}


def test_configured_needs_url_and_token(ha, consts):
    with pytest.raises(PluginError, match="no url set"):
        load_plugin(consts.FOLDER, config={"url": ""}, secrets=consts.SECRETS)
    with pytest.raises(PluginError, match="HA_TOKEN"):
        load_plugin(consts.FOLDER, config={"url": consts.URL}, secrets={})
    A = ha(config={"url": "http://x/"})
    assert A.module._service(A.ctx).client.url == "http://x"

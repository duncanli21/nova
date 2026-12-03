"""Shared by the places tests: the plugin loaded afresh for every test the way core loads it, its
modules handed to the test module as `P` (places.py), `quota` and `<name>_py` for the others
(osm_py is osm.py), and `cfg`, which sets on the plugin's service what the tests set on
core's CFG and environment before the move. Nothing here reaches a network host."""

import contextlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api.testing import FakeContext, home_timezone, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
KEY = "GOOGLE_MAPS_API_KEY"
PACKAGE = "nova_plugins.places"
# The plugin's modules; a test module's global of the same name is set to the module (see above).
MODULES = {
    "P": "places",
    "quota": "quota",
    "service_py": "service",
    "transit_py": "transit",
    "osm_py": "osm",
    "home_py": "home",
    "google_py": "google",
}


def _forget_modules():
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]


@pytest.fixture(autouse=True)
def places_plugin(request, monkeypatch, tmp_path):
    """the loaded plugin: `plugin`, its modules `P`, `quota`, `service` and the others by their
    names, `ctx` (the context the service was made from, kept as the server's context as if the
    server had started) and `build(**fields)`, which makes the service again from a new
    FakeContext. The data folder is tmp_path; no setting, secret or slot is set. A test module's
    globals named in MODULES are set to the plugin's modules for the test."""
    _forget_modules()
    plugin = load_plugin(FOLDER)
    modules = {part: sys.modules[f"{PACKAGE}.{part}"] for part in MODULES.values()}
    for name, part in MODULES.items():
        if hasattr(request.module, name):
            monkeypatch.setattr(request.module, name, modules[part])
    found = SimpleNamespace(plugin=plugin, P=modules.pop("places"), ctx=None, **modules)

    def build(**fields):
        fields.setdefault("data_dir", tmp_path)
        found.service._shared.clear()
        found.ctx = FakeContext.for_plugin(FOLDER, **fields)
        made = found.service.get(found.ctx)
        made.app = found.ctx
        return made

    found.build = build
    build()
    yield found
    _forget_modules()


@pytest.fixture
def cfg(places_plugin):
    """cfg(**changes) for the rest of one test, as the old tests called it on core's CFG: `home`
    is the data folder, `home_timezone` the zone of the plugin API's date helpers, `key` the
    Google key ("" = none), `slots` the slots the context offers; any other name is a setting of
    the plugin. Each call keeps what the earlier ones set and makes the service again."""
    state = {"config": {}, "secrets": {}, "slots": {}, "data_dir": None}

    with contextlib.ExitStack() as stack:

        def apply(**changes):
            if "home" in changes:
                state["data_dir"] = Path(changes.pop("home"))
            if "home_timezone" in changes:
                stack.enter_context(home_timezone(changes.pop("home_timezone")))
            if "key" in changes:
                key = changes.pop("key")
                state["secrets"] = {KEY: key} if key else {}
            if "slots" in changes:
                state["slots"] = changes.pop("slots")
            state["config"].update(changes)
            fields = {"config": dict(state["config"]), "secrets": state["secrets"]}
            fields["slots"] = state["slots"]
            if state["data_dir"] is not None:
                fields["data_dir"] = state["data_dir"]
            return places_plugin.build(**fields)

        yield apply

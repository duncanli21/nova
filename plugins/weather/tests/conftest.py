"""Shared by the weather tests: the plugin loaded afresh for every test, the way core loads it, and
its modules handed to a test module through the globals named in MODULES (`W` is weather.py, `MS`
is plugin.py). Nothing here reaches a network host: the tests hand the plugin fake clients."""

import sys
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import load_plugin

FOLDER = Path(__file__).resolve().parent.parent
PACKAGE = "nova_plugins.weather"
# a test module's global -> the plugin's module it is set to (None: plugin.py)
MODULES = {"W": "weather", "MS": None}


def _forget_modules():
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]


@pytest.fixture(autouse=True)
def weather_plugin(request, monkeypatch):
    _forget_modules()
    plugin = load_plugin(FOLDER)
    for name, part in MODULES.items():
        if hasattr(request.module, name):
            module = sys.modules[PACKAGE if part is None else f"{PACKAGE}.{part}"]
            monkeypatch.setattr(request.module, name, module)
    yield plugin
    _forget_modules()

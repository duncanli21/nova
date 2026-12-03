"""Shared by the web_search tests: the plugin loaded afresh for every test the way core loads it,
its modules handed to a test module through the globals named in MODULES (`W` is websearch.py,
`K` keyless.py, `S` search.py, `B` backends.py and `MS` plugin.py, which holds the tool's spec as
core's session.py did before the move). Engine health starts empty for every test. Nothing here
reaches a network host: the tests hand the plugin fake clients."""

import sys
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import load_plugin

FOLDER = Path(__file__).resolve().parent.parent
PACKAGE = "nova_plugins.web_search"
# a test module's global -> the plugin's module it is set to (None: the package, plugin.py)
MODULES = {"W": "websearch", "K": "keyless", "S": "search", "B": "backends", "MS": None}


def _forget_modules():
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]


@pytest.fixture(autouse=True)
def web_search_plugin(request, monkeypatch):
    """the loaded plugin (its Plugin object); a test module's globals named in MODULES are set to
    the plugin's modules for the test"""
    _forget_modules()
    plugin = load_plugin(FOLDER)
    for name, part in MODULES.items():
        if hasattr(request.module, name):
            module = sys.modules[PACKAGE if part is None else f"{PACKAGE}.{part}"]
            monkeypatch.setattr(request.module, name, module)
    health = sys.modules[f"{PACKAGE}.websearch"].SHARED_HEALTH
    monkeypatch.setattr(health, "until", {})
    monkeypatch.setattr(health, "info", {})
    yield plugin
    _forget_modules()

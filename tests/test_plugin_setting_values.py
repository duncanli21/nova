"""A plugin setting of the wrong type skips its plugin with a reason that names the file, the key
and the expected type, never the value: a setting can hold the owner's address or position."""

import logging
import sys

import pytest
from speakrail import cli, config, plugins

MANIFEST = """\
name = "spot"
description = "A test plugin with private settings."
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
home_lat = ""
radius = 1
"""
CODE = "from speakrail.plugin_api import Plugin\n\nplugin = Plugin()\n"
VALUE = "47.6"


@pytest.fixture(autouse=True)
def clean_modules():
    yield
    for name in [n for n in sys.modules if n.split(".")[0] == plugins.NAMESPACE]:
        del sys.modules[name]


@pytest.fixture
def spot(tmp_path, monkeypatch):
    """the plugin in a temp tree, its settings read from a temp home through `env`"""
    folders = tmp_path / "plugins"
    (folders / "spot").mkdir(parents=True)
    (folders / "spot" / "plugin.toml").write_text(MANIFEST, encoding="utf-8")
    (folders / "spot" / "plugin.py").write_text(CODE, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    env = {"NOVA_HOME": str(home)}
    real = config.plugin_settings
    monkeypatch.setattr(config, "plugin_dirs", lambda: [folders])
    monkeypatch.setattr(config, "plugin_settings", lambda: real(env))
    return home, env


def listed_and_logged(caplog, capsys) -> tuple[str, str, str]:
    """(the plugin's state, the `plugin list` output, the log of a plain load)"""
    with caplog.at_level(logging.DEBUG):
        registry = plugins.load_configured(set())
    assert cli.main(["plugin", "list"]) == 0
    (status,) = registry.statuses
    return status.state, capsys.readouterr().out, caplog.text + status.reason


def test_a_number_where_text_is_expected_in_nova_toml_is_never_echoed(spot, caplog, capsys):
    home, _ = spot
    (home / "nova.toml").write_text(
        f"[plugins.spot]\nenabled = true\nhome_lat = {VALUE}\n", encoding="utf-8"
    )
    state, listed, logged = listed_and_logged(caplog, capsys)
    assert state == "skipped"
    assert "plugins.spot.home_lat must be str" in logged
    assert "nova.toml" in logged
    assert VALUE not in listed and VALUE not in logged


@pytest.mark.parametrize("text", [VALUE, f"[{VALUE}]", f"{VALUE}.1"])
def test_a_wrong_value_in_a_variable_is_never_echoed(spot, caplog, capsys, text):
    _, env = spot
    env |= {"NOVA_PLUGIN_SPOT_ENABLED": "true", "NOVA_PLUGIN_SPOT_RADIUS": text}
    state, listed, logged = listed_and_logged(caplog, capsys)
    assert state == "skipped"
    assert "NOVA_PLUGIN_SPOT_RADIUS: plugins.spot.radius" in logged
    assert VALUE not in listed and VALUE not in logged

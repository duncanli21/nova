"""The weather README promises what the manifest and the settings actually are."""

import tomllib
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
README = (FOLDER / "README.md").read_text(encoding="utf-8")
MANIFEST = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))


def test_every_setting_is_named():
    missing = [f"`{key}`" for key in MANIFEST["config"] if f"`{key}`" not in README]
    assert missing == []


def test_every_contact_is_named():
    missing = [host for host in MANIFEST["contacts"] if host not in README]
    assert missing == []


def test_the_settings_show_where_and_how():
    assert "## Settings" in README
    assert "[plugins.weather]" in README
    assert "NOVA_PLUGIN_WEATHER_" in README
    assert 'location = "Berlin"' in README

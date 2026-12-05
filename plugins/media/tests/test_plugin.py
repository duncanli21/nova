"""The media plugin as core loads it: the manifest, the load checks and the prompt's ability."""

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import FakeContext, load_plugin

from .conftest import FOLDER


def test_it_loads_with_playerctl_present_and_defaults(fake_playerctl):
    plugin = load_plugin(FOLDER)
    assert list(plugin.tools) == ["media_control", "media_now_playing"]


def test_the_defaults_are_the_documented_ones():
    ctx = FakeContext.for_plugin(FOLDER)
    assert dict(ctx.config) == {"player": "", "ignore_players": "", "volume_step": 0.1}


def test_without_playerctl_the_plugin_is_skipped_with_the_install_hint(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(PluginError, match="playerctl is not installed .install the playerctl"):
        load_plugin(FOLDER)


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        ({"player": "--help"}, "player must be a name"),
        ({"ignore_players": "firefox,-a"}, "ignore_players must be comma-separated names"),
        ({"ignore_players": "a b"}, "ignore_players must be comma-separated names"),
        ({"volume_step": 0.0}, "volume_step must be between 0.01 and 0.5"),
        ({"volume_step": 0.9}, "volume_step must be between 0.01 and 0.5"),
    ],
)
def test_a_bad_setting_skips_the_plugin_with_its_reason(fake_playerctl, config, reason):
    with pytest.raises(PluginError, match=reason):
        load_plugin(FOLDER, config=config)


def test_the_manifest_contacts_nothing_and_has_an_ability(fake_playerctl):
    import tomllib

    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    assert manifest["contacts"] == [] and manifest["hosted_model"] is False
    assert manifest["ability"].startswith("control the music player")

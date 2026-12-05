"""The media README promises what the manifest and the settings actually are."""

import tomllib
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent
README = (FOLDER / "README.md").read_text(encoding="utf-8")
MANIFEST = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))


def test_every_setting_is_named():
    missing = [f"`{key}`" for key in MANIFEST["config"] if f"`{key}`" not in README]
    assert missing == []


def test_every_setting_shows_its_default_and_an_example():
    for key, default in MANIFEST["config"].items():
        section = README.split(f"### `{key}`", 1)[1].split("\n### ", 1)[0]
        assert "**Default and values:**" in section, key
        assert f"`{default or chr(34) * 2}`" in section, key
        assert "**Trade-off:**" in section, key
        assert "```toml" in section, key


def test_the_settings_show_where_and_how():
    assert "## Settings" in README
    assert "[plugins.media]" in README
    assert "NOVA_PLUGIN_MEDIA_" in README
    assert "install" in README and "playerctl" in README


def test_both_tools_are_named():
    assert "`media_control`" in README and "`media_now_playing`" in README

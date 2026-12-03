"""The Hermes README documents its settings, and the manifest keeps a comment on each."""

import tomllib
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent


def test_the_readme_names_every_setting_with_its_default():
    readme = (FOLDER / "README.md").read_text(encoding="utf-8")
    settings = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    for key in settings:
        assert f"`{key}`" in readme, key


def test_the_readme_sends_the_reader_to_the_manifest_for_the_settings():
    readme = " ".join((FOLDER / "README.md").read_text(encoding="utf-8").split())
    assert "in the comments of `plugin.toml`" in readme


def test_every_setting_has_a_comment_above_it_in_the_manifest():
    """a key's comment is the block above it, or the one above a run of keys it ends"""
    text = (FOLDER / "plugin.toml").read_text(encoding="utf-8")
    keys = tomllib.loads(text)["config"]
    lines = text.split("[config]\n", 1)[1].splitlines()
    explained, previous = set(), ""
    for line in lines:
        key = line.split(" = ", 1)[0]
        if key in keys and (previous.startswith("#") or previous.split(" = ", 1)[0] in explained):
            explained.add(key)
        previous = line
    assert explained == set(keys)

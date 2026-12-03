"""The thinking_sounds plugin as a plugin author sees it: its manifest, the filler it offers and
its config checks."""

import tomllib
from pathlib import Path

import pytest
from speakrail.plugin_api import FillIn, PluginError
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
DEFAULT_FILLERS = ["Hmm.", "Hmm, let me think.", "Um,", "Let's see..."]


def manifest() -> dict:
    return tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))


def context(**overrides):
    config = {**manifest()["config"], **overrides}
    return FakeContext.for_plugin(FOLDER, config=config)


def offered(**overrides):
    plugin = load_plugin(FOLDER)
    return plugin.fill_ins[0](context(**overrides))


def test_the_manifest_contacts_nothing_and_needs_no_secret():
    data = manifest()
    assert data["name"] == "thinking_sounds"
    assert data["contacts"] == [] and data["secrets"] == []
    assert data["hosted_model"] is False


def test_the_defaults_are_the_four_fillers_a_wait_and_on():
    config = manifest()["config"]
    assert config["on"] is True
    assert config["delay_s"] == 1.2
    assert config["fillers"] == DEFAULT_FILLERS


def test_it_registers_one_filler_and_a_check_and_nothing_else():
    plugin = load_plugin(FOLDER)
    assert len(plugin.fill_ins) == 1 and len(plugin.checks) == 1
    assert not plugin.tools and not plugin.phrases and not plugin.events
    assert not plugin.prompt_facts and not plugin.reply_filters


def test_it_offers_the_wait_and_the_fillers():
    given = offered()
    assert isinstance(given, FillIn)
    assert given.delay_s == 1.2
    assert given.texts == tuple(DEFAULT_FILLERS)


def test_a_pick_is_one_of_the_fillers_and_never_the_one_just_said():
    given = offered()
    picks = [given.pick() for _ in range(200)]
    assert set(picks) <= set(DEFAULT_FILLERS)
    assert all(a != b for a, b in zip(picks, picks[1:], strict=False))


def test_a_blank_filler_is_left_out():
    given = offered(fillers=["Hmm.", " ", "Let's see..."])
    assert given.texts == ("Hmm.", "Let's see...")
    assert {given.pick() for _ in range(40)} == {"Hmm.", "Let's see..."}


def test_no_filler_left_means_no_filler_is_offered():
    assert offered(fillers=["", "  "]) is None


def test_a_delay_that_is_not_greater_than_zero_skips_the_plugin():
    with pytest.raises(PluginError, match="delay_s"):
        load_plugin(FOLDER, config={"delay_s": 0})


def test_fillers_with_nothing_in_them_skip_the_plugin():
    with pytest.raises(PluginError, match="fillers"):
        load_plugin(FOLDER, config={"fillers": []})

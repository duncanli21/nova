"""The go_away plugin as a plugin author sees it: its manifest, its phrases, and what each does."""

import tomllib
from pathlib import Path

import pytest
from speakrail.plugin_api import phrase_words
from speakrail.plugin_api.testing import FakePhraseContext, call_phrase, load_plugin

FOLDER = Path(__file__).resolve().parent.parent


def test_the_manifest_contacts_nothing_and_needs_no_secret_or_setting():
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    assert manifest["name"] == "go_away"
    assert manifest["contacts"] == [] and manifest["secrets"] == []
    assert manifest["hosted_model"] is False
    assert manifest["config"] == {}


def test_it_registers_the_old_phrases_and_nothing_else():
    plugin = load_plugin(FOLDER)
    assert [p.words for p in plugin.phrases.values()] == [
        ("go", "away"),
        ("stop", "listening"),
        ("go", "to", "sleep"),
    ]
    assert not plugin.tools and not plugin.prompt_facts


@pytest.mark.parametrize("said", ["go away", "Stop listening", "go to sleep"])
def test_each_phrase_asks_for_the_sleep_after_the_reply(said):
    plugin = load_plugin(FOLDER)
    ctx = FakePhraseContext.for_plugin(FOLDER)
    call_phrase(plugin, said, ctx)
    assert ctx.sleeps == ["dismissed"]


def test_when_the_sleep_cannot_be_armed_it_does_nothing_more():
    plugin = load_plugin(FOLDER)
    ctx = FakePhraseContext.for_plugin(FOLDER, sleep_result=False)
    call_phrase(plugin, "go away", ctx)
    assert ctx.sleeps == ["dismissed"]


def test_plain_speech_with_the_words_apart_is_none_of_the_phrases():
    plugin = load_plugin(FOLDER)
    said = phrase_words("should the go signal come away from here")
    windows = {said[i : i + n] for n in (2, 3) for i in range(len(said) - n + 1)}
    assert not windows & set(plugin.phrases)

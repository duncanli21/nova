"""With the wake gate switched on and no wake word set, the word in force is the assistant's
name; a wake word that is set always wins."""

import asyncio
import dataclasses
from types import SimpleNamespace

import pytest
from speakrail import config
from speakrail.harness import drawer, wake


@pytest.fixture(autouse=True)
def fresh_warnings(monkeypatch):
    monkeypatch.setattr(wake, "_WARNED", set(), raising=False)


def configured(monkeypatch, *, name="Nova", words="", variants=""):
    changed = dataclasses.replace(
        config.CFG, assistant_name=name, wake=words, wake_variants=variants, wake_on="on"
    )
    for module in (config, wake, drawer):
        monkeypatch.setattr(module, "CFG", changed, raising=False)


def gate():
    async def build():
        built = wake.WakeGate(SimpleNamespace(send=lambda _: None))
        built.close()
        return built

    return asyncio.run(build())


def test_the_default_name_gives_the_word_it_always_had(monkeypatch):
    configured(monkeypatch)
    built = gate()
    assert built.name == "nova"
    assert built.names == wake.VARIANTS["nova"]
    assert drawer.snapshot()["wake_name"] == "nova"


def test_another_name_is_the_word_in_force_without_the_mishearings_of_nova(monkeypatch):
    configured(monkeypatch, name="Juno")
    built = gate()
    assert built.name == "juno"
    assert built.names == {"juno"}
    assert drawer.snapshot()["wake_name"] == "juno"


@pytest.mark.parametrize("name", ["Nova", "Juno"])
def test_an_explicit_wake_word_wins_over_the_name(monkeypatch, name):
    configured(monkeypatch, name=name, words="Jarvis, Ada")
    built = gate()
    assert built.name == "jarvis"
    assert built.names == {"jarvis"} | wake.VARIANTS["ada"]
    assert drawer.snapshot()["wake_name"] == "Jarvis"


def test_the_mishearings_of_nova_apply_when_the_word_in_force_is_nova(monkeypatch):
    configured(monkeypatch, name="Juno", words="nova")
    assert gate().names == wake.VARIANTS["nova"]


# ---------------------------------------------------------------- a word the matcher can never hear


@pytest.mark.parametrize("name", ["Mr Jeeves", "Zoë", "R2D2"])
def test_a_fallback_word_the_matcher_cannot_produce_is_warned_about_once(monkeypatch, capsys, name):
    configured(monkeypatch, name=name)
    built = gate()
    out = capsys.readouterr().out
    assert built.name == name.lower()  # never raises, the gate still comes up
    assert len(out.splitlines()) == 1
    assert "assistant name" in out and "[wake] word" in out and "single plain word" in out


@pytest.mark.parametrize("word", ["Zoë", "R2D2", "mr jeeves"])
def test_an_explicit_word_the_matcher_cannot_produce_is_warned_about_once(
    monkeypatch, capsys, word
):
    configured(monkeypatch, name="Juno", words=word)
    gate()
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1
    assert "wake word setting" in out and "single plain word" in out


@pytest.mark.parametrize(
    ("name", "words"), [("Juno", ""), ("Zoë", "jarvis"), ("Nova", "ada, juno")]
)
def test_a_plain_word_in_force_logs_nothing(monkeypatch, capsys, name, words):
    configured(monkeypatch, name=name, words=words)
    gate()
    assert capsys.readouterr().out == ""


def test_the_check_uses_the_matchers_own_normalisation():
    for word in ("juno", "nova", "ada"):
        assert wake.norm(word) == word
    for word in ("zoë", "r2d2", "mr jeeves"):
        assert wake.norm(word) != word


def test_an_unmatchable_word_is_warned_about_once_per_process(monkeypatch, capsys):
    configured(monkeypatch, name="Zoë")
    for _ in range(3):
        gate()
    assert len(capsys.readouterr().out.splitlines()) == 1
    configured(monkeypatch, name="R2D2")
    gate()
    gate()
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1 and "r2d2" in out


def test_switching_the_wake_gate_on_from_the_drawer_builds_one_gate(monkeypatch):
    configured(monkeypatch)
    built = []

    def make_gate(session):
        built.append(1)
        return SimpleNamespace(
            start=lambda: built.append("start"), close=lambda: built.append("close")
        )

    monkeypatch.setattr(wake, "make_gate", make_gate)
    session = SimpleNamespace(wake=None, send=lambda _: None)
    drawer._apply_wake(session)
    assert built == [1, "start"]
    assert session.wake is not None
    running = session.wake
    built.clear()
    drawer._apply_wake(session)  # already on: the one built to compare is dropped, never started
    assert built == [1]
    assert session.wake is running

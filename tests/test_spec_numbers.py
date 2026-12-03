"""A number the final transcript reads differently from the speculation's peek (harness/session.py:
_on_words, _spec_promote, _on_confirm_peek, _peek_consumed; harness/cascade.py: heard_words,
_peek_duplicate). Comparing words by their letters alone made every number equal to every other
("31,16" and "31,169." both had none), so a speculation built on a number cut short was adopted.
A real MicroSession on handoff_fakes.Live, driven step by step as in test_spec_wait.py."""

import sys
import time
from pathlib import Path

import pytest
from speakrail.harness import async_results, cascade
from speakrail.harness import protocol as P
from speakrail.harness import session as MS

sys.path.insert(0, str(Path(__file__).resolve().parent))  # the scene of test_spec_wait.py
from test_spec_wait import SIL_HALF, SPEAK_P, play, settle  # noqa: E402

ASKED = ("Now,", "the", "square", "root", "of")


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(home=str(tmp_path / "home"))
    monkeypatch.setattr(async_results, "_subs", [])
    return tmp_path


async def spec_on(sc, *peek):
    """the user asked; a silent frame starts a speculation, its peek reads `peek`, it decides;
    returns where the peek's words start"""
    await sc.start()
    await sc.speech()
    await sc.words(*ASKED)
    await sc.release()
    await sc.frame(SIL_HALF)
    await sc.answer(*peek)
    await sc.release()
    return sc.lv.audio_ms


async def final(sc, text, start, end):
    """the final transcript's word, timed as the test says"""
    w = {"text": text, "start": start, "end": end}
    sc.s._on_words({"type": "transcript", "text": text, "words": [w]}, time.monotonic())
    await settle()


def reply_prompts(sc):
    """the prompt of every reply asked for, as text"""
    reqs = sc.s.http.requests
    return [P.decode(r["json"]["prompt"]) for r in reqs if r["json"].get("stream")]


def test_a_peek_that_cut_the_number_short_is_discarded_and_the_reply_uses_the_final(env):
    async def scene(sc):
        start = await spec_on(sc, "31,16")
        await final(sc, "31,169.", start, start + 280)
        assert [e["why"] for e in sc.lv.types("spec_discard")] == ["new words"]
        await sc.release()  # the final word's own call
        await sc.frame(SIL_HALF)  # a new speculation
        await sc.answer()  # its peek: nothing after the final word
        await sc.release()
        await sc.frame(SIL_HALF)

    sc, _ = play(env, scene)
    assert [e["text"] for e in sc.lv.types("endpoint")] == ["Now, the square root of 31,169."]
    assert len(sc.specs()) == 2
    assert "31,169." in reply_prompts(sc)[-1]
    assert reply_prompts(sc)[-1].count("31,16") == 1  # only inside 31,169


def test_a_number_the_final_reads_shorter_is_discarded_too(env):
    async def scene(sc):
        start = await spec_on(sc, "169.")
        await final(sc, "69.", start, start + 240)

    sc, _ = play(env, scene)
    assert [e["why"] for e in sc.lv.types("spec_discard")] == ["new words"]


@pytest.mark.parametrize("said", ["31,169.", "31169"])
def test_a_final_number_equal_to_the_peeks_keeps_the_speculation(env, said):
    async def scene(sc):
        start = await spec_on(sc, "31,169.")
        await final(sc, said, start, start + 200)
        await sc.frame(SIL_HALF)

    sc, _ = play(env, scene)
    assert sc.lv.types("spec_discard") == []
    assert [e["reason"] for e in sc.lv.types("endpoint")] == ["early+spec"]
    assert "31,169." in reply_prompts(sc)[-1]


ANT_SPEAKING = [*SPEAK_P, 0.6, 0.85, 0.9]  # still speaking, about to stop: ant160 over ANT4's tau
ANT_SILENT = [*SIL_HALF, 0.8, 0.9, 0.95]  # today's trigger


@pytest.mark.parametrize(
    ("early", "confirm", "same"),
    [("31,16", "31,169.", False), ("169.", "69.", False), ("31,169.", "31169", True)],
)
def test_the_confirmation_peek_compares_the_early_speculations_numbers(
    env, monkeypatch, early, confirm, same
):
    """(v4) an early speculation peeked a number; today's trigger peeks again: the same number keeps
    it, a different one replaces it"""
    monkeypatch.setattr(MS, "ANT4", [(6, 0.7)])

    async def scene(sc):
        await sc.start()
        await sc.speech()
        await sc.words(*ASKED[:-1])
        await sc.release()
        await sc.frame(ANT_SPEAKING)  # the early speculation
        await sc.answer("of", early)
        await sc.frame(ANT_SPEAKING)  # speech after its peek: the confirmation is not skipped
        await sc.frame(ANT_SILENT)
        assert sc.asr.asked[0].startswith("mconf:")
        await sc.answer("of", confirm)

    sc, _ = play(env, scene)
    assert [e["same"] for e in sc.lv.types("early_confirm")] == [same]
    c = sc.s.counters
    assert (c["early_confirmed"], c["early_replaced"]) == ((1, 0) if same else (0, 1))


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("Now, the square root of 31,169.", ["now", "the", "square", "root", "of", "31169"]),
        ("31,16", ["3116"]),
        ("169.", ["169"]),
        ("69.", ["69"]),
        ("It's a self-check", ["its", "a", "selfcheck"]),
    ],
)
def test_heard_words_keeps_numbers_and_drops_a_comma_inside_one(text, words):
    assert cascade.heard_words(text) == words


@pytest.mark.parametrize(
    ("peek", "live", "duplicate"),
    [
        ("31,16", "31,169.", False),
        ("169.", "69.", False),
        ("31,169.", "31169", True),
        ("FDBV3", "FDBB3?", True),  # the same word spelled differently, as before
    ],
)
def test_a_live_word_after_the_peek_is_its_duplicate_only_if_its_number_is_the_same(
    env, peek, live, duplicate
):
    async def scene(sc):
        ws = [
            {"text": "of", "start": 1000.0, "end": 1200.0},
            {"text": peek, "start": 1200.0, "end": 1600.0},
        ]
        sc.s._peek_consumed({"words": ws})
        return sc.s._peek_duplicate({"text": live, "start": 1200.0, "end": 1680.0})

    _, got = play(env, scene)
    assert got is duplicate

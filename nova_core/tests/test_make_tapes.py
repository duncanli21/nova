# Modified by the Nova project; see nova_core/CHANGES.md.
"""The tape maker's pause splice, on synthetic audio: no TTS engine is needed."""
import importlib.util
from pathlib import Path

import numpy as np

SPEC = importlib.util.spec_from_file_location("make_tapes", Path(__file__).resolve().parent.parent / "verify" / "make_tapes.py")
mt = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mt)
SR = mt.SR


def speech(seconds, seed=0):
    return (np.random.default_rng(seed).normal(0, 3000, int(seconds * SR))).astype(np.float32)


def utterance(words, word_s=0.4, gap_s=0.06):
    """loud noise for each word with a short quiet gap between them, and where each gap starts (samples)"""
    parts, gaps = [], []
    for i, _ in enumerate(words):
        parts.append(speech(word_s, i))
        if i < len(words) - 1:
            gaps.append(sum(len(p) for p in parts))
            parts.append(np.zeros(int(gap_s * SR), np.float32))
    return np.concatenate(parts), gaps


def test_the_boundary_is_the_gap_nearest_the_expected_point():
    x, gaps = utterance(["a", "b", "c", "d"])
    expected = gaps[1] - int(0.1 * SR)                      # an estimate 0.1 s off, with other gaps further away
    got = mt.find_boundary(x, expected)
    assert gaps[1] <= got <= gaps[1] + int(0.06 * SR)


def test_with_no_gap_the_boundary_is_the_quietest_stretch_in_range():
    x = speech(3.0)
    x[int(1.6 * SR):int(1.7 * SR)] *= 0.01
    got = mt.find_boundary(x, int(1.5 * SR))
    assert int(1.6 * SR) <= got <= int(1.7 * SR)


def test_a_boundary_out_of_reach_is_not_taken():
    x = speech(4.0)
    x[int(3.5 * SR):int(3.6 * SR)] = 0                      # quiet, but 2 s from the estimate
    assert abs(mt.find_boundary(x, 2 * SR) - 2 * SR) <= int(mt.SEARCH_S * SR)


def test_the_silence_is_spliced_in_whole_and_nothing_else_changes():
    texts = ["how many kilometers is", "twenty-six miles"]
    words, _ = utterance(["how", "many", "kilometers", "is", "twenty", "six", "miles"], gap_s=0.08)
    out, (start,) = mt.splice_pauses(words, texts, [0.8])
    assert len(out) == len(words) + int(0.8 * SR)
    cut = int(round(start * SR))
    assert not out[cut:cut + int(0.8 * SR)].any()           # the pause is silence
    assert np.array_equal(out[:cut], words[:cut])           # both sides are the one utterance's own samples
    assert np.array_equal(out[cut + int(0.8 * SR):], words[cut:])


def test_the_pause_lands_between_the_words_that_the_text_splits():
    """letters before the split: 'how many kilometers is' 19 of 35 -> ~54% of the audio; the gap there is the pause's place"""
    words, gaps = utterance(["how", "many", "kilometers", "is", "twenty", "six", "miles"], word_s=0.3, gap_s=0.08)
    _, (start,) = mt.splice_pauses(words, ["how many kilometers is", "twenty-six miles"], [0.8])
    assert gaps[3] / SR - 0.02 <= start <= gaps[3] / SR + 0.1


def test_two_pauses_are_each_placed_and_reported_in_the_result_time():
    texts = ["one two", "three four", "five six"]
    words, _ = utterance(["one", "two", "three", "four", "five", "six"], gap_s=0.08)
    out, (s1, s2) = mt.splice_pauses(words, texts, [0.5, 1.0])
    assert len(out) == len(words) + int(1.5 * SR) and s1 < s2
    assert not out[int(round(s1 * SR)):int(round(s1 * SR)) + int(0.5 * SR)].any()
    assert not out[int(round(s2 * SR)):int(round(s2 * SR)) + int(1.0 * SR)].any()


def test_a_pause_line_is_one_tts_request_and_its_hold_label_matches_the_silence(tmp_path, monkeypatch):
    asked = []

    def fake_speak(url, voice, text):
        asked.append(text)
        return utterance(text.split())[0]

    monkeypatch.setattr(mt, "speak", fake_speak)
    monkeypatch.setattr(mt, "OUT", tmp_path)
    mt.build("u", "t", "v", [{"say": ["How many kilometers is", 0.8, "twenty-six miles?"], "after": 1.0, "reply": {"within": 5.0}}])
    assert asked == ["How many kilometers is twenty-six miles?"]
    import json
    tape = json.loads((tmp_path / "t.json").read_text())
    (hold,) = [l for l in tape["labels"] if l["kind"] == "hold"]
    assert round(hold["to"] - hold["from"], 2) == 0.8
    assert tape["speech"][0][2] == "How many kilometers is twenty-six miles?"
    (reply,) = [l for l in tape["labels"] if l["kind"] == "reply"]
    assert reply["at"] > hold["to"]

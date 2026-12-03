"""The duck gate: Nova lowers its own voice only on a confident turn head or on a word the ASR
just heard. The head alone rates room noise at p~0.5, so a single frame must not duck."""

import time
from types import SimpleNamespace

import pytest
from speakrail.harness import async_results, cascade
from speakrail.harness import session as ms

SILENT = [0.02, 0.02, 0.02, 0.02, 0.0]


@pytest.fixture(autouse=True)
def _no_leaked_subscriptions(monkeypatch):
    """A session subscribes to async results as it starts; these sessions never close, so keep the
    subscriptions out of later tests in the same process."""
    monkeypatch.setattr(async_results, "_subs", [])


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


def make_session(sent, **duck):
    cfg = cascade.Cfg(barge_in="duck", search="off")
    m = ms.MicroCfg(bias={}, duck_gain=0.5, **duck)
    s = ms.MicroSession(cfg, Hub(), sent.append, mcfg=m)
    s.R = ms.Reply("speak", 1, cascade.Turn(1))
    return s


def frame(s, p0, t):
    s._on_head({"type": "turn", "t": t * 1000, "p": [p0, *SILENT[1:]]}, t, 0.0)


def ducks(sent):
    return [e for e in sent if e.get("type") == "duck"]


def test_a_single_high_head_frame_does_not_duck():
    sent = []
    s = make_session(sent, duck_frames=2, duck_tau=0.99, duck_word_s=1.5)
    frame(s, 1.0, time.monotonic())
    assert ducks(sent) == []


def test_n_consecutive_frames_at_or_above_the_threshold_duck():
    sent = []
    s = make_session(sent, duck_frames=2, duck_tau=0.99, duck_word_s=1.5)
    t = time.monotonic()
    frame(s, 0.995, t)
    assert ducks(sent) == []
    frame(s, 0.995, t + 0.08)
    assert ducks(sent) == [{"type": "duck", "gain": 0.5}]


def test_a_word_within_the_window_ducks():
    sent = []
    s = make_session(sent, duck_frames=2, duck_tau=0.99, duck_word_s=1.5)
    t = time.monotonic()
    s._on_words(
        {"type": "transcript", "text": "hey", "words": [{"text": "hey", "start": 0, "end": 200}]},
        t - 1.0,
    )
    frame(s, 0.6, t)
    assert ducks(sent) == [{"type": "duck", "gain": 0.5}]


def test_a_word_older_than_the_window_does_not_duck():
    sent = []
    s = make_session(sent, duck_frames=2, duck_tau=0.99, duck_word_s=1.5)
    t = time.monotonic()
    s._on_words(
        {"type": "transcript", "text": "hey", "words": [{"text": "hey", "start": 0, "end": 200}]},
        t - 2.0,
    )
    frame(s, 0.6, t)
    assert ducks(sent) == []

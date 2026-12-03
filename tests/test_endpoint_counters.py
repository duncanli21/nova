"""How an endpoint came about, so a session's counters say it: the head's frames at the threshold,
and whether the turn ended on the silence fallback rather than a head fire."""

import time
from types import SimpleNamespace

import pytest
from speakrail.harness import async_results, cascade
from speakrail.harness import session as ms

SILENT = [0.02, 0.02, 0.02, 0.02, 0.0]
AT_TAU = [0.02, 0.97, 0.0, 0.0, 0.0]


@pytest.fixture(autouse=True)
def _no_leaked_subscriptions(monkeypatch):
    monkeypatch.setattr(async_results, "_subs", [])


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


def make_session(sent, **mcfg):
    c = cascade.Cfg(barge_in="off", search="off", peek=False, spec=False)
    return ms.MicroSession(c, Hub(), sent.append, mcfg=ms.MicroCfg(bias={}, **mcfg))


def open_turn(s, tid=0):
    tr = cascade.Turn(tid)
    tr.words = [
        {
            "text": "hello",
            "raw": " hello",
            "start": 0,
            "end": 500,
            "lag_ms": None,
            "fed_ms": 0,
            "t": 0.0,
            "turn": tid,
        }
    ]
    s.turn = tr
    s.rule_open = True
    s.rule_text = ["hello"]
    s.sil_anchor_ms = 0.0
    return tr


def frame(s, p, at_ms, t=None):
    t = time.monotonic() if t is None else t
    s._on_head({"type": "turn", "t": at_ms, "p": p}, t, 0.0)


def test_every_frame_at_the_threshold_is_counted():
    sent = []
    s = make_session(sent, k=4)
    tr = open_turn(s)
    for n in range(3):
        frame(s, AT_TAU, 80 * (n + 1))
    assert s.counters["head_hits"] == 3
    assert tr.head_hits == 3


def test_a_frame_below_the_threshold_is_not_counted_and_does_not_undo_the_count():
    sent = []
    s = make_session(sent)
    tr = open_turn(s)
    frame(s, AT_TAU, 80)
    frame(s, SILENT, 160)
    frame(s, AT_TAU, 240)
    assert tr.head_hits == 2
    assert s.counters["head_hits"] == 2


def test_a_speaking_frame_is_not_counted():
    sent = []
    s = make_session(sent)
    tr = open_turn(s)
    frame(s, [0.9, 0.97, 0.0, 0.0, 0.0], 80)  # the head hears the user: not a silent frame
    assert tr.head_hits == 0 and s.counters["head_hits"] == 0


def test_a_new_turn_counts_its_own_frames():
    sent = []
    s = make_session(sent)
    open_turn(s)
    frame(s, AT_TAU, 80)
    s.turn = None
    tr = open_turn(s, 1)
    assert tr.head_hits == 0
    frame(s, AT_TAU, 800)
    assert tr.head_hits == 1 and s.counters["head_hits"] == 2


def test_a_head_fire_is_counted_as_a_fire_not_as_a_fallback():
    sent = []
    s = make_session(sent, k=1)
    tr = open_turn(s)
    s._commit = lambda t, f: s._close_user_turn(True)
    frame(s, AT_TAU, 80)
    assert s.counters["head_fires"] == 1
    assert s.counters["silence_fallback"] == 0
    assert tr.silence_fallback is False
    assert tr.ep_reason == "complete"


def test_the_silence_fallback_says_so_and_is_counted():
    sent = []
    s = make_session(sent, silence_fallback_ms=240, k=3)
    tr = open_turn(s)
    s._commit = lambda t, f: s._close_user_turn(True)
    for n in range(3):
        frame(s, SILENT, 80 * (n + 1))
    assert s.counters["silence_fallback"] == 1
    assert tr.silence_fallback is True
    assert tr.ep_reason == "silence"


def test_the_turn_event_carries_the_counts():
    sent = []
    s = make_session(sent)
    tr = open_turn(s)
    frame(s, AT_TAU, 80)
    s._close_user_turn(True)
    s._log_turn(tr)
    event = [e for e in sent if e.get("type") == "turn"][-1]
    assert (event["head_hits"], event["silence_fallback"]) == (1, False)


def test_the_endpoint_event_carries_the_counts():
    sent = []
    s = make_session(sent)
    tr = open_turn(s)
    tr.last_word_end_ms = 500
    frame(s, AT_TAU, 80)
    s.pending_fire = {"id": 80.0, "t": time.monotonic()}
    s._on_peek({"id": 80.0, "ms": 1, "text": "", "words": []}, time.monotonic())
    endpoint = [e for e in sent if e.get("type") == "endpoint"][-1]
    assert (endpoint["head_hits"], endpoint["silence_fallback"]) == (1, False)

"""The endpoint rule's k: the configured number of consecutive frames at turn_tau is what runs.

A session's log said the rule armed on the first frame at 0.9 with no run behind it, while the
code's default is 3. It is not the rule: every setup that ships sets `turn_k = 1` (the head was
benchmarked at K=1), and a setting in the setup's own config is loaded over the default. These
tests hold both halves: k frames in a row are needed for the k the session was given, and the
setup's file is where that k comes from.
"""

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.harness import async_results, cascade
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent
SILENT = [0.02, 0.02, 0.02, 0.02, 0.0]
AT_TAU = [0.02, 0.97, 0.0, 0.0, 0.0]
SPEAKING = [0.9, 0.97, 0.0, 0.0, 0.0]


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
    s = ms.MicroSession(c, Hub(), sent.append, mcfg=ms.MicroCfg(bias={}, **mcfg))
    tr = cascade.Turn(0)
    tr.words = [
        {
            "text": "hello",
            "raw": " hello",
            "start": 0,
            "end": 500,
            "lag_ms": None,
            "fed_ms": 0,
            "t": 0.0,
            "turn": 0,
        }
    ]
    s.turn = tr
    s.rule_open = True
    s.rule_text = ["hello"]
    armed = []
    s._commit = lambda t, frame_ms: armed.append(frame_ms)
    return s, armed


def frame(s, p, at_ms):
    s._on_head({"type": "turn", "t": at_ms, "p": p}, time.monotonic(), 0.0)


def test_k_frames_at_the_threshold_are_needed():
    sent = []
    s, armed = make_session(sent, k=3)
    frame(s, AT_TAU, 80)
    frame(s, AT_TAU, 160)
    assert armed == []
    frame(s, AT_TAU, 240)
    assert armed == [240]


def test_one_frame_below_the_threshold_restarts_the_run():
    sent = []
    s, armed = make_session(sent, k=3)
    frame(s, AT_TAU, 80)
    frame(s, AT_TAU, 160)
    frame(s, SILENT, 240)
    frame(s, AT_TAU, 320)
    frame(s, AT_TAU, 400)
    assert armed == []
    frame(s, AT_TAU, 480)
    assert armed == [480]


def test_a_frame_that_still_hears_the_user_restarts_the_run():
    """the head's speaking branch returns before the rule, and clears the run: near the end of a
    word the head flickers between speaking and silent, which is why k=3 does not fit the arms"""
    sent = []
    s, armed = make_session(sent, k=3)
    frame(s, AT_TAU, 80)
    frame(s, AT_TAU, 160)
    frame(s, SPEAKING, 240)
    frame(s, AT_TAU, 320)
    frame(s, AT_TAU, 400)
    assert armed == []


def test_k_of_one_arms_on_the_first_frame():
    sent = []
    s, armed = make_session(sent, k=1)
    frame(s, AT_TAU, 80)
    assert armed == [80]
    assert s.counters["head_fires"] == 1


def test_the_session_takes_k_from_the_config(cfg, monkeypatch):
    import sys

    from speakrail.harness import server

    sys.path.insert(0, str(ROOT / "nova_core" / "tests"))
    from handoff_fakes import server_args

    server_args(monkeypatch)
    cfg(turn_k=2)
    assert server.micro_cfg({}, SimpleNamespace(silence_ms=1000)).k == 2


def test_the_shipped_12b_setup_runs_k_of_one():
    """the code's fallback is 3; the setup Nova runs on the 12B sets 1 in its own [harness] table,
    and that is the number the rule got (the arms landed on the first frame at tau)"""
    import tomllib

    setup = tomllib.loads((ROOT / "nova_core" / "configs" / "amd-12b-48k.toml").read_text())
    assert setup["harness"]["turn_k"] == 1
    assert ms.MicroCfg().k == 3

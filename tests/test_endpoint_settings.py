"""The end-of-turn knobs in nova.toml. Each keeps today's value, so a setup that sets nothing runs
what Nova ran before; the values a setup gives reach the session: the endpoint rule's tau and k,
the speculation's threshold, the head's re-test before a held reply goes out, the wait after an
arm when there is no peek, and the silence fallback."""

import dataclasses
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import config, nova_config
from speakrail.harness import async_results, cascade
from speakrail.harness import protocol as P
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent
KINDS = {f.name: f.type for f in dataclasses.fields(config.Config)}


@pytest.fixture(autouse=True)
def _no_leaked_subscriptions(monkeypatch):
    monkeypatch.setattr(async_results, "_subs", [])


def load_toml(tmp_path, text):
    path = tmp_path / "nova.toml"
    path.write_text(text, encoding="utf-8")
    return nova_config.read(path, KINDS)


def from_json(tmp_path, values):
    path = tmp_path / "old.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return {"NOVA_HOME": str(tmp_path / "home"), "SPEAKRAIL_CONFIG": str(path)}


def test_every_turn_setting_keeps_todays_value():
    c = config.Config()
    assert (c.silence_ms, c.turn_tau, c.turn_k) == (1000, 0.9, 3)
    assert (c.spec, c.spec_tau) == (True, 0.5)
    assert (c.early_tau, c.early_retest) == (0.99, True)
    assert c.commit_extra_frames == 2
    assert (c.hold_first_audio, c.hold_first_audio_max_ms, c.hold_first_audio_tau) == (
        True,
        1200,
        0.8,
    )


def test_the_turn_settings_come_from_the_turns_table(tmp_path):
    values = load_toml(
        tmp_path,
        "[turns]\nsilence_ms = 650\nturn_tau = 0.8\nspec_tau = 0.7\n"
        "early_tau = 0.95\nearly_retest = false\ncommit_extra_frames = 0\n",
    )
    assert values == {
        "silence_ms": 650,
        "turn_tau": 0.8,
        "spec_tau": 0.7,
        "early_tau": 0.95,
        "early_retest": False,
        "commit_extra_frames": 0,
    }
    assert load_toml(
        tmp_path,
        "[turns]\nhold_first_audio = false\n"
        "hold_first_audio_max_ms = 900\nhold_first_audio_tau = 0.85\n",
    ) == {
        "hold_first_audio": False,
        "hold_first_audio_max_ms": 900,
        "hold_first_audio_tau": 0.85,
    }


def test_a_wrong_type_is_refused_with_its_section_and_key(tmp_path):
    with pytest.raises(ValueError, match=r"turns\.silence_ms must be int"):
        load_toml(tmp_path, "[turns]\nsilence_ms = 0.65\n")


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("silence_ms", -1),
        ("turn_tau", 1.5),
        ("turn_tau", 0),
        ("spec_tau", -0.1),
        ("spec_tau", 1.1),
        ("early_tau", 2.0),
        ("commit_extra_frames", -1),
        ("hold_first_audio_max_ms", 0),
        ("hold_first_audio_max_ms", 5001),
        ("hold_first_audio_tau", 0),
        ("hold_first_audio_tau", 1.2),
    ],
)
def test_a_value_out_of_range_stops_nova(tmp_path, key, value):
    with pytest.raises(ValueError, match=key):
        config.load(env=from_json(tmp_path, {key: value}))


def test_the_environment_sets_each_turn_setting(tmp_path):
    env = {
        "NOVA_HOME": str(tmp_path / "home"),
        "SILENCE_MS": "650",
        "TURN_TAU": "0.8",
        "SPEC_TAU": "0.7",
        "EARLY_TAU": "0.95",
        "EARLY_RETEST": "0",
        "COMMIT_EXTRA_FRAMES": "0",
        "HOLD_FIRST_AUDIO": "0",
        "HOLD_FIRST_AUDIO_MAX_MS": "800",
        "HOLD_FIRST_AUDIO_TAU": "0.9",
    }
    c = config.load(env=env)
    assert (c.silence_ms, c.turn_tau, c.spec_tau, c.early_tau) == (650, 0.8, 0.7, 0.95)
    assert (c.early_retest, c.commit_extra_frames) == (False, 0)
    assert (c.hold_first_audio, c.hold_first_audio_max_ms, c.hold_first_audio_tau) == (
        False,
        800,
        0.9,
    )


def test_the_session_takes_the_hold_settings_from_the_config(cfg, monkeypatch):
    from speakrail.harness import server

    _args(monkeypatch)
    cfg(hold_first_audio=False, hold_first_audio_max_ms=800, hold_first_audio_tau=0.9)
    m = server.micro_cfg({}, SimpleNamespace(silence_ms=1000))
    assert (m.hold_first_audio, m.hold_first_audio_max_ms, m.hold_first_audio_tau) == (
        False,
        800,
        0.9,
    )


def _args(monkeypatch):
    sys.path.insert(0, str(ROOT / "nova_core" / "tests"))
    from handoff_fakes import server_args

    return server_args(monkeypatch)


def test_the_session_takes_the_spec_tau_and_commit_wait_from_the_config(cfg, monkeypatch):
    from speakrail.harness import server

    _args(monkeypatch)
    cfg(spec_tau=0.7, commit_extra_frames=0)
    c = server.session_cfg({})
    assert (c.spec_tau, c.commit_extra_frames) == (0.7, 0)


def test_the_session_takes_the_early_settings_from_the_config(cfg, monkeypatch):
    from speakrail.harness import server

    _args(monkeypatch)
    cfg(early_tau=0.95, early_retest=False)
    m = server.micro_cfg({}, SimpleNamespace(silence_ms=1000))
    assert (m.early_tau, m.early_retest) == (0.95, False)


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


def held_reply_session(**mcfg):
    """a session with a held speculative reply whose fork has decided speak, waiting for the rule;
    `fired` collects what `_fire` was called with (the release path), so the gate is what is
    tested"""
    sent = []
    c = cascade.Cfg(barge_in="off", search="off", peek=False, spec=True, spec_tau=0.5)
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
    sp = ms.Spec(time.monotonic(), 480.0, 0, 0)
    sp.dec = P.SPEAK
    sp.reply = ms.Reply("speak", 1, tr)
    sp.rec = {"probs": {P.DECISION_NAME[P.SPEAK]: 1.0}}
    s.mspec = sp
    fired = []
    s._fire = lambda t, frame_ms, early=False: fired.append(early)
    return s, sp, fired


def test_a_held_reply_is_re_tested_against_the_head_by_default():
    s, _, fired = held_reply_session()
    assert s._early_check(time.monotonic(), 480.0, pf=0.2) is False
    assert fired == []


def test_with_the_re_test_off_the_fork_s_decision_alone_releases_it():
    s, _, fired = held_reply_session(early_retest=False)
    assert s._early_check(time.monotonic(), 480.0, pf=0.2) is True
    assert fired == [True] and s.counters["early_release"] == 1


def test_the_re_test_off_still_waits_for_the_fork_to_say_speak():
    s, sp, fired = held_reply_session(early_retest=False)
    sp.dec = P.LISTEN
    assert s._early_check(time.monotonic(), 480.0, pf=0.2) is False
    assert fired == []


def test_the_early_threshold_still_gates_the_release():
    s, _, fired = held_reply_session(early_retest=False, early_tau=0.99)
    assert s._early_check(time.monotonic(), 480.0, pf=0.2) is True
    assert fired == [True]
    s2, sp2, fired2 = held_reply_session(early_retest=False, early_tau=0.99)
    sp2.rec = {"probs": {P.DECISION_NAME[P.SPEAK]: 0.94}}
    assert s2._early_check(time.monotonic(), 480.0, pf=0.2) is False
    assert fired2 == []

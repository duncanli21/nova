"""A speculation trigger held back by a per-word decision in flight (harness/session.py:
_on_head, _decide_loop): it fires once that decision returns, so the early endpoint does not
depend on a decision fitting inside one 80 ms head frame. A real MicroSession on
handoff_fakes.Live; each decision returns only when the test releases it and each peek is
answered by the test, so the order of events is the test's, not the clock's."""

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import SIL_HALF, SPEAK_P, FakeHttp, FakeResponse, Live  # noqa: E402
from speakrail.harness import async_results  # noqa: E402
from speakrail.harness import protocol as P  # noqa: E402
from speakrail.harness import session as MS  # noqa: E402

SETTLE_TURNS = 50  # event-loop turns for what a step started to run to its next wait
SPEECH_FRAMES = 4  # as Live.turn
QUIET_FRAMES = 10  # 800 ms of pause below spec_tau
SIL_LOW = [0.02, 0.2, 0.05, 0.02, 0.06]  # silent, P(fire) 0.22: under spec_tau (0.5)
SURE = -0.0001  # the logprob of the chosen decision: p(speak) clears early_tau
UNSURE = -12.0
# timings, and the context length (the system prompt has today's date)
VOLATILE = ("t", "ms", "age_ms", "lag_ms", "fed_ms", "ctx")


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(home=str(tmp_path / "home"))
    monkeypatch.setattr(async_results, "_subs", [])
    return tmp_path


async def settle():
    for _ in range(SETTLE_TURNS):
        await asyncio.sleep(0)


def _sse(*chunks):
    return [f"data: {json.dumps(c)}" for c in chunks] + ["data: [DONE]"]


class Model:
    """the speakrail model: speak after <complete>, listen otherwise (yield over our speech);
    each decision is held until release()"""

    def __init__(self):
        self.held: list[asyncio.Future] = []

    def route(self, req):
        b = req["json"]
        ids = b["prompt"]
        if b.get("stream"):
            return FakeResponse(
                lines=_sse(
                    {"choices": [{"text": "Sure. ", "finish_reason": None}]},
                    {"choices": [{"text": "", "finish_reason": "stop", "stop_reason": P.SPEAK}]},
                )
            )
        allowed = b.get("allowed_token_ids")
        if not allowed:
            return FakeResponse(body={"choices": [{"text": "", "logprobs": None}]})
        if P.SPEAK in allowed:
            dec = P.SPEAK if ids[-1] == P.IDS["<complete>"] else P.LISTEN
        else:
            dec = P.YIELD
        top = {f"token_id:{i}": (SURE if i == dec else UNSURE) for i in allowed}
        logprobs = {"tokens": [f"token_id:{dec}"], "top_logprobs": [top]}
        body = {"choices": [{"text": "", "logprobs": logprobs}]}
        gate = asyncio.get_running_loop().create_future()
        self.held.append(gate)

        async def later():
            await gate
            return FakeResponse(body=body)

        return later()


class Peeks:
    """the ASR: records each peek; answer() replies to the oldest with the words given"""

    def __init__(self, lv):
        self.lv, self.asked = lv, []

    async def send(self, msg):
        m = json.loads(msg)
        if m.get("type") == "peek":
            self.asked.append(m["id"])

    async def close(self):
        pass

    def answer(self, *words):
        start = self.lv.audio_ms
        ws = [{"text": w, "start": start, "end": start + 200} for w in words]
        ev = {"type": "transcript.peek", "id": self.asked.pop(0), "ms": 40, "words": ws}
        self.lv.s._on_peek({**ev, "text": " ".join(words)}, time.monotonic())


class Scene:
    def __init__(self, log_dir):
        self.lv = Live(log_dir)
        self.s = self.lv.s
        self.model = Model()
        self.s.http = FakeHttp({"/v1/completions": self.model.route})
        self.asr = self.s.asr_ws = Peeks(self.lv)

    async def start(self):
        self.lv.start()
        await settle()

    def head(self, p):
        """one head frame, nothing else run yet"""
        lv = self.lv
        lv.audio_ms += 80
        lv.frame += 80
        self.s.clock.push(1280, time.monotonic())
        self.s._on_head({"type": "turn", "t": lv.frame, "p": p}, time.monotonic(), 0.0)

    async def frame(self, p):
        """one head frame, at once (no 80 ms wait), and what it started"""
        self.head(p)
        await settle()

    async def speech(self):
        """the user speaks long enough for Live.words' timestamps to fall after the session start"""
        for _ in range(SPEECH_FRAMES):
            await self.frame(SPEAK_P)

    async def words(self, *ws):
        self.lv.words(*ws)
        await settle()

    async def release(self):
        """the oldest decision in flight returns"""
        self.model.held.pop(0).set_result(None)
        await settle()

    async def answer(self, *words):
        self.asr.answer(*words)
        await settle()

    def specs(self):
        return self.lv.types("spec")

    async def blocked(self):
        """the user said words; a silent frame over spec_tau comes while their decision runs"""
        await self.start()
        await self.speech()
        await self.words("What's", "the", "weather")
        assert len(self.model.held) == 1
        await self.frame(SIL_HALF)
        assert self.specs() == []
        return self.lv.frame

    def order(self):
        """the events up to the endpoint, without their timings"""
        events = self.lv.events
        upto = next(i for i, e in enumerate(events) if e["type"] == "endpoint")
        return [{k: v for k, v in e.items() if k not in VOLATILE} for e in events[: upto + 1]]


def play(env, scene_fn):
    async def go():
        sc = Scene(env / "session")
        try:
            return sc, await scene_fn(sc)
        finally:
            await sc.s.close()

    return asyncio.run(go())


def test_a_blocked_trigger_fires_the_spec_when_the_decision_returns_and_early_follows(env):
    async def scene(sc):
        trigger = await sc.blocked()
        await sc.release()
        assert [(e["frame_ms"], e["early"]) for e in sc.specs()] == [(trigger, False)]
        await sc.answer("in", "Berlin?")
        await sc.release()
        await sc.frame(SIL_HALF)

    sc, _ = play(env, scene)
    assert len(sc.specs()) == 1
    assert [e["decision"] for e in sc.lv.types("spec_decided")] == ["speak"]
    assert len(sc.lv.types("early")) == 1
    assert [e["reason"] for e in sc.lv.types("arm")] == ["early"]
    assert [e["reason"] for e in sc.lv.types("endpoint")] == ["early+spec"]
    assert sc.lv.types("error") == []


def test_a_speech_frame_before_the_decision_returns_cancels_the_wanted_spec(env):
    async def scene(sc):
        await sc.blocked()
        await sc.frame(SPEAK_P)
        await sc.release()

    sc, _ = play(env, scene)
    assert sc.specs() == []


def test_the_turn_closing_before_the_decision_returns_cancels_the_wanted_spec(env):
    async def scene(sc):
        await sc.blocked()
        sc.s._close_user_turn(False)
        await sc.words("Also")  # a new turn; its word waits for the decision in flight
        await sc.release()
        await sc.release()

    sc, _ = play(env, scene)
    assert sc.specs() == []


def test_a_chat_reset_before_the_decision_returns_cancels_the_wanted_spec(env):
    async def scene(sc):
        await sc.blocked()
        sc.s._do_reset()
        await sc.release()

    sc, _ = play(env, scene)
    assert sc.specs() == []


def test_a_held_back_spec_fires_once(env):
    """the spec it started is discarded by a new word: that word's decision returning does not
    start another one"""

    async def scene(sc):
        await sc.blocked()
        await sc.release()
        await sc.words("in")
        await sc.release()

    sc, _ = play(env, scene)
    assert len(sc.specs()) == 1
    assert [e["why"] for e in sc.lv.types("spec_discard")] == ["new words"]


def _rule_closed(s):
    s.rule_open = False


def _spec_running(s):
    s.mspec = MS.Spec(time.monotonic(), 0.0, len(s.ctx.ids), len(s.turn.words))


def _endpoint_pending(s):
    s.pending_fire = {"id": 0.0, "t": time.monotonic()}


def _agent_speaking(s):
    s._agent_speaking = lambda: True


def _no_words(s):
    s.turn.words.clear()


def _spec_off(s):
    s.cfg.spec = False


def _peek_off(s):
    s.cfg.peek = False


CONDITIONS = [
    _rule_closed,
    _spec_running,
    _endpoint_pending,
    _agent_speaking,
    _no_words,
    _spec_off,
    _peek_off,
]


@pytest.mark.parametrize("condition", CONDITIONS)
def test_each_condition_still_stops_the_held_back_spec(env, condition):
    async def scene(sc):
        await sc.blocked()
        condition(sc.s)
        await sc.release()

    sc, _ = play(env, scene)
    assert sc.specs() == []


@pytest.mark.parametrize("setting", [_spec_off, _peek_off])
def test_speculation_or_peek_off_starts_no_spec_on_a_silent_frame(env, setting):
    """the switch slow machines get (resolver): no spec, held back or not"""

    async def scene(sc):
        setting(sc.s)
        await sc.start()
        await sc.speech()
        await sc.words("What's", "the", "weather")
        await sc.release()
        await sc.frame(SIL_HALF)

    sc, _ = play(env, scene)
    assert sc.specs() == []


def test_a_held_back_trigger_whose_recheck_fails_is_dropped_not_kept_for_a_later_call(env):
    """the trigger belongs to the call in flight: once that call returns it is gone, whether it
    fired or not, so a later call (a late word in a pause below spec_tau) starts no spec"""

    async def scene(sc):
        await sc.blocked()
        _endpoint_pending(sc.s)
        await sc.release()
        assert sc.specs() == []
        sc.s.pending_fire = None
        for _ in range(QUIET_FRAMES):
            await sc.frame(SIL_LOW)
        await sc.words("add")
        await sc.release()

    sc, _ = play(env, scene)
    assert sc.specs() == []


def test_a_silent_frame_below_spec_tau_while_a_call_runs_starts_no_spec(env):
    async def scene(sc):
        await sc.start()
        await sc.speech()
        await sc.words("What's", "the", "weather")
        await sc.frame(SIL_LOW)
        await sc.release()

    sc, _ = play(env, scene)
    assert sc.specs() == []


def test_a_trigger_with_a_word_queued_but_not_taken_waits_for_that_words_call(env):
    """the word arrives on the trigger frame's tick: the loop has not taken it yet (not busy, the
    queue not empty), so the spec waits for that word's call"""

    async def scene(sc):
        await sc.start()
        await sc.speech()
        sc.lv.words("What's", "the", "weather")
        sc.head(SIL_HALF)
        await settle()
        assert sc.specs() == []
        assert len(sc.model.held) == 1
        await sc.release()

    sc, _ = play(env, scene)
    assert len(sc.specs()) == 1


def test_the_held_back_spec_waits_until_every_queued_word_is_decided(env):
    """a word queued behind the call in flight: the spec starts after its call too, not between the
    two (a fork taken there is discarded once that word reaches the context)"""

    async def scene(sc):
        await sc.blocked()
        await sc.words("in")
        await sc.release()
        assert sc.specs() == []
        await sc.release()

    sc, _ = play(env, scene)
    types = [e["type"] for e in sc.lv.events if e["type"] in ("decision", "spec")]
    assert types == ["decision", "decision", "spec"]


# The events of a turn whose trigger was not blocked, as the code before the held-back spec
# gave them (timings left out): they must not change.
def _chose(name):
    return {k: (1.0 if k == name else 0.0) for k in IDLE_SET}


def _decision(name, why):
    return {"type": "decision", "set": "idle", "decision": name, "probs": _chose(name), "why": why}


def _word(text, start, **peek):
    w = {"type": "word", "text": text, "raw": " " + text, "start": start, "end": start + 200.0}
    return {**w, "turn": 0, **peek}


IDLE_SET = ("speak", "interrupt", "listen", "listen_muted", "interject")
HEAD = {"type": "head", "armed": False, "agent": False}
TEXT = "What's the weather in Berlin?"
UNBLOCKED = [
    *(
        {**HEAD, "frame_ms": f, "p": SPEAK_P, "spec": False, "turn": None}
        for f in (80.0, 160.0, 240.0, 320.0)
    ),
    *(_word(w, 20.0) for w in ("What's", "the", "weather")),
    _decision("listen", "word"),
    {**HEAD, "frame_ms": 400.0, "p": SIL_HALF, "spec": False, "turn": 0},
    {"type": "spec", "turn": 0, "frame_ms": 400.0, "early": False},
    {"type": "spec_peek", "n_words": 2, "text": "in Berlin?", "turn": 0},
    {"type": "spec_decided", "decision": "speak", "probs": _chose("speak")},
    {**HEAD, "frame_ms": 480.0, "p": SIL_HALF, "spec": True, "turn": 0},
    {"type": "early", "frame_ms": 480.0, "p_speak": 1.0, "pf": 0.62, "shadow": False},
    {"type": "arm", "reason": "early", "frame_ms": 480.0},
    *(_word(w, 400.0, peek=True) for w in ("in", "Berlin?")),
    _decision("speak", "complete (spec)"),
    {
        "type": "endpoint",
        "turn": 0,
        "text": TEXT,
        "reason": "early+spec",
        "head_hits": 0,
        "silence_fallback": False,
    },
]


def test_nothing_blocked_gives_the_same_events_as_before(env):
    async def scene(sc):
        await sc.start()
        await sc.speech()
        await sc.words("What's", "the", "weather")
        await sc.release()
        await sc.frame(SIL_HALF)
        await sc.answer("in", "Berlin?")
        await sc.release()
        await sc.frame(SIL_HALF)

    sc, _ = play(env, scene)
    assert sc.order() == UNBLOCKED

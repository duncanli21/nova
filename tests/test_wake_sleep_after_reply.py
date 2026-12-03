"""The wake gate's one way to put her to sleep after the reply (`WakeGate.sleep_after_reply`),
which the goodbye path and a plugin's phrase both take."""

import asyncio

import pytest
from speakrail.harness import wake

BYE_LINE = "(wake gate: goodbye heard, sleeping after the reply)"


@pytest.fixture
def gate_on(cfg):
    cfg(assistant_name="Nova", wake="", wake_variants="", wake_on="on")


# ---------------------------------------------------------------- the one sleep after the reply


class Seat:
    def __init__(self):
        self.lines, self.sent = [], []

    def _line(self, text):
        self.lines.append(text)

    def send(self, obj):
        self.sent.append(obj)


@pytest.fixture
def gate(gate_on):
    return wake.WakeGate(Seat())


def say(gate, text, t=100.0):
    ws = [{"text": w, "start": i * 300, "end": i * 300 + 250} for i, w in enumerate(text.split())]
    return gate.filter("transcript", {"words": ws}, t)


def test_goodbye_still_sleeps_after_the_reply_with_the_same_line(gate):
    gate.awake = True
    say(gate, "okay bye Nova")
    assert gate.bye_at is not None
    assert gate.s.lines == [BYE_LINE]
    gate.on_speech_end()
    assert not gate.awake
    assert gate.s.lines == [BYE_LINE, "(wake gate: asleep, goodbye)"]


def test_goodbye_said_twice_arms_the_sleep_once(gate):
    gate.awake = True
    say(gate, "bye Nova")
    say(gate, "good night Nova")
    assert gate.s.lines == [BYE_LINE]


def test_sleep_after_reply_arms_once_and_only_while_awake(gate):
    assert gate.sleep_after_reply("dismissed") is False
    assert gate.bye_at is None and gate.s.lines == []
    gate.awake = True
    assert gate.sleep_after_reply("dismissed") is True
    assert gate.sleep_after_reply("again") is False
    assert gate.s.lines == ["(wake gate: dismissed, sleeping after the reply)"]


def test_sleep_after_reply_cuts_a_long_reason(gate):
    gate.awake = True
    gate.sleep_after_reply("x" * 500)
    assert gate.s.lines == [f"(wake gate: {'x' * wake.WHY_MAX_CHARS}, sleeping after the reply)"]


def test_with_no_reply_the_armed_sleep_comes_after_the_fallback(gate, monkeypatch):
    gate.awake = True
    gate.s.turn = gate.s.R = None
    gate.sleep_after_reply("dismissed")
    gate.bye_at -= 9  # past the no-reply wait

    async def one_tick():
        task = asyncio.ensure_future(gate.loop())
        await asyncio.sleep(0.4)
        task.cancel()

    asyncio.run(one_tick())
    assert not gate.awake
    assert gate.s.lines[-1] == "(wake gate: asleep, goodbye (no reply))"

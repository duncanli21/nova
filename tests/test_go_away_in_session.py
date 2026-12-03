"""The go_away plugin in a real session: while the wake gate is on and she is awake, "go away",
"stop listening" or "go to sleep" put her to sleep once the current reply has played, the old
fork's dismissal; without the gate, asleep, from her own voice or a peek it does nothing."""

import asyncio
import itertools
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import plugins
from speakrail.harness import async_results, cascade
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent
WORD_MS = 200
STEP_MS = 250  # words of one phrase, close together
EVENT_GAP_MS = 2000  # a pause before each new event: the wake gate's start-of-phrase rule
DISMISSED = "(wake gate: dismissed, sleeping after the reply)"


@pytest.fixture
def enable(tmp_path, cfg, monkeypatch):
    """the shipped go_away plugin, switched on as the only plugin"""
    cfg(home=str(tmp_path / "home"), assistant_name="Nova", wake="", wake_variants="")
    monkeypatch.setattr(async_results, "_subs", [])
    root = tmp_path / "plugins"
    shutil.copytree(
        ROOT / "plugins" / "go_away",
        root / "go_away",
        ignore=shutil.ignore_patterns("tests", "__pycache__"),
    )
    registry = plugins.load(
        [root], {"go_away": {"enabled": True}}, reserved_tools=set(), context=plugins.app_context
    )
    assert [s.state for s in registry.statuses] == ["on"], registry.statuses
    plugins.activate(registry)
    yield
    plugins.activate(plugins.Registry())


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


class Mic:
    """the ASR socket: the given messages, then the end of the stream"""

    def __init__(self, msgs):
        self.msgs = list(msgs)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.msgs:
            raise StopAsyncIteration
        return self.msgs.pop(0)


class Ear:
    """A session with the model, ASR and TTS left out, fed ASR events as the socket would."""

    def __init__(self):
        self.sent = []
        self.s = ms.MicroSession(
            cascade.Cfg(search="off"), Hub(), self.sent.append, mcfg=ms.MicroCfg(bias={})
        )
        self.s.llm.warm = quiet
        self.s.http = SimpleNamespace(close=quiet)
        self.ms = itertools.count(1000, EVENT_GAP_MS)

    def words(self, text: str) -> list[dict]:
        start = next(self.ms)
        return [
            {"text": w, "start": start + i * STEP_MS, "end": start + i * STEP_MS + WORD_MS}
            for i, w in enumerate(text.split())
        ]

    async def feed(self, *events: dict) -> None:
        await self.s._asr_reader(Mic([json.dumps(ev) for ev in events]), self.s.asr_gen, 0.0)

    async def say(self, *texts: str) -> None:
        """one final transcript event per text"""
        await self.feed(*({"type": "transcript", "words": self.words(t)} for t in texts))

    def lines(self, marker: str) -> list[str]:
        return [line[line.index(marker) :] for line in self.s.tl if marker in line]


def in_session(scene):
    async def main():
        ear = Ear()
        try:
            await scene(ear)
        finally:
            await ear.s.close()
        return ear

    return asyncio.run(main())


@pytest.fixture
def gate_on(cfg):
    cfg(wake_on="on")


def test_go_away_sleeps_after_the_reply(gate_on, enable):
    async def scene(ear):
        await ear.say("Nova no go away")
        assert ear.s.wake.bye_at is not None and ear.s.wake.awake
        ear.s.wake.on_speech_end()
        assert not ear.s.wake.awake

    ear = in_session(scene)
    assert ear.lines("(wake gate: dismissed") == [DISMISSED]
    assert ear.lines("(phrase: ") == ["(phrase: go_away heard 'go away')"]


@pytest.mark.parametrize("said", ["stop listening", "go to sleep"])
def test_the_other_phrases_sleep_after_the_reply_too(gate_on, enable, said):
    async def scene(ear):
        await ear.say(f"Nova {said}")
        assert ear.s.wake.bye_at is not None

    assert in_session(scene).lines("(wake gate: dismissed") == [DISMISSED]


def test_stop_listening_split_across_events(gate_on, enable):
    async def scene(ear):
        await ear.say("Nova please stop", "listening")
        assert ear.s.wake.bye_at is not None

    in_session(scene)


def test_normal_speech_does_not_dismiss(gate_on, enable):
    async def scene(ear):
        await ear.say("Nova should the go signal come away from here")
        assert ear.s.wake.awake and ear.s.wake.bye_at is None

    assert in_session(scene).lines("(wake gate: dismissed") == []


def test_without_the_wake_gate_nothing_happens_and_nothing_fails(cfg, enable):
    cfg(wake_on="off")

    async def scene(ear):
        assert ear.s.wake is None
        await ear.say("go away")

    ear = in_session(scene)
    assert ear.lines("(phrase: ") == ["(phrase: go_away heard 'go away')"]
    assert ear.lines("(wake gate:") == []
    assert not [e for e in ear.sent if isinstance(e, dict) and e.get("type") == "error"]


def test_asleep_nothing_happens(gate_on, enable):
    async def scene(ear):
        await ear.say("go away", "stop listening")
        assert not ear.s.wake.awake and ear.s.wake.bye_at is None

    ear = in_session(scene)
    assert ear.lines("(phrase: ") == [] and ear.lines("(wake gate: dismissed") == []


def test_her_own_words_dropped_as_echo_never_dismiss(gate_on, enable):
    async def scene(ear):
        await ear.say("Nova hello")
        ear.s._echo_gate = lambda t: True
        ear.s._echo_heard = lambda t: {"go", "away"}
        await ear.say("go away")
        assert ear.lines("(echo dropped: ") == ["(echo dropped: go away)"]
        assert ear.s.wake.bye_at is None

    assert in_session(scene).lines("(phrase: ") == []


def test_peek_words_never_dismiss_and_the_final_words_do_once(gate_on, enable):
    async def scene(ear):
        await ear.say("Nova hello")
        words = ear.words("go away")
        ear.s.pending_fire = {"id": "p1"}
        await ear.feed({"type": "transcript.peek", "id": "p1", "words": words})
        assert ear.s.wake.bye_at is None
        await ear.feed({"type": "transcript", "words": [dict(w) for w in words]})
        assert ear.s.wake.bye_at is not None

    assert in_session(scene).lines("(wake gate: dismissed") == [DISMISSED]

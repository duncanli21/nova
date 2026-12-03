"""Plugins act on phrases the user says (`Plugin.phrase`), in a session: which heard words core
matches (the user's final words after the wake gate and the echo filter, never a peek's, never
her own voice), and the handler's context."""

import asyncio
import itertools
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import plugins
from speakrail.harness import async_results, cascade
from speakrail.harness import session as ms

WORD_MS = 200
STEP_MS = 250  # words of one phrase, close together
EVENT_GAP_MS = 2000  # a pause before each new event: the wake gate's start-of-phrase rule

PHRASES = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
HEARD = []


@plugin.phrase("go away", "Stop listening!")
def gone(ctx, phrase):
    HEARD.append(("gone", phrase, ctx.session_key, ctx.sleep_after_reply("dismissed")))


@plugin.phrase("away")
def away(ctx, phrase):
    HEARD.append(("away", phrase))


@plugin.phrase("make it break")
def breaks(ctx, phrase):
    raise RuntimeError("the handler broke")
"""

SECOND = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
HEARD = []


@plugin.phrase("go away")
def also(ctx, phrase):
    HEARD.append(("second", phrase))
"""

# A phrase that ends on the wake word: only it could span a sleep and the wake that follows (the
# gate puts the name between them), so it shows whether the window was cleared.
SPANS = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
HEARD = []


@plugin.phrase("go nova")
def spans(ctx, phrase):
    HEARD.append(phrase)
"""


# ---------------------------------------------------------------- in a session


def write_plugin(root: Path, name: str, code: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "d"\nversion = "1"\ncontacts = []\n'
        "hosted_model = false\nsecrets = []\npython_requires = []\n[config]\n",
        encoding="utf-8",
    )
    (folder / "plugin.py").write_text(code, encoding="utf-8")


@pytest.fixture
def enable(tmp_path, cfg, monkeypatch):
    """enable(name=code, ...) loads those plugins, in that order, as the active registry."""
    cfg(home=str(tmp_path / "home"))
    monkeypatch.setattr(async_results, "_subs", [])

    def go(**sources: str) -> plugins.Registry:
        root = tmp_path / "plugins"
        for name, code in sources.items():
            write_plugin(root, name, code)
        registry = plugins.load(
            [root],
            {name: {"enabled": True} for name in sources},
            reserved_tools=set(),
            context=plugins.app_context,
        )
        assert all(s.state == "on" for s in registry.statuses), registry.statuses
        plugins.activate(registry)
        return registry

    yield go
    plugins.activate(plugins.Registry())


@pytest.fixture
def gate_on(cfg):
    cfg(assistant_name="Nova", wake="", wake_variants="", wake_on="on")


@pytest.fixture
def gate_off(cfg):
    cfg(wake="", wake_on="off")


def heard(name="demo") -> list:
    return sys.modules[f"nova_plugins.{name}"].HEARD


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
        assert not [e for e in self.sent if isinstance(e, dict) and e.get("type") == "error"]

    async def say(self, *texts: str) -> None:
        """one final transcript event per text"""
        await self.feed(*({"type": "transcript", "words": self.words(t)} for t in texts))

    def lines(self, marker: str) -> list[str]:
        """the timeline lines that start with `marker`, without their time"""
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


def fired(ear) -> list[str]:
    return ear.lines("(phrase: ")


def test_a_phrase_fires_its_handler_with_the_phrase_as_registered(enable, gate_off):
    enable(demo=PHRASES)

    async def scene(ear):
        await ear.say("okay please stop listening now")

    ear = in_session(scene)
    assert heard() == [("gone", "Stop listening!", ear.s.session_key, False)]
    assert fired(ear) == ["(phrase: demo heard 'Stop listening!')"]


def test_a_phrase_split_over_two_transcript_events_fires_once(enable, gate_off):
    enable(demo=PHRASES)

    async def scene(ear):
        await ear.say("please stop", "listening")
        await ear.say("listening")

    in_session(scene)
    assert [h[:2] for h in heard()] == [("gone", "Stop listening!")]


def spaced(first: str, second: str, gap_ms: float) -> list[dict]:
    """two words, `gap_ms` from the end of the first to the start of the second"""
    return [
        {"text": first, "start": 1000, "end": 1000 + WORD_MS},
        {"text": second, "start": 1000 + WORD_MS + gap_ms, "end": 1000 + 2 * WORD_MS + gap_ms},
    ]


@pytest.mark.parametrize(("gap_ms", "fires"), [(2500, False), (1000, True)])
def test_a_long_pause_inside_a_phrase_breaks_it(enable, gate_off, gap_ms, fires):
    enable(demo=PHRASES, second=SECOND)

    async def scene(ear):
        first, second = spaced("go", "away", gap_ms)
        await ear.feed({"type": "transcript", "words": [first]})
        await ear.feed({"type": "transcript", "words": [second]})

    in_session(scene)
    assert (heard("second") == [("second", "go away")]) is fires


def test_plain_speech_with_the_words_apart_does_not_fire(enable, gate_off):
    enable(demo=PHRASES)

    async def scene(ear):
        await ear.say("should the go signal come back from here")

    ear = in_session(scene)
    assert heard() == [] and fired(ear) == []


def test_a_longer_and_a_shorter_phrase_on_one_word_both_fire_in_order(enable, gate_off):
    enable(demo=PHRASES, second=SECOND)

    async def scene(ear):
        await ear.say("just go away")

    ear = in_session(scene)
    assert [h[:2] for h in heard()] == [("gone", "go away"), ("away", "away")]
    assert heard("second") == [("second", "go away")]
    assert fired(ear) == [
        "(phrase: demo heard 'go away')",
        "(phrase: demo heard 'away')",
        "(phrase: second heard 'go away')",
    ]


def test_without_the_wake_gate_sleep_after_reply_changes_nothing(enable, gate_off):
    enable(demo=PHRASES)

    async def scene(ear):
        assert ear.s.wake is None
        await ear.say("go away")

    ear = in_session(scene)
    assert heard()[0][3] is False
    assert ear.lines("(wake gate:") == []


def test_peek_words_never_fire_and_the_final_words_that_repeat_them_fire_once(enable, gate_off):
    """the peek delivers the words early; the live stream re-emits them, which _on_words drops as
    a duplicate of the peek: the phrase fires from those final words, once"""
    enable(demo=PHRASES)

    async def scene(ear):
        words = ear.words("go away")
        ear.s.pending_fire = {"id": "p1"}
        await ear.feed({"type": "transcript.peek", "id": "p1", "words": words})
        assert [w["text"] for w in ear.s.turn.words] == ["go", "away"]  # the peek's, taken
        assert heard() == []
        await ear.feed({"type": "transcript", "words": [dict(w) for w in words]})
        assert [w["text"] for w in ear.s.turn.words] == ["go", "away"]  # no second copy

    in_session(scene)
    assert [h[:2] for h in heard()] == [("gone", "go away"), ("away", "away")]


def test_words_the_echo_filter_drops_never_fire(enable, gate_off):
    enable(demo=PHRASES)

    async def scene(ear):
        ear.s._echo_gate = lambda t: True
        ear.s._echo_heard = lambda t: {"go", "away"}
        await ear.say("go away")
        assert ear.lines("(echo dropped: ") == ["(echo dropped: go away)"]

    ear = in_session(scene)
    assert heard() == [] and fired(ear) == []


def test_a_handler_that_raises_is_logged_by_plugin_without_the_users_words(
    enable, gate_off, caplog
):
    enable(demo=PHRASES)

    async def scene(ear):
        with caplog.at_level(logging.ERROR):
            await ear.say("secretive words then make it break")
            await ear.say("go away")

    ear = in_session(scene)
    assert fired(ear) == [
        "(phrase: demo heard 'make it break')",
        "(phrase: demo heard 'go away')",
        "(phrase: demo heard 'away')",
    ]
    (record,) = [r for r in caplog.records if "phrase handler" in r.getMessage()]
    assert record.name == "nova_plugins.demo"
    assert "demo" in record.getMessage() and "breaks" in record.getMessage()
    assert "secretive" not in caplog.text


# ---------------------------------------------------------------- with the wake gate


def test_asleep_no_phrase_fires(enable, gate_on):
    enable(demo=PHRASES)

    async def scene(ear):
        await ear.say("go away", "stop listening")

    ear = in_session(scene)
    assert not ear.s.wake.awake
    assert heard() == [] and fired(ear) == []


def test_awake_a_phrase_arms_the_sleep_after_the_reply_once(enable, gate_on):
    enable(demo=PHRASES)

    async def scene(ear):
        await ear.say("Nova go away")
        assert ear.s.wake.bye_at is not None
        await ear.say("stop listening")
        ear.s.wake.on_speech_end()

    ear = in_session(scene)
    assert [h[3] for h in heard() if h[0] == "gone"] == [True, False]
    assert ear.lines("(wake gate:") == [
        "(wake gate: awake on 'Nova')",
        "(wake gate: dismissed, sleeping after the reply)",
        "(wake gate: asleep, goodbye)",
    ]


def test_the_window_clears_when_she_sleeps(enable, gate_on):
    enable(window=SPANS)

    async def scene(ear):
        await ear.say("Nova please go")
        ear.s.wake._sleep("test")
        await ear.say("Nova play")  # wakes her: "go" was before the sleep

    ear = in_session(scene)
    assert heard("window") == [] and fired(ear) == []


def test_the_window_clears_when_she_wakes(enable, gate_on):
    enable(window=SPANS)

    async def scene(ear):
        await ear.say("Nova please go")
        ear.s.wake.awake = False  # asleep without the sleep's own clearing
        await ear.say("Nova play")

    ear = in_session(scene)
    assert heard("window") == [] and fired(ear) == []


def test_a_phrase_with_the_wake_word_in_it_fires_while_awake(enable, gate_on):
    enable(window=SPANS)

    async def scene(ear):
        await ear.say("Nova play")
        await ear.say("let us go Nova")

    in_session(scene)
    assert heard("window") == ["go nova"]


def test_the_window_clears_on_a_conversation_reset(enable, gate_off):
    enable(demo=PHRASES)

    async def scene(ear):
        await ear.say("please go")
        ear.s.reset_due = ""
        ear.s._do_reset()
        await ear.say("away")

    in_session(scene)
    assert [h[0] for h in heard()] == ["away"]

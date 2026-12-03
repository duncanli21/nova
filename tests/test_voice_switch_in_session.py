"""The voice_switch plugin in a real session: "switch to <voice> voice" and its other forms pick a
voice the TTS server lists, from the reply to that very phrase, and the pick lasts like the
drawer's; "switch back to normal voice" restores the default. persona_switch keeps working
beside it."""

import asyncio
import itertools
import json
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import async_results, cascade, drawer, voice_choice
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent
ROWS = [
    {"id": "alpha", "saved": True},
    {"id": "bogo", "saved": True},
    {"id": "cartoon-evil", "saved": True},
]


@pytest.fixture
def enable(request, tmp_path, cfg, monkeypatch):
    """voice_switch (and the plugins a test names by indirect parametrize) as the only plugins;
    the server lists ROWS and the settings' voice is alpha"""
    cfg(
        home=str(tmp_path / "home"),
        settings_file=str(tmp_path / "settings.json"),
        persona_dir=str(tmp_path / "personas"),
        tts_engine="breeze",
        voice="alpha",
        persona="nova",
        assistant_name="Juno",
        wake_on="off",
        wake="",
    )
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(voice_choice, "_server_rows", lambda: ROWS)
    monkeypatch.setattr(voice_choice, "_engine", "breeze")
    monkeypatch.setattr(voice_choice, "_known", None)
    monkeypatch.setattr(voice_choice, "_ids", [])
    voice_choice.reload()
    names = getattr(request, "param", ("voice_switch",))
    root = tmp_path / "plugins"
    for name in names:
        shutil.copytree(
            ROOT / "plugins" / name,
            root / name,
            ignore=shutil.ignore_patterns("tests", "__pycache__"),
        )
    registry = plugins.load(
        [root],
        {name: {"enabled": True} for name in names},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    assert {s.state for s in registry.statuses} == {"on"}, registry.statuses
    plugins.activate(registry)
    yield
    plugins.activate(plugins.Registry())


class Worker:
    device = "cpu"
    stats = {"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}

    def __init__(self):
        self.said = []

    def say(self, seg):
        self.said.append((seg.text, seg.voice))

    def kill(self, utt):
        pass


class Hub:
    engine = "breeze"

    def __init__(self):
        self.worker = Worker()
        self.phrase_cache = None


async def quiet(*args, **kwargs):
    return None


class Mic:
    def __init__(self, msgs):
        self.msgs = list(msgs)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.msgs:
            raise StopAsyncIteration
        return self.msgs.pop(0)


class Ear:
    """A session with the model, ASR and TTS left out, fed final transcripts as the socket would."""

    def __init__(self):
        self.s = ms.MicroSession(
            cascade.Cfg(search="off"), Hub(), lambda *a: None, mcfg=ms.MicroCfg(bias={})
        )
        self.s.llm.warm = quiet
        self.s.http = SimpleNamespace(close=quiet)
        self.ms = itertools.count(1000, 4000)
        self.replies = itertools.count(1)

    async def say(self, *texts: str) -> None:
        for text in texts:
            start = next(self.ms)
            words = [
                {"text": w, "start": start + i * 250, "end": start + i * 250 + 200}
                for i, w in enumerate(text.split())
            ]
            ev = {"type": "transcript", "words": words}
            await self.s._asr_reader(Mic([json.dumps(ev)]), self.s.asr_gen, 0.0)

    def reply(self, text: str = "Hello.") -> None:
        """the reply to what was just said, as the decide loop would cut it"""
        reply = ms.Reply("speak", next(self.replies), cascade.Turn(-1))
        self.s._speak_text(reply, text)
        self.s._flush(reply, final=True)

    @property
    def voices_spoken(self) -> list[str]:
        return [voice for _, voice in self.s.hub.worker.said]

    def lines(self, marker: str) -> list[str]:
        return [line[line.index(marker) :] for line in self.s.tl if marker in line]


def in_session(scene):
    async def main():
        ear = Ear()
        try:
            await ear.s._refresh_voices()
            await scene(ear)
        finally:
            await ear.s.close()
        return ear

    return asyncio.run(main())


def test_the_reply_to_the_phrase_is_spoken_in_the_new_voice_and_the_pick_lasts(enable):
    async def scene(ear):
        ear.reply("Before.")
        await ear.say("okay switch to your bogo voice")
        ear.reply("After.")

    ear = in_session(scene)
    assert ear.voices_spoken == ["alpha", "bogo"]
    assert ear.lines("(voice -> ") == ["(voice -> bogo)"]
    assert config.CFG.voice == "bogo"
    assert config.read_settings(config.settings_path(config.CFG))["voice"] == "bogo"


@pytest.mark.parametrize(
    "said",
    [
        "switch to bogo voice",
        "switch to the bogo voice",
        "use my bogo voice",
        "use your cartoon evil voice",
    ],
)
def test_each_phrase_form_changes_the_voice(enable, said):
    async def scene(ear):
        await ear.say(said)
        ear.reply()

    ear = in_session(scene)
    assert ear.voices_spoken[-1] == ("cartoon-evil" if "cartoon" in said else "bogo")


@pytest.mark.parametrize(
    "said",
    [
        "i like the bogo voice actors",
        "the bogo voice",
        "bogo voice please",
        "switch to bogo",
        "switch to pirate voice",
    ],
)
def test_speech_that_is_no_phrase_or_names_an_unknown_voice_changes_nothing(enable, said):
    async def scene(ear):
        await ear.say(said)
        ear.reply()

    ear = in_session(scene)
    assert ear.voices_spoken == ["alpha"] and config.CFG.voice == "alpha"
    assert ear.lines("(voice -> ") == []


def test_switch_back_restores_the_default_voice_and_forgets_the_pick(enable):
    async def scene(ear):
        await ear.say("switch to bogo voice")
        ear.reply("In bogo.")
        await ear.say("switch back to your normal voice")
        ear.reply("Normal again.")

    ear = in_session(scene)
    default = voice_choice.default_voice()
    assert ear.voices_spoken == ["bogo", default]
    assert config.CFG.voice == default
    assert "voice" not in config.read_settings(config.settings_path(config.CFG))
    assert ear.lines("(voice -> ") == ["(voice -> bogo)", "(voice -> default)"]


def test_a_voice_the_server_gained_is_a_phrase_in_the_next_session(enable, monkeypatch):
    async def first(ear):
        await ear.say("switch to dora voice")
        assert config.CFG.voice == "alpha"

    in_session(first)
    monkeypatch.setattr(
        voice_choice, "_server_rows", lambda: [*ROWS, {"id": "dora", "saved": True}]
    )

    async def second(ear):
        assert "dora" in ear.s.voice_names
        await ear.say("switch to dora voice")
        ear.reply()

    ear = in_session(second)
    assert ear.voices_spoken == ["dora"]


def test_the_prompt_lists_the_voices_and_says_only_the_system_switches(enable):
    async def scene(ear):
        assert 'by saying "switch to <name> voice"' in ear.s.system
        assert "alpha, bogo, cartoon evil" in ear.s.system
        await ear.say("switch to bogo voice")
        assert "alpha, bogo, cartoon evil" in ear.s.system  # the list does not change with the pick

    in_session(scene)


def test_the_prompt_says_nothing_of_voices_when_the_plugin_is_off(cfg, tmp_path, monkeypatch):
    cfg(
        home=str(tmp_path / "home"),
        assistant_name="Juno",
        wake_on="off",
        wake="",
        tts_engine="breeze",
    )
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(voice_choice, "_server_rows", lambda: ROWS)
    monkeypatch.setattr(voice_choice, "_engine", "breeze")
    voice_choice.reload()
    plugins.activate(plugins.Registry())

    async def scene(ear):
        assert 'voice"' not in ear.s.system and "alpha" not in ear.s.system

    in_session(scene)


def test_an_engine_with_one_voice_lists_none_and_no_phrase_switches(enable, monkeypatch):
    monkeypatch.setattr(voice_choice, "_engine", "pocket")

    async def scene(ear):
        assert "switch to <name> voice" not in ear.s.system
        await ear.say("switch to bogo voice")

    in_session(scene)
    assert config.CFG.voice == "alpha"


@pytest.mark.parametrize("enable", [("voice_switch", "persona_switch")], indirect=True)
def test_persona_phrases_keep_working_beside_the_voice_ones(enable):
    async def scene(ear):
        await ear.say("switch to evil mode")
        assert ear.s.m.persona == "evil"
        await ear.say("switch to bogo voice")
        assert ear.s.m.persona == "evil" and config.CFG.voice == "bogo"
        ear.reply("Both.")
        await ear.say("switch back to normal mode")
        assert ear.s.m.persona == "nova"
        assert config.CFG.voice == "bogo"  # the persona's way back does not touch the voice

    ear = in_session(scene)
    assert ear.voices_spoken == ["bogo"]
    assert 'switch to <name> mode"' in ear.s.system and 'switch to <name> voice"' in ear.s.system


def test_a_reply_speculated_in_the_old_voice_is_dropped_when_the_phrase_is_heard(enable):
    async def scene(ear):
        s = ear.s
        s.mspec = ms.Spec(time.monotonic(), 0.0, len(s.ctx.ids), 0)
        s.mspec.reply = ms.Reply("speak", 99, cascade.Turn(-1), held=True)
        s.mspec.reply.voice = "alpha"  # held audio, cut in the voice the phrase leaves
        await ear.say("switch to your bogo voice")
        assert s.mspec is None
        ear.reply("Now.")

    ear = in_session(scene)
    assert ear.lines("(spec discarded: voice switch") == ["(spec discarded: voice switch)"]
    assert ear.voices_spoken == ["bogo"]

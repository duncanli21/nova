"""Phrases a plugin makes for each session (`Plugin.phrase_maker`), such as one per listed persona
(`PhraseContext.personas`): what may be registered, when core calls the maker, what it keeps of
what the maker gives, and the test helper reaching a made phrase."""

import asyncio
import itertools
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import plugins
from speakrail.harness import async_results, cascade, persona
from speakrail.harness import session as ms
from speakrail.plugin_api import Plugin, PluginError, made_phrases
from speakrail.plugin_api.testing import FakePhraseContext, call_phrase

MAKER = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
HEARD = []
MADE = []


@plugin.phrase("say static")
def static(ctx, phrase):
    HEARD.append(("static", phrase))


def heard(ctx, phrase):
    HEARD.append(("made", phrase))


@plugin.phrase_maker
def make(ctx):
    MADE.append(tuple(ctx.personas))
    return {f"be {name.replace('-', ' ')}": heard for name in ctx.personas}
"""

GIVES_BAD = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
HEARD = []


def heard(ctx, phrase):
    HEARD.append(phrase)


async def late(ctx, phrase):
    HEARD.append("never")


@plugin.phrase("say static")
def static(ctx, phrase):
    HEARD.append(phrase)


@plugin.phrase_maker
def make(ctx):
    return {
        "": heard,
        "one two three four five six seven": heard,
        "Say static!": heard,
        "async one": late,
        "no arguments": lambda: None,
        5: heard,
        "fine one": heard,
    }
"""

BROKEN = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
HEARD = []
GIVES = []


@plugin.phrase("say static")
def static(ctx, phrase):
    HEARD.append(phrase)


@plugin.phrase_maker
def make(ctx):
    if not GIVES:
        raise RuntimeError("the maker broke")
    return GIVES[0]
"""


# ---------------------------------------------------------------- registration


def test_a_phrase_maker_is_sync_and_takes_the_context():
    async def coroutine(ctx): ...

    def no_context(): ...

    with pytest.raises(PluginError, match="sync"):
        Plugin().phrase_maker(coroutine)
    with pytest.raises(PluginError, match="1 positional"):
        Plugin().phrase_maker(no_context)


def test_phrase_makers_are_kept_in_registration_order():
    plugin = Plugin()

    def one(ctx):
        return {}

    def two(ctx):
        return {}

    assert plugin.phrase_maker(one) is one
    plugin.phrase_maker(two)
    assert plugin.phrase_makers == [one, two]


def test_call_phrase_reaches_a_made_phrase():
    plugin = Plugin()
    heard = []
    plugin.phrase_maker(lambda ctx: {f"be {n}": lambda c, p: heard.append(p) for n in ctx.personas})
    call_phrase(plugin, "Be noir", FakePhraseContext(personas=("nova", "noir")))
    assert heard == ["be noir"]
    with pytest.raises(LookupError, match="be nova, be noir"):
        call_phrase(plugin, "be calm", FakePhraseContext(personas=("nova", "noir")))


def test_two_made_phrases_with_the_same_words_keep_the_first():
    def first(ctx, phrase): ...

    def second(ctx, phrase): ...

    kept, problems = made_phrases({"Be noir!": first, "be noir": second}, set())
    assert [(p.text, p.words, p.fn) for p in kept] == [("Be noir!", ("be", "noir"), first)]
    assert problems == ["phrase 'be noir' is registered twice"]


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
def personas_dir(tmp_path):
    folder = tmp_path / "personas"
    folder.mkdir()
    return folder


@pytest.fixture
def enable(tmp_path, personas_dir, cfg, monkeypatch):
    """enable(code) loads it as the plugin `demo`, the active registry; gives its module"""
    cfg(
        home=str(tmp_path / "home"),
        persona_dir=str(personas_dir),
        persona="nova",
        assistant_name="Juno",
        wake_on="off",
        wake="",
    )
    monkeypatch.setattr(async_results, "_subs", [])

    def go(code: str):
        root = tmp_path / "plugins"
        write_plugin(root, "demo", code)
        registry = plugins.load(
            [root], {"demo": {"enabled": True}}, reserved_tools=set(), context=plugins.app_context
        )
        assert all(s.state == "on" for s in registry.statuses), registry.statuses
        plugins.activate(registry)
        return sys.modules["nova_plugins.demo"]

    yield go
    plugins.activate(plugins.Registry())


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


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

    async def say(self, *texts: str) -> None:
        for text in texts:
            start = next(self.ms)
            words = [
                {"text": w, "start": start + i * 250, "end": start + i * 250 + 200}
                for i, w in enumerate(text.split())
            ]
            ev = {"type": "transcript", "words": words}
            await self.s._asr_reader(Mic([json.dumps(ev)]), self.s.asr_gen, 0.0)

    def lines(self, marker: str) -> list[str]:
        return [line[line.index(marker) :] for line in self.s.tl if marker in line]


def in_session(*texts: str) -> Ear:
    async def main():
        ear = Ear()
        try:
            await ear.say(*texts)
        finally:
            await ear.s.close()
        return ear

    return asyncio.run(main())


def test_a_made_phrase_fires_with_the_phrase_as_made(enable):
    demo = enable(MAKER)
    ear = in_session("okay be nova witty please", "say static")
    # "be nova" is said on the way to "be nova witty": as with registered phrases, both fire
    assert demo.HEARD == [("made", "be nova"), ("made", "be nova witty"), ("static", "say static")]
    assert ear.lines("(phrase: ") == [
        "(phrase: demo heard 'be nova')",
        "(phrase: demo heard 'be nova witty')",
        "(phrase: demo heard 'say static')",
    ]


def test_the_maker_runs_once_per_session_and_sees_the_listed_personas(enable, personas_dir):
    demo = enable(MAKER)
    (personas_dir / "pirate.md").write_text("You are {name}, a pirate.")
    in_session("be pirate", "be noir", "nothing much")
    assert len(demo.MADE) == 1 and list(demo.MADE[0]) == persona.names()
    assert "pirate" in demo.MADE[0] and "evil" in demo.MADE[0]
    (personas_dir / "parrot.md").write_text("You are {name}, a parrot.")
    in_session("be parrot")  # a persona file written later: the next session has its phrase
    assert demo.HEARD == [("made", "be pirate"), ("made", "be noir"), ("made", "be parrot")]
    assert "parrot" in demo.MADE[1] and len(demo.MADE) == 2


def test_a_maker_is_not_called_before_words_are_heard(enable):
    demo = enable(MAKER)
    in_session()
    assert demo.MADE == []


def test_what_a_phrase_could_not_be_is_left_out_and_logged(enable, caplog):
    demo = enable(GIVES_BAD)
    with caplog.at_level(logging.WARNING):
        in_session(
            "one two three four five six seven",
            "async one",
            "no arguments",
            "say static",
            "fine one",
        )
    assert demo.HEARD == ["say static", "fine one"]  # the static one fires once, not twice
    logged = [r for r in caplog.records if r.name == "nova_plugins.demo"]
    assert len(logged) == 6
    assert all("plugin demo: phrase maker make" in r.getMessage() for r in logged)


@pytest.mark.parametrize("gives", [None, ["be good"], "be good"])
def test_a_maker_that_raises_or_gives_no_mapping_gives_no_phrases(enable, caplog, gives):
    demo = enable(BROKEN)
    if gives is not None:
        demo.GIVES.append(gives)
    with caplog.at_level(logging.WARNING):
        in_session("be good", "say static")
    assert demo.HEARD == ["say static"]
    (record,) = [r for r in caplog.records if r.name == "nova_plugins.demo"]
    assert "plugin demo: phrase maker make" in record.getMessage()


def test_the_context_lists_the_personas_as_the_drawer_does(enable, personas_dir):
    demo = enable(MAKER)
    (personas_dir / "pirate.md").write_text("Arr.")
    in_session("hello")
    assert list(demo.MADE[0]) == persona.names()

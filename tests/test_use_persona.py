"""A phrase handler switching the session to any listed persona (`PhraseContext.use_persona`):
built-in or file, for the session only, from the next reply; unknown names and the persona it
runs as already change nothing."""

import asyncio
import itertools
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import async_results, cascade, drawer
from speakrail.harness import protocol as P
from speakrail.harness import session as ms
from speakrail.plugin_api.testing import FakePhraseContext

SWITCHES = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
HEARD = []


def switch(name):
    def handler(ctx, phrase):
        HEARD.append((name, ctx.persona, ctx.use_persona(name), ctx.persona))

    return handler


plugin.phrase("be evil")(switch("evil"))
plugin.phrase("be pirate")(switch("pirate"))
plugin.phrase("be normal")(switch(""))
plugin.phrase("be nobody")(switch("nobody"))
plugin.phrase("be hidden")(switch("demo:evil"))
"""

PIRATE = "You are {name}, a pirate in {city}."
EVIL_MARK = "supervillain"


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
    """loads the switching plugin as the active registry"""
    cfg(
        home=str(tmp_path / "home"),
        persona_dir=str(personas_dir),
        persona="nova",
        assistant_name="Juno",
        wake_on="off",
        wake="",
    )
    monkeypatch.setattr(async_results, "_subs", [])
    root = tmp_path / "plugins"
    write_plugin(root, "demo", SWITCHES)
    registry = plugins.load(
        [root], {"demo": {"enabled": True}}, reserved_tools=set(), context=plugins.app_context
    )
    assert all(s.state == "on" for s in registry.statuses), registry.statuses
    plugins.activate(registry)
    yield sys.modules["nova_plugins.demo"].HEARD
    plugins.activate(plugins.Registry())


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


async def listen(http, ids, allowed, bias=None, cache_salt=None):
    """the decide a pass makes with no reply wanted: the tests never reach a model"""
    return P.LISTEN, {d: 0.0 for d in allowed}, {}, 0.0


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
        self.sent = []
        self.s = ms.MicroSession(
            cascade.Cfg(search="off"), Hub(), self.sent.append, mcfg=ms.MicroCfg(bias={})
        )
        self.s.llm.warm = quiet
        self.s.llm.decide = listen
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


def prior_exchange(ear, user=("hello", "there"), answer="hi"):
    """a finished turn already in the context, as a conversation before the switch"""
    for word in user:
        ear.s.ctx.word(word)
    ear.s.ctx.input_token("<complete>")
    ear.s.ctx.call(P.SPEAK, "idle")
    ear.s.ctx.reply_text(answer, loss=False)
    ear.s.ctx.end_reply(loss=False)


def append_queued(ear):
    """what the decide pass does with the words still queued: each appended once"""
    for item in ear.s.inq:
        if item[0] in ("word", "complete", "user_bc", "sil"):
            ear.s._append_input(item)
    ear.s.inq.clear()


def user_text(ear):
    """what the user said, as the new context holds it (everything after the last user turn mark)"""
    return ear.s.ctx.render().rsplit("<|turn>user\n", 1)[1]


def in_session(scene):
    async def main():
        ear = Ear()
        try:
            await scene(ear)
        finally:
            await ear.s.close()
        return ear

    return asyncio.run(main())


def test_with_no_reply_live_a_built_in_persona_refreshes_at_the_next_pass_and_back(enable):
    async def scene(ear):
        prior_exchange(ear)
        await ear.say("be evil")
        assert ear.s.R is None and ear.s.refresh_due is True
        assert EVIL_MARK not in ear.s.system  # the prompt is rebuilt at the next pass
        await ear.s._process([])  # the session's next pass, before it decides on a reply
        assert ear.s.refresh_due is False and ear.s.n_resets == 0
        assert ear.s.system.startswith("You are Juno, the household voice assistant, and you are")
        assert "hello there" in ear.s.ctx.render()  # the conversation is kept
        await ear.say("be evil")  # already: nothing changes
        assert ear.s.refresh_due is False
        await ear.say("be normal")
        await ear.s._process([])
        assert ear.s.refresh_due is False
        assert EVIL_MARK not in ear.s.system

    ear = in_session(scene)
    assert enable == [
        ("evil", "nova", True, "evil"),
        ("evil", "evil", False, "evil"),
        ("", "evil", True, "nova"),
    ]
    assert ear.lines("(persona -> ") == ["(persona -> evil)", "(persona -> nova)"]
    assert config.CFG.persona == "nova"


def test_the_refresh_keeps_every_prior_turn_and_the_new_persona_leads(enable):
    async def scene(ear):
        prior_exchange(ear, user=("hello", "there"), answer="hi there")
        await ear.say("be evil")
        await ear.s._process([])
        text = ear.s.ctx.render()
        assert EVIL_MARK in text and text.index(EVIL_MARK) < text.index("hello there")
        assert "hello there" in text and "Assistant: " not in text
        assert ear.s.n_resets == 0

    in_session(scene)


def test_the_phrase_words_are_in_the_context_once(enable):
    async def scene(ear):
        await ear.say("be evil")
        await ear.s._process([])  # the refresh at the head keeps the words queued
        append_queued(ear)
        assert user_text(ear).split() == ["be", "evil"]

    in_session(scene)


def test_with_a_reply_live_the_switch_waits_for_its_end(enable):
    async def scene(ear):
        prior_exchange(ear)
        reply = ear.s.R = ms.Reply("speak", 1, None)
        await ear.say("be evil")
        assert ear.s.refresh_due is True
        await ear.s._process([])  # a pass while it plays: no refresh mid-reply
        assert ear.s.refresh_due is True
        assert EVIL_MARK not in ear.s.system  # the reply playing keeps its persona
        await ear.s._process([("reply_end", reply)])
        assert ear.s.refresh_due is False and ear.s.R is None and ear.s.n_resets == 0
        assert EVIL_MARK in ear.s.system

    in_session(scene)


def test_a_persona_file_written_after_the_plugin_loaded_is_reached(enable, personas_dir):
    (personas_dir / "pirate.md").write_text("# mine\n" + PIRATE + "\n")

    async def scene(ear):
        await ear.say("be pirate")
        await ear.s._process([])
        assert ear.s.system.startswith("You are Juno, a pirate in ")

    ear = in_session(scene)
    assert enable == [("pirate", "nova", True, "pirate")]
    assert ear.lines("(persona -> ") == ["(persona -> pirate)"]


@pytest.mark.parametrize("said", ["be nobody", "be hidden", "be pirate"])
def test_a_name_that_is_not_listed_changes_nothing(enable, said):
    async def scene(ear):
        await ear.say(said)
        assert ear.s.refresh_due is False and ear.s.m.persona == "nova"

    ear = in_session(scene)
    assert [(before, result, after) for _, before, result, after in enable] == [
        ("nova", False, "nova")
    ]
    assert ear.lines("(persona -> ") == []


def test_back_to_the_users_persona_when_already_there_changes_nothing(enable):
    async def scene(ear):
        await ear.say("be normal")
        assert ear.s.refresh_due is False

    ear = in_session(scene)
    assert enable == [("", "nova", False, "nova")]
    assert ear.lines("(persona -> ") == []


def test_the_refresh_keeps_the_standing_instructions(enable):
    async def scene(ear):
        ear.s.user_rules = "answer in French"
        prior_exchange(ear)
        await ear.say("be evil")
        await ear.s._process([])
        assert "answer in French" in ear.s.system
        assert "hello there" in ear.s.ctx.render() and ear.s.n_resets == 0

    in_session(scene)


def test_a_persona_pick_in_the_drawer_switches_the_live_conversation_in_place(enable, monkeypatch):
    async def scene(ear):
        prior_exchange(ear)
        monkeypatch.setattr(drawer, "_sess", ear.s)
        out = drawer.change_settings({"persona": "evil"})
        assert out["restarts"] is False
        assert ear.s.m.persona == "evil" and ear.s.refresh_due is True
        await ear.s._process([])
        assert ear.s.refresh_due is False and ear.s.n_resets == 0
        assert EVIL_MARK in ear.s.system and "hello there" in ear.s.ctx.render()
        assert config.CFG.persona == "evil"  # the pick is saved for the next conversation too

    in_session(scene)


def test_a_new_conversation_from_the_drawer_goes_back_to_the_users_persona(enable, monkeypatch):
    async def scene(ear):
        await ear.say("be evil")
        monkeypatch.setattr(drawer, "_sess", ear.s)
        assert drawer.new_conversation() == {"ok": True, "persona": "nova"}
        assert ear.s.m.persona == "nova"
        assert EVIL_MARK not in ear.s.system

    in_session(scene)


def test_a_sleep_keeps_the_switched_persona(enable, cfg):
    cfg(wake_on="on")

    async def scene(ear):
        await ear.say("Juno be evil")
        assert ear.s.wake.awake
        ear.s.wake._sleep("test")
        assert ear.s.m.persona == "evil"

    in_session(scene)


def test_the_saved_settings_are_untouched(enable, tmp_path):
    before = drawer.snapshot()

    async def scene(ear):
        await ear.say("be evil")
        after = drawer.snapshot()
        assert after["settings"]["persona"] == before["settings"]["persona"] == "nova"
        assert after["personas"] == before["personas"]

    in_session(scene)
    assert config.CFG.persona == "nova"
    assert not (tmp_path / "home" / "nova.toml").exists()


def test_the_fake_phrase_context_switches_as_core_does():
    ctx = FakePhraseContext(name="demo", persona="nova", personas=("nova", "evil"))
    assert ctx.use_persona("") is False
    assert ctx.use_persona("evil") is True
    assert ctx.persona == "evil"
    assert ctx.use_persona("evil") is False
    assert ctx.use_persona("nobody") is False
    assert ctx.use_persona("") is True
    assert ctx.persona == "nova"
    assert ctx.personas_used == ["evil", ""]

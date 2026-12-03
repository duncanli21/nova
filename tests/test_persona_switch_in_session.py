"""The persona_switch plugin in a real session: "switch to <persona> mode" and its other forms
switch to any listed persona, built-in or file, from the next reply (a reply playing finishes
first); "switch back to normal mode" and "<persona> mode off" go back to the user's own, for the
session only."""

import asyncio
import itertools
import json
import re
import shutil
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import async_results, cascade, drawer
from speakrail.harness import protocol as P
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent
NAME = "Juno"
ON = [
    "switch to {} mode",
    "switch to {} persona",
    "{} mode on",
    "activate {} mode",
    "enable {} mode",
]
OFF = ["{} mode off", "disable {} mode"]
BACK = ["switch back to normal mode", "switch back to normal persona"]
NOIR_MARK = "1940s private eye"
PIRATE = "# a persona of my own\nYou are {name}, a pirate who answers in sea shanties.\n"
PIRATE_MARK = "sea shanties"


@pytest.fixture
def personas_dir(tmp_path):
    folder = tmp_path / "personas"
    folder.mkdir()
    return folder


@pytest.fixture
def enable(tmp_path, personas_dir, cfg, monkeypatch):
    """the shipped persona_switch plugin, switched on as the only plugin; the user's persona is
    nova and the wake word is off"""
    cfg(
        home=str(tmp_path / "home"),
        persona_dir=str(personas_dir),
        persona="nova",
        assistant_name=NAME,
        wake_on="off",
        wake="",
    )
    monkeypatch.setattr(async_results, "_subs", [])
    root = tmp_path / "plugins"
    shutil.copytree(
        ROOT / "plugins" / "persona_switch",
        root / "persona_switch",
        ignore=shutil.ignore_patterns("tests", "__pycache__"),
    )
    registry = plugins.load(
        [root],
        {"persona_switch": {"enabled": True}},
        reserved_tools=set(),
        context=plugins.app_context,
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
        self.s = ms.MicroSession(
            cascade.Cfg(search="off"), Hub(), lambda *a: None, mcfg=ms.MicroCfg(bias={})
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

    async def turn(self, *texts: str) -> None:
        """what is said, then the session's next pass with no reply live"""
        await self.say(*texts)
        await self.s._process([])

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


def test_the_prompt_tells_the_model_the_personas_and_that_only_the_plugin_switches(
    enable, personas_dir
):
    (personas_dir / "pirate.md").write_text(PIRATE)

    async def scene(ear):
        assert "switch to <name> mode" in ear.s.system
        assert "butler, calm, coach, evil, noir, nova, nova witty, pirate" in ear.s.system
        await ear.turn("switch to noir mode")
        assert "switch to <name> mode" in ear.s.system  # still there after the switch

    in_session(scene)


def test_prompt_facts_hand_the_personas_it_is_given_to_the_fact(enable):
    _, band = plugins.prompt_facts(resets=0, summarised=False, personas=("ada", "bob_two"))
    assert 'by saying "switch to <name> mode": ada, bob two.' in band[0]
    assert plugins.prompt_facts(resets=0, summarised=False) == ([], [])  # none given: no fact


def test_the_prompt_says_nothing_of_personas_when_the_plugin_is_off(cfg, tmp_path):
    cfg(home=str(tmp_path / "home"), assistant_name=NAME, wake_on="off", wake="")
    plugins.activate(plugins.Registry())

    async def scene(ear):
        assert "switch to <name> mode" not in ear.s.system

    in_session(scene)


@pytest.mark.parametrize("form", ON)
def test_each_on_phrase_switches_to_a_built_in_persona_at_the_next_pass(enable, form):
    async def scene(ear):
        await ear.say(f"okay {form.format('Noir')} now")
        assert ear.s.m.persona == "noir" and ear.s.refresh_due is True
        assert NOIR_MARK not in ear.s.system
        await ear.s._process([])  # no reply live: the prompt is rebuilt before it replies
        assert ear.s.refresh_due is False and ear.s.n_resets == 0
        assert NOIR_MARK in ear.s.system and f"You are {NAME}," in ear.s.system

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> noir)"]
    assert config.CFG.persona == "nova"


@pytest.mark.parametrize("form", ON)
def test_each_on_phrase_switches_to_a_persona_file(enable, personas_dir, form):
    (personas_dir / "pirate.md").write_text(PIRATE)

    async def scene(ear):
        await ear.turn(form.format("pirate"))
        assert ear.s.m.persona == "pirate"
        assert ear.s.system.startswith(f"You are {NAME}, a pirate who answers in sea shanties.")

    in_session(scene)


def test_a_hyphenated_name_is_said_with_a_space(enable):
    async def scene(ear):
        await ear.turn("switch to nova witty mode")
        assert ear.s.m.persona == "nova-witty"
        assert "witty and dryly sarcastic" in ear.s.system

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> nova-witty)"]


@pytest.mark.parametrize("form", OFF)
def test_each_off_phrase_goes_back_from_that_persona(enable, form):
    async def scene(ear):
        await ear.turn("evil mode on")
        assert "supervillain" in ear.s.system
        await ear.turn(form.format("evil"))
        assert ear.s.m.persona == "nova" and "supervillain" not in ear.s.system

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> evil)", "(persona -> nova)"]


@pytest.mark.parametrize("form", OFF)
def test_an_off_phrase_for_a_persona_that_is_not_current_changes_nothing(enable, form):
    async def scene(ear):
        await ear.turn("activate evil mode")
        await ear.say(form.format("noir"))
        assert ear.s.m.persona == "evil" and ear.s.refresh_due is False

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> evil)"]


@pytest.mark.parametrize("said", BACK)
def test_back_to_normal_from_a_switched_persona_and_from_normal(enable, said):
    async def scene(ear):
        await ear.say(said)  # in normal mode: nothing
        assert ear.s.refresh_due is False
        await ear.turn("switch to butler mode")
        await ear.turn(said)
        assert ear.s.m.persona == "nova" and "English butler" not in ear.s.system

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> butler)", "(persona -> nova)"]


@pytest.mark.parametrize("said", BACK)
def test_back_to_normal_goes_to_the_users_own_persona_setting(enable, cfg, said):
    cfg(persona="noir")

    async def scene(ear):
        await ear.turn("evil mode on")
        await ear.turn(said)
        assert ear.s.m.persona == "noir" and NOIR_MARK in ear.s.system

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> evil)", "(persona -> noir)"]
    assert config.CFG.persona == "noir"


def test_switch_to_a_name_with_mode_or_persona_after_it_switches(enable):
    async def scene(ear):
        await ear.turn("switch to coach mode")
        assert ear.s.m.persona == "coach"
        await ear.turn("switch to calm persona")
        assert ear.s.m.persona == "calm" and "unhurried" in ear.s.system

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> coach)", "(persona -> calm)"]


@pytest.mark.parametrize("det", ["your", "the", "my"])
def test_a_determiner_before_the_name_or_normal_still_switches(enable, det):
    async def scene(ear):
        await ear.turn(f"Nova, switch to {det} butler persona")
        assert ear.s.m.persona == "butler" and "English butler" in ear.s.system
        await ear.turn(f"switch back to {det} normal persona")
        assert ear.s.m.persona == "nova" and "English butler" not in ear.s.system
        await ear.turn(f"switch to {det} noir mode")
        assert ear.s.m.persona == "noir"

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == [
        "(persona -> butler)",
        "(persona -> nova)",
        "(persona -> noir)",
    ]


@pytest.mark.parametrize(
    "said",
    [
        "the normal mode of transport is the bus",
        "your normal persona is fine",
        "I like the noir mode of the film",
        "back to the normal mode",
        "switch to a calm mode of working",
    ],
)
def test_a_determiner_does_not_make_a_mid_sentence_phrase_fire(enable, said):
    async def scene(ear):
        await ear.turn("evil mode on")
        await ear.say(said)
        assert ear.s.m.persona == "evil" and ear.s.refresh_due is False

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> evil)"]


def test_a_name_that_is_not_listed_changes_nothing(enable):
    async def scene(ear):
        await ear.say("switch to pirate mode", "pirate mode on", "activate the pirate mode")
        assert ear.s.m.persona == "nova" and ear.s.refresh_due is False

    ear = in_session(scene)
    assert ear.lines("(phrase: ") == [] and ear.lines("(persona -> ") == []


def test_plain_speech_changes_nothing(enable):
    async def scene(ear):
        await ear.say("the evil queen was in a mode of despair", "I switched the calm music on")
        assert ear.s.m.persona == "nova" and ear.s.refresh_due is False

    in_session(scene)


# A phrase fires as its last word arrives, so a sentence that only starts like one must not.
@pytest.mark.parametrize(
    "said",
    [
        "I need to switch to coach class",
        "should I switch to calm music",
        "things went back to normal",
        "back to normal",
        "put the washer on normal mode",
    ],
)
def test_a_name_or_normal_without_mode_or_persona_after_it_changes_nothing(enable, said):
    async def scene(ear):
        await ear.turn("evil mode on")
        await ear.say(said)
        assert ear.s.m.persona == "evil" and ear.s.refresh_due is False

    ear = in_session(scene)
    assert ear.lines("(persona -> ") == ["(persona -> evil)"]
    assert ear.lines("(phrase: ") == ["(phrase: persona_switch heard 'evil mode on')"]


def test_with_a_reply_live_the_switch_waits_for_its_end(enable):
    async def scene(ear):
        reply = ear.s.R = ms.Reply("speak", 1, None)
        await ear.say("switch to calm mode")
        assert ear.s.refresh_due is True
        await ear.s._process([])  # a pass while it plays: no refresh mid-reply
        assert ear.s.refresh_due is True
        assert "unhurried" not in ear.s.system  # the reply playing keeps its persona
        await ear.s._process([("reply_end", reply)])
        assert ear.s.refresh_due is False and ear.s.R is None and ear.s.n_resets == 0
        assert "unhurried" in ear.s.system

    in_session(scene)


@pytest.mark.parametrize("said", ["switch to evil mode", "switch back to normal mode"])
def test_a_reply_speculated_before_the_switch_is_discarded_and_the_system_rebuilt(enable, said):
    async def scene(ear):
        if said.startswith("switch back"):
            await ear.turn("switch to evil mode")
            ear.s.tl.clear()
        # the speculative reply was started on the old persona's context before the phrase fired
        ear.s.mspec = ms.Spec(time.monotonic(), 0.0, len(ear.s.ctx.ids), 0)
        await ear.say(said)
        assert ear.s.mspec is None  # dropped as the phrase is heard: it can no longer be adopted
        await ear.s._process([])
        assert ear.s.refresh_due is False and ear.s.n_resets == 0

    ear = in_session(scene)
    order = [
        line[line.index("(") :]
        for line in ear.s.tl
        if any(m in line for m in ("(phrase:", "(persona ->", "(spec discarded", "(chat reset"))
    ]
    assert [line[:8] for line in order] == ["(phrase:", "(persona", "(spec di"]


SAID_ONCE = ["hello", "there", "friend", "switch", "to", "evil", "mode"]


def user_text(ear):
    """what the user said, as the new context holds it (everything after the last user turn mark)"""
    said = ear.s.ctx.render().rsplit("<|turn>user\n", 1)[1]
    return re.sub(r"\[->[a-z_]+\]", "", said)  # the decide made on it is shown inline by render()


def test_the_new_context_holds_each_word_of_a_multi_event_turn_once(enable):
    async def scene(ear):
        await ear.say("hello there friend")  # still queued: the decide loop has not run
        await ear.say("switch to evil mode")
        await ear.s._process([])  # the refresh at the head
        assert "supervillain" in ear.s.system and ear.s.n_resets == 0
        for it in ear.s.inq:
            if it[0] in ("word", "complete", "user_bc", "sil"):
                ear.s._append_input(it)
        assert user_text(ear).split() == SAID_ONCE

    in_session(scene)


def test_a_word_held_by_a_dropped_speculation_is_in_the_new_context_once(enable):
    async def scene(ear):
        await ear.say("hello there friend")
        held, ear.s.inq = list(ear.s.inq), []  # a speculation took them as its live words
        ear.s.mspec = ms.Spec(time.monotonic(), 0.0, len(ear.s.ctx.ids), 0)
        ear.s.mspec.held_live.extend(held)
        await ear.say("switch to evil mode")
        batch, ear.s.inq = ear.s.inq, []
        await ear.s._process(batch)
        assert user_text(ear).split() == SAID_ONCE

    in_session(scene)


def test_the_pass_in_progress_appends_the_phrase_words_once(enable):
    async def scene(ear):
        await ear.say("hello there friend", "switch to evil mode")
        batch, ear.s.inq = ear.s.inq, []  # the decide loop took them: it is processing this batch
        assert [it[0] for it in batch].count("word") == 7
        await ear.s._process(batch)
        assert ear.s.n_resets == 0 and "supervillain" in ear.s.system
        assert user_text(ear).split() == SAID_ONCE

    in_session(scene)


def test_a_persona_switch_does_not_carry_into_the_next_session(enable):
    async def first(ear):
        await ear.turn("switch to evil mode")
        assert ear.s.m.persona == "evil"

    async def second(ear):
        assert ear.s.m.persona == "nova" and "supervillain" not in ear.s.system

    in_session(first)
    in_session(second)
    assert config.CFG.persona == "nova"


def test_a_persona_file_added_later_works_from_the_next_session(enable, personas_dir):
    async def before(ear):
        await ear.say("hello there")  # this session's phrases are made now
        (personas_dir / "pirate.md").write_text(PIRATE)
        await ear.say("switch to pirate mode")
        assert ear.s.m.persona == "nova"

    async def after(ear):
        await ear.turn("switch to pirate mode")
        assert PIRATE_MARK in ear.s.system

    in_session(before)
    in_session(after)


def test_a_new_conversation_from_the_drawer_goes_back_to_the_users_persona(enable, monkeypatch):
    async def scene(ear):
        await ear.turn("enable coach mode")
        monkeypatch.setattr(drawer, "_sess", ear.s)
        assert drawer.new_conversation() == {"ok": True, "persona": "nova"}
        assert ear.s.m.persona == "nova"

    in_session(scene)


def test_a_sleep_keeps_the_switched_persona(enable, cfg):
    cfg(wake_on="on")

    async def scene(ear):
        await ear.say(f"{NAME} switch to noir mode")
        assert ear.s.wake.awake
        ear.s.wake._sleep("test")
        assert ear.s.m.persona == "noir"

    in_session(scene)


def test_the_users_settings_are_never_written(enable, tmp_path):
    before = drawer.snapshot()

    async def scene(ear):
        await ear.turn("evil mode on")
        after = drawer.snapshot()
        assert after["settings"]["persona"] == before["settings"]["persona"] == "nova"
        assert after["personas"] == before["personas"]
        await ear.turn("evil mode off")

    in_session(scene)
    assert config.CFG.persona == "nova"
    assert not (tmp_path / "home" / "nova.toml").exists()

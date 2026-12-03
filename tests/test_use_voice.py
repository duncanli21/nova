"""A phrase handler picking the TTS voice (`PhraseContext.use_voice`, `.voices`): the same setting
the drawer saves, from the next reply, checked against the list cached at session start."""

import asyncio
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import async_results, cascade, drawer, voice_choice
from speakrail.harness import session as ms
from speakrail.plugin_api.testing import FakePhraseContext

ROWS = [
    {"id": "alpha", "seconds": 6.5, "saved": True, "description": "A calm voice"},
    {"id": "cartoon-evil", "seconds": 5.2, "saved": True, "description": ""},
    {"id": "gone", "seconds": 1.0, "saved": False, "description": ""},
    {"id": "beta", "seconds": 5.2, "saved": True, "description": ""},
]


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(
        home=str(tmp_path / "home"),
        settings_file=str(tmp_path / "settings.json"),
        tts_engine="breeze",
        voice="alpha",
        persona="nova",
        wake_on="off",
        wake="",
    )
    monkeypatch.setattr(voice_choice, "_server_rows", lambda: ROWS)
    monkeypatch.setattr(voice_choice, "_engine", "breeze")
    monkeypatch.setattr(voice_choice, "_known", None)
    monkeypatch.setattr(voice_choice, "_ids", [])
    monkeypatch.setattr(voice_choice, "_reported_down", False, raising=False)
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(async_results, "_subs", [])
    return tmp_path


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


def session():
    return ms.MicroSession(
        cascade.Cfg(search="off"), Hub(), lambda *_: None, mcfg=ms.MicroCfg(bias={})
    )


def reply_in(s, number, text):
    reply = ms.Reply("speak", number, cascade.Turn(-1))
    s._speak_text(reply, text)
    s._flush(reply, final=True)


# ---------------------------------------------------------------- the cached list
def test_the_list_is_empty_until_the_server_was_asked_and_then_keeps_its_order(env):
    assert voice_choice.known_ids() == ()
    voice_choice.reload()
    assert voice_choice.known_ids() == ("alpha", "cartoon-evil", "beta")  # not the unsaved one


def test_an_engine_with_one_voice_lists_none(env, monkeypatch):
    voice_choice.reload()
    monkeypatch.setattr(voice_choice, "_engine", "pocket")
    assert voice_choice.known_ids() == ()


def test_a_server_that_cannot_be_reached_keeps_the_list_it_had(env, monkeypatch):
    voice_choice.reload()

    def down():
        raise voice_choice.VoiceError("the voice server cannot be reached")

    monkeypatch.setattr(voice_choice, "_server_rows", down)
    voice_choice.reload()
    assert voice_choice.known_ids() == ("alpha", "cartoon-evil", "beta")


# ---------------------------------------------------------------- the pick
def test_a_pick_of_a_listed_voice_is_the_setting_the_drawer_saves(env):
    voice_choice.reload()
    assert drawer.pick_voice("beta") is True
    assert config.CFG.voice == "beta"
    assert config.read_settings(config.settings_path(config.CFG))["voice"] == "beta"


def test_a_pick_never_asks_the_server(env, monkeypatch):
    voice_choice.reload()

    def never():
        raise AssertionError("the audio path asked the server")

    monkeypatch.setattr(voice_choice, "_server_rows", never)
    assert drawer.pick_voice("beta") is True


@pytest.mark.parametrize("name", ["nobody", "gone", "", "Beta"])
def test_a_voice_not_in_the_list_changes_nothing(env, name):
    voice_choice.reload()
    assert drawer.pick_voice(name) is False
    assert config.CFG.voice == "alpha"
    assert "voice" not in config.read_settings(config.settings_path(config.CFG))


def test_the_voice_already_in_use_is_no_switch(env):
    voice_choice.reload()
    assert drawer.pick_voice("alpha") is False


def test_a_pick_before_the_list_is_known_changes_nothing(env):
    assert drawer.pick_voice("beta") is False


def test_a_pick_works_out_no_default_and_saves_on_another_thread(env, monkeypatch):
    voice_choice.reload()
    monkeypatch.setattr(drawer, "_SAVER", ThreadPoolExecutor(max_workers=1))
    defaults, writers = [], []
    monkeypatch.setattr(voice_choice, "default_voice", lambda: defaults.append(1) or "")
    real_write = config.write_settings

    def write(path, values):
        writers.append(threading.current_thread())
        real_write(path, values)

    monkeypatch.setattr(config, "write_settings", write)
    assert drawer.pick_voice("beta") is True
    assert config.CFG.voice == "beta"  # the next reply has it at once
    assert defaults == []  # only the way back needs it
    drawer._SAVER.submit(int).result()  # the save has run
    assert len(writers) == 1 and writers[0] is not threading.current_thread()
    assert config.read_settings(config.settings_path(config.CFG))["voice"] == "beta"


def test_switch_back_forgets_a_saved_pick_that_is_the_defaults_own_id(env, monkeypatch):
    voice_choice.reload()
    monkeypatch.setattr(voice_choice, "default_voice", lambda: "alpha")
    config.write_settings(config.settings_path(config.CFG), {"voice": "alpha"})
    assert drawer.pick_voice(None) is False  # nothing to hear
    assert "voice" not in config.read_settings(config.settings_path(config.CFG))


def test_a_failed_refresh_is_said_once_until_the_server_answers_again(env, monkeypatch, capsys):
    def down():
        raise voice_choice.VoiceError("the voice server cannot be reached")

    monkeypatch.setattr(voice_choice, "_server_rows", down)
    voice_choice.reload()
    voice_choice.reload()
    assert capsys.readouterr().out.count("[voice] the voice list could not be fetched") == 1
    monkeypatch.setattr(voice_choice, "_server_rows", lambda: ROWS)
    voice_choice.reload()
    monkeypatch.setattr(voice_choice, "_server_rows", down)
    voice_choice.reload()
    assert capsys.readouterr().out.count("[voice] the voice list could not be fetched") == 1


def test_none_restores_the_default_and_forgets_the_saved_pick(env, cfg):
    voice_choice.reload()
    default = voice_choice.default_voice()
    assert drawer.pick_voice("beta") is True
    assert drawer.pick_voice(None) is True
    assert config.CFG.voice == default
    assert "voice" not in config.read_settings(config.settings_path(config.CFG))
    assert drawer.pick_voice(None) is False  # already the default


def test_an_engine_with_one_voice_cannot_be_switched(env, monkeypatch):
    voice_choice.reload()
    monkeypatch.setattr(voice_choice, "_engine", "pocket")
    assert drawer.pick_voice("beta") is False


# ---------------------------------------------------------------- in a session
def test_the_phrase_turns_reply_is_spoken_in_the_new_voice_and_the_pick_persists(env):
    async def scene():
        s = session()
        try:
            voice_choice.reload()
            await s._refresh_voices()
            reply_in(s, 1, "Before.")
            ears = s.phrases._ears  # what a plugin reaches through ctx.use_voice
            assert ears.voices() == ("alpha", "cartoon-evil", "beta")
            assert ears.use_voice("cartoon-evil") is True
            reply_in(s, 2, "After.")
            assert ears.use_voice(None) is True
            reply_in(s, 3, "Back.")
            return s
        finally:
            await s.close()

    s = asyncio.run(scene())
    # the default is what the settings give: none here, so the worker's own voice (empty id)
    assert s.hub.worker.said == [("Before.", "alpha"), ("After.", "cartoon-evil"), ("Back.", "")]
    assert [line[line.index("(") :] for line in s.tl if "(voice" in line] == [
        "(voice -> cartoon-evil)",
        "(voice -> default)",
    ]


def test_a_voice_that_is_not_listed_is_refused_in_a_session(env):
    async def scene():
        s = session()
        try:
            voice_choice.reload()
            return s.phrases._ears.use_voice("nobody")
        finally:
            await s.close()

    assert asyncio.run(scene()) is False
    assert config.CFG.voice == "alpha"


def test_a_reply_speculated_in_the_old_voice_is_dropped_by_the_switch(env):
    async def scene():
        s = session()
        try:
            voice_choice.reload()
            s.mspec = ms.Spec(time.monotonic(), 0.0, len(s.ctx.ids), 0)
            s.mspec.reply = ms.Reply("speak", 1, cascade.Turn(-1), held=True)
            s.mspec.reply.voice = "alpha"  # its audio was cut in the old voice, held
            s.phrases._ears.use_voice("beta")
            return s
        finally:
            await s.close()

    s = asyncio.run(scene())
    assert s.mspec is None
    assert any("(spec discarded: voice switch" in line for line in s.tl)


def test_a_speculation_with_no_audio_yet_is_kept(env):
    async def scene():
        s = session()
        try:
            voice_choice.reload()
            s.mspec = ms.Spec(time.monotonic(), 0.0, len(s.ctx.ids), 0)
            s.phrases._ears.use_voice("beta")
            return s.mspec
        finally:
            await s.close()

    assert asyncio.run(scene()) is not None


WANTER = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
plugin.wants_voices = True
SEEN = []


@plugin.prompt_fact
def fact(ctx):
    return "Voices: " + ", ".join(ctx.voices) + "." if ctx.voices else None


def said(ctx, phrase):
    SEEN.append(phrase)


@plugin.phrase_maker
def per_voice(ctx):
    return {f"say {voice} please": said for voice in ctx.voices}
"""


@pytest.fixture
def wanter(tmp_path):
    """a loaded plugin that wants the voice list"""
    root = tmp_path / "plugins" / "wanter"
    root.mkdir(parents=True)
    (root / "plugin.toml").write_text(
        'name = "wanter"\ndescription = "d"\nversion = "1"\ncontacts = []\nhosted_model = false\n'
        "secrets = []\npython_requires = []\n[config]\n",
        encoding="utf-8",
    )
    (root / "plugin.py").write_text(WANTER, encoding="utf-8")
    registry = plugins.load(
        [root.parent],
        {"wanter": {"enabled": True}},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    plugins.activate(registry)
    yield registry
    plugins.activate(plugins.Registry())


def test_the_session_refreshes_the_list_in_a_thread_and_later_prompts_have_it(env, wanter):
    async def scene():
        s = session()
        try:
            assert s.voice_names == ()
            await s._refresh_voices()
            return s.voice_names
        finally:
            await s.close()

    assert asyncio.run(scene()) == ("alpha", "cartoon-evil", "beta")


def test_core_asks_for_voices_only_while_a_loaded_plugin_says_it_wants_them(env, monkeypatch):
    asked = []
    monkeypatch.setattr(voice_choice, "_server_rows", lambda: asked.append(1) or ROWS)

    async def refresh():
        s = session()
        try:
            await s._refresh_voices()
        finally:
            await s.close()

    assert plugins.current().wants_voices() is False
    asyncio.run(refresh())
    assert asked == []


def test_a_plugin_that_wants_voices_makes_the_session_ask(env, wanter, monkeypatch):
    asked = []
    monkeypatch.setattr(voice_choice, "_server_rows", lambda: asked.append(1) or ROWS)
    assert wanter.wants_voices() is True

    async def refresh():
        s = session()
        try:
            await s._refresh_voices()
        finally:
            await s.close()

    asyncio.run(refresh())
    assert asked == [1]


async def quiet(*args, **kwargs):
    return None


def started(monkeypatch, heard):
    """a session whose start runs everything but the ASR socket; `heard` gets what it knew when
    the socket (and so the user's first word) would have opened"""
    s = session()
    s.llm.warm = quiet
    s.http = SimpleNamespace(close=quiet)

    async def socket(self):
        heard.append((self.voice_names, self.system))

    monkeypatch.setattr(cascade.Session, "start", socket)
    return s


def test_the_session_has_the_voice_list_and_its_prompt_before_the_first_word(
    env, wanter, monkeypatch
):
    monkeypatch.setattr(
        voice_choice, "_server_rows", lambda: time.sleep(0.2) or ROWS
    )  # a server slower than the start itself
    heard = []

    async def scene():
        s = started(monkeypatch, heard)
        try:
            await s.start()
        finally:
            await s.close()

    asyncio.run(scene())
    names, system = heard[0]
    assert names == ("alpha", "cartoon-evil", "beta")
    assert "Voices: alpha, cartoon-evil, beta." in system


def test_a_list_that_comes_too_late_does_not_hold_the_start_and_is_used_when_it_arrives(
    env, wanter, monkeypatch
):
    release = threading.Event()
    monkeypatch.setattr(voice_choice, "_server_rows", lambda: release.wait(30) and ROWS)
    monkeypatch.setattr(ms, "VOICE_WAIT_S", 0.05)
    heard = []

    async def scene():
        s = started(monkeypatch, heard)
        try:
            await s.start()  # would not return in 30 s if it waited for the list
            before = s.voice_names
            release.set()
            await asyncio.gather(*s._plugin_tasks)
            return before, s.voice_names
        finally:
            release.set()
            await s.close()

    before, after = asyncio.run(scene())
    assert heard[0][0] == () and before == ()
    assert after == ("alpha", "cartoon-evil", "beta")


def test_phrases_are_made_again_when_the_voice_list_changes(env, wanter):
    async def scene():
        s = session()
        try:
            words = lambda text: [  # noqa: E731
                {"text": w, "start": i * 250, "end": i * 250 + 200}
                for i, w in enumerate(text.split())
            ]
            s.phrases.heard(words("hello"))  # the list is empty: nothing is made from it
            assert s.phrases._phrases() == []
            voice_choice.reload()  # the refresh finished after the first word
            s.phrases.heard(words("say beta please"))
            return [p.text for _, p in s.phrases._phrases()]
        finally:
            await s.close()

    texts = asyncio.run(scene())
    assert "say beta please" in texts
    assert [t for t in texts if "alpha" in t] == ["say alpha please"]


# ---------------------------------------------------------------- a reply already live
def live(s, *, voice="alpha", played=False, tool=False):
    """a reply the early rule adopted from a peek's words, as it stands when the phrase's last
    word is heard"""
    snap = s._snapshot()
    s.ctx.input_token("<complete>")
    reply = ms.Reply("speak", 7, cascade.Turn(-1))
    reply.ctx_snapshot, reply.voice = snap, voice
    reply.units = [("tool", "t", {}, {})] if tool else [("w", "Sure.")]
    reply.t_play = time.monotonic() if played else None
    s.R, s.turn = reply, None
    return reply, snap


async def cut_pass(s):
    """the decide loop's next pass over what the switch queued"""
    calls = []

    async def idle(why, complete=False):
        calls.append((why, complete))

    s._idle_call = idle
    batch, s.inq = s.inq, []
    await s._process(batch)
    return calls


def test_a_reply_live_with_no_audio_played_is_cut_and_made_again_in_the_new_voice(env):
    async def scene():
        s = session()
        voice_choice.reload()
        reply, snap = live(s)
        before = len(s.ctx.ids)
        assert s.phrases._ears.use_voice("beta") is True
        calls = await cut_pass(s)
        return s, reply, snap, before, calls

    s, reply, snap, before, calls = asyncio.run(scene())
    assert reply.cut and s.R is None
    assert len(s.ctx.ids) == snap[0] < before  # back to before the reply's call
    assert calls == [("voice switch", True)]  # the model is asked again at once
    assert any("voice switch" in line for line in s.tl)
    assert reply.voice == "alpha" and config.CFG.voice == "beta"  # the next one takes the new


def test_a_reply_with_audio_already_played_finishes_in_the_old_voice(env):
    async def scene():
        s = session()
        voice_choice.reload()
        reply, _ = live(s, played=True)
        assert s.phrases._ears.use_voice("beta") is True
        calls = await cut_pass(s)
        return s, reply, calls

    s, reply, calls = asyncio.run(scene())
    assert not reply.cut and s.R is reply and calls == []
    assert reply.voice == "alpha"


def test_a_reply_that_ran_a_tool_is_not_cut_for_a_voice(env):
    async def scene():
        s = session()
        voice_choice.reload()
        reply, _ = live(s, tool=True)
        assert s.phrases._ears.use_voice("beta") is True
        calls = await cut_pass(s)
        return s, reply, calls

    s, reply, calls = asyncio.run(scene())
    assert not reply.cut and s.R is reply and calls == []


def test_a_reply_not_yet_in_a_voice_needs_no_cut(env):
    async def scene():
        s = session()
        voice_choice.reload()
        reply, _ = live(s, voice=None)
        assert s.phrases._ears.use_voice("beta") is True
        return s, reply, await cut_pass(s)

    s, reply, calls = asyncio.run(scene())
    assert not reply.cut and calls == []


# ---------------------------------------------------------------- the plugin API
DEMO = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
SEEN = []


@plugin.prompt_fact
def fact(ctx):
    SEEN.append(ctx.voices)
    return None


@plugin.phrase("say hi")
def hi(ctx, phrase):
    SEEN.append((ctx.voices, ctx.use_voice("beta")))
"""


def test_a_prompt_fact_and_a_phrase_handler_see_the_voices(env, tmp_path):
    root = tmp_path / "plugins" / "demo"
    root.mkdir(parents=True)
    (root / "plugin.toml").write_text(
        'name = "demo"\ndescription = "d"\nversion = "1"\ncontacts = []\nhosted_model = false\n'
        "secrets = []\npython_requires = []\n[config]\n",
        encoding="utf-8",
    )
    (root / "plugin.py").write_text(DEMO, encoding="utf-8")
    registry = plugins.load(
        [root.parent],
        {"demo": {"enabled": True}},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    plugins.activate(registry)
    try:
        plugins.prompt_facts(resets=0, summarised=False, voices=("a", "b"))
        assert plugins.prompt_facts(resets=0, summarised=False) == ([], [])
        seen = sys.modules["nova_plugins.demo"].SEEN
        assert seen == [("a", "b"), ()]
    finally:
        plugins.activate(plugins.Registry())


def test_the_fake_phrase_context_switches_like_core():
    ctx = FakePhraseContext(voices=("alpha", "beta"), voice="alpha")
    assert ctx.voices == ("alpha", "beta")
    assert ctx.use_voice("beta") is True and ctx.voice == "beta"
    assert ctx.use_voice("beta") is False  # already in use
    assert ctx.use_voice("nobody") is False
    assert ctx.use_voice(None) is True and ctx.voice == "alpha"
    assert ctx.voices_used == ["beta", None]

"""The thinking_sounds plugin in a real session: one filler when a reply is slow, none on a fast
reply, one per wait, a tool call's filler, an uncached filler skipped, the live switch, and the
phrases joining the voice's phrase cache."""

import asyncio
import json
import textwrap
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import async_results, cascade, drawer, phrase_render
from speakrail.harness import phrase_cache as pc_mod
from speakrail.harness import session as ms

FILLERS = ("Hmm.", "Um,")

MANIFEST = """name = "thinking_sounds"
description = "a test plugin"
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
on = true
delay_s = 0.05
fillers = ["Hmm.", "Um,"]
"""

PLUGIN = """
from speakrail.plugin_api import FillIn, Plugin

plugin = Plugin()


@plugin.fill_in
def fill(context):
    texts = tuple(context.config["fillers"])
    state = {"last": ""}

    def pick():
        choice = next((text for text in texts if text != state["last"]), texts[0])
        state["last"] = choice
        return choice

    return FillIn(float(context.config["delay_s"]), texts, pick)
"""


def enable(tmp_path, monkeypatch, cfg, *, start_on=True, delay_s=0.05, fillers=FILLERS):
    cfg(
        home=str(tmp_path / "home"),
        settings_file=str(tmp_path / "settings.json"),
        wake_on="off",
        wake="",
    )
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    root = tmp_path / "plugins"
    folder = root / "thinking_sounds"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(MANIFEST)
    (folder / "plugin.py").write_text(textwrap.dedent(PLUGIN))
    registry = plugins.load(
        [root],
        {
            "thinking_sounds": {
                "enabled": True,
                "on": start_on,
                "delay_s": delay_s,
                "fillers": list(fillers),
            }
        },
        reserved_tools=set(),
        context=plugins.app_context,
    )
    assert [s.state for s in registry.statuses] == ["on"], registry.statuses
    plugins.activate(registry)


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    enable(tmp_path, monkeypatch, cfg)
    yield tmp_path
    plugins.activate(plugins.Registry())


class Cache:
    def __init__(self, texts=FILLERS):
        self.texts = set(texts)
        self.index = {}

    def get(self, text):
        return b"\x01\x00" * 240 if text in self.texts else None


class Worker:
    device = "cpu"
    stats = {"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    ref = "alpha"
    seed = 42
    cfg_scale = 1.0
    instruction = None

    def __init__(self):
        self.said = []

    def say(self, seg):
        self.said.append(seg)


class Hub:
    engine = "breeze"

    def __init__(self, cache=None):
        self.worker = Worker()
        self.phrase_cache = Cache() if cache is None else cache
        self.next_utt = 1

    def new_utt(self, _session):
        utt = self.next_utt
        self.next_utt += 1
        return utt


def session(sent=None, cache=None, log_dir=None):
    sent = [] if sent is None else sent
    s = ms.MicroSession(
        cascade.Cfg(search="off"),
        Hub(cache),
        lambda m, *_: sent.append(m),
        log_dir=log_dir,
        mcfg=ms.MicroCfg(bias={}),
    )
    s.http = SimpleNamespace(close=lambda: asyncio.sleep(0))
    return s


def frames(sent):
    return [m for m in sent if isinstance(m, bytes)]


def test_a_slow_reply_gets_one_filler_after_the_delay(env):
    async def scene():
        sent = []
        s = session(sent)
        s._close_user_turn(True)
        assert s._fillin_spoken is False
        await asyncio.sleep(2.1)  # well past delay_s, so a loaded machine cannot miss it
        return s, sent

    s, sent = asyncio.run(scene())
    assert s._fillin_spoken is True
    assert len(frames(sent)) == 1


def test_a_fast_reply_cancels_the_filler(env):
    async def scene():
        sent = []
        s = session(sent)
        s._close_user_turn(True)
        r = ms.Reply("speak", s.hub.new_utt(s), cascade.Turn(0))
        s.R = r
        s.on_tts_audio(SimpleNamespace(utt=r.utt), b"\x02\x00" * 100)
        await asyncio.sleep(2.1)
        return s

    s = asyncio.run(scene())
    assert s._fillin_spoken is False and s._fillin_utt is None


def test_at_most_one_filler_per_wait(env):
    async def scene():
        sent = []
        s = session(sent)
        s._close_user_turn(True)
        await asyncio.sleep(2.1)
        return s, sent

    s, sent = asyncio.run(scene())
    assert s._fillin_spoken is True
    said = len(frames(sent))
    s._filler_tool()
    assert s._fillin_spoken is True and len(frames(sent)) == said


def test_a_tool_call_says_one_filler_at_once(env):
    async def runner(name, args):
        return {"ok": True}

    async def scene():
        sent = []
        s = session(sent)
        s.m.client_tools = [{"name": "calc", "description": "", "parameters": {}}]
        s.client_tool_names = {"calc"}
        s.m.client_tool_runner = runner
        r = ms.Reply("speak", s.hub.new_utt(s), cascade.Turn(0))
        await s._run_tool(r, "calc", {})
        return s, sent

    s, sent = asyncio.run(scene())
    assert s._fillin_spoken is True and len(frames(sent)) == 1


def test_a_tool_call_with_the_reply_already_speaking_gets_no_filler(env):
    s = session()
    r = ms.Reply("speak", s.hub.new_utt(s), cascade.Turn(0))
    r.turn.t_first_pcm = 1.0
    s.R = r
    s._filler_tool()
    assert s._fillin_spoken is False


def test_a_filler_not_in_the_voice_cache_is_skipped(env):
    s = session(cache=Cache(texts=()))
    s._filler_tool()
    assert s._fillin_spoken is False and s._fillin_utt is None


def test_the_live_switch_turns_the_fillers_off_and_on(env):
    async def scene():
        drawer.change_settings({"thinking_sounds": False})
        off = session()
        off._filler_tool()
        assert off._fillin_spoken is False
        drawer.change_settings({"thinking_sounds": True})
        on = session()
        on._filler_tool()
        assert on._fillin_spoken is True

    asyncio.run(scene())


def test_a_filler_is_not_in_the_history_or_on_the_page(env):
    async def scene():
        sent = []
        s = session(sent)
        s._filler_tool()
        assert s._fillin_spoken is True
        assert s.hist == []
        assert not any(m.get("type") == "reply_delta" for m in sent if isinstance(m, dict))

    asyncio.run(scene())


def test_barge_in_stops_the_filler(env):
    async def scene():
        sent = []
        s = session(sent)
        s._filler_tool()
        assert s._fillin_utt is not None
        utt = s._fillin_utt
        s._filler_barge_in()
        assert s._fillin_utt is None
        stop = next(m for m in sent if isinstance(m, dict) and m.get("type") == "stop_audio")
        assert stop["utt"] == utt, "the stop names the filler, not the reply for the user's turn"

    asyncio.run(scene())


def test_the_plugin_phrases_join_the_voice_phrase_render_list(env, monkeypatch):
    class FakeCache:
        index = {}
        pcm = {}
        dir = SimpleNamespace(name="fake")

        def __init__(self, *args, **kwargs):
            pass

        def load(self):
            return self

    seen = {}
    monkeypatch.setattr(pc_mod, "PhraseCache", FakeCache)
    monkeypatch.setattr(
        phrase_render, "start", lambda voice, cache, phrases: seen.update(phrases=phrases)
    )
    s = session()
    s.hub.__dict__.pop("phrase_cache", None)
    s._phrases("")
    assert set(FILLERS) <= set(seen["phrases"])


def test_the_plugin_fillers_join_the_phrase_cache_list(env):
    assert set(FILLERS) <= set(pc_mod.phrases_list())


def test_a_custom_filler_joins_the_phrase_cache_list_too(tmp_path, monkeypatch, cfg):
    enable(tmp_path, monkeypatch, cfg, fillers=("Mm-hm.", "Well now."))
    try:
        phrases = pc_mod.phrases_list()
        assert {"Mm-hm.", "Well now."} <= set(phrases)
        assert not set(FILLERS) & set(phrases)
    finally:
        plugins.activate(plugins.Registry())


def test_without_the_plugin_no_filler_joins_the_phrase_cache_list(tmp_path, cfg):
    cfg(home=str(tmp_path / "home"), settings_file=str(tmp_path / "settings.json"))
    assert not set(FILLERS) & set(pc_mod.phrases_list())


def test_a_pocket_voice_renders_the_fillers_in_the_background_too(env, monkeypatch):
    class FakePocket:
        index = {}
        pcm = {}
        dir = SimpleNamespace(name="fake")

        def __init__(self, *args, **kwargs):
            pass

        def load(self):
            return self

    seen = {}
    monkeypatch.setattr(pc_mod, "PocketPhraseCache", FakePocket)
    monkeypatch.setattr(
        phrase_render, "start", lambda voice, cache, phrases: seen.update(phrases=phrases)
    )
    s = session()
    s.hub.engine = "pocket"
    s.hub.worker.voice = "alba"
    s.hub.worker.model = "tts"
    s.hub.__dict__.pop("phrase_cache", None)
    s._phrases("")
    assert set(FILLERS) <= set(seen["phrases"])


def test_a_saved_pick_is_saved_like_a_drawer_setting(env):
    assert drawer.settings_view()["thinking_sounds"] is True
    drawer.change_settings({"thinking_sounds": False})
    assert drawer.settings_view()["thinking_sounds"] is False
    assert json.loads((env / "settings.json").read_text()) == {"thinking_sounds": "off"}
    assert config.read_settings(config.settings_path(config.CFG)) == {"thinking_sounds": "off"}


@pytest.mark.parametrize("bad", ["maybe", 3, None, ["on"]])
def test_a_value_that_is_not_a_switch_is_refused(env, bad):
    before = drawer.settings_view()["thinking_sounds"]
    with pytest.raises(ValueError):
        drawer.change_settings({"thinking_sounds": bad})
    assert drawer.settings_view()["thinking_sounds"] is before


def test_without_the_plugin_the_switch_is_off_and_cannot_be_turned_on(tmp_path, cfg, monkeypatch):
    cfg(settings_file=str(tmp_path / "settings.json"), home=str(tmp_path / "home"))
    monkeypatch.setattr(drawer, "_sess", None)
    assert drawer.settings_view()["thinking_sounds"] is False
    with pytest.raises(ValueError, match="plugin"):
        drawer.change_settings({"thinking_sounds": True})
    assert not (tmp_path / "settings.json").exists()


def test_the_plugin_can_start_off(tmp_path, monkeypatch, cfg):
    enable(tmp_path, monkeypatch, cfg, start_on=False)
    try:
        assert drawer.settings_view()["thinking_sounds"] is False
    finally:
        plugins.activate(plugins.Registry())


def test_the_state_says_the_plugin_is_loaded_and_the_delay_it_starts_with(env):
    view = drawer.settings_view()
    assert view["thinking_sounds_loaded"] is True
    assert view["thinking_delay_s"] == 0.05  # the plugin's own delay_s until a live value is saved


def test_a_saved_live_delay_is_the_one_the_state_shows(env):
    drawer.change_settings({"thinking_delay_s": 1.5})
    assert drawer.settings_view()["thinking_delay_s"] == 1.5


def test_a_live_delay_out_of_range_is_refused_and_nothing_is_saved(env):
    for bad in (0.1, 3.1, "1.5", True):
        with pytest.raises(ValueError):
            drawer.change_settings({"thinking_delay_s": bad})
    assert drawer.settings_view()["thinking_delay_s"] == 0.05
    assert not (env / "settings.json").exists()


def test_the_live_delay_reaches_the_next_wait_without_a_restart(tmp_path, monkeypatch, cfg):
    """A plugin that waits 5 s, a live 0.2: the filler plays on the live value."""
    enable(tmp_path, monkeypatch, cfg, delay_s=5.0)
    drawer.change_settings({"thinking_delay_s": 0.2})

    async def scene():
        s = session()
        s._close_user_turn(True)
        await asyncio.sleep(2.3)
        return s

    try:
        assert asyncio.run(scene())._fillin_spoken is True
    finally:
        plugins.activate(plugins.Registry())


def test_without_a_live_delay_the_plugins_own_delay_still_holds(tmp_path, monkeypatch, cfg):
    enable(tmp_path, monkeypatch, cfg, delay_s=5.0)

    async def scene():
        s = session()
        s._close_user_turn(True)
        await asyncio.sleep(2.3)
        return s

    try:
        assert asyncio.run(scene())._fillin_spoken is False
    finally:
        plugins.activate(plugins.Registry())


def test_a_filler_that_plays_is_logged_with_its_wait(env, tmp_path):
    log = tmp_path / "logs"

    async def scene():
        s = session(log_dir=str(log))
        s._close_user_turn(True)
        await asyncio.sleep(2.1)
        return s

    s = asyncio.run(scene())
    assert s._fillin_spoken is True
    events = [json.loads(line) for line in (log / "events.jsonl").read_text().splitlines()]
    said = [e for e in events if e["type"] == "filler"]
    assert len(said) == 1
    assert said[0]["text"] in FILLERS
    assert isinstance(said[0]["waited_ms"], int) and said[0]["waited_ms"] >= 0
    assert "filler" in (log / "timeline.live.txt").read_text()


def test_a_fast_reply_logs_no_filler(env, tmp_path):
    log = tmp_path / "logs"

    async def scene():
        s = session(log_dir=str(log))
        s._close_user_turn(True)
        r = ms.Reply("speak", s.hub.new_utt(s), cascade.Turn(0))
        s.R = r
        s.on_tts_audio(SimpleNamespace(utt=r.utt), b"\x02\x00" * 100)
        await asyncio.sleep(2.1)
        return s

    s = asyncio.run(scene())
    assert s._fillin_spoken is False
    events = [json.loads(line) for line in (log / "events.jsonl").read_text().splitlines()]
    assert not [e for e in events if e["type"] == "filler"]
    timeline = log / "timeline.live.txt"
    assert not timeline.exists() or "filler" not in timeline.read_text()


def test_without_the_plugin_the_state_says_it_is_not_loaded(tmp_path, cfg, monkeypatch):
    cfg(settings_file=str(tmp_path / "settings.json"), home=str(tmp_path / "home"))
    monkeypatch.setattr(drawer, "_sess", None)
    plugins.activate(plugins.Registry())
    view = drawer.settings_view()
    assert view["thinking_sounds_loaded"] is False and view["thinking_delay_s"] == 0.0

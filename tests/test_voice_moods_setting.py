"""The voice moods switch: a live setting (`voice_moods`) that is saved like the other drawer
settings, starts from the plugin's own `on` when nothing is saved, and reaches the plugin's
prompt fact and reply filter."""

import asyncio
import json
import textwrap
from types import SimpleNamespace

import pytest
from speakrail import config, plugins
from speakrail.harness import async_results, cascade, drawer
from speakrail.harness import session as ms
from speakrail.plugin_api.testing import FakeContext

# A stand-in for the real plugin: it says what it was told, so the tests see the switch.
MANIFEST = """name = "voice_moods"
description = "a test plugin"
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
on = true
"""
PLUGIN = """
from speakrail.plugin_api import Fed, Plugin

plugin = Plugin()
SEEN = []


class Watcher:
    def feed(self, text, final=False):
        return Fed(text)


@plugin.prompt_fact
def fact(ctx):
    return "Moods are on." if ctx.voice_moods else None


@plugin.reply_filter
def make(ctx):
    SEEN.append(ctx.voice_moods)
    return Watcher()
"""


def enable(tmp_path, monkeypatch, cfg, *, start_on=True, **settings):
    cfg(
        home=str(tmp_path / "home"),
        settings_file=str(tmp_path / "settings.json"),
        wake_on="off",
        wake="",
        **settings,
    )
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    root = tmp_path / "plugins"
    folder = root / "voice_moods"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(MANIFEST)
    (folder / "plugin.py").write_text(textwrap.dedent(PLUGIN))
    registry = plugins.load(
        [root],
        {"voice_moods": {"enabled": True, "on": start_on}},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    assert [s.state for s in registry.statuses] == ["on"], registry.statuses
    plugins.activate(registry)


@pytest.fixture
def on_by_default(tmp_path, monkeypatch, cfg):
    enable(tmp_path, monkeypatch, cfg)
    yield tmp_path
    plugins.activate(plugins.Registry())


@pytest.fixture
def off_by_default(tmp_path, monkeypatch, cfg):
    enable(tmp_path, monkeypatch, cfg, start_on=False)
    yield tmp_path
    plugins.activate(plugins.Registry())


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu",
        stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []},
        say=lambda seg: None,
    )
    phrase_cache = None


def session(engine="stub"):
    hub = Hub()
    hub.engine = engine
    s = ms.MicroSession(cascade.Cfg(search="off"), hub, lambda *_: None, mcfg=ms.MicroCfg(bias={}))
    s.http = SimpleNamespace(close=lambda: asyncio.sleep(0))
    return s


def test_nothing_saved_follows_the_plugins_own_start_up_setting(on_by_default):
    assert plugins.moods_on() is True
    assert drawer.settings_view()["voice_moods"] is True


def test_the_plugin_can_start_off(off_by_default):
    assert plugins.moods_on() is False
    assert drawer.settings_view()["voice_moods"] is False


def test_a_saved_pick_beats_the_plugins_start_up_setting(off_by_default):
    drawer.change_settings({"voice_moods": True})
    assert plugins.moods_on() is True and drawer.settings_view()["voice_moods"] is True
    drawer.change_settings({"voice_moods": False})
    assert plugins.moods_on() is False and drawer.settings_view()["voice_moods"] is False


def test_the_pick_is_saved_with_the_other_drawer_settings(on_by_default):
    drawer.change_settings({"voice_moods": False})
    assert json.loads((on_by_default / "settings.json").read_text()) == {"voice_moods": "off"}
    assert config.read_settings(config.settings_path(config.CFG)) == {"voice_moods": "off"}


@pytest.mark.parametrize("bad", ["maybe", 3, None, ["on"]])
def test_a_value_that_is_not_a_switch_is_refused_and_nothing_changes(on_by_default, bad):
    with pytest.raises(ValueError):
        drawer.change_settings({"voice_moods": bad})
    assert not (on_by_default / "settings.json").exists()
    assert plugins.moods_on() is True


def test_without_the_plugin_the_switch_is_off_and_cannot_be_turned_on(tmp_path, cfg, monkeypatch):
    cfg(settings_file=str(tmp_path / "settings.json"), home=str(tmp_path / "home"))
    monkeypatch.setattr(drawer, "_sess", None)
    assert drawer.settings_view()["voice_moods"] is False
    with pytest.raises(ValueError, match="plugin"):
        drawer.change_settings({"voice_moods": True})
    assert not (tmp_path / "settings.json").exists()


def test_the_prompt_fact_is_there_only_while_the_switch_is_on(off_by_default):
    def facts():
        return plugins.prompt_facts(resets=0, summarised=False)[1]

    assert facts() == []
    drawer.change_settings({"voice_moods": True})
    assert facts() == ["Moods are on."]
    drawer.change_settings({"voice_moods": False})
    assert facts() == []


def test_a_conversation_started_after_turning_it_on_carries_the_fact(off_by_default):
    s = session(engine="breeze")
    assert "Moods are on." not in s.system

    async def go():  # a reset warms the model's cache in a task: it needs a loop
        drawer.change_settings({"voice_moods": True})
        s._do_reset()
        assert "Moods are on." in s.system
        drawer.change_settings({"voice_moods": False})
        s._do_reset()
        assert "Moods are on." not in s.system

    asyncio.run(go())


def test_a_session_on_another_engine_is_told_nothing_of_moods(off_by_default):
    """only the Breeze worker speaks a delivery, so another engine gets no fact and no mood"""
    drawer.change_settings({"voice_moods": True})
    s = session()
    assert "Moods are on." not in s.system
    s._speak_text(ms.Reply("speak", 1, cascade.Turn(-1)), "Hello there.")
    assert sys_modules_plugin().SEEN == [False]


def test_the_filter_is_told_the_switch_as_each_reply_starts(on_by_default):
    s = session(engine="breeze")
    seen = sys_modules_plugin().SEEN
    s._speak_text(ms.Reply("speak", 1, cascade.Turn(-1)), "Hello there.")
    drawer.change_settings({"voice_moods": False})
    s._speak_text(ms.Reply("speak", 2, cascade.Turn(-1)), "Hello there.")
    assert seen == [True, False]


def sys_modules_plugin():
    import sys

    return sys.modules["nova_plugins.voice_moods"]


def test_turning_it_on_rebuilds_the_prompt_in_place(off_by_default):
    s = session(engine="breeze")
    drawer._sess = s
    s.ctx.word("hello")
    s.ctx.input_token("<complete>")
    assert "Moods are on." not in s.system

    async def go():
        drawer.change_settings({"voice_moods": True})
        assert s.refresh_due is True
        await s._process([])  # the refresh at the head of the next pass
        assert s.refresh_due is False and s.n_resets == 0
        assert "Moods are on." in s.system
        assert s.ctx.render().count("hello") == 1  # the conversation is kept, said once

    asyncio.run(go())


def test_turning_it_off_leaves_the_conversation_alone(on_by_default):
    s = session()
    drawer._sess = s
    drawer.change_settings({"voice_moods": False})
    assert s.refresh_due is False


def test_saving_the_same_pick_again_does_not_rebuild_the_prompt(off_by_default):
    s = session()
    drawer._sess = s
    drawer.change_settings({"voice_moods": True})
    s.refresh_due = False
    drawer.change_settings({"voice_moods": True})
    assert s.refresh_due is False


def test_the_answer_says_the_save_never_restarts_the_conversation(off_by_default):
    s = session(engine="breeze")
    drawer._sess = s
    assert drawer.change_settings({"voice_moods": True})["restarts"] is False
    assert drawer.change_settings({"voice_moods": True})["restarts"] is False
    assert drawer.change_settings({"voice_moods": False})["restarts"] is False


def test_a_fake_prompt_context_takes_the_switch():
    assert FakeContext(voice_moods=True).voice_moods is True
    assert FakeContext().voice_moods is False

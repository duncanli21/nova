"""The voice_moods plugin in a real session: a mood tag at the start of a reply is never shown,
spoken or kept in the transcript, and that reply's segments (and no other's) carry the mood's
delivery; the switch is live; with the plugin off or the switch off the prompt is untouched."""

import asyncio
import shutil
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import plugins
from speakrail.harness import async_results, cascade, drawer
from speakrail.harness import session as ms

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "plugins"
MOODS = tomllib.loads((PLUGINS / "voice_moods" / "plugin.toml").read_text())["config"]
EXCITED = (MOODS["mood_excited"], MOODS["cfg_scale"])


def activate(tmp_path, names, config=None):
    root = tmp_path / "plugins"
    for name in names:
        shutil.copytree(
            PLUGINS / name, root / name, ignore=shutil.ignore_patterns("tests", "__pycache__")
        )
    registry = plugins.load(
        [root],
        {name: {"enabled": True, **(config or {}).get(name, {})} for name in names},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    assert [s.state for s in registry.statuses] == ["on"] * len(names), registry.statuses
    plugins.activate(registry)


@pytest.fixture
def env(tmp_path, cfg, monkeypatch):
    cfg(
        home=str(tmp_path / "home"),
        settings_file=str(tmp_path / "settings.json"),
        tts_engine="breeze",
        voice="alpha",
        persona="nova",
        wake_on="off",
        wake="",
    )
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    yield tmp_path
    plugins.activate(plugins.Registry())


class Worker:
    device = "cpu"
    stats = {"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}

    def __init__(self):
        self.said = []

    def say(self, seg):
        self.said.append(seg)


class Hub:
    engine = "breeze"

    def __init__(self):
        self.worker = Worker()
        self.phrase_cache = None


def session(sent=None):
    sent = [] if sent is None else sent
    s = ms.MicroSession(
        cascade.Cfg(search="off"), Hub(), lambda m, *_: sent.append(m), mcfg=ms.MicroCfg(bias={})
    )
    s.http = SimpleNamespace(close=lambda: asyncio.sleep(0))
    return s


def say(s, text, n=1, chunks=None):
    r = ms.Reply("speak", n, cascade.Turn(-1))
    for chunk in chunks or [text]:
        s._speak_text(r, chunk)
    s._flush(r, final=True)
    return r


def heard(s):
    return [(g.text, g.delivery) for g in s.hub.worker.said]


def test_a_tagged_reply_is_spoken_with_the_mood_and_the_tag_is_nowhere_but_the_models_context(env):
    activate(env, ["voice_moods"])
    sent = []
    s = session(sent)
    r = say(s, "", chunks=["[exc", "ited] Great ", "news. There is more."])
    assert heard(s) == [("Great news.", EXCITED), ("There is more.", EXCITED)]
    page = "".join(m["text"] for m in sent if m.get("type") == "reply_delta")
    assert "[" not in page and page.split() == ["Great", "news.", "There", "is", "more."]
    assert [u[1] for u in r.units] == ["Great", "news.", "There", "is", "more."]
    s._emit(r, 10**9)
    assert "[excited] Great news. There is more." in s.ctx.render()
    s._hist_reply(r)
    assert not any("[excited]" in line for line in s.hist)


def test_the_mood_is_for_that_one_reply(env):
    activate(env, ["voice_moods"])
    s = session()
    say(s, "[whisper] Quietly now.", n=1)
    say(s, "Back to normal.", n=2)
    assert heard(s) == [
        ("Quietly now.", (MOODS["mood_whisper"], MOODS["cfg_scale"])),
        ("Back to normal.", None),
    ]


def test_the_switch_is_live_between_replies(env):
    activate(env, ["voice_moods"])
    s = session()
    drawer.change_settings({"voice_moods": False})
    say(s, "[excited] Off now.", n=1)
    drawer.change_settings({"voice_moods": True})
    say(s, "[excited] On again.", n=2)
    assert heard(s) == [("Off now.", None), ("On again.", EXCITED)]


def test_a_stray_tag_is_stripped_when_moods_are_off(env):
    activate(env, ["voice_moods"], {"voice_moods": {"on": False}})
    s = session()
    say(s, "[excited] Hello. [calm] There.")
    assert heard(s) == [("Hello.", None), ("[calm] There.", None)]


def test_a_mood_tag_on_an_interjection_is_never_spoken_or_shown(env):
    activate(env, ["voice_moods"])
    sent = []
    s = session(sent)
    s._interject_say(ms.Reply("interject", 1, cascade.Turn(-1)), "[whisper] Quietly now.")
    assert [m["text"] for m in sent if m.get("type") == "interject"] == ["Quietly now."]
    assert heard(s) == [("Quietly now.", (MOODS["mood_whisper"], MOODS["cfg_scale"]))]


def test_a_mood_tag_in_the_middle_is_stripped_and_ignored(env):
    activate(env, ["voice_moods"])
    s = session()
    say(s, "Hello. [excited] There.")
    assert heard(s) == [("Hello.", None), ("There.", None)]


def test_a_voice_on_the_deny_list_gets_no_mood_but_still_no_tag(env):
    activate(env, ["voice_moods"], {"voice_moods": {"voices_deny": ["alpha"]}})
    s = session()
    say(s, "[excited] Hello there.")
    assert heard(s) == [("Hello there.", None)]


def test_the_prompt_has_the_fact_only_while_moods_are_on(env):
    activate(env, ["voice_moods"], {"voice_moods": {"on": False}})
    without = session().system
    assert "mood tag" not in without
    drawer.change_settings({"voice_moods": True})
    s = session()
    assert "[warm], [excited], [dry], [calm], [whisper], [serious]" in s.system
    drawer.change_settings({"voice_moods": False})
    assert session().system == without


def test_with_the_plugin_off_the_prompt_and_the_speech_are_the_default(env):
    nothing = session()
    activate(env, ["voice_moods"], {"voice_moods": {"on": False}})
    assert session().system == nothing.system
    plugins.activate(plugins.Registry())
    say(nothing, "[excited] Plain.")
    assert heard(nothing) == [("[excited] Plain.", None)]


def test_it_runs_beside_the_persona_switch_plugin(env):
    activate(env, ["voice_moods", "persona_switch"])
    s = session()
    assert "mood tag" in s.system and "switch to <name> mode" in s.system
    say(s, "[calm] Easy now.")
    assert heard(s) == [("Easy now.", (MOODS["mood_calm"], MOODS["cfg_scale"]))]

"""Voices and personas are separate: a persona never picks a voice. The voice is the user's pick
(the drawer or a spoken phrase) or the layout's default. A leftover `[personas.<name>]` table in
nova.toml is ignored, with one line saying so."""

import asyncio
import logging
from dataclasses import fields

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail import config, nova_config
from speakrail.harness import async_results, cascade, drawer, voice_choice
from speakrail.harness import session as ms

KINDS = {f.name: f.type for f in fields(config.Config)}
ROWS = [{"id": "alpha"}, {"id": "beta"}, {"id": "gamma"}]
KEY = "test-key-123"


def read(tmp_path, text):
    path = tmp_path / "nova.toml"
    path.write_text(text)
    return nova_config.read(path, KINDS)


def warnings_of(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


# ---------------------------------------------------------------- the file
def test_a_leftover_persona_table_is_ignored_and_said_once(tmp_path, caplog):
    text = '[personas.butler]\nvoice = "beta"\n[assistant]\nvoice = "alpha"\n'
    with caplog.at_level(logging.WARNING):
        values = read(tmp_path, text)
        read(tmp_path, text)
    assert "persona_voices" not in values and values["voice"] == "alpha"
    said = warnings_of(caplog)
    assert len(said) == 1 and "[personas" in said[0] and "no longer" in said[0]
    assert str(tmp_path / "nova.toml") in said[0] and "beta" not in said[0]


@pytest.mark.parametrize(
    "text",
    [
        "[personas]\nbutler = 3\n",
        "[personas.butler]\nvoice = 3\n",
        '[personas.butler]\nvoices = "x"\n',
    ],
)
def test_whatever_the_leftover_table_holds_it_is_no_error(tmp_path, text):
    assert "persona_voices" not in read(tmp_path, text)


def test_the_config_has_no_setting_for_a_persona_voice():
    assert "persona_voices" not in KINDS
    assert "persona_voices" not in config.SETTINGS_ONLY


def test_personas_is_not_a_plugin_table_and_the_loader_never_sees_it(tmp_path):
    path = tmp_path / "nova.toml"
    path.write_text('[personas.butler]\nvoice = "beta"\n')
    assert nova_config.read_plugins(path) == {}


# ---------------------------------------------------------------- which voice speaks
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
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    monkeypatch.setattr(voice_choice, "_server_rows", lambda: ROWS)
    monkeypatch.setattr(voice_choice, "_engine", "breeze")
    monkeypatch.setattr(voice_choice, "_known", None)
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(async_results, "_subs", [])  # a session here must not outlive the test
    return tmp_path


def test_the_reply_voice_is_the_users_pick(env, cfg):
    assert voice_choice.reply_voice() == "alpha"
    cfg(voice="gamma")
    assert voice_choice.reply_voice() == "gamma"


def test_an_engine_with_one_voice_gets_none(env, monkeypatch):
    monkeypatch.setattr(voice_choice, "_engine", "pocket")
    assert voice_choice.reply_voice() == ""


def test_a_clip_to_clone_is_left_to_the_worker(env, cfg):
    cfg(voice="/some/where/clip.wav")
    assert voice_choice.reply_voice() == ""


# ---------------------------------------------------------------- in a session
class Worker:
    device = "cpu"
    stats = {"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}

    def __init__(self):
        self.said = []

    def say(self, seg):
        self.said.append((seg.text, seg.voice))


class Hub:
    engine = "breeze"

    def __init__(self):
        self.worker = Worker()
        self.phrase_cache = None


def reply_in(s, number, text):
    reply = ms.Reply("speak", number, cascade.Turn(-1))
    s._speak_text(reply, text)
    s._flush(reply, final=True)


def test_a_switch_of_persona_leaves_the_voice_alone(env):
    s = ms.MicroSession(
        cascade.Cfg(search="off"), Hub(), lambda *_: None, mcfg=ms.MicroCfg(bias={})
    )
    reply_in(s, 1, "As myself.")
    ears = s.phrases._ears  # what the persona_switch plugin reaches through ctx.use_persona
    assert ears.use_persona("butler") is True
    reply_in(s, 2, "As the butler.")
    assert ears.use_persona("nova") is True
    reply_in(s, 3, "As myself again.")
    assert [voice for _, voice in s.hub.worker.said] == ["alpha", "alpha", "alpha"]


def test_the_list_has_the_same_keys_whatever_persona_the_session_runs_as(env):
    def listing():
        async def go():
            app = web.Application()
            drawer.add_routes(app)
            async with TestClient(TestServer(app)) as client:
                reply = await client.get(f"/api/voices?ck={KEY}")
                return await reply.json()

        return asyncio.run(go())

    body = listing()
    assert list(body) == ["engine", "reachable", "voices", "selected", "current", "default"]
    assert body["selected"] == "alpha" and body["current"] == "alpha"

    class Live:
        m = ms.MicroCfg(bias={}, persona="butler")

    drawer._sess = Live()
    assert listing() == body


# ---------------------------------------------------------------- the saved pick
def test_a_saved_pick_the_server_no_longer_has_gives_way_to_the_default_once(
    env, cfg, monkeypatch, capsys
):
    cfg(voice="deleted")
    monkeypatch.setattr(voice_choice, "default_voice", lambda: "alpha")
    voice_choice.refresh()
    assert config.CFG.voice == "alpha"
    voice_choice.refresh()  # now fine: nothing more said
    said = capsys.readouterr().out
    assert said.count("saved voice is not on the TTS server") == 1


def test_a_saved_pick_stays_when_the_default_is_not_on_the_server_either(
    env, cfg, monkeypatch, capsys
):
    cfg(voice="deleted")
    monkeypatch.setattr(voice_choice, "default_voice", lambda: "also-gone")
    voice_choice.refresh()
    assert config.CFG.voice == "deleted"


def test_a_saved_pick_is_left_alone_when_the_server_cannot_be_asked(env, cfg, monkeypatch):
    cfg(voice="deleted")

    def down():
        raise voice_choice.VoiceError("the voice server cannot be reached")

    monkeypatch.setattr(voice_choice, "_server_rows", down)
    voice_choice.refresh()
    assert config.CFG.voice == "deleted"

"""The voice setting in a live session: a reply speaks in the voice picked when its first segment
is cut, a pick made meanwhile waits for the next reply, and a bad pick changes nothing."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail import config
from speakrail.harness import async_results, cascade, drawer, voice_choice
from speakrail.harness import session as ms

KEY = "test-key-123"
ROWS = [{"id": "alpha", "saved": True}, {"id": "beta", "saved": True}]


class Worker:
    """records each segment it is given, with the voice the session chose for it"""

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

    def new_utt(self, session):
        return 1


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
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(async_results, "_subs", [])  # a session here must not outlive the test
    return tmp_path


def session():
    s = ms.MicroSession(
        cascade.Cfg(search="off"), Hub(), lambda *_: None, mcfg=ms.MicroCfg(bias={})
    )
    s.http = SimpleNamespace(close=lambda: asyncio.sleep(0))
    return s


def speak(s, reply, text):
    s._speak_text(reply, text)
    s._flush(reply, final=True)


def pick(voice):
    async def go():
        app = web.Application()
        drawer.add_routes(app)
        async with TestClient(TestServer(app)) as client:
            reply = await client.post(f"/api/settings?ck={KEY}", json={"voice": voice})
            return reply.status, await reply.json()

    return asyncio.run(go())


def test_a_pick_applies_at_the_next_reply_never_in_the_middle_of_one(env):
    s = session()
    first = ms.Reply("speak", 1, cascade.Turn(-1))
    s._speak_text(first, "Hello there. ")
    assert pick("beta")[0] == 200  # the drawer is used while the first reply is still being cut
    s._speak_text(first, "More words follow. ")
    s._flush(first, final=True)
    speak(s, ms.Reply("speak", 2, cascade.Turn(-1)), "A new reply.")
    assert s.hub.worker.said == [
        ("Hello there.", "alpha"),
        ("More words follow.", "alpha"),
        ("A new reply.", "beta"),
    ]


def test_the_pick_is_saved_and_shown_in_the_settings(env):
    status, body = pick("beta")
    assert status == 200 and body["voice"] == "beta"
    assert config.CFG.voice == "beta"
    saved = json.loads((env / "settings.json").read_text())
    assert saved["voice"] == "beta"
    assert config.read_settings(config.settings_path(config.CFG))["voice"] == "beta"


@pytest.mark.parametrize("bad", ["gamma", "../etc/passwd", 5, "a b", ["alpha"]])
def test_an_unknown_or_malformed_voice_is_refused_and_the_current_voice_stays(env, bad):
    status, body = pick(bad)
    assert status == 400 and "error" in body
    assert config.CFG.voice == "alpha"
    assert not (env / "settings.json").exists()


def test_a_slow_voice_server_does_not_stall_the_event_loop_during_a_pick(env, monkeypatch):
    import time

    def slow():
        time.sleep(0.6)
        return ROWS

    monkeypatch.setattr(voice_choice, "_server_rows", slow)

    async def go():
        ticks = []

        async def ticker():
            while True:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.02)

        app = web.Application()
        drawer.add_routes(app)
        async with TestClient(TestServer(app)) as client:
            task = asyncio.create_task(ticker())
            reply = await client.post(f"/api/settings?ck={KEY}", json={"voice": "beta"})
            task.cancel()
            return reply.status, ticks

    status, ticks = asyncio.run(go())
    assert status == 200 and config.CFG.voice == "beta"
    gaps = [b - a for a, b in zip(ticks, ticks[1:], strict=False)]
    assert len(ticks) > 10 and max(gaps) < 0.3  # the loop kept running during the 0.6 s wait


@pytest.mark.parametrize("empty", [None, ""])
def test_null_or_empty_restores_the_default_voice_and_forgets_the_saved_pick(
    env, monkeypatch, empty
):
    monkeypatch.setattr(voice_choice, "default_voice", lambda: "alpha")
    assert pick("beta")[0] == 200 and config.CFG.voice == "beta"
    status, body = pick(empty)
    assert status == 200 and body["voice"] == "alpha"
    assert config.CFG.voice == "alpha"
    assert "voice" not in json.loads((env / "settings.json").read_text())


def test_a_reset_needs_no_voice_server(env, monkeypatch):
    monkeypatch.setattr(voice_choice, "default_voice", lambda: "alpha")
    assert pick("beta")[0] == 200

    def down():
        raise voice_choice.VoiceError("the voice server cannot be reached")

    monkeypatch.setattr(voice_choice, "_server_rows", down)
    assert pick(None)[0] == 200 and config.CFG.voice == "alpha"


def test_default_voice_is_what_the_settings_give_without_the_saved_pick(env, monkeypatch):
    monkeypatch.setenv("VOICE", "from-the-environment")
    (env / "settings.json").write_text('{"voice": "beta"}')
    monkeypatch.setenv("SPEAKRAIL_SETTINGS", str(env / "settings.json"))
    assert config.load().voice == "beta"
    assert voice_choice.default_voice() == "from-the-environment"


def test_an_unknown_voice_is_named_in_the_error(env):
    assert pick("gamma") == (400, {"error": "no voice called 'gamma'"})


def test_a_voice_server_that_is_down_refuses_the_pick_and_keeps_the_voice(env, monkeypatch):
    def down():
        raise voice_choice.VoiceError("the voice server cannot be reached")

    monkeypatch.setattr(voice_choice, "_server_rows", down)
    assert pick("beta") == (400, {"error": "the voice server cannot be reached"})
    assert config.CFG.voice == "alpha"


def test_an_engine_with_one_voice_refuses_a_pick(env, monkeypatch):
    monkeypatch.setattr(voice_choice, "_engine", "pocket")
    assert pick("beta") == (400, {"error": "this speech engine has one voice"})
    assert config.CFG.voice == "alpha"


def test_such_an_engine_gets_no_voice_with_its_segments(env, monkeypatch):
    monkeypatch.setattr(voice_choice, "_engine", "pocket")

    async def scene():
        s = session()
        s.hub.engine = "pocket"
        speak(s, ms.Reply("speak", 1, cascade.Turn(-1)), "Hello there.")
        return s.hub.worker.said

    assert asyncio.run(scene()) == [("Hello there.", "")]


def test_a_voice_that_is_a_file_is_left_to_the_worker(env, cfg):
    cfg(voice="/some/where/clip.wav")

    async def scene():
        s = session()
        speak(s, ms.Reply("speak", 1, cascade.Turn(-1)), "Hello there.")
        return s.hub.worker.said

    assert asyncio.run(scene()) == [("Hello there.", "")]


def test_the_state_snapshot_shows_the_voice(env):
    assert drawer.snapshot()["settings"]["voice"] == "alpha"


class Response:
    status_code = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=None):
        yield b"\x00\x00"


@pytest.mark.parametrize(
    ("seg_voice", "sent"), [("beta", "beta"), ("", "alpha")], ids=["the reply's", "the worker's"]
)
def test_the_worker_asks_the_server_for_the_voice_of_the_segment(monkeypatch, seg_voice, sent):
    import requests
    from speakrail.harness import tts

    posted = []
    monkeypatch.setattr(
        requests, "post", lambda url, data, files, **kw: posted.append((data, files)) or Response()
    )
    worker = tts.BreezeWorker("alpha", None, None, None)
    list(worker._stream(tts.Segment(1, 0, "Hello there.", seg_voice)))
    data, files = posted[0]
    assert data["voice_id"] == sent and files is None

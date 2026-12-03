"""The voices the TTS server can speak with, and `GET /api/voices` (harness/voice_choice.py)."""

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail.harness import drawer
from speakrail.harness import voice_choice as voices

KEY = "test-key-123"

# What Breeze-TTS-2.cpp answers on GET /v1/voices (more keys than Nova reads).
SERVER_ROWS = [
    {
        "id": "alpha",
        "frames": 81,
        "seconds": 6.48,
        "encode_ms": 0,
        "saved": True,
        "ref_text": "Some words.",
        "description": "A calm voice",
        "metadata": {},
    },
    {"id": "beta", "seconds": 5.2, "saved": True, "description": "", "metadata": {}},
]


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(
        home=str(tmp_path / "home"),
        settings_file=str(tmp_path / "settings.json"),
        tts_engine="breeze",
        voice="alpha",
        persona="nova",
    )
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(voices, "_server_rows", lambda: SERVER_ROWS)
    monkeypatch.setattr(voices, "started_with", "")
    monkeypatch.setattr(voices, "_known", None)
    return tmp_path


def get(path="/api/voices", key=KEY, headers=None):
    async def go():
        app = web.Application()
        drawer.add_routes(app)
        async with TestClient(TestServer(app)) as client:
            url = path + (f"?ck={key}" if key else "")
            reply = await client.get(url, headers=headers)
            return reply.status, await reply.json()

    return asyncio.run(go())


def test_the_list_gives_id_description_and_seconds_and_which_voice_is_current(env):
    voices.started_with = "beta"
    status, body = get()
    assert status == 200
    assert body == {
        "engine": "breeze",
        "reachable": True,
        "voices": [
            {"id": "alpha", "description": "A calm voice", "seconds": 6.48},
            {"id": "beta", "description": "", "seconds": 5.2},
        ],
        "selected": "alpha",
        "current": "alpha",
        "default": "beta",
    }
    assert list(body) == [
        "engine",
        "reachable",
        "voices",
        "selected",
        "current",
        "default",
    ]


def test_it_needs_the_access_key_and_a_listed_origin(env):
    assert get(key="")[0] == 401
    assert get(key="wrong")[0] == 401
    assert get(headers={"Origin": "http://evil.example"})[0] == 403


def test_a_voice_server_that_is_down_gives_an_empty_list_not_an_error(env, monkeypatch):
    def down():
        raise voices.VoiceError("the voice server cannot be reached")

    monkeypatch.setattr(voices, "_server_rows", down)
    status, body = get()
    assert status == 200
    assert body["reachable"] is False and body["voices"] == []
    assert body["current"] == "alpha"


def test_a_voice_server_answering_nonsense_gives_an_empty_list(env, monkeypatch):
    monkeypatch.setattr(voices, "_server_rows", lambda: [1, "x", {"id": 3}, {"id": "ok"}])
    body = get()[1]
    assert body["voices"] == [{"id": "ok", "description": "", "seconds": None}]


def test_an_engine_with_one_voice_lists_it_and_one_with_none_lists_nothing(env, cfg):
    cfg(tts_engine="pocket", voice="alba")
    body = get()[1]
    assert body["engine"] == "pocket" and body["reachable"] is True
    assert body["voices"] == [{"id": "alba", "description": "", "seconds": None}]
    cfg(tts_engine="pocket", voice="")
    assert get()[1]["voices"] == []


def test_the_server_is_asked_at_the_address_of_the_tts_url(env, cfg):
    cfg(tts_url="http://127.0.0.1:8137/v1/audio/speech")
    assert voices.server_url() == "http://127.0.0.1:8137/v1/voices"
    cfg(tts_url="")
    assert voices.server_url() == "http://127.0.0.1:7860/v1/voices"

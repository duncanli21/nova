"""Designing a voice from a description, and keeping one as a saved Breeze voice.

Breeze has no endpoint that turns a description into a saved voice: the description only reaches a
render as `instruction`, and a saved voice is always made from a reference clip
(`Breeze-TTS-2.cpp/docs/voices.md`, "Making a saved voice"). So a design is one render of the
configured line, the WAV waits here until the listener keeps it, and keeping uploads that same clip
to `POST /v1/voices` with the line as its transcript.
"""

from __future__ import annotations

import asyncio
import io
import wave
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail import config
from speakrail.harness import drawer, voice_design

SPEECH = "http://127.0.0.1:8137/v1/audio/speech"
PCM = b"\x01\x00" * (24000 * 12)  # one second of tone, repeated twelve times


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(
        tts_engine="breeze",
        tts_url=SPEECH,
        voice_design_text="The harbour lights came on one by one as the tide turned.",
        voice_design_seconds=20,
        voice_design_cfg=1.5,
    )
    monkeypatch.setattr(voice_design, "_current", None)
    monkeypatch.setattr(voice_design, "_speech", lambda url, fields: PCM)
    return tmp_path


def test_the_description_is_the_instruction_and_the_cap_is_the_configured_length(env):
    fields = voice_design.speech_fields("  warm older man, slow, slight rasp  ", 7)

    assert fields == {
        "text": "The harbour lights came on one by one as the tide turned.",
        "instruction": "warm older man, slow, slight rasp",
        "seed": "7",
        "cfg_scale": "1.5",
        "max_new_tokens": "250",
    }


def test_a_design_is_wrapped_as_a_24k_mono_wav_and_reports_its_length(env):
    clip = voice_design.design("warm older man")

    assert clip.wav[:4] == b"RIFF"
    with wave.open(io.BytesIO(clip.wav)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 24000)
        assert w.getnframes() == 24000 * 12
    assert clip.seconds == 12.0


def test_each_design_without_a_seed_picks_its_own(env):
    first = voice_design.design("warm older man")
    second = voice_design.design("warm older man")

    assert first.seed != second.seed
    assert 0 < first.seed <= voice_design.SEED_MAX


def test_a_description_is_needed(env):
    for empty in ("", "   ", None, 5):
        with pytest.raises(ValueError):
            voice_design.design(empty)


def test_a_description_that_is_too_long_is_refused(env):
    with pytest.raises(ValueError):
        voice_design.design("x" * (voice_design.MAX_DESCRIPTION_CHARS + 1))


def test_a_busy_speech_server_is_reported_as_busy(env, monkeypatch):
    def busy(url, fields):
        raise voice_design.Busy

    monkeypatch.setattr(voice_design, "_speech", busy)
    with pytest.raises(voice_design.Busy):
        voice_design.design("warm older man")


def test_a_speech_server_that_cannot_be_reached_is_unreachable(monkeypatch):
    def down(*args, **kwargs):
        raise voice_design.requests.ConnectionError("refused")

    monkeypatch.setattr(voice_design.requests, "post", down)
    with pytest.raises(voice_design.Unreachable):
        voice_design._speech(SPEECH, {"text": "x", "instruction": "y", "seed": "7"})


def test_keeping_registers_the_sample_it_just_played(env, monkeypatch):
    calls = []
    monkeypatch.setattr(voice_design, "_list", lambda url: [])
    monkeypatch.setattr(
        voice_design,
        "_register",
        lambda url, name, wav, text, description: calls.append((url, name, wav, text, description)),
    )
    clip = voice_design.design("warm older man, slow")

    out = voice_design.keep(clip.id, "harbour-old")

    assert list(out) == ["id", "seconds"]
    assert out == {"id": "harbour-old", "seconds": 12.0}
    assert calls == [
        (
            voice_design.voices_url(),
            "harbour-old",
            clip.wav,
            "The harbour lights came on one by one as the tide turned.",
            "warm older man, slow",
        )
    ]


def test_a_busy_server_while_saving_is_busy(env, monkeypatch):
    monkeypatch.setattr(voice_design, "_list", lambda url: [])
    monkeypatch.setattr(
        voice_design.requests, "post", lambda *a, **k: SimpleNamespace(status_code=409)
    )
    clip = voice_design.design("warm older man")

    with pytest.raises(voice_design.Busy):
        voice_design.keep(clip.id, "harbour-old")


def test_a_sample_is_kept_once(env, monkeypatch):
    monkeypatch.setattr(voice_design, "_list", lambda url: [])
    monkeypatch.setattr(voice_design, "_register", lambda *a: None)
    clip = voice_design.design("warm older man")
    voice_design.keep(clip.id, "harbour-old")

    with pytest.raises(ValueError):
        voice_design.keep(clip.id, "harbour-old")


def test_a_sample_that_is_not_the_one_waiting_is_refused(env, monkeypatch):
    monkeypatch.setattr(voice_design, "_list", lambda url: [])
    monkeypatch.setattr(voice_design, "_register", lambda *a: pytest.fail("must not post"))
    voice_design.design("warm older man")

    with pytest.raises(ValueError):
        voice_design.keep("not-the-id", "harbour-old")


def test_keeping_never_overwrites_a_voice_the_server_already_has(env, monkeypatch):
    monkeypatch.setattr(voice_design, "_list", lambda url: [{"id": "heart", "saved": True}])
    monkeypatch.setattr(voice_design, "_register", lambda *a: pytest.fail("must not post"))
    clip = voice_design.design("warm older man")

    with pytest.raises(ValueError):
        voice_design.keep(clip.id, "heart")


def test_a_name_is_what_breeze_accepts_as_a_filename(env, monkeypatch):
    monkeypatch.setattr(voice_design, "_list", lambda url: [])
    monkeypatch.setattr(voice_design, "_register", lambda *a: pytest.fail("must not post"))
    clip = voice_design.design("warm older man")

    for bad in ("", "with space", "sla/sh", "x" * 65, None, 3):
        with pytest.raises(ValueError):
            voice_design.keep(clip.id, bad)


def test_a_clip_below_the_documented_minimum_is_not_kept(env, monkeypatch):
    monkeypatch.setattr(voice_design, "_speech", lambda url, fields: PCM[: 24000 * 2 * 4])
    monkeypatch.setattr(voice_design, "_list", lambda url: [])
    monkeypatch.setattr(voice_design, "_register", lambda *a: pytest.fail("must not post"))
    clip = voice_design.design("warm older man")

    with pytest.raises(ValueError):
        voice_design.keep(clip.id, "harbour-old")


def test_another_engine_cannot_design_voices(env, cfg):
    cfg(tts_engine="pocket")

    with pytest.raises(ValueError):
        voice_design.design("warm older man")


# ---------------------------------------------------------------- the drawer's routes
KEY = "design-key-1234"


@pytest.fixture
def keyed(monkeypatch):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", KEY)


def post(path, body, headers=None):
    async def go():
        app = web.Application()
        drawer.add_routes(app, "")
        async with TestClient(TestServer(app)) as client:
            reply = await client.post(
                path, json=body, headers={"X-Access-Key": KEY} if headers is None else headers
            )
            return reply.status, await reply.read(), dict(reply.headers)

    return asyncio.run(go())


def test_the_design_route_answers_the_wav_with_the_seed(keyed, env, monkeypatch):
    monkeypatch.setattr(voice_design, "_speech", lambda url, fields: PCM)
    status, body, headers = post("/api/voices/design", {"description": "warm older man", "seed": 9})

    assert status == 200
    assert body[:4] == b"RIFF" and headers["Content-Type"] == "audio/wav"
    assert headers["X-Design-Seed"] == "9"
    assert headers["Cache-Control"] == "no-store"


def test_the_keep_route_answers_the_voice_and_its_length(keyed, env, monkeypatch):
    monkeypatch.setattr(voice_design, "_list", lambda url: [])
    monkeypatch.setattr(voice_design, "_register", lambda *a: None)
    status, body, _ = post("/api/voices/design", {"description": "warm older man", "seed": 9})
    assert status == 200
    clip_id = voice_design._current.id

    status, body, _ = post("/api/voices/keep", {"id": clip_id, "name": "harbour-old"})

    assert status == 200
    assert body == b'{"id": "harbour-old", "seconds": 12.0}'


def test_a_busy_speech_server_is_a_503(keyed, env, monkeypatch):
    def busy(url, fields):
        raise voice_design.Busy

    monkeypatch.setattr(voice_design, "_speech", busy)
    status, body, _ = post("/api/voices/design", {"description": "warm older man"})

    assert (status, body) == (503, b'{"error": "the speech server is busy"}')


def test_an_unreachable_speech_server_is_a_502(keyed, env, monkeypatch):
    def down(url, fields):
        raise voice_design.Unreachable

    monkeypatch.setattr(voice_design, "_speech", down)
    status, body, _ = post("/api/voices/design", {"description": "warm older man"})

    assert (status, body) == (502, b'{"error": "the speech server did not answer"}')


def test_both_routes_need_the_access_key(keyed, env):
    assert post("/api/voices/design", {"description": "x"}, headers={})[0] == 401
    assert post("/api/voices/keep", {"id": "x", "name": "y"}, headers={})[0] == 401


def test_the_design_settings_are_checked_at_start_up(monkeypatch):
    monkeypatch.setenv("VOICE_DESIGN_SECONDS", "2")
    with pytest.raises(ValueError) as caught:
        config.load()
    assert "voice_design.seconds" in str(caught.value)


def test_the_design_settings_have_defaults(monkeypatch):
    for key in ("VOICE_DESIGN_TEXT", "VOICE_DESIGN_SECONDS", "VOICE_DESIGN_CFG"):
        monkeypatch.delenv(key, raising=False)
    loaded = config.load()
    assert loaded.voice_design_seconds == 20
    assert loaded.voice_design_cfg == 1.5
    assert loaded.voice_design_text.strip()

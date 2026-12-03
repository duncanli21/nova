"""The Breeze reference voices that ship with Nova, and their registration on a Breeze server."""

from __future__ import annotations

import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.harness import default_voices as voices

SPEECH_URL = "http://127.0.0.1:8137/v1/audio/speech"


@pytest.fixture(autouse=True)
def _one_line_each_test(monkeypatch):
    voices._said.clear()
    yield
    voices._said.clear()


def test_a_missing_voice_is_registered_from_its_reference_and_transcript(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(voices, "_list", lambda url: [])
    monkeypatch.setattr(
        voices, "_register", lambda url, name, wav, text: calls.append((name, wav, text))
    )

    added = voices.register_missing(SPEECH_URL)

    assert added == list(voices.SHIPPED)
    assert [name for name, _, _ in calls] == list(voices.SHIPPED)
    for name, wav, text in calls:
        assert wav.startswith(b"RIFF")
        assert text == (voices.VOICES_DIR / name / voices.TEXT_NAME).read_text().strip()
    assert "registered the shipped default voices: " + ", ".join(voices.SHIPPED) in (
        capsys.readouterr().out
    )


def test_a_voice_the_server_already_has_is_never_overwritten(monkeypatch):
    calls = []
    monkeypatch.setattr(
        voices,
        "_list",
        lambda url: [{"id": "heart", "saved": True}, {"id": "michael", "saved": False}],
    )
    monkeypatch.setattr(voices, "_register", lambda url, name, wav, text: calls.append(name))

    added = voices.register_missing(SPEECH_URL)

    assert added == ["ivy", "george", "fenrir"]
    assert calls == added


def test_a_server_that_does_not_answer_logs_one_line_and_registers_nothing(monkeypatch, capsys):
    def down(url):
        raise voices.requests.ConnectionError("refused")

    monkeypatch.setattr(voices, "_list", down)
    monkeypatch.setattr(voices, "_register", lambda *a: pytest.fail("must not post"))

    assert voices.register_missing(SPEECH_URL) == []
    out = capsys.readouterr().out
    assert out.count("[voice]") == 1 and "did not answer" in out


def test_one_voice_failing_does_not_stop_the_others(monkeypatch, capsys):
    calls = []

    def register(url, name, wav, text):
        if name == "george":
            raise OSError("the disk is full")
        calls.append(name)

    monkeypatch.setattr(voices, "_list", lambda url: [])
    monkeypatch.setattr(voices, "_register", register)

    assert voices.register_missing(SPEECH_URL) == ["heart", "ivy", "michael", "fenrir"]
    assert calls == ["heart", "ivy", "michael", "fenrir"]
    out = capsys.readouterr().out
    assert out.count("[voice]") == 2 and "george" in out


def test_the_setting_turns_the_registration_off(cfg, monkeypatch):
    cfg(default_voices=False)
    monkeypatch.setattr(voices, "_list", lambda url: pytest.fail("must not ask the server"))

    assert voices.register_missing(SPEECH_URL) == []


def test_register_posts_the_fields_the_breeze_api_documents(monkeypatch):
    posted = []

    class Reply:
        def raise_for_status(self):
            pass

    def post(url, **fields):
        posted.append((url, fields))
        return Reply()

    monkeypatch.setattr(voices.requests, "post", post)

    voices._register("http://127.0.0.1:8137/v1/voices", "heart", b"RIFFdata", "The words.")

    url, fields = posted[0]
    assert url == "http://127.0.0.1:8137/v1/voices"
    assert fields["data"] == {
        "ref_text": "The words.",
        "name": "heart",
        "description": voices.DESCRIPTIONS["heart"],
    }
    filename, audio, content_type = fields["files"]["ref_audio"]
    assert (filename, audio, content_type) == (voices.WAV_NAME, b"RIFFdata", "audio/wav")


def test_the_retired_default_falls_back_to_heart_with_one_line(capsys):
    assert voices.effective_voice("/opt/nova/harness/voices/female_a.wav") == "heart"
    assert voices.effective_voice("female_a") == "heart"
    assert capsys.readouterr().out.count("[voice]") == 1


def test_a_file_of_one_s_own_is_not_touched(tmp_path):
    own = tmp_path / "female_a.wav"
    own.write_bytes(b"RIFF")

    assert voices.effective_voice(str(own)) == str(own)
    assert voices.effective_voice("heart") == "heart"
    assert voices.effective_voice("") == ""


def test_every_shipped_voice_carries_a_reference_a_transcript_and_a_licence():
    for name in voices.SHIPPED:
        folder = voices.VOICES_DIR / name
        with wave.open(str(folder / voices.WAV_NAME)) as wav:
            assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, 24000, 2)
            seconds = wav.getnframes() / wav.getframerate()
            assert 10 <= seconds <= 16, (name, seconds)
        assert (folder / voices.TEXT_NAME).read_text().strip()
        note = (folder / "LICENSE-NOTE.md").read_text()
        assert "Apache" in note and "Kokoro-82M" in note
        assert "No human recording" in note and "non-commercial" in note


def test_the_voices_url_is_the_voices_endpoint_of_the_speech_url():
    assert voices.voices_url(SPEECH_URL) == "http://127.0.0.1:8137/v1/voices"
    assert voices.voices_url("http://127.0.0.1:7860/v1/audio/speech") == (
        "http://127.0.0.1:7860/v1/voices"
    )


def test_the_breeze_generated_default_is_gone():
    assert not (voices.VOICES_DIR / "female_a.wav").exists()
    assert not (voices.VOICES_DIR / "female_a.txt").exists()


def test_a_shipped_default_is_not_reported_missing_before_the_server_has_it(
    cfg, monkeypatch, tmp_path
):
    from speakrail import run

    cfg(default_voices=True, home=str(tmp_path))
    tts = SimpleNamespace(
        params={"voices_dir": str(tmp_path / "voices")},
        harness={"worker": "breeze"},
        slug="breeze-cpp",
        id="tts/breeze-cpp",
    )
    resolved = SimpleNamespace(harness={"voice": "heart"}, engines={"tts": tts}, params={})
    monkeypatch.setattr(run, "paths", lambda: (Path(tmp_path), Path(tmp_path / "models")))

    assert run.missing_voice(resolved) == ""

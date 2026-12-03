# Modified by the Nova project; see nova_core/CHANGES.md.
"""The reference voices that ship with Nova, registered on the user's Breeze server at start.

A default is a reference WAV and its exact transcript, not a saved `.breeze`: the WAV is
Apache-2.0 Kokoro-82M output that any Breeze build can rebuild, while a `.breeze` is model-derived
data made by non-commercial weights (`docs/voices.md`, "Sharing a voice"). The upload is the one
Breeze documents with `POST /v1/voices` (`Breeze-TTS-2.cpp/docs/voices.md`, "Making a saved voice").
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

import requests

from ..config import CFG

VOICES_DIR = Path(__file__).resolve().parent / "voices"
WAV_NAME = "reference.wav"
TEXT_NAME = "transcript.txt"
# Ids in the order they are registered. An id the server already has (saved or cached) is skipped,
# so a voice of the user's own with the same name is never overwritten.
SHIPPED = ("heart", "ivy", "michael", "george", "fenrir")
# Shown by the drawer next to each id.
DESCRIPTIONS = {
    "heart": "Warm, clear US woman.",
    "ivy": "Clear, friendly British woman.",
    "michael": "Warm, conversational US man.",
    "george": "Warm, measured British man.",
    "fenrir": "Deep, steady US man.",
}
# A local server answers at once; a longer wait means it is down.
LIST_TIMEOUT_S = 3
# The server encodes the reference before answering: about a second for 12-15 s of audio.
REGISTER_TIMEOUT_S = 60
# The Breeze-generated clip that used to ship (its non-commercial licence does not fit this repo).
RETIRED = ("female_a.wav", "female_a")
FALLBACK = "heart"

# Every failure is said once: the start-up asks again on the next start, and Nova must still start.
_said: set[str] = set()


def voices_url(speech_url: str) -> str:
    """The `/v1/voices` endpoint beside the speech URL Nova was given."""
    parts = urlsplit(speech_url)
    return f"{parts.scheme}://{parts.netloc}/v1/voices"


def register_missing(speech_url: str, enabled: bool | None = None) -> list[str]:
    """Register each shipped voice the server does not have; returns the ids added.

    Never raises: a server that does not answer, or refuses one voice, logs one line and Nova
    goes on without it.
    """
    if enabled is None:
        enabled = CFG.default_voices
    if not enabled:
        return []
    url = voices_url(speech_url)
    try:
        have = {
            row["id"]
            for row in _list(url)
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        }
    except Exception:
        _once(
            "list",
            "[voice] the shipped default voices were not checked: the voice server did not answer",
        )
        return []
    added = []
    for name in SHIPPED:
        if name in have:
            continue
        try:
            wav, text = _reference(name)
            _register(url, name, wav, text)
        except Exception:
            _once(name, f"[voice] the shipped default voice {name!r} could not be registered")
            continue
        added.append(name)
    if added:
        print("[voice] registered the shipped default voices: " + ", ".join(added), flush=True)
    return added


def effective_voice(voice: str) -> str:
    """`voice`, with a reference to the retired Breeze clip answered by the shipped heart voice.

    A file of the user's own at that name is left alone; only a missing one falls back.
    """
    if os.path.basename(voice.rstrip("/")) not in RETIRED:
        return voice
    if voice not in RETIRED and os.path.exists(voice):
        return voice
    _once("retired", "[voice] the female_a default is retired: using the shipped heart voice")
    return FALLBACK


def _reference(name: str) -> tuple[bytes, str]:
    folder = VOICES_DIR / name
    return (folder / WAV_NAME).read_bytes(), (folder / TEXT_NAME).read_text().strip()


def _list(url: str) -> list:
    reply = requests.get(url, timeout=LIST_TIMEOUT_S)
    reply.raise_for_status()
    rows = reply.json()
    return rows if isinstance(rows, list) else []


def _register(url: str, name: str, wav: bytes, text: str) -> None:
    reply = requests.post(
        url,
        data={"ref_text": text, "name": name, "description": DESCRIPTIONS[name]},
        files={"ref_audio": (WAV_NAME, wav, "audio/wav")},
        timeout=REGISTER_TIMEOUT_S,
    )
    reply.raise_for_status()


def _once(key: str, line: str) -> None:
    if key not in _said:
        _said.add(key)
        print(line, flush=True)

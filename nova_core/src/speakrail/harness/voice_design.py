"""Designing a voice from a text description with Breeze, and keeping one as a saved voice.

Breeze has no endpoint that turns a description into a saved voice: the description only reaches a
render as `instruction`, and a saved voice is always made from a reference clip
(`Breeze-TTS-2.cpp/docs/voices.md`, "Making a saved voice"). So a design is one render of the
configured line (`POST /v1/audio/speech`, `docs/server.md`, "Voice design"), the WAV waits here
until the listener keeps it, and keeping uploads that same clip to `POST /v1/voices` with the line
as its transcript. The `.breeze` file lands in the speech server's own voices folder, which is the
user's, never the repository.
"""

from __future__ import annotations

import io
import random
import re
import uuid
import wave
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests

from ..config import CFG, VOICE_DESIGN_TEXT_MAX
from . import voice_choice

# Breeze's frame rate: one frame is 80 ms (`Breeze-TTS-2.cpp/docs/cli.md`, "`--max-new`").
FRAMES_PER_S = 12.5
# The server's rate for a reference (`Breeze-TTS-2.cpp/docs/server.md`, `X-Sample-Rate`).
SAMPLE_RATE = 24000
# The description is the render's `instruction`, free text; a sentence or two is all a voice needs.
MAX_DESCRIPTION_CHARS = 600
# A saved voice's name becomes a filename on the speech server (`docs/voices.md`, "Making a saved
# voice"), so it takes the same letters, digits, dash and underscore, up to 64.
NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Breeze's documented working range for a reference starts at five seconds
# (`Breeze-TTS-2.cpp/docs/voices.md`, "Reference length").
MIN_SECONDS = 5.0
# Seeds are Breeze's own 31-bit range; the server takes any whole number.
SEED_MAX = 2**31 - 1
# A 20 s clip renders in a few seconds; a much longer wait means a server that hung.
SPEECH_TIMEOUT_S = 120.0
# The server encodes the reference before answering: about a second for 12-20 s of audio.
REGISTER_TIMEOUT_S = 60.0
# A local server answers at once; a longer wait means it is down.
LIST_TIMEOUT_S = 5.0


class Busy(Exception):
    """every generation slot of the speech server is taken"""


class Unreachable(Exception):
    """the speech server did not answer, or answered with nothing that can be kept"""


@dataclass(frozen=True)
class Clip:
    """one designed sample: the audio, and what it was rendered from"""

    id: str
    description: str
    text: str
    seed: int
    wav: bytes
    seconds: float


# The sample waiting to be kept. One listener, one clip: a new design replaces the old one.
_current: Clip | None = None


def speech_url() -> str:
    """the speech endpoint beside the address the server was given (`CFG.tts_url`)"""
    parts = urlsplit(CFG.tts_url or voice_choice.DEFAULT_SPEECH_URL)
    return f"{parts.scheme}://{parts.netloc}/v1/audio/speech"


def voices_url() -> str:
    return voice_choice.server_url()


def speech_fields(description: str, seed: int) -> dict[str, str]:
    """the form fields of one design render, as Breeze's own design example posts them"""
    return {
        "text": _line(),
        "instruction": description.strip(),
        "seed": str(seed),
        "cfg_scale": str(CFG.voice_design_cfg),
        "max_new_tokens": str(round(CFG.voice_design_seconds * FRAMES_PER_S)),
    }


def design(description, seed=None) -> Clip:
    """render one sample from a description; a seed given is the one used, else a fresh one, so
    each call is a different take of the same description"""
    _breeze()
    text = _description(description)
    seed = _seed(seed)
    pcm = _speech(speech_url(), speech_fields(text, seed))
    if len(pcm) < 2:
        raise Unreachable
    pcm = pcm[: len(pcm) & ~1]
    clip = Clip(
        id=uuid.uuid4().hex[:16],
        description=text,
        text=_line(),
        seed=seed,
        wav=wav_bytes(pcm),
        seconds=round(len(pcm) / 2 / SAMPLE_RATE, 2),
    )
    global _current
    _current = clip
    return clip


def keep(clip_id, name) -> dict:
    """save the sample waiting under `name`, with its line as the transcript; never over a voice
    the server already has"""
    global _current
    _breeze()
    clip = _current
    if clip is None or not isinstance(clip_id, str) or clip_id != clip.id:
        raise ValueError("no sample is waiting: design one first")
    name = _name(name)
    if clip.seconds < MIN_SECONDS:
        raise ValueError("the sample is too short to keep: design another")
    try:
        taken = {row["id"] for row in _list(voices_url()) if isinstance(row, dict)}
    except requests.RequestException as error:
        raise Unreachable from error
    if name in taken:
        raise ValueError(f"a voice called {name!r} is already on the speech server")
    try:
        _register(voices_url(), name, clip.wav, clip.text, clip.description)
    except requests.RequestException as error:
        raise Unreachable from error
    _current = None
    print(f"[voice] the designed voice was saved as {name!r}", flush=True)
    return {"id": name, "seconds": clip.seconds}


def wav_bytes(pcm: bytes) -> bytes:
    """headerless s16le mono PCM as a WAV, which is what a reference upload takes"""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return out.getvalue()


def _line() -> str:
    """the configured line a design speaks, which is also the kept voice's transcript"""
    line = CFG.voice_design_text.strip()
    if not line or len(line) > VOICE_DESIGN_TEXT_MAX:
        raise ValueError("voice_design.text must be 1 to 600 characters")
    return line


def _description(description) -> str:
    if not isinstance(description, str) or not description.strip():
        raise ValueError("a description is needed")
    text = description.strip()
    if len(text) > MAX_DESCRIPTION_CHARS:
        raise ValueError("the description is too long")
    return text


def _seed(seed) -> int:
    if seed is None:
        return random.randint(0, SEED_MAX)
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= SEED_MAX:
        raise ValueError("the seed must be a whole number")
    return seed


def _name(name) -> str:
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("a name is letters, digits, dash or underscore, up to 64 characters")
    return name


def _breeze() -> None:
    if not voice_choice.switchable():
        raise ValueError("this speech engine cannot design voices")


def _speech(url: str, fields: dict[str, str]) -> bytes:
    try:
        reply = requests.post(url, data=fields, timeout=(5.0, SPEECH_TIMEOUT_S))
    except requests.RequestException as error:
        raise Unreachable from error
    if reply.status_code in (409, 503):
        raise Busy
    if reply.status_code >= 400:
        raise ValueError("the speech server refused the design")
    return reply.content


def _list(url: str) -> list:
    reply = requests.get(url, timeout=LIST_TIMEOUT_S)
    reply.raise_for_status()
    rows = reply.json()
    return rows if isinstance(rows, list) else []


def _register(url: str, name: str, wav: bytes, text: str, description: str) -> None:
    reply = requests.post(
        url,
        data={"ref_text": text, "name": name, "description": description},
        files={"ref_audio": (f"{name}.wav", wav, "audio/wav")},
        timeout=REGISTER_TIMEOUT_S,
    )
    if reply.status_code == 409:  # the encode takes a generation slot, so a busy server refuses it
        raise Busy
    reply.raise_for_status()

"""Which voices the TTS server can speak with, and which one the next reply uses.

Only Breeze-TTS-2.cpp keeps a list of saved voices (`GET /v1/voices`) and takes a `voice_id` with
each request, so only it can change voice while running. Every other engine has the one voice it
was started with.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from .. import config
from ..config import CFG

# The address tts.py and phrase_cache.py fall back to when `tts_url` is empty.
DEFAULT_SPEECH_URL = "http://127.0.0.1:7860/v1/audio/speech"
# A local server answers at once; a longer wait means it is down, and the drawer waits on it.
LIST_TIMEOUT_S = 3

# The engine and voice the process started with: set by the server once its TTS worker is up (the
# engine flag can differ from the setting).
started_with = ""
_engine = ""
# The ids the TTS server last listed; None until it has been asked.
_known: set[str] | None = None
# The same ids in the server's order, for a plugin that lists them and must answer the same way
# each time.
_ids: list[str] = []
# The last request failed and the log said so: a server that stays down is said once.
_reported_down = False


class VoiceError(ValueError):
    """the voice server cannot say which voices it has"""


def server_url() -> str:
    parts = urlsplit(CFG.tts_url or DEFAULT_SPEECH_URL)
    return f"{parts.scheme}://{parts.netloc}/v1/voices"


def _server_rows() -> list:
    import requests

    try:
        reply = requests.get(server_url(), timeout=LIST_TIMEOUT_S)
        reply.raise_for_status()
        return reply.json()
    except (requests.RequestException, ValueError) as error:
        # not the error's text: it holds the address
        raise VoiceError("the voice server cannot be reached") from error


def _rows() -> list[dict]:
    """{id, description, seconds} of each voice the server has saved"""
    global _known, _ids
    answer = _server_rows()
    rows = [
        {
            "id": row["id"],
            "description": row.get("description") or "",
            "seconds": row.get("seconds"),
        }
        for row in (answer if isinstance(answer, list) else [])
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row.get("saved", True)
    ]
    _known = {row["id"] for row in rows}
    _ids = [row["id"] for row in rows]
    return rows


def known_ids() -> tuple[str, ...]:
    """the voice ids last listed, in the server's order, without asking it (a phrase is matched on
    the audio path); empty until it was asked and for an engine that has one voice"""
    return tuple(_ids) if switchable() else ()


def reload() -> None:
    """ask the server for its voices again; the list it had stays when it cannot answer (said
    once in the log until it does)"""
    global _reported_down
    try:
        _rows()
    except VoiceError:
        if not _reported_down:
            print("[voice] the voice list could not be fetched: keeping the one it had", flush=True)
        _reported_down = True
    else:
        _reported_down = False


def default_voice() -> str:
    """the voice the settings give without the drawer's saved pick"""
    return config.load(saved=False).voice


def refresh() -> None:
    """ask the server which voices it has, so a saved pick it no longer has gives way to the
    default; best effort"""
    reload()
    if _known is None or not switchable() or CFG.voice in _known or CFG.voice.endswith(".wav"):
        return
    fallback = default_voice()
    print(
        "[voice] the saved voice is not on the TTS server: "
        + (f"using the default {fallback!r}" if fallback in _known else "keeping it"),
        flush=True,
    )
    if fallback in _known:
        object.__setattr__(CFG, "voice", fallback)


def start(tts_engine: str, voice: str) -> None:
    global _engine, started_with
    _engine, started_with = tts_engine, voice


def engine() -> str:
    return _engine or CFG.tts_engine


def switchable() -> bool:
    return engine() == "breeze"


def check_pick(voice: str) -> None:
    """ValueError, with a wording fit for the drawer, unless the TTS server has this voice saved"""
    if not switchable():
        raise ValueError("this speech engine has one voice")
    if voice not in {row["id"] for row in _rows()}:
        raise ValueError(f"no voice called {voice!r}")


def reply_voice() -> str:
    """the voice id to send with each segment of a reply that starts now: the user's pick (the
    drawer or a spoken one), else the layout's default; a persona never picks a voice. Empty
    leaves it to the worker, which knows the voice it started with (and a clip to clone, which
    cannot be switched to)."""
    if not switchable() or CFG.voice.endswith(".wav"):
        return ""
    return CFG.voice


def listing() -> dict:
    """what `GET /api/voices` answers: always the same keys, in this order"""
    reachable = True
    if switchable():
        try:
            rows = _rows()
        except VoiceError:
            rows, reachable = [], False
    else:
        rows = [{"id": CFG.voice, "description": "", "seconds": None}] if CFG.voice else []
    return {
        "engine": engine(),
        "reachable": reachable,
        "voices": rows,
        "selected": CFG.voice,
        "current": reply_voice() or CFG.voice,
        "default": started_with,
    }

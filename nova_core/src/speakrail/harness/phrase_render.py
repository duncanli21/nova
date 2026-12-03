"""Rendering the phrase clips of a voice in the background, only while nothing is spoken.

A voice that has no clips yet is not waited for: its replies use live TTS until its clips exist
(`PhraseCache.get` finds nothing). The TTS server renders one request at a time, so a clip is
rendered only when the session and the TTS worker are idle, and the next one asks again.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable

# How long to wait before asking again whether the session is idle. Short enough that a pause in
# a conversation is used, long enough not to spin.
IDLE_POLL_S = 1.0


# What the TTS server answers while it holds another request (tts.py retries on the same two).
BUSY_STATUSES = (409, 503)


class RenderJob(threading.Thread):
    def __init__(self, voice: str, cache, phrases: list[str], busy: Callable[[], bool]):
        super().__init__(daemon=True, name=f"phrase-cache-{voice}")
        self.voice, self.cache, self.phrases, self.busy = voice, cache, phrases, busy
        self.state = "waiting"
        self._halt = threading.Event()

    def stop(self) -> None:
        self._halt.set()

    def progress(self) -> dict:
        done = sum(1 for phrase in self.phrases if phrase in self.cache.index)
        return {"rendered": done, "total": len(self.phrases), "state": self.state}

    def run(self) -> None:
        try:
            for phrase in [p for p in self.phrases if p not in self.cache.index]:
                while not self._render(phrase):
                    self.state = "waiting"
                    if self._halt.wait(IDLE_POLL_S):
                        return
                if self._halt.is_set():
                    return
        except Exception as error:  # noqa: BLE001 - the state says it failed; the log says why
            self.state = "failed"
            print(f"[phrase cache] {self.voice}: rendering stopped: {error!r}", flush=True)
        else:
            self.state = "done"

    def _stop_now(self) -> bool:
        return self._halt.is_set() or self.busy()

    def _render(self, phrase: str) -> bool:
        """One attempt at one clip, only while nothing is spoken; False when it was not made because
        speech is (or began), so the live request is never made to wait for a clip"""
        import requests

        from .phrase_cache import Aborted, write_index

        if self._stop_now():
            return False
        self.state = "rendering"
        try:
            raw = self.cache._render_one(phrase, tries=1, abort=self._stop_now)
        except Aborted:
            return False
        except requests.HTTPError as error:
            if error.response is not None and error.response.status_code in BUSY_STATUSES:
                return False  # the server is busy with another request: not a failure
            raise
        pcm = self.cache.trim_lead(raw)
        name = hashlib.sha256(phrase.encode()).hexdigest()[:16] + ".pcm"
        self.cache.dir.mkdir(parents=True, exist_ok=True)
        (self.cache.dir / name).write_bytes(pcm)
        self.cache.index[phrase] = name
        self.cache.pcm[phrase] = pcm
        write_index(self.cache.dir, self.cache.index)
        return True


# Whether nothing is spoken, heard or being answered: set by the server, which knows its session
# and its TTS worker. Until then nothing counts as idle, so nothing is rendered.
def _never_idle() -> bool:
    return False


idle: Callable[[], bool] = _never_idle

# voice -> its job, for the life of the process: a voice is started once, and a failed one is not
# retried at every reply
_jobs: dict[str, RenderJob] = {}


def start(voice: str, cache, phrases: list[str]) -> RenderJob:
    if voice not in _jobs:
        _jobs[voice] = RenderJob(voice, cache, phrases, lambda: not idle())
        _jobs[voice].start()
    return _jobs[voice]


def stop_all() -> None:
    for job in _jobs.values():
        job.stop()


def progress() -> dict[str, dict]:
    """voice -> {rendered, total, state}: what `/api/state` shows"""
    return {voice: job.progress() for voice, job in _jobs.items()}

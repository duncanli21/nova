#!/usr/bin/env python3
# Modified by the Nova project; see nova_core/CHANGES.md.
"""Pre-rendered first segments (2026-10-03): the TTS audio of the phrases replies most often START with ("Okay,", "Sure.",
"Checking.", "One sec," ...), rendered once per voice, so the first clause of a reply plays without waiting for TTS.

Phrases: data/phrases.json, built from the training replies (the first TTS segment exactly as session._cut
cuts it live: up to the first . ? ! ; : or comma after 3 characters, at most 6 words; the most frequent N) plus the
diversifier's lead-in pools (generator/diversify_v3.py). Rendering: the live TTS request exactly (Breeze API, the voice's
reference wav + its transcript, seed, cfg scale, the same int8 build). Breeze is not bit-reproducible across runs (takes of
one phrase differ, measured 10-03), so a clip is one take of what the live TTS would say, not the very same audio; leading silence
and trailing silence over MAX_TAIL_S are trimmed. Cache: phrase_cache/<voice key>/ (one .pcm per phrase + index.json); the voice key hashes the reference audio,
its transcript and every render setting, so another voice (a new clone) renders into its own directory and never reuses
another voice's clips.

    python3 phrase_cache.py render --voice <ref.wav>    renders what is missing for that voice (idempotent)
    python3 phrase_cache.py status --voice <ref.wav>
"""
from __future__ import annotations
import argparse, hashlib, json, os, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
from .. import config                         # noqa: E402
from ..config import CFG                     # noqa: E402
ROOT = Path(CFG.phrase_cache_dir)
SR = 24000
BREEZE_URL = CFG.tts_url or "http://127.0.0.1:7860/v1/audio/speech"
FIRST_CLAUSE_CHARS = 3                       # session.MicroCfg.first_clause_chars
LEAD_KEEP_S = 0.03                           # leading silence kept before the first voiced sample
SILENCE = 300                                # |int16| below this is silence (about -40 dBFS)
MAX_TAIL_S = 0.15                            # trailing silence kept (a quarter of the takes end in 0.4-1 s of it: a gap before the
                                             # next clause, which plays right after the cached one)


def first_segment(text: str, need: int = FIRST_CLAUSE_CHARS):
    """the first TTS segment of a reply as session._cut cuts it (first=True: a comma ends it too); None if the
    text has no boundary"""
    seen = 0
    for i, ch in enumerate(text):
        seen += 1
        if seen >= need and (ch in ".?!;:\n" or ch == ","):
            return text[:i + 1].strip() or None
    return None


def norm(s: str) -> str:
    """lookup key: whitespace collapsed (the live segment passes through strip_tags + strip)"""
    return " ".join(s.split())


def read_index(folder: Path) -> dict:
    """Nova: a folder's index.json; a missing or unreadable one is an empty index, so the clips are rendered again"""
    try:
        index = json.loads((folder / "index.json").read_text())
    except (OSError, ValueError):
        return {}
    return index if isinstance(index, dict) else {}


def write_index(folder: Path, index: dict):
    """Nova: temp file + rename, so a stop in the middle never leaves a half-written index"""
    tmp = folder / "index.json.tmp"
    tmp.write_text(json.dumps(index, indent=0, ensure_ascii=False))
    os.replace(tmp, folder / "index.json")


# ------------------------------------------------------------------ the phrase list
class Aborted(Exception):
    """Nova: a render was dropped half way because speech began (see _render_one's abort)"""


class PhraseCache:
    def __init__(self, ref: str, seed: int = 42, cfg_scale: float = 1.0, instruction: str | None = None,
                 engine: str = "breeze2-slim-int8:" + CFG.breeze_int8):
        # engine: the TTS build the clips come from (the server runs Breeze 2 slim, int8 backbone,text_encoder,depth):
        # part of the voice key, so clips from another build are never served
        self.ref, self.seed, self.cfg_scale, self.instruction, self.engine = ref, seed, cfg_scale, instruction, engine
        if ref.endswith(".wav"):
            self.ref_bytes = open(ref, "rb").read()
            self.ref_text = open(ref.rsplit(".", 1)[0] + ".txt").read().strip()
        else:   # amd-port: a voice saved on Breeze-TTS-2.cpp (voice_id); the key hashes its .breeze file when found
            self.engine = engine = "breeze-cpp"
            vf = config.breeze_voices_folder() / f"{ref}.breeze"
            self.ref_bytes = vf.read_bytes() if vf.exists() else ref.encode()
            self.ref_text = ""
        key = json.dumps({"engine": engine, "ref_sha": hashlib.sha256(self.ref_bytes).hexdigest(), "ref_text": self.ref_text,
                          "seed": seed, "cfg": cfg_scale, "instruction": instruction, "trim": [LEAD_KEEP_S, SILENCE, MAX_TAIL_S]}, sort_keys=True)
        self.key = hashlib.sha256(key.encode()).hexdigest()[:16]
        self.dir = ROOT / f"{Path(ref).stem}_{self.key}"
        self.index = read_index(self.dir)
        self.pcm: dict[str, bytes] = {}

    def load(self):
        """phrase -> int16 PCM bytes, for every rendered phrase"""
        for p, f in self.index.items():
            fp = self.dir / f
            if fp.exists(): self.pcm[p] = fp.read_bytes()
        return self

    def get(self, segment: str) -> bytes | None:
        return self.pcm.get(norm(segment))

    def _render_one(self, text: str, url: str = BREEZE_URL, tries: int = 500, abort=None) -> bytes:
        """Nova: tries=1 is one attempt (a busy server raises); abort() is asked between chunks and drops the request"""
        import requests
        data = {"text": text, "seed": str(self.seed), "cfg_scale": str(self.cfg_scale)}
        if self.instruction: data["instruction"] = self.instruction
        if self.ref.endswith(".wav"):
            data["ref_text"] = self.ref_text; files = {"ref_audio": ("ref.wav", self.ref_bytes, "audio/wav")}
        else:
            data["voice_id"] = self.ref; files = None
        for _ in range(tries):                                       # 409/503: the server is busy with another request
            r = requests.post(url, data=data, files=files, stream=True, timeout=(5, 60))
            if r.status_code not in (409, 503): break
            r.close(); time.sleep(0.05)
        r.raise_for_status()
        chunks = []
        for c in r.iter_content(chunk_size=None):
            if abort is not None and abort():
                r.close(); raise Aborted()
            if c: chunks.append(c)
        b = b"".join(chunks)
        return b[:len(b) & ~1]

    @staticmethod
    def trim_lead(pcm: bytes) -> bytes:
        import numpy as np
        a = np.frombuffer(pcm, dtype=np.int16)
        voiced = np.nonzero(np.abs(a) > SILENCE)[0]
        if not len(voiced): return pcm
        start = max(0, int(voiced[0]) - int(LEAD_KEEP_S * SR))
        end = min(len(a), int(voiced[-1]) + 1 + int(MAX_TAIL_S * SR))
        return a[start:end].tobytes()

    def render(self, phrases: list[str], log=print, urls: list[str] | None = None):
        """renders what is missing; several identical Breeze servers (urls) render in parallel (one request each: the
        server allows one at a time)"""
        from concurrent.futures import ThreadPoolExecutor
        import threading
        urls = urls or [BREEZE_URL]
        self.dir.mkdir(parents=True, exist_ok=True)
        json.dump({"ref": self.ref, "ref_text": self.ref_text, "seed": self.seed, "cfg_scale": self.cfg_scale,
                   "instruction": self.instruction, "engine": self.engine}, open(self.dir / "voice.json", "w"), indent=1)
        todo = [p for p in phrases if p not in self.index]
        t0 = time.time(); st = {"k": 0, "trim": 0.0}; lock = threading.Lock()
        def worker(w):
            for p in todo[w::len(urls)]:
                raw = self._render_one(p, urls[w]); pcm = self.trim_lead(raw)
                f = hashlib.sha256(p.encode()).hexdigest()[:16] + ".pcm"
                (self.dir / f).write_bytes(pcm)
                with lock:
                    self.index[p] = f; st["k"] += 1; st["trim"] += (len(raw) - len(pcm)) / 2 / SR; k = st["k"]
                    if k % 50 == 0: write_index(self.dir, self.index)
                    if k % 50 == 0 or k == len(todo):
                        log(f"[phrase cache] {k}/{len(todo)} rendered on {len(urls)} server(s) ({time.time() - t0:.0f} s, "
                            f"silence trimmed {st['trim'] / k * 1000:.0f} ms avg)")
        with ThreadPoolExecutor(len(urls)) as ex: list(ex.map(worker, range(len(urls))))
        write_index(self.dir, self.index)
        return len(todo)


class PocketPhraseCache(PhraseCache):
    """The same clips rendered by Pocket TTS on audiocpp_server, with the live PocketWorker's request (tts.pocket_body).
    The key covers the engine, the server's model id and the voice (a wav's bytes, or a voice name), so Pocket clips
    never mix with Breeze clips or with another Pocket voice. Pocket samples too: a clip is one take, as with Breeze."""

    def __init__(self, voice: str, model: str = CFG.tts_model):
        from .tts import pocket_voice_args
        self.voice, self.model, self.engine = voice, model, f"pocket:{model}"
        self.voice_args = pocket_voice_args(voice)
        ident = hashlib.sha256(open(voice, "rb").read()).hexdigest() if voice.endswith(".wav") else voice
        key = json.dumps({"engine": self.engine, "voice": ident, "trim": [LEAD_KEEP_S, SILENCE, MAX_TAIL_S]}, sort_keys=True)
        self.key = hashlib.sha256(key.encode()).hexdigest()[:16]
        self.dir = ROOT / f"pocket_{Path(voice).stem or 'default'}_{self.key}"
        self.index = read_index(self.dir)
        self.pcm: dict[str, bytes] = {}
        self.ref = voice; self.ref_text = self.seed = self.cfg_scale = self.instruction = None   # voice.json fields

    def _render_one(self, text: str, url: str = BREEZE_URL, tries: int = 500, abort=None) -> bytes:
        """Nova: tries=1 is one attempt (a busy server raises); abort() is asked between chunks and
        drops the request, as PhraseCache's does for a background render."""
        import requests
        from .tts import pocket_body
        for _ in range(tries):                                       # 503: the model is busy with another request
            r = requests.post(url, json=pocket_body(self.model, text, self.voice_args), stream=True, timeout=(5, 60))
            if r.status_code != 503: break
            r.close(); time.sleep(0.05)
        r.raise_for_status()
        chunks = []
        for c in r.iter_content(chunk_size=None):
            if abort is not None and abort():
                r.close(); raise Aborted()
            if c: chunks.append(c)
        pcm = b"".join(chunks)
        return pcm[:len(pcm) & ~1]


def phrases_list():
    """The clips every voice should have: data/phrases.json's, then what the enabled plugins want
    cached (their fillers), so one list serves both a reply's first clause and a filler."""
    p = HERE / "data" / "phrases.json"
    phrases = json.load(open(p))["phrases"] if p.exists() else []
    return [*phrases, *plugin_phrases()]


def plugin_phrases() -> list[str]:
    """What enabled plugins ask to have cached. Empty where no plugin is loaded (the render command
    is its own process) and when one cannot be asked: a plugin never keeps a voice's clips from
    being made."""
    try:
        from ..plugins import cached_phrases

        return list(cached_phrases())
    except Exception:  # noqa: BLE001 - the phrase cache must still build
        return []


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["render", "status"])
    ap.add_argument("--engine", default=CFG.tts_engine, choices=["breeze", "pocket"])
    ap.add_argument("--voice", default="", help="breeze: reference wav (its transcript next to it as .txt); pocket: a voice name or a wav")
    ap.add_argument("--urls", default=BREEZE_URL, help="comma-separated TTS servers to render on in parallel")
    a = ap.parse_args()
    if a.engine == "breeze" and not a.voice:
        ap.error("--voice is required for Breeze")
    pc = PhraseCache(a.voice) if a.engine == "breeze" else PocketPhraseCache(a.voice); ph = phrases_list()
    if a.cmd == "status":
        print(f"{pc.dir}: {sum(1 for p in ph if p in pc.index)}/{len(ph)} phrases rendered")
    else:
        n = pc.render(ph, urls=a.urls.split(",")); print(f"{pc.dir}: {n} rendered now, {len(pc.index)} total")

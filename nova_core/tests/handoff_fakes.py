"""Fakes for the hand-off tests (test_handoff_*.py, test_async_result_nudge.py): nothing here reaches a model or a socket.
FakeCLI, FakeHttp, AsyncioSpy and no_sockets live in speakrail.plugin_api.testing (the plugins' tests use
them too) and are re-exported here.

  FakeCLI       a fake command-line program (claude, hermes), written into tmp_path as a Python script. Each run appends
                what it saw to runs.jsonl (argv, stdin, the names of its environment variables and the values of the
                ones the test names, pid, process group, cwd, niceness), then does what the test queued for that run:
                print, exit with a code, hold until released or killed (with a `sleep` in its process group), or not start.
  hermes_stream the stdout of `hermes chat --format stream-json` (hermes_cli/stream_json.py's events).
  FakeHttp      a stand-in for aiohttp.ClientSession: records each POST and answers it from the route its URL ends with
                (a function of the request, or a queue of FakeResponse); client_sessions() puts it behind
                aiohttp.ClientSession and records what each session was opened with.
  AsyncioSpy    the asyncio a module sees, with wait_for and sleep recorded (and shortened where a test says).
  no_sockets    any socket connect or name lookup in the test is refused and recorded.
  speakrail_llm the vLLM answers the live sessions need (decisions and streamed replies), as a FakeHttp route.
  Live          a real MicroSession with a fake TTS hub, a fake ASR and FakeHttp for vLLM, driven in real time.
"""
import asyncio
import copy
import json
import os
import socket
import sys
import time
from pathlib import Path

from speakrail.config import CORE_SECRETS
from speakrail.harness import protocol as P
from speakrail.harness import session as MS
from speakrail.harness.cascade import Cfg
from speakrail.plugin_api.testing import (  # noqa: F401 -- moved there for the plugins' tests, re-exported
    AsyncioSpy, FakeCLI, FakeHttp, FakeResponse, alive, client_sessions, eventually, gone, group_members,
    no_sockets, run)

def claude_answer(text, session_id="s-test", is_error=False, **extra):
    """the stdout of `claude -p --output-format json`: this CLI prints every message as a list, the last one the result"""
    return json.dumps([{"type": "system", "subtype": "init"},
                       {"type": "result", "subtype": "success", "is_error": is_error, "result": text,
                        "session_id": session_id, "num_turns": 2, **extra}])


# one variable of each kind a Hermes child's environment loses, by kind: the hermes plugin's ENV_DROP / _KEYS on top of
# config.child_env (NOVA_PLUGIN_*, every plugin manifest's secrets, the moved variables); set them with
# drop_markers(), compare names only (never a value)
HERMES_CHILD_DROPS = {
    "HERMES_SESSION_ prefix": "HERMES_SESSION_ID", "HERMES_UI_ prefix": "HERMES_UI_PORT",
    "HERMES_RPC_ prefix": "HERMES_RPC_SOCKET", "HERMES_CRON_ prefix": "HERMES_CRON_JOB",
    "HERMES_KERNEL prefix": "HERMES_KERNEL_ID", "HERMES_DELEGATED prefix": "HERMES_DELEGATED",
    "_HERMES_ prefix": "_HERMES_INTERNAL", "AI_AGENT key": "AI_AGENT", "HERMES_AGENT key": "HERMES_AGENT",
    "NOVA_PLUGIN_ prefix": "NOVA_PLUGIN_DEMO_TOKEN", "moved variable": "HA_URL", "manifest secret": "DEMO_HANDOFF_SECRET",
    **{f"core secret {name}": name for name in CORE_SECRETS}}


def drop_markers(tmp_path, monkeypatch) -> dict:
    """set every HERMES_CHILD_DROPS variable to a marker, with a plugin (not enabled) whose manifest names the secret;
    returns the settings cfg() must also get (plugin_dirs)"""
    plugin = Path(tmp_path) / "plugins" / "demo"; plugin.mkdir(parents=True)
    (plugin / "plugin.toml").write_text('name = "demo"\nsecrets = ["DEMO_HANDOFF_SECRET"]\n')
    for k in HERMES_CHILD_DROPS.values():
        monkeypatch.setenv(k, "marker")
    return {"plugin_dirs": str(Path(tmp_path) / "plugins")}


def leaked(run_record) -> list[str]:
    """the kinds of HERMES_CHILD_DROPS whose variable reached a fake's run (kinds only, so a failure prints no value)"""
    return [kind for kind, name in HERMES_CHILD_DROPS.items() if name in run_record["env"]]


def hermes_stream(text, session_id="h-1", exit_code=0, texts=None, **extra):
    """the stdout of `hermes chat --format stream-json`: an init event, the streamed text events, then the result envelope
    (the shape of hermes_cli/stream_json.py; texts=None streams the final text as one event)"""
    events: list[dict] = [{"type": "system", "subtype": "init", "model": "", "session_id": session_id}]
    events += [{"type": "text", "text": x} for x in ([text] if texts is None and text else texts or [])]
    events.append({"type": "result", "session_id": session_id, "exit_code": exit_code, "text": text,
                   "tokens": {"input": 120, "output": 30, "total": 150, "cache_read": 0, "cache_write": 0},
                   "duration_ms": 1234, **extra})
    return "".join(json.dumps(e) + "\n" for e in events)


def server_args(monkeypatch, *argv):
    """the ARGS server.main() parses from `server --stub *argv` (its defaults read the settings and secrets then):
    main() is stopped where it would build the web app, and server.ARGS is put back after the test"""
    from aiohttp import web
    from speakrail.harness import server

    class Parsed(Exception):
        pass

    def stop(*_, **__): raise Parsed
    monkeypatch.setattr(server, "ARGS", None)
    monkeypatch.setattr(server, "check_key_strength", lambda _required: None)   # tests use short made-up keys
    monkeypatch.setattr(web, "Application", stop)
    monkeypatch.setattr(sys, "argv", ["server", "--stub", *argv])
    try:
        server.main()
    except Parsed:
        return server.ARGS
    raise AssertionError("server.main() went past building its web app")


# ------------------------------------------------------------------ the speakrail model (vLLM), scripted
LLM_DECIDE_S = 0.03     # a decision's latency, about the real one
LLM_WORD_S = 0.01       # between streamed words


def _sse(*chunks):
    return [f"data: {json.dumps(c)}" for c in chunks] + ["data: [DONE]"]


def speakrail_llm(req):
    """the rules of test_session.py's mock vLLM that the hand-off scenarios use: a user turn naming Claude gets a
    claude_code call, one asking the bigger model an ask_frontier call; replies after their results report them; a
    decision is speak after <complete> or a tool response, listen otherwise (overlap: continue on a backchannel, else
    yield)"""
    b = req["json"]; ids = b["prompt"]
    if b.get("stream"):
        near, tail = P.decode(ids[-14:]), P.decode(ids[-60:])
        if "<|turn>model" in near and ("Claude" in near or "bigger" in near):
            call = ('<|tool_call>call:claude_code{task:<|"|>check the disk<|"|>}<tool_call|>' if "Claude" in near else
                    '<|tool_call>call:ask_frontier{depth:<|"|>quick<|"|>,question:<|"|>is a pension worth it<|"|>}'
                    '<tool_call|>')
            return FakeResponse(lines=_sse({"choices": [{"text": call, "finish_reason": None}]},
                                           {"choices": [{"text": "", "finish_reason": "stop", "stop_reason": 50}]}))
        words = ("The bigger model says yes." if "response:ask_frontier{answer" in tail
                 else "Asking the bigger model." if "response:ask_frontier{task_id" in tail
                 else "Claude says the disk is fine." if "response:claude_code{answer" in tail
                 else "Asking Claude." if "response:claude_code{task_id" in tail else "Sure.").split(" ")
        return FakeResponse(lines=_sse(*({"choices": [{"text": w + " ", "finish_reason": None}]} for w in words),
                                       {"choices": [{"text": "", "finish_reason": "stop", "stop_reason": P.SPEAK}]}),
                            delay=LLM_WORD_S)
    allowed = b.get("allowed_token_ids")
    if not allowed:                                                 # warm
        return FakeResponse(body={"choices": [{"text": "", "logprobs": None}]})
    last = ids[-1]
    if P.SPEAK in allowed:
        dec = P.SPEAK if last == P.IDS["<complete>"] or P.decode(ids[-2:]).endswith("<tool_response|>") else P.LISTEN
    else:
        dec = P.CONTINUE if last == P.IDS["<user_bc>"] else P.YIELD
    top = {f"token_id:{i}": (-0.01 if i == dec else -5.0) for i in allowed}

    async def later():
        await asyncio.sleep(LLM_DECIDE_S)
        return FakeResponse(body={"choices": [{"text": "", "logprobs": {"tokens": [f"token_id:{dec}"], "top_logprobs": [top]}}]})
    return later()


# ------------------------------------------------------------------ a live session without engines
SPEECH_S_PER_CHAR = 0.02     # the fake TTS's audio length per character (short, so replies play out quickly)
SPEAK_P = [0.9, 0.02, 0.05, 0.01, 0.02]; SIL_HALF = [0.02, 0.6, 0.3, 0.02, 0.06]; SIL_DONE = [0.02, 0.95, 0.02, 0.01, 0.0]
IDLE = [0.02, 0.1, 0.1, 0.02, 0.76]     # head frame probabilities: speaking, complete, incomplete, bc, wait


class _Worker:
    def __init__(self, hub):
        self.hub = hub; self.killed = set(); self.device = "fake"; self.said = []; self.stats = {"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
        self.gate: asyncio.Event | None = None   # an asyncio.Event: each segment's audio plays, but it is done (so a reply can end) only once set

    def say(self, seg):
        self.said.append(seg.text)

        async def go():
            await asyncio.sleep(0.02)
            if seg.utt in self.killed: return
            n = int(SPEECH_S_PER_CHAR * len(seg.text) * MS.TTS_RATE)
            seg.samples = n; self.hub._on_audio(seg, b"\x00\x00" * n)
            if self.gate is not None: await self.gate.wait()
            if seg.utt in self.killed: return
            seg.done = True; self.stats["segments"] += 1; self.hub._on_done(seg)
        asyncio.get_running_loop().create_task(go())

    def kill(self, utt): self.killed.add(utt)


class _Hub:
    engine = "fake"

    def __init__(self): self.owners = {}; self.next_utt = 1; self.worker = _Worker(self)

    def new_utt(self, s): u = self.next_utt; self.next_utt += 1; self.owners[u] = s; return u

    def idle(self): return True

    def _on_audio(self, seg, pcm):
        if (s := self.owners.get(seg.utt)): s.on_tts_audio(seg, pcm)

    def _on_done(self, seg):
        if (s := self.owners.get(seg.utt)): s.on_tts_done(seg)


class _ASR:
    """answers each peek 65 ms later with the words the test says are still in the delay line"""

    def __init__(self): self.sess = None; self.pending_words = []

    async def send(self, msg):
        m = json.loads(msg)
        if m.get("type") == "peek":
            async def answer():
                await asyncio.sleep(0.065)
                words, self.pending_words = self.pending_words, []
                self.sess._on_peek({"type": "transcript.peek", "id": m["id"], "ms": 40, "words": words,
                                    "text": " ".join(w["text"] for w in words)}, time.monotonic())
            asyncio.get_running_loop().create_task(answer())

    async def close(self): pass


class Live:
    """a MicroSession (the settings of test_session.py's Driver) whose vLLM is FakeHttp(speakrail_llm); every message
    to the page is in .events. Build it inside a running event loop; start() starts the decision loop."""

    def __init__(self, log_dir, **micro):
        self.events = []; self.played = set(); self.audio_ms = 0.0; self.frame = 0
        cfg = Cfg(delay_ms=480, barge_in="off", peek=True, spec=True, spec_tau=0.5, search="off")
        self.hub = _Hub()                                    # self.hub.worker.gate holds speech (see _Worker)
        self.s = MS.MicroSession(cfg, self.hub, self.send, log_dir=str(log_dir), mcfg=MS.MicroCfg(bias={}, **micro))
        self.http = self.s.http = FakeHttp({"/v1/completions": speakrail_llm})
        self.asr = self.s.asr_ws = _ASR(); self.asr.sess = self.s

    def send(self, obj):
        if isinstance(obj, bytes):
            utt = int.from_bytes(obj[:2], "little")
            if utt not in self.played:                       # the page starts playing 20 ms later
                self.played.add(utt); asyncio.get_running_loop().call_soon(self.s.note_play_start, utt, 20)
            return
        self.events.append(obj)

    def start(self):
        self.s.decider = asyncio.create_task(self.s._decide_loop())

    async def frames(self, n, p):
        """n head frames, 80 ms each in real time"""
        for _ in range(n):
            self.audio_ms += 80; self.frame += 80
            self.s.clock.push(1280, time.monotonic())
            self.s._on_head({"type": "turn", "t": self.frame, "p": p}, time.monotonic(), 0.0)
            await asyncio.sleep(0.08)

    def words(self, *ws):
        out = [{"text": w, "start": self.audio_ms - 300, "end": self.audio_ms - 100} for w in ws]
        self.s._on_words({"type": "transcript", "text": " ".join(ws), "words": out}, time.monotonic())

    async def turn(self, *words):
        """the user says words, then is quiet until the end rule fires"""
        await self.frames(4, SPEAK_P); self.words(*words)
        await self.frames(1, SIL_HALF); await self.frames(4, SIL_DONE)

    async def until(self, cond, timeout=5.0) -> bool:
        """quiet head frames until cond() holds (False after timeout)"""
        t0 = time.monotonic()
        while not cond():
            if time.monotonic() - t0 > timeout: return False
            await self.frames(1, IDLE)
        return True

    def types(self, k): return [e for e in self.events if e.get("type") == k]

    def decisions(self): return [(e["why"], e["decision"]) for e in self.types("decision")]

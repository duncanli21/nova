"""Dictation routing (harness/dictation.py, the ASR reader in harness/cascade.py, the websocket in
harness/server.py): while the dictation key is held the user's speech is transcribed and typed,
and the assistant hears nothing: no turn, no decision, no reply. A real MicroSession (the fakes of
nova_core/tests/handoff_fakes.py) reads fake ASR messages; the typer and the cleanup model are
fakes. Nothing is typed into a real window."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from speakrail.harness import async_results, dictation, server, typer
from speakrail.harness import session as _session_module

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
import handoff_fakes  # noqa: E402
from handoff_fakes import IDLE, SPEAK_P, Live  # noqa: E402

_REAL = _session_module.MicroSession
SETTLE_MS = 200
CLEAN = "Meet on Wednesday at three."
RAW = "um meet on tuesday no wait wednesday at three"


@pytest.fixture(autouse=True)
def no_leaked_subscribers(monkeypatch):
    """a session made here subscribes to the async results and is never closed: the list the
    other tests count its subscribers in is a fresh one for each test"""
    monkeypatch.setattr(async_results, "_subs", [])


@pytest.fixture
def on(cfg, monkeypatch):
    """dictation on, a short settle, and a typer that records instead of typing"""
    cfg(dictation=True, dictation_settle_ms=SETTLE_MS, dictation_max_seconds=60.0)
    typed = []

    async def fake_type(text, **_):
        typed.append(text)
        return typer.Typed(True, "wtype")

    monkeypatch.setattr(typer, "type_text", fake_type)
    return typed


class Model:
    """the cleanup's `complete`"""

    def __init__(self, reply=CLEAN):
        self.reply, self.asked = reply, []

    async def __call__(self, messages, max_tokens):
        self.asked.append(messages)
        return self.reply


class Mic:
    """the ASR socket: the messages the test gives, then the end of the stream"""

    def __init__(self, msgs):
        self.msgs = [json.dumps(m) for m in msgs]

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.msgs:
            raise StopAsyncIteration
        return self.msgs.pop(0)


def transcript(lv, *words):
    ws = [{"text": w, "start": lv.audio_ms, "end": lv.audio_ms + 200} for w in words]
    return {"type": "transcript", "text": " ".join(words), "words": ws}


def head(frame, p):
    return {"type": "turn", "t": frame, "p": p}


def peek(lv, *words):
    ws = [{"text": w, "start": lv.audio_ms, "end": lv.audio_ms + 200} for w in words]
    return {"type": "transcript.peek", "id": 1, "ms": 40, "words": ws, "text": " ".join(words)}


async def hear(lv, *msgs):
    await lv.s._asr_reader(Mic(msgs), lv.s.asr_gen, 0.0)
    await asyncio.sleep(0.15)  # the decide loop would take them by now


async def until(cond, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            return False
        await asyncio.sleep(0.02)
    return True


def states(lv):
    return [e["state"] for e in lv.types("dictation")]


def assistant_was_left_alone(lv):
    return (
        lv.s.n_turns == 0
        and lv.types("endpoint") == []
        and lv.types("decision") == []
        and lv.types("reply_start") == []
        and lv.types("word") == []
    )


def run(body):
    return asyncio.run(body())


# ---------------------------------------------------------------- speech during dictation


def test_speech_while_the_key_is_held_is_typed_and_makes_no_assistant_turn(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        lv.start()
        switch = dictation.Dictation(lv.s, local=True, complete=Model())
        lv.s.dictation = switch
        await switch.control("down")
        # what the ASR sends for a spoken sentence: head frames, a peek, final words, the end
        await hear(
            lv,
            head(1, SPEAK_P),
            peek(lv, "um", "meet"),
            transcript(lv, "um", "meet", "on", "tuesday"),
            head(2, SPEAK_P),
            transcript(lv, "no", "wait", "wednesday", "at", "three"),
            head(3, handoff_fakes.SIL_DONE),
            head(4, handoff_fakes.SIL_DONE),
            head(5, handoff_fakes.SIL_DONE),
            head(6, IDLE),
        )
        assert assistant_was_left_alone(lv)  # nothing happened in the assistant while held
        await switch.control("up")
        assert await until(lambda: "typed" in states(lv))
        assert on == [CLEAN]
        assert assistant_was_left_alone(lv)  # nor after: the words were never its turn
        assert lv.s.turn is None and lv.s.rule_text == []
        await lv.s.close()

    run(body)


def test_the_cleanup_model_is_given_the_words_that_were_said(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        model = Model()
        switch = lv.s.dictation = dictation.Dictation(lv.s, local=True, complete=model)
        await switch.control("down")
        await hear(lv, transcript(lv, "um", "meet", "on", "tuesday", "no", "wait", "wednesday"))
        await hear(lv, transcript(lv, "at", "three"))
        await switch.control("up")
        assert await until(lambda: "typed" in states(lv))
        assert model.asked[0][-1]["content"] == f"<transcript>{RAW}</transcript>"

    run(body)


def test_after_a_dictation_the_assistant_hears_normally_again(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        lv.start()
        switch = lv.s.dictation = dictation.Dictation(lv.s, local=True, complete=Model())
        await switch.control("down")
        await hear(lv, transcript(lv, "dictated", "words"))
        await switch.control("up")
        assert await until(lambda: "typed" in states(lv))
        await lv.turn("hello", "there")  # now ordinary speech is a turn
        assert await lv.until(lambda: lv.types("endpoint"))
        assert lv.s.n_turns >= 1 and on == ["dictated words"]  # only the dictation was typed
        await lv.s.close()

    run(body)


def test_without_dictation_speech_is_a_normal_turn_even_with_the_switch_present(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        lv.start()
        lv.s.dictation = dictation.Dictation(lv.s, local=True, complete=Model())
        await lv.turn("hello", "there")
        assert await lv.until(lambda: lv.types("endpoint"))
        assert lv.s.n_turns >= 1 and on == []
        await lv.s.close()

    run(body)


def test_words_that_arrive_late_but_inside_the_settle_are_part_of_the_dictation(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        model = Model()
        switch = lv.s.dictation = dictation.Dictation(lv.s, local=True, complete=model)
        await switch.control("down")
        await hear(lv, transcript(lv, "first"))
        await switch.control("up")  # released; the recogniser still trails the audio
        await asyncio.sleep(SETTLE_MS / 2000)
        await hear(lv, transcript(lv, "second"))
        assert await until(lambda: "typed" in states(lv))
        assert on == ["first second"]
        assert model.asked[0][-1]["content"] == "<transcript>first second</transcript>"

    run(body)


def test_words_after_the_settle_are_not_dictation(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        model = Model()
        switch = lv.s.dictation = dictation.Dictation(lv.s, local=True, complete=model)
        await switch.control("down")
        await hear(lv, transcript(lv, "first"))
        await switch.control("up")
        assert await until(lambda: "typed" in states(lv))
        assert model.asked[0][-1]["content"] == "<transcript>first</transcript>"
        await hear(lv, transcript(lv, "late"))  # now an ordinary word
        assert lv.s.turn is not None and "late" in lv.s.turn.text()

    run(body)


def test_nothing_said_types_nothing_and_says_so(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        model = Model()
        switch = lv.s.dictation = dictation.Dictation(lv.s, local=True, complete=model)
        await switch.control("down")
        await switch.control("up")
        assert await until(lambda: "empty" in states(lv))
        assert on == [] and model.asked == []

    run(body)


def test_cleanup_false_in_the_request_types_the_words_as_heard(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        model = Model()
        switch = lv.s.dictation = dictation.Dictation(lv.s, local=True, complete=model)
        await switch.control("down", cleanup=False)
        await hear(lv, transcript(lv, "um", "hello", "there"))
        await switch.control("up")
        assert await until(lambda: "typed" in states(lv))
        assert on == ["um hello there"] and model.asked == []

    run(body)


def test_a_cleanup_the_model_gets_wrong_types_the_words_as_heard(on, tmp_path):
    async def body():
        lv = Live(tmp_path, desktop=True)
        switch = lv.s.dictation = dictation.Dictation(
            lv.s, local=True, complete=Model("The capital of France is Paris, as everyone knows.")
        )
        await switch.control("down")
        await hear(lv, transcript(lv, "capital", "of", "france"))
        await switch.control("up")
        assert await until(lambda: "typed" in states(lv))
        assert on == ["capital of france"]
        typed = lv.types("dictation")[-1]
        assert typed["cleaned"] is False and "typed as heard" in typed["message"]

    run(body)


# ---------------------------------------------------------------- the key


class Quiet:
    """a session stub for the key's own behaviour"""

    def __init__(self):
        self.events, self.cancelled = [], []
        self.wake = SimpleNamespace(last=0.0)

    def send(self, obj):
        self.events.append(obj)

    def _cancel_reply(self, why):
        self.cancelled.append(why)


def stub_switch(local=True, **kw):
    s = Quiet()
    return s, dictation.Dictation(s, local=local, complete=Model(), **kw)


def test_pressing_the_key_stops_a_reply_that_is_playing(on):
    async def body():
        s, d = stub_switch()
        await d.control("down")
        assert s.cancelled == ["dictation"] and d.active

    run(body)


def test_a_repeated_down_is_ignored_and_does_not_clear_the_words(on):
    async def body():
        s, d = stub_switch()
        await d.control("down")
        d.filter("transcript", {"words": [{"text": "kept"}]}, 0)
        await d.control("down")
        assert d.words == ["kept"] and [e["state"] for e in s.events] == ["listening"]

    run(body)


def test_an_up_with_no_down_does_nothing(on):
    async def body():
        s, d = stub_switch()
        await d.control("up")
        assert s.events == [] and not d.active

    run(body)


def test_a_key_held_too_long_ends_by_itself_and_types_what_was_said(on, cfg):
    async def body():
        cfg(dictation_max_seconds=0.15)
        s, d = stub_switch()
        await d.control("down")
        d.filter("transcript", {"words": [{"text": "hello"}]}, 0)
        assert await until(lambda: any(e["state"] == "typed" for e in s.events))
        assert on == ["hello"]
        assert any("Time limit" in e["message"] for e in s.events)

    run(body)


def test_a_bad_edge_is_refused_with_a_reason(on):
    async def body():
        s, d = stub_switch()
        await d.control("sideways")
        assert s.events[0]["state"] == "failed" and not d.active

    run(body)


def test_a_wake_gate_that_sleeps_after_quiet_is_kept_awake_by_the_dictation(on):
    async def body():
        s, d = stub_switch()
        await d.control("down")
        d.filter("transcript", {"words": [{"text": "hello"}]}, 0)
        assert s.wake.last > 0

    run(body)


def test_events_the_assistant_does_not_need_to_be_spared_still_go_through(on):
    async def body():
        s, d = stub_switch()
        await d.control("down")
        err = {"type": "error"}
        assert d.filter("error", err, 0) is err
        assert d.filter("turn", {}, 0) is None and d.filter("transcript.peek", {}, 0) is None

    run(body)


def test_not_dictating_every_event_goes_through_unchanged(on):
    s, d = stub_switch()
    ev = {"words": [{"text": "x"}]}
    assert d.filter("transcript", ev, 0) is ev and d.filter("turn", ev, 0) is ev


# ---------------------------------------------------------------- who may dictate


def test_a_remote_client_is_refused_and_its_speech_stays_with_the_assistant(on):
    async def body():
        s, d = stub_switch(local=False)
        await d.control("down")
        assert s.events[0]["state"] == "denied" and "this computer" in s.events[0]["message"]
        assert not d.active and s.cancelled == []
        ev = {"words": [{"text": "x"}]}
        assert d.filter("transcript", ev, 0) is ev  # still an ordinary turn
        await d.control("up")
        assert on == []

    run(body)


def test_with_the_setting_off_there_is_no_switch_and_a_request_is_refused(cfg):
    async def body():
        cfg(dictation=False)
        s = Quiet()
        assert dictation.attach(s, local=True) is None and not hasattr(s, "dictation")
        await dictation.handle(s, "down")
        assert s.events == [
            {"type": "dictation", "state": "denied", "message": dictation.OFF_MESSAGE}
        ]

    run(body)


def test_the_setting_on_gives_a_session_its_switch(cfg):
    cfg(dictation=True)
    s = Quiet()
    assert dictation.attach(s, local=True) is s.dictation and s.dictation.local


def test_a_cleanup_that_is_not_a_boolean_is_ignored(on):
    async def body():
        s, d = stub_switch()
        s.dictation = d
        await dictation.handle(s, "down", cleanup="no")
        assert d.cleanup is None

    run(body)


# ---------------------------------------------------------------- over the websocket


def test_the_dictate_message_on_the_socket_routes_speech_away_from_the_assistant(
    on, tmp_path, monkeypatch
):
    """/ws with a real session behind it: {cmd: dictate} down, speech, up -> typed, no turn."""
    monkeypatch.setattr(server, "origin_allowed", lambda request: True)
    monkeypatch.setattr(server, "claim", _always)
    monkeypatch.setattr(server, "GATE", None)
    monkeypatch.setattr(server, "ARGS", SimpleNamespace(stub=False, sessions_dir="", barge="duck"))
    monkeypatch.setattr(server, "session_cfg", lambda q: object())
    seen = {}

    def micro_cfg(q, cfg, request=None):
        return SimpleNamespace(desktop=True)

    def make_session(cfg, hub, send, log_dir=None, mcfg=None):
        lv = live_of(tmp_path, mcfg.desktop)
        lv.s._send_out = send  # what the session sends goes to the socket
        lv.s.start = _nothing
        lv.s.summary = lambda: {"turns": 0, "word_end_to_ear": {"p50": 0}}
        lv.start()
        seen["lv"] = lv
        return lv.s

    monkeypatch.setattr(server, "micro_cfg", micro_cfg)
    from speakrail.harness import session as session_module

    monkeypatch.setattr(session_module, "MicroSession", make_session)
    monkeypatch.setattr(dictation, "chat_completer", lambda http, url, model: Model())

    async def exchange():
        app = web.Application()
        app.router.add_get("/ws", server.ws_handler)
        got = []
        async with TestServer(app) as srv:
            client = ClientSession()
            try:
                ws = await client.ws_connect(srv.make_url("/ws"))
                await _until_event(ws, got, "hello")
                await ws.send_str(json.dumps({"cmd": "dictate", "edge": "down"}))
                await _until_event(ws, got, "dictation", "listening")
                lv = seen["lv"]
                await hear(
                    lv,
                    head(1, SPEAK_P),
                    transcript(lv, "um", "meet", "on", "tuesday", "no", "wait", "wednesday"),
                    head(2, handoff_fakes.SIL_DONE),
                    head(3, handoff_fakes.SIL_DONE),
                    head(4, handoff_fakes.SIL_DONE),
                )
                await ws.send_str(json.dumps({"cmd": "dictate", "edge": "up"}))
                await _until_event(ws, got, "dictation", "typed")
                await ws.send_str(json.dumps({"cmd": "stop"}))
                await ws.close()
            finally:
                await client.close()
        return got

    got = asyncio.run(exchange())
    kinds = [(e["type"], e.get("state")) for e in got]
    assert ("dictation", "listening") in kinds and ("dictation", "typed") in kinds
    assert on == [CLEAN]
    leaked = {"endpoint", "decision", "reply_start", "reply_delta", "word"}
    assert not leaked & {e["type"] for e in got}  # the page was told no assistant event
    assert assistant_was_left_alone(seen["lv"])


def test_a_dictate_message_from_a_remote_page_is_refused_over_the_socket(on, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "origin_allowed", lambda request: True)
    monkeypatch.setattr(server, "claim", _always)
    monkeypatch.setattr(server, "GATE", None)
    monkeypatch.setattr(server, "ARGS", SimpleNamespace(stub=False, sessions_dir="", barge="duck"))
    monkeypatch.setattr(server, "session_cfg", lambda q: object())
    monkeypatch.setattr(
        server, "micro_cfg", lambda q, cfg, request=None: SimpleNamespace(desktop=False)
    )
    seen = {}

    def make_session(cfg, hub, send, log_dir=None, mcfg=None):
        lv = live_of(tmp_path, mcfg.desktop)
        lv.s._send_out = send
        lv.s.start = _nothing
        lv.s.summary = lambda: {"turns": 0, "word_end_to_ear": {"p50": 0}}
        seen["lv"] = lv
        return lv.s

    from speakrail.harness import session as session_module

    monkeypatch.setattr(session_module, "MicroSession", make_session)

    async def exchange():
        app = web.Application()
        app.router.add_get("/ws", server.ws_handler)
        got = []
        async with TestServer(app) as srv:
            client = ClientSession()
            try:
                ws = await client.ws_connect(srv.make_url("/ws"))
                await _until_event(ws, got, "hello")
                await ws.send_str(json.dumps({"cmd": "dictate", "edge": "down"}))
                await _until_event(ws, got, "dictation", "denied")
                await ws.send_str(json.dumps({"cmd": "stop"}))
                await ws.close()
            finally:
                await client.close()
        return got

    got = asyncio.run(exchange())
    assert [e for e in got if e["type"] == "dictation"][0]["state"] == "denied"
    assert on == []


def live_of(tmp_path, desktop):
    """a Live (which builds its own MicroSession) made while server.py's lookup of MicroSession
    is patched to the factory that is calling this: the real class is put back for the call"""
    from speakrail.harness import session as session_module

    factory = session_module.MicroSession
    session_module.MicroSession = _REAL
    try:
        return Live(tmp_path, desktop=desktop)
    finally:
        session_module.MicroSession = factory


async def _always(ws):
    return True


async def _nothing():
    return None


async def _until_event(ws, got, kind, state=None, timeout=5):
    """read the socket's JSON messages into `got` until one of `kind` (and `state`) arrives"""
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        msg = await ws.receive(timeout=timeout)
        if msg.type != web.WSMsgType.TEXT:
            continue
        event = json.loads(msg.data)
        got.append(event)
        if event["type"] == kind and (state is None or event.get("state") == state):
            return event
    raise AssertionError(f"no {kind} {state} on the socket: {got}")

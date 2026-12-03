"""The audio.cpp bridge's step stream: a token may end mid-character, so its bytes are joined.

audio.cpp puts each token's raw bytes in the step's JSON string, so a Devanagari character split
over two tokens makes one payload invalid UTF-8. The bridge must decode the stream as bytes with
one incremental decoder per decoder life, never drop the session on a bad byte.
"""

import asyncio
import importlib.util
from pathlib import Path

BRIDGE = Path(__file__).resolve().parent.parent / "engines" / "asr" / "audiocpp" / "bridge.py"

_spec = importlib.util.spec_from_file_location("asr_bridge", BRIDGE)
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)


def steps_event(*texts):
    """One SSE line whose step texts are the raw bytes audio.cpp would put in each string."""
    steps = [b'{"frame":%d,"token":%d,"text":"' % (i, i) + t + b'"}' for i, t in enumerate(texts)]
    return b"data: " + b'{"type":"transcript.steps","steps":[' + b",".join(steps) + b"]}\n\n"


class Chunks:
    """A reader handing back the body in the given pieces, then end of stream."""

    def __init__(self, chunks):
        self._chunks = list(chunks)

    async def read(self, _n):
        return self._chunks.pop(0) if self._chunks else b""

    async def readline(self):
        raise AssertionError("the body is not chunk-encoded")


def collect(chunks):
    async def run():
        live = bridge.LiveRequest("127.0.0.1", 1, "voxtral-rt", 16000)
        live.reader = Chunks(chunks)
        return [ev async for ev in live.events({})]

    return asyncio.run(run())


def texts(events):
    return [stp.get("text") for ev in events for stp in ev["steps"]]


def test_a_character_split_over_two_steps_comes_out_whole():
    # "न" is e0 a4 a8: the first step holds its first two bytes, the second the rest.
    body = steps_event(" वि".encode() + b"\xe0\xa4", b"\xa8" + "म".encode())
    evs = collect([body])
    assert texts(evs) == [" वि", "नम"]
    assert "".join(t for t in texts(evs) if t) == " विनम"


def test_a_wire_chunk_split_inside_the_payload_changes_nothing():
    body = steps_event("क".encode() + b"\xe0", b"\xa4\xb7")
    cut = body.index(b"\xe0") + 1  # inside the first token's last character
    evs = collect([body[:cut], body[cut:]])
    assert "".join(t for t in texts(evs) if t) == "कष"


def test_an_invalid_byte_becomes_the_replacement_character_and_the_stream_goes_on():
    evs = collect([steps_event(b"a\xffb", b"ok")])
    assert texts(evs) == ["a\ufffdb", "ok"]


def test_plain_ascii_is_unchanged():
    assert texts(collect([steps_event(b" hello", b" world")])) == [" hello", " world"]


def test_a_step_that_only_holds_part_of_a_character_has_no_text():
    # It must not look like a control token ("" ends a word) either.
    evs = collect([steps_event(b"\xe0", b"\xa4\xa8")])
    assert texts(evs) == [None, "न"]

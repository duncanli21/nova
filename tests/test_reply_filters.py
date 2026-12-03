"""A plugin's reply filter in a real session: it sees a reply's text as it streams, what it
returns is what the page shows and what goes to speech, and the delivery it sets belongs to
that one reply's segments."""

import asyncio
import textwrap
from types import SimpleNamespace

import pytest
import requests
from speakrail import plugins
from speakrail.harness import async_results, cascade, tts
from speakrail.harness import session as ms
from speakrail.plugin_api import Plugin, PluginError
from speakrail.plugin_api.testing import load_plugin

MANIFEST = """name = "tagger"
description = "a test plugin"
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
"""

# A filter that drops a leading "[x]" (held until the bracket closes or the text cannot be one)
# and asks for a whisper for the reply it opened.
PLUGIN = """
from speakrail.plugin_api import Delivery, Fed, Plugin

plugin = Plugin()
WHISPER = Delivery("whisper", 1.5)


class Tagger:
    def __init__(self, voice):
        self.voice, self.head, self.open = voice, "", False

    def feed(self, text, final=False):
        if self.open:
            return Fed(text)
        self.head += text
        if self.head.startswith("[") and "]" not in self.head and not final:
            return Fed("")
        self.open = True
        if self.head.startswith("[x]"):
            return Fed(self.head[3:].lstrip(), WHISPER, "[x]")
        return Fed(self.head)


@plugin.reply_filter
def make(ctx):
    return Tagger(ctx.voice)
"""


@pytest.fixture
def enable(tmp_path, cfg, monkeypatch):
    cfg(home=str(tmp_path / "home"), wake_on="off", wake="")
    monkeypatch.setattr(async_results, "_subs", [])
    root = tmp_path / "plugins"
    folder = root / "tagger"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(MANIFEST)
    (folder / "plugin.py").write_text(textwrap.dedent(PLUGIN))
    registry = plugins.load(
        [root], {"tagger": {"enabled": True}}, reserved_tools=set(), context=plugins.app_context
    )
    assert [s.state for s in registry.statuses] == ["on"], registry.statuses
    plugins.activate(registry)
    yield
    plugins.activate(plugins.Registry())


class Worker:
    device = "cpu"
    stats = {"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}

    def __init__(self):
        self.said = []

    def say(self, seg):
        self.said.append(seg)


class Hub:
    engine = "breeze"

    def __init__(self):
        self.worker = Worker()
        self.phrase_cache = None

    def new_utt(self, session):
        return 1


def session(sent=None):
    sent = [] if sent is None else sent
    s = ms.MicroSession(
        cascade.Cfg(search="off"), Hub(), lambda m, *_: sent.append(m), mcfg=ms.MicroCfg(bias={})
    )
    s.http = SimpleNamespace(close=lambda: asyncio.sleep(0))
    return s


def reply(n=1):
    return ms.Reply("speak", n, cascade.Turn(-1))


def stream(s, r, chunks):
    for chunk in chunks:
        s._speak_text(r, chunk)
    s._flush(r, final=True)


def test_text_is_held_until_the_filter_decides_and_the_tag_never_reaches_page_or_speech(enable):
    sent = []
    s = session(sent)
    r = reply()
    stream(s, r, ["[", "x", "] Oh ", "nice. And more."])
    assert [g.text for g in s.hub.worker.said] == ["Oh nice.", "And more."]
    deltas = "".join(m["text"] for m in sent if m.get("type") == "reply_delta")
    assert "[" not in deltas and deltas.split() == ["Oh", "nice.", "And", "more."]
    assert [u[1] for u in r.units] == ["Oh", "nice.", "And", "more."]


def test_a_reply_with_no_tag_flows_through_at_once(enable):
    s = session()
    r = reply()
    s._speak_text(r, "Hello there. ")
    assert [g.text for g in s.hub.worker.said] == ["Hello there."]


def test_the_delivery_is_on_every_segment_of_its_reply_and_the_next_reply_has_none(enable):
    s = session()
    stream(s, reply(1), ["[x] First clause here. ", "Second clause here."])
    stream(s, reply(2), ["Plain reply."])
    assert [(g.text, g.delivery) for g in s.hub.worker.said] == [
        ("First clause here.", ("whisper", 1.5)),
        ("Second clause here.", ("whisper", 1.5)),
        ("Plain reply.", None),
    ]


def test_the_filter_is_told_the_replys_voice(enable, cfg):
    cfg(tts_engine="breeze", voice="alpha")
    s = session()
    seen = []
    loaded = plugins.current().loaded()[0]
    original = loaded.plugin.reply_filters[0]
    loaded.plugin.reply_filters[0] = lambda ctx: (seen.append(ctx.voice), original(ctx))[1]
    stream(s, reply(), ["Hi there."])
    assert seen == ["alpha"]


def test_what_the_filter_took_off_stays_in_the_models_context(enable):
    s = session()
    r = reply()
    stream(s, r, ["[x] Oh nice."])
    s._emit(r, 10**9)
    assert "[x] Oh nice." in s.ctx.render()
    assert [h for h in s.hist if h.startswith("Assistant")] == []


def test_a_delivery_skips_the_phrase_cache_clip_and_none_uses_it(enable):
    s = session()
    s.hub.phrase_cache = SimpleNamespace(get=lambda text: b"\0\0" * 10)
    s.hub.worker.ref = "alpha"

    async def go():
        stream(s, reply(1), ["[x] Sure."])
        assert [g.text for g in s.hub.worker.said] == ["Sure."]
        stream(s, reply(2), ["Sure."])
        assert [g.text for g in s.hub.worker.said] == ["Sure."]  # the second came from the cache

    asyncio.run(go())


def test_a_filter_that_raises_is_dropped_and_the_text_goes_on_unchanged(enable):
    s = session()
    loaded = plugins.current().loaded()[0]

    def broken(ctx):
        class Bad:
            def feed(self, text, final=False):
                raise RuntimeError("boom")

        return Bad()

    loaded.plugin.reply_filters[0] = broken
    stream(s, reply(), ["[x] Oh nice. ", "More."])
    assert [g.text for g in s.hub.worker.said] == ["[x] Oh nice.", "More."]


def test_without_a_filter_the_text_and_delivery_are_untouched():
    s = session()
    stream(s, reply(), ["[x] Oh nice."])
    assert [(g.text, g.delivery) for g in s.hub.worker.said] == [("[x] Oh nice.", None)]


def test_breeze_sends_a_segments_delivery_and_nothing_else_changes(monkeypatch):
    posted = []

    class Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=None):
            return iter([])

        def close(self):
            pass

    monkeypatch.setattr(requests, "post", lambda url, data, **kw: posted.append(data) or Response())
    worker = tts.BreezeWorker.__new__(tts.BreezeWorker)
    worker.ref, worker.ref_bytes, worker.url = "alpha", None, "http://tts.invalid/v1"
    worker.seed, worker.instruction, worker.cfg_scale = 7, "Speak clearly.", 1.0
    worker.killed_utts, worker.resp = set(), None
    plain = tts.Segment(1, 0, "Hello.")
    moody = tts.Segment(1, 1, "Hello.", delivery=("whisper", 1.5))
    for seg in (plain, moody, plain):
        list(worker._stream(seg))
    assert [(d["instruction"], d["cfg_scale"]) for d in posted] == [
        ("Speak clearly.", "1.0"),
        ("whisper", "1.5"),
        ("Speak clearly.", "1.0"),
    ]


def test_a_reply_with_no_text_never_builds_a_filter(enable):
    s = session()
    calls = []
    loaded = plugins.current().loaded()[0]
    loaded.plugin.reply_filters[0] = lambda ctx: calls.append(ctx)
    s._flush(reply(), final=True)
    assert calls == []


def test_the_kept_tag_goes_before_a_tool_call_at_the_start_of_a_reply(enable):
    s = session()
    r = reply()
    stream(s, r, ["[x]"])
    r.units.append(("tool", "look", {}, "ok"))
    s._emit(r, 10**9)
    rendered = s.ctx.render()
    assert "[x]" in rendered and rendered.index("[x]") < rendered.index("look")


class Stream:
    """what the llm's stream is to `_interject`: the model's words, then its stop"""

    def __init__(self, text):
        self.text = text
        self.stop = ms.INTERJECT_END

    def __aiter__(self):
        async def go():
            yield self.text

        return go()


def test_an_interjection_runs_through_the_filter_too(enable):
    sent = []
    s = session(sent)
    s.llm = SimpleNamespace(stream=lambda *args, **kwargs: Stream("[x] Oh nice."))
    asyncio.run(s._interject())
    assert [m["text"] for m in sent if m.get("type") == "interject"] == ["Oh nice."]
    assert [(g.text, g.delivery) for g in s.hub.worker.said] == [("Oh nice.", ("whisper", 1.5))]
    assert "[x] Oh nice." in s.ctx.render()
    assert s.hist == ["Assistant (live task, said while they kept talking): Oh nice."]


def test_reply_filter_must_be_a_sync_function_of_one_argument():
    plugin = Plugin()
    with pytest.raises(PluginError):
        plugin.reply_filter(lambda: None)
    with pytest.raises(PluginError):

        async def later(ctx): ...

        plugin.reply_filter(later)


def test_load_plugin_reaches_a_plugin_with_a_reply_filter(tmp_path):
    folder = tmp_path / "tagger"
    folder.mkdir()
    (folder / "plugin.toml").write_text(MANIFEST)
    (folder / "plugin.py").write_text(textwrap.dedent(PLUGIN))
    assert len(load_plugin(folder).reply_filters) == 1

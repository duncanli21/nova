"""`ToolContext.say_now` speaks to the context's own session only; `session_key` names it."""

import asyncio
import gc
import logging
import re
import sys
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import plugins
from speakrail.harness import cascade
from speakrail.harness import session as ms
from speakrail.plugin_api import NOTICE_MAX_CHARS
from speakrail.plugin_api.testing import FakeContext

SAYER = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []
KEPT = []
ENDING = []


@plugin.tool("demo_say", {"description": "d", "args": {"word": "string"}})
async def demo_say(ctx, word=""):
    LOG.append(("tool", ctx.session_key))
    said = {"said": word}
    took = await ctx.say_now("ping", said, notice=word)
    said["said"] = "changed after say_now"  # the session must have been given its own copy
    return {"took": took}


@plugin.on("session_start")
def started(ctx):
    KEPT.append(ctx)
    LOG.append(("session_start", ctx.session_key))


@plugin.on("conversation_reset")
def reset(ctx):
    LOG.append(("conversation_reset", ctx.session_key))


@plugin.on("session_end")
async def ended(ctx, transcript):
    LOG.append(("session_end", ctx.session_key))
    ENDING.append(await ctx.say_now("ping", {"said": "bye"}))
"""


def write_plugin(root: Path, name: str, code: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "d"\nversion = "1"\ncontacts = []\n'
        "hosted_model = false\nsecrets = []\npython_requires = []\n[config]\n",
        encoding="utf-8",
    )
    (folder / "plugin.py").write_text(code, encoding="utf-8")


@pytest.fixture
def enable(tmp_path):
    def go(**sources: str) -> plugins.Registry:
        root = tmp_path / "plugins"
        for name, code in sources.items():
            write_plugin(root, name, code)
        registry = plugins.load(
            [root],
            {name: {"enabled": True} for name in sources},
            reserved_tools=set(),
            context=plugins.app_context,
        )
        assert all(s.state == "on" for s in registry.statuses), registry.statuses
        plugins.activate(registry)
        return registry

    yield go
    plugins.activate(plugins.Registry())


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


def make_session(sent: list | None = None) -> ms.MicroSession:
    """A session with the model, ASR and TTS left out; what it sends the page goes to `sent`."""
    s = ms.MicroSession(
        cascade.Cfg(search="searxng"),
        Hub(),
        (sent if sent is not None else []).append,
        mcfg=ms.MicroCfg(bias={}),
    )
    s.llm.warm = quiet
    s.http = SimpleNamespace(close=quiet)
    return s


async def start_plugins(s: ms.MicroSession) -> None:
    """What `start()` does for the plugins, without the decide loop that would empty `inq`."""
    s._plugins_started = True
    await plugins.emit_session("session_start", s.plugin_conversation)


def reply() -> SimpleNamespace:
    return SimpleNamespace(turn=SimpleNamespace(id=1, text=lambda: "hi"), held=False)


def demo():
    return sys.modules["nova_plugins.demo"]


def notices(sent: list) -> list[str]:
    return [event["text"] for event in sent if event.get("type") == "notice"]


def test_say_now_reaches_only_its_session(enable):
    enable(demo=SAYER)

    async def main():
        sent_a, sent_b = [], []
        a, b = make_session(sent_a), make_session(sent_b)
        try:
            result = await a._run_tool(reply(), "demo_say", {"word": "tea"})
            return result, list(a.inq), list(b.inq), notices(sent_a), notices(sent_b)
        finally:
            await a.close()
            await b.close()

    result, queued_a, queued_b, notices_a, notices_b = asyncio.run(main())

    assert result == {"took": 1}
    assert queued_a == [("async", "ping", {"said": "tea"})]
    assert queued_b == []
    assert notices_a == ["tea"]
    assert notices_b == []


def test_kept_session_start_context_can_say_now_later(enable):
    enable(demo=SAYER)

    async def main():
        a, b = make_session(), make_session()
        try:
            await start_plugins(a)
            kept = demo().KEPT[0]
            a.end_plugin_conversation()  # a reset: the kept context's session goes on
            await asyncio.sleep(0)
            # Server work: a task the session knows nothing of.
            took = await asyncio.create_task(kept.say_now("ping", {"said": "later"}))
            return took, list(a.inq), list(b.inq)
        finally:
            await a.close()
            await b.close()

    took, queued_a, queued_b = asyncio.run(main())

    assert took == 1
    assert queued_a == [("async", "ping", {"said": "later"})]
    assert queued_b == []


def test_say_now_after_close_returns_0(enable, caplog):
    enable(demo=SAYER)

    async def main():
        a, b = make_session(), make_session()
        await start_plugins(a)
        kept = demo().KEPT[0]
        await a.close()
        after_close = await kept.say_now("ping", {"said": "late"})
        queued_b = list(b.inq)
        await b.close()
        return weakref.ref(a), kept, after_close, queued_b

    with caplog.at_level(logging.DEBUG, logger="nova_plugins.demo"):
        ref, kept, after_close, queued_b = asyncio.run(main())
    gc.collect()

    assert after_close == 0
    # A closing session takes nothing either: its session_end handler is told so.
    assert demo().ENDING == [0]
    assert queued_b == []
    assert any("say_now" in r.getMessage() for r in caplog.records)
    # A kept context does not keep its session, and says nothing once it is gone.
    assert ref() is None
    assert asyncio.run(kept.say_now("ping", {"said": "gone"})) == 0


def test_say_now_vets_like_say_later(enable, caplog):
    registry = enable(demo=SAYER)
    loaded = registry.loaded()[0]

    async def main():
        sent = []
        a = make_session(sent)
        try:
            await start_plugins(a)
            kept = demo().KEPT[0]
            refused = [
                await kept.say_now("no such kind!", {"x": 1}),
                await kept.say_now("", {"x": 1}),
                await kept.say_now(5, {"x": 1}),
                await kept.say_now("ping", {"x": 1}, notice=5),
                await kept.say_now("ping", {"x": float("nan")}),
                await kept.say_now("ping", ["not", "a", "dict"]),
            ]
            queued_after_refusals = list(a.inq)
            took = await kept.say_now("ping", {"x": 1}, notice="n" * (NOTICE_MAX_CHARS + 9))
            return refused, queued_after_refusals, took, list(a.inq), notices(sent)
        finally:
            await a.close()

    with caplog.at_level(logging.DEBUG, logger="nova_plugins.demo"):
        refused, queued_after_refusals, took, queued, sent_notices = asyncio.run(main())

    assert refused == [0] * 6
    assert queued_after_refusals == []
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 6 and all(m.startswith("say_now: ") for m in errors), errors
    assert took == 1
    assert queued == [("async", "ping", {"x": 1})]
    assert sent_notices == ["n" * NOTICE_MAX_CHARS]
    # A context made without a session has nobody to speak to.
    alone = plugins.tool_context(loaded, http=None, utterance="", state={})
    assert asyncio.run(alone.say_now("ping", {"x": 1})) == 0


def test_session_key_is_stable_across_events_and_differs_between_sessions(enable):
    registry = enable(demo=SAYER)

    async def main():
        a, b = make_session(), make_session()
        await start_plugins(a)
        await start_plugins(b)
        await a._run_tool(reply(), "demo_say", {"word": "x"})
        a.end_plugin_conversation()
        await a._settle_plugin_tasks()
        await a._run_tool(reply(), "demo_say", {"word": "y"})
        await a.close()
        await b._run_tool(reply(), "demo_say", {"word": "z"})
        await b.close()
        return a.session_key, b.session_key

    own_a, own_b = asyncio.run(main())
    log = demo().LOG

    # Closing a session ends its conversation too, so a reset follows each session_end.
    assert [event for event, _ in log] == [
        "session_start",
        "session_start",
        "tool",
        "conversation_reset",
        "tool",
        "session_end",
        "conversation_reset",
        "tool",
        "session_end",
        "conversation_reset",
    ]
    keys_a = [log[0][1], *(key for _, key in log[2:7])]
    keys_b = [log[1][1], *(key for _, key in log[7:])]
    # One key per session: the session's own, which its hand-offs are kept under too.
    assert keys_a == [own_a] * 6 and keys_b == [own_b] * 4
    assert own_a != own_b
    assert all(re.fullmatch(r"live-\d+", key) for key in (own_a, own_b))
    alone = plugins.tool_context(registry.loaded()[0], http=None, utterance="", state={})
    assert alone.session_key == ""


def test_fake_context_records_say_now():
    ctx = FakeContext()
    assert ctx.session_key == "s1"
    assert asyncio.run(ctx.say_now("ping", {"x": 1}, notice="look")) == 1
    assert asyncio.run(ctx.say_now("pong", {"y": 2})) == 1
    assert ctx.said_now == [("ping", {"x": 1}, "look"), ("pong", {"y": 2}, "")]
    assert ctx.said == []

    refused = FakeContext(session_key="s7", say_now_result=0)
    assert refused.session_key == "s7"
    assert asyncio.run(refused.say_now("ping", {"x": 1})) == 0
    assert refused.said_now == [("ping", {"x": 1}, "")]

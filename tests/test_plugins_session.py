"""The running assistant asks the plugin registry: declaration, dispatch, facts and events."""

import asyncio
import dataclasses
import datetime
import gc
import json
import logging
import re
import sys
import time
import traceback
import tracemalloc
import weakref
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import config, plugin_api, plugins
from speakrail.harness import (
    async_results,
    cascade,
    protocol,
    server,
)
from speakrail.harness import session as ms
from speakrail.plugins import result as plugin_result

GOLDEN = Path(__file__).resolve().parent / "golden" / "tools_default.json"

PLUGIN_CODE = """
import asyncio
import datetime

from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []
SPEC = {"description": "d", "args": {"word": "string"}}


@plugin.tool("demo_echo", SPEC)
async def demo_echo(ctx, word=""):
    ctx.state["n"] = ctx.state.get("n", 0) + 1
    return {"word": word, "n": ctx.state["n"], "heard": ctx.utterance}


@plugin.tool("demo_write", SPEC, stateful=True)
async def demo_write(ctx, word=""):
    LOG.append("wrote")
    return {"ok": True}


@plugin.tool("demo_hang", SPEC, timeout_s=0.05)
async def demo_hang(ctx, word=""):
    await asyncio.sleep(30)


@plugin.tool("demo_boom", SPEC)
async def demo_boom(ctx, word=""):
    raise RuntimeError("/private/path key=abc123")


@plugin.tool("demo_say", SPEC)
async def demo_say(ctx, word=""):
    return {"took": await ctx.say_later("timer", {"timer": word})}


@plugin.tool("demo_when", SPEC)
async def demo_when(ctx, word=""):
    return {"at": datetime.datetime(2026, 1, 1)}


@plugin.tool("demo_set", SPEC)
async def demo_set(ctx, word=""):
    return {"items": {1, 2}}


@plugin.tool("demo_keys", SPEC)
async def demo_keys(ctx, word=""):
    return {1: "one"}


@plugin.tool("demo_need", {"description": "d", "args": {"word": "string"}})
async def demo_need(ctx, word):
    return {"word": word}


@plugin.tool("demo_type", SPEC)
async def demo_type(ctx, word=""):
    return {"n": len(5)}


@plugin.tool("demo_inner_timeout", SPEC)
async def demo_inner_timeout(ctx, word=""):
    raise TimeoutError("inside the tool")


@plugin.prompt_fact
def says_hello(ctx):
    return "The demo plugin is on."


@plugin.prompt_fact
def says_nothing(ctx):
    return None


@plugin.prompt_fact
def breaks(ctx):
    raise RuntimeError("no")


class Lists:
    async def list_add(self, http, list_name, item):
        return {"added": item}

    async def todo_add(self, http, text, due, list_name):
        return {"todo": text}


@plugin.provides("lists")
def lists(ctx):
    return Lists()


@plugin.on("session_start")
def started(ctx):
    LOG.append(("start", ctx.name))


@plugin.on("session_end")
def ended(ctx, transcript):
    LOG.append(("end", transcript, dict(ctx.state)))


@plugin.on("conversation_reset")
def reset(ctx):
    LOG.append(("reset", dict(ctx.state)))


@plugin.on("server_start")
async def server_started(ctx):
    LOG.append(("server_start", ctx.name))


@plugin.on("server_stop")
def server_stopped(ctx):
    LOG.append(("server_stop", ctx.name))
"""


def hang(event: str, after: str = "") -> str:
    """Plugin code: a handler for `event` that never finishes, then optionally one that follows."""
    extra = ", transcript" if event == "session_end" else ""
    code = (
        f'\n@plugin.on("{event}")\nasync def hang_{event}(ctx{extra}):\n'
        "    try:\n        await asyncio.sleep(30)\n    finally:\n"
        f'        LOG.append("{event} hang ended")\n'
    )
    if after:
        code += (
            f'\n@plugin.on("{event}")\ndef after_{event}(ctx{extra}):\n    LOG.append("{after}")\n'
        )
    return PLUGIN_CODE + code


ONE_TOOL = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.tool("{name}_tool", {{"description": "d", "args": {{}}}})
async def {name}_tool(ctx):
    return {{}}
"""


# The old hand-off flags and --frontier as the server parses them when none is given (its start-up
# notice reads them).
NO_CLAUDE_FLAGS = {
    "claude": None,
    "claude_model": None,
    "claude_mode": None,
    "claude_cwd": None,
    "frontier": None,
}


def write_plugin(root: Path, name: str, code: str, secrets: str = "[]") -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "d"\nversion = "1"\ncontacts = []\n'
        f"hosted_model = false\nsecrets = {secrets}\npython_requires = []\n[config]\n",
        encoding="utf-8",
    )
    (folder / "plugin.py").write_text(code, encoding="utf-8")


@pytest.fixture
def enable(tmp_path):
    """enable(demo=code, ...) loads those plugins, in that order, as the active registry."""

    def go(reserved=(), **sources: str) -> plugins.Registry:
        root = tmp_path / "plugins"
        for name, code in sources.items():
            write_plugin(root, name, code)
        registry = plugins.load(
            [root],
            {name: {"enabled": True} for name in sources},
            reserved_tools=set(reserved),
            context=plugins.app_context,
        )
        assert all(s.state == "on" for s in registry.statuses), registry.statuses
        plugins.activate(registry)
        return registry

    yield go
    plugins.activate(plugins.Registry())


@pytest.fixture
def event_limit(monkeypatch):
    """event_limit(seconds) sets how long a plugin event handler may take, for core and plugins."""

    def apply(seconds: float) -> None:
        changed = dataclasses.replace(config.CFG, plugin_event_timeout_s=seconds)
        monkeypatch.setattr(config, "CFG", changed)
        monkeypatch.setattr(ms, "CFG", changed)

    return apply


def demo_log() -> list:
    return sys.modules["nova_plugins.demo"].LOG


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


def make_session() -> ms.MicroSession:
    """A session with the model, ASR and TTS left out: only its own wiring is real."""
    s = ms.MicroSession(
        cascade.Cfg(search="searxng"), Hub(), lambda event: None, mcfg=ms.MicroCfg(bias={})
    )
    s.llm.warm = quiet
    s.http = SimpleNamespace(close=quiet)
    return s


def reply(held=False) -> SimpleNamespace:
    return SimpleNamespace(turn=SimpleNamespace(id=1, text=lambda: " play it "), held=held)


def run_in_session(scenario):
    """Run `scenario(session)` on a fresh session and close it, so it leaves no subscription."""

    async def main():
        s = make_session()
        try:
            return await scenario(s)
        finally:
            await s.close()

    return asyncio.run(main())


def declared(s: ms.MicroSession) -> list[str]:
    return [d["function"]["name"] for d in s.decls]


def test_plugin_tools_are_declared_after_the_builtins_and_before_other_abilities(enable):
    enable(beta=ONE_TOOL.format(name="beta"), alpha=ONE_TOOL.format(name="alpha"))
    golden = [d["function"]["name"] for d in json.loads(GOLDEN.read_text(encoding="utf-8"))]
    golden.remove("web_search")  # the web_search plugin's, not enabled here (3c-b Task 5)
    at = golden.index("get_time") + 1

    names = run_in_session(lambda s: asyncio.sleep(0, declared(s)))

    assert names == [*golden[:at], "beta_tool", "alpha_tool", *golden[at:]]


NAMED_TOOL = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.tool("named_tool", {"description": "Ask {name}; {x} stays.", "args": {"q": "string"},
                            "arg_descriptions": {"q": "for {name}"}, "returns": "{name: state}"})
async def named_tool(ctx, q=""):
    return {}
"""


def test_the_assistants_name_shows_in_the_declaration_built_for_a_session(enable, monkeypatch):
    monkeypatch.setattr(config, "CFG", dataclasses.replace(config.CFG, assistant_name="Juno"))
    enable(named=NAMED_TOOL)

    (decl,) = run_in_session(
        lambda s: asyncio.sleep(0, [d for d in s.decls if d["function"]["name"] == "named_tool"])
    )

    text = json.dumps(decl)
    assert "Ask Juno; {x} stays." in text
    assert "for Juno" in text
    assert "{name}" not in text


def test_core_tool_names_are_reserved_when_the_server_starts(tmp_path, monkeypatch):
    write_plugin(tmp_path / "p", "demo", PLUGIN_CODE.replace("demo_echo", "dice_roll"))
    monkeypatch.setattr(config, "plugin_dirs", lambda: [tmp_path / "p"])
    monkeypatch.setattr(config, "plugin_settings", lambda: (None, {"demo": {"enabled": True}}, {}))
    args = SimpleNamespace(stub=True, host="h", port=1, **NO_CLAUDE_FLAGS)
    monkeypatch.setattr(server, "ARGS", args)
    try:
        asyncio.run(server.on_startup(None))
        (status,) = plugins.current().statuses
        assert status.state == "skipped"
        assert "dice_roll" in status.reason
    finally:
        plugins.activate(plugins.Registry())


def test_plugin_tool_runs_and_its_result_reaches_the_model(enable):
    enable(demo=PLUGIN_CODE)
    events = []

    async def scenario(s):
        s.send = events.append
        result = await s._run_tool(reply(), "demo_echo", {"word": "hi", "stale": 1})
        return result, "".join(s.tl)

    result, timeline = run_in_session(scenario)

    assert result == {"word": "hi", "n": 1, "heard": "play it"}
    (event,) = [e for e in events if e.get("type") == "tool"]
    assert (event["name"], event["args"], event["result"]) == (
        "demo_echo",
        {"word": "hi", "stale": 1},
        result,
    )
    assert "TOOL demo_echo" in timeline
    assert "unavailable" not in timeline


def test_stateful_plugin_tool_waits_until_the_reply_is_adopted(enable):
    enable(demo=PLUGIN_CODE)

    async def scenario(s):
        held = reply(held=True)
        task = asyncio.ensure_future(s._run_tool(held, "demo_write", {}))
        await asyncio.sleep(0.1)
        before = list(demo_log())
        held.held = False
        result = await asyncio.wait_for(task, 2)
        return before, result, list(demo_log())

    before, result, after = run_in_session(scenario)

    assert (before, result, after) == ([], {"ok": True}, ["wrote"])


def test_hanging_plugin_tool_times_out_and_the_reply_goes_on(enable):
    enable(demo=PLUGIN_CODE)

    async def scenario(s):
        started = time.monotonic()
        result = await s._run_tool(reply(), "demo_hang", {})
        return result, time.monotonic() - started

    result, seconds = run_in_session(scenario)

    assert result == {"error": "timed out"}
    assert seconds < 2


def test_plugin_tool_exception_returns_a_fixed_phrase_without_exception_text(enable, caplog):
    enable(demo=PLUGIN_CODE)

    result = run_in_session(lambda s: s._run_tool(reply(), "demo_boom", {}))

    assert result == {"error": "failed"}
    assert "abc123" not in json.dumps(result)
    assert "abc123" in caplog.text  # the plugin's own log keeps the detail


def test_prompt_fact_appears_in_the_system_text_and_none_adds_nothing(enable):
    baseline = run_in_session(lambda s: asyncio.sleep(0, s.system))
    enable(demo=PLUGIN_CODE)

    system = run_in_session(lambda s: asyncio.sleep(0, s.system))

    # fact 3: no search fact here, web search is a plugin's (3c-b Task 5)
    assert " 3. The demo plugin is on." in system
    assert system.replace(" 3. The demo plugin is on.", "") == baseline


NUMERIC_FACT = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.prompt_fact
def count(ctx):
    return 5
"""


def test_a_prompt_fact_that_is_not_text_is_logged_once_per_plugin(enable, caplog):
    enable(numeric=NUMERIC_FACT)

    assert plugins.prompt_facts(resets=0, summarised=False) == ([], [])
    assert plugins.prompt_facts(resets=0, summarised=False) == ([], [])

    messages = [r.getMessage() for r in caplog.records if r.name.endswith(".numeric")]
    assert len(messages) == 1
    assert "count" in messages[0] and "int" in messages[0]
    assert "5" not in messages[0].replace("count", "")


def test_session_start_and_end_events_fire_with_the_transcript(enable, monkeypatch):
    enable(demo=PLUGIN_CODE)
    monkeypatch.setattr(cascade.Session, "start", quiet)

    async def scenario(s):
        await s.start()
        s.hist = ["user: hello", "nova: hi"]
        s.conv_summary = "earlier talk"
        await s.close()

    asyncio.run(scenario(make_session()))

    kinds = [entry[0] for entry in demo_log()]
    assert kinds == ["start", "end", "reset"]
    assert demo_log()[0] == ("start", "demo")
    assert demo_log()[1][1] == [
        "(Earlier part of the conversation, summarised: earlier talk)",
        "user: hello",
        "nova: hi",
    ]
    assert demo_log()[1][1][-2:] == ["user: hello", "nova: hi"]


def test_conversation_state_survives_calls_and_is_cleared_on_reset(enable):
    enable(demo=PLUGIN_CODE)

    async def scenario(s):
        counts = [(await s._run_tool(reply(), "demo_echo", {}))["n"] for _ in range(2)]
        s._do_reset()
        await asyncio.sleep(0.05)
        return counts, (await s._run_tool(reply(), "demo_echo", {}))["n"]

    counts, after = run_in_session(scenario)

    assert counts == [1, 2]
    assert after == 1
    assert ("reset", {"n": 2}) in demo_log()


def test_say_later_reaches_a_live_session_and_returns_the_count(enable):
    enable(demo=PLUGIN_CODE)

    async def scenario(s):
        result = await s._run_tool(reply(), "demo_say", {"word": "tea"})
        return result, list(s.inq)

    result, queued = run_in_session(scenario)

    assert result == {"took": 1}
    assert queued == [("async", "timer", {"timer": "tea"})]
    assert asyncio.run(async_results.publish("timer", {"timer": "x"})) == 0


NOTICE_CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
SPEC = {"description": "d", "args": {"word": "string"}}


@plugin.tool("notice_say", SPEC)
async def notice_say(ctx, word=""):
    return {"took": await ctx.say_later("ping", {"said": "done"}, notice=word)}


@plugin.tool("notice_odd", SPEC)
async def notice_odd(ctx, word=""):
    return {"took": await ctx.say_later("ping", {"said": "done"}, notice=5)}
"""


def page_and_queue(tool: str, word: str) -> tuple[dict, list, list]:
    """One call's result, the session's queue after it, and each notice the page was sent with
    the queue as it was at that moment."""
    seen = []

    async def main():
        s = ms.MicroSession(
            cascade.Cfg(search="searxng"),
            Hub(),
            lambda event: seen.append((event, list(s.inq))),
            mcfg=ms.MicroCfg(bias={}),
        )
        s.llm.warm = quiet
        s.http = SimpleNamespace(close=quiet)
        try:
            result = await s._run_tool(reply(), tool, {"word": word})
            return result, list(s.inq)
        finally:
            await s.close()

    result, queued = asyncio.run(main())
    return result, queued, [(e, q) for e, q in seen if e.get("type") == "notice"]


def test_a_notice_reaches_the_page_before_its_result_is_queued(enable):
    enable(notice=NOTICE_CODE)

    result, queued, notices = page_and_queue("notice_say", "⏰ tea timer")

    assert result == {"took": 1}
    assert notices == [({"type": "notice", "text": "⏰ tea timer"}, [])]
    assert queued == [("async", "ping", {"said": "done"})]


def test_a_notice_over_the_cap_is_cut(enable):
    enable(notice=NOTICE_CODE)
    assert plugin_api.NOTICE_MAX_CHARS == 120

    _, _, notices = page_and_queue("notice_say", "x" * 500)

    assert [e["text"] for e, _ in notices] == ["x" * plugin_api.NOTICE_MAX_CHARS]


def test_an_empty_notice_sends_the_page_nothing(enable):
    enable(notice=NOTICE_CODE)

    result, queued, notices = page_and_queue("notice_say", "")

    assert (result, notices) == ({"took": 1}, [])
    assert queued == [("async", "ping", {"said": "done"})]


def test_a_notice_that_is_not_text_is_refused_and_logged(enable, caplog):
    enable(notice=NOTICE_CODE)

    result, queued, notices = page_and_queue("notice_odd", "")

    assert (result, queued, notices) == ({"took": 0}, [], [])
    assert any("notice" in r.getMessage() for r in caplog.records if r.name.endswith(".notice"))


def test_a_subscriber_that_takes_two_arguments_still_gets_a_result_with_a_notice():
    taken, noticed = [], []

    async def with_notice(kind, result, *, notice=""):
        noticed.append(notice)

    async_results.subscribe(lambda kind, result: taken.append((kind, result)))
    async_results.subscribe(with_notice)
    try:
        count = asyncio.run(async_results.publish("ping", {"a": 1}, notice="n"))
    finally:
        async_results._subs.clear()

    assert count == 2
    assert taken == [("ping", {"a": 1})]
    assert noticed == ["n"]


VALUE_CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
VALUE = None


@plugin.tool("give", {"description": "d"})
async def give(ctx):
    return VALUE
"""


def nested(levels: int) -> dict:
    """A dict inside dicts, `levels` containers deep."""
    value: dict = {"a": "x"}
    for _ in range(levels - 1):
        value = {"a": value}
    return value


def shared(levels: int) -> dict:
    inner: object = 1
    for _ in range(levels):
        inner = [inner, inner]
    return {"a": inner}


def selfish_dict() -> dict:
    value: dict = {}
    value["a"] = value
    return value


def selfish_list() -> dict:
    items: list = []
    items.append(items)
    return {"a": items}


class BrokenDict(dict):
    def items(self):
        raise RuntimeError("no items")

    def values(self):
        raise RuntimeError("no values")

    def __iter__(self):
        raise RuntimeError("no iteration")


class ExitingDict(dict):
    def __iter__(self):
        raise SystemExit("plugin code ending the process")


class BrokenList(list):
    def __iter__(self):
        raise RuntimeError("no iteration")


REFUSED = {
    "dict that exits": ExitingDict(a=1),
    "dict inside that exits": {"a": ExitingDict(a=1)},
    # Floats add nothing to the walk's character count: only the encoded text shows their size.
    "4990 long floats": {"a": [1.2345678901234567e-300] * 4990},
    # Each "\x00" counts one character in the walk and takes six once encoded.
    "4900 strings that grow when encoded": {"a": ["\x00"] * 4900},
    "dict that cannot be read": BrokenDict(a=1),
    "dict inside that cannot be read": {"a": BrokenDict(a=1)},
    "list that cannot be read": {"a": BrokenList([1])},
    "shared references 14 deep": shared(14),
    "4 MB string": {"a": "x" * 4_000_000},
    "2400 strings of 100 KB": {"a": ["x" * 100_000] * 2400},
    "4900 ints of 4000 digits": {"a": [10**3999] * 4900},
    "a key of 4 MB": {"k" * 4_000_000: 1},
    "just over the size bound": {"a": "x" * 32_000},
    "huge int": {"a": 10**5000},
    "huge negative int": {"a": -(10**5000)},
    "shared references 26 deep": shared(26),
    "33 levels": nested(33),
    # Only the node budget refuses this: 5001 tiny values are far under the size bound.
    "5001 nodes": {"a": [0] * 4999},
    "nan": {"a": float("nan")},
    "inf": {"a": float("inf")},
    "-inf": {"a": float("-inf")},
    "dict containing itself": selfish_dict(),
    "list containing itself": selfish_list(),
    "nested key": {"a": {1: "x"}},
    "key in a list": {"a": [{2: 3}]},
    "lone surrogate": {"a": "\ud800"},
    "lone surrogate key": {"\udc00": 1},
    "bytes": {"a": b"x"},
    "set": {"a": {1}},
}


@pytest.mark.parametrize("name", REFUSED)
def test_what_the_session_could_not_take_is_refused_quickly_by_both_paths(enable, name):
    registry = enable(deep=VALUE_CODE)
    sys.modules["nova_plugins.deep"].VALUE = REFUSED[name]
    loaded, _ = registry.tool("give")
    taken = []
    async_results.subscribe(lambda k, r: taken.append((k, r)))

    async def scenario():
        answer = await plugins.run_tool(
            "give", {}, http=None, utterance="", state={}, default_timeout_s=5
        )
        return answer, await plugins.app_context(loaded).say_later("timer", REFUSED[name])

    began = time.monotonic()
    try:
        answer, said = asyncio.run(scenario())
    finally:
        async_results._subs.clear()

    assert time.monotonic() - began < 1
    assert answer == plugins.BAD_RESULT
    assert said == 0
    assert taken == []


ACCEPTED = {
    "just under the size bound": {"a": "x" * 31_000},
    "32 levels": nested(32),
    "5000 nodes": {"a": [0] * 4998},
    "empty dict": {},
    "tuple": {"a": (1, "x")},
    "bool": {"a": True},
    "every type": {
        "s": "caf\u00e9 \U0001f600",
        "n": None,
        "b": False,
        "i": 1,
        "f": 1.5,
        "l": [1, "x", None, {"k": [2.5, False]}],
        "t": ({"a": 1}, "y"),
        "d": {"inner": {"deeper": ["z"]}},
        "e": {},
    },
}


def encodes_like_the_session(result: dict) -> None:
    """What the session does with a result: the model text, the page event and the history."""
    protocol.tool_result_text("demo", result).encode("utf-8")
    json.dumps(result)
    json.dumps(result, ensure_ascii=False)[:600].encode("utf-8")


@pytest.mark.parametrize(
    "name", ["4 MB string", "2400 strings of 100 KB", "4900 ints of 4000 digits"]
)
def test_an_oversized_result_is_refused_before_anything_encodes_it(name):
    began = time.monotonic()

    refusal = plugin_result.vet_result(REFUSED[name])

    assert refusal == "too large (over 32000 characters)"
    assert time.monotonic() - began < 0.1


class Endless(list):
    """a list that never ends, counting the items the check pulled from it"""

    def __init__(self):
        super().__init__()
        self.pulled = 0

    def __iter__(self):
        while True:
            self.pulled += 1
            yield 1


class EndlessDict(dict):
    """a dict whose keys and values never end"""

    def __init__(self):
        super().__init__()
        self.pulled = 0

    def __iter__(self):
        while True:
            self.pulled += 1
            yield f"k{self.pulled}"

    def values(self):
        while True:
            self.pulled += 1
            yield 1


@pytest.mark.parametrize("shape", ["top", "nested in a dict", "nested in a list", "dict"])
def test_an_endless_answer_is_refused_after_the_limit_without_building_it(shape):
    endless = EndlessDict() if shape == "dict" else Endless()
    result = {
        "top": {"rows": endless},
        "nested in a dict": {"a": {"b": endless}},
        "nested in a list": {"a": [[endless]]},
        "dict": {"a": endless},
    }[shape]
    began = time.monotonic()

    refusal = plugin_result.vet_result(result)

    assert refusal.startswith("too large")
    reads = 2 if shape == "dict" else 1  # a dict is read for its keys and for its values
    assert endless.pulled <= reads * (plugin_result.MAX_RESULT_NODES + 1)
    assert time.monotonic() - began < 0.5


# Long enough that copying it a few thousand times takes a hundred megabytes, short enough that
# a check which did so would not take the machine down with it.
BIG_TEXT_CHARS = 20_000


class ClaimsNoLength(str):
    """text that says it is empty"""

    def __len__(self):
        return 0


class ClaimsNegativeSize(int):
    """a number whose size, as it tells it, takes characters off the count"""

    def bit_length(self):
        return -(10**12)


class RepeatedKey(dict):
    """one long key given over and over, and values read only to be counted"""

    def __init__(self, key, times):
        super().__init__()
        self.key, self.times, self.values_read = key, times, False

    def __iter__(self):
        return iter([self.key] * self.times)

    def values(self):
        self.values_read = True
        return {}.values()


def _hostile_size(shape):
    big = "x" * BIG_TEXT_CHARS
    if shape == "text that says it is empty":
        return {"a": [ClaimsNoLength(big)] * 4900}
    if shape == "a number that takes characters off the count":
        return {"n": ClaimsNegativeSize(1), "a": [big] * 4900}
    return {"a": RepeatedKey(ClaimsNoLength(big), 4990)}


@pytest.mark.parametrize(
    "shape",
    [
        "text that says it is empty",
        "a number that takes characters off the count",
        "one long key given over and over",
    ],
)
def test_sizes_are_counted_on_the_copy_so_a_plugins_own_methods_cannot_shrink_them(shape):
    result = _hostile_size(shape)
    tracemalloc.start()
    try:
        refusal = plugin_result.vet_result(result)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert refusal == f"too large (over {plugin_result.MAX_RESULT_CHARS} characters)"
    # Refused after a few copies of the text, never after thousands of them.
    assert peak < 20 * BIG_TEXT_CHARS * 4
    inner = result["a"]
    if isinstance(inner, RepeatedKey):
        assert not inner.values_read


class EndlessItems(dict):
    """one key; the walk is satisfied, but its `items()` (what the JSON encoder reads) never ends"""

    pulled = 0

    def items(self):
        while True:
            EndlessItems.pulled += 1
            yield "k", 1


class SecondPassEndless(list):
    """yields one item the first time it is iterated and never stops the second time"""

    passes = 0
    pulled = 0

    def __iter__(self):
        SecondPassEndless.passes += 1
        if SecondPassEndless.passes == 1:
            yield 1
            return
        while True:
            SecondPassEndless.pulled += 1
            yield 1


class CountingList(list):
    """counts how often it is iterated"""

    passes = 0

    def __iter__(self):
        CountingList.passes += 1
        return super().__iter__()


class CountingDict(dict):
    iterations = 0
    items_calls = 0
    values_calls = 0

    def __iter__(self):
        CountingDict.iterations += 1
        return super().__iter__()

    def items(self):
        CountingDict.items_calls += 1
        return super().items()

    def values(self):
        CountingDict.values_calls += 1
        return super().values()


def test_a_dict_with_endless_items_is_not_read_a_second_time_by_the_encoder():
    EndlessItems.pulled = 0
    began = time.monotonic()
    refusal = plugin_result.vet_result({"a": EndlessItems(k=1)})
    assert isinstance(refusal, dict) and refusal == {"a": {"k": 1}}
    assert EndlessItems.pulled == 0 and time.monotonic() - began < 0.5


def test_a_dict_with_endless_items_through_the_tool_path_comes_back_at_once(enable):
    enable(deep=VALUE_CODE)
    module = sys.modules["nova_plugins.deep"]
    EndlessItems.pulled = 0
    module.VALUE = EndlessItems(k=1)
    began = time.monotonic()

    answer = asyncio.run(
        plugins.run_tool("give", {}, http=None, utterance="", state={}, default_timeout_s=5)
    )

    assert answer == {"k": 1} and EndlessItems.pulled == 0
    assert time.monotonic() - began < 0.5


def test_a_dict_with_endless_items_through_the_slot_path_is_sent_as_plain_data():
    from speakrail.harness import house

    EndlessItems.pulled = 0
    assert house._sendable("list_add", EndlessItems(k=1)) == {"k": 1}
    assert EndlessItems.pulled == 0


def test_a_list_whose_second_pass_never_ends_is_read_once():
    SecondPassEndless.passes = SecondPassEndless.pulled = 0
    answer = plugin_result.vet_result({"a": SecondPassEndless()})
    assert answer == {"a": [1]}
    assert SecondPassEndless.passes == 1 and SecondPassEndless.pulled == 0


def test_each_container_is_iterated_exactly_once():
    CountingList.passes = 0
    CountingDict.iterations = CountingDict.items_calls = CountingDict.values_calls = 0
    answer = plugin_result.vet_result({"l": CountingList([1, 2]), "d": CountingDict(a=1, b=2)})
    assert answer == {"l": [1, 2], "d": {"a": 1, "b": 2}}
    assert CountingList.passes == 1
    assert CountingDict.iterations == 1 and CountingDict.values_calls == 1
    assert CountingDict.items_calls == 0


def test_the_checked_value_is_made_of_plain_types_only():
    class S(str):
        pass

    class I(int):  # noqa: E742
        pass

    class F(float):
        pass

    answer = plugin_result.vet_result(
        {S("k"): [S("s"), I(3), F(1.5), True, None, (1, 2), CountingList([1]), CountingDict(a=1)]}
    )
    assert isinstance(answer, dict)

    def kinds(value):
        if isinstance(value, dict):
            return {type(value)} | {t for k, v in value.items() for t in kinds(k) | kinds(v)}
        if isinstance(value, list):
            return {type(value)} | {t for v in value for t in kinds(v)}
        return {type(value)}

    assert kinds(answer) <= {dict, list, str, int, float, bool, type(None)}
    assert answer == {"k": ["s", 3, 1.5, True, None, [1, 2], [1], {"a": 1}]}


def test_non_string_keys_and_foreign_objects_keep_their_verdicts():
    assert plugin_result.vet_result({1: "x"}) == "keys of type int, not str"
    assert plugin_result.vet_result({"a": object()}) == "a value of type object"
    assert plugin_result.vet_result({"a": {1, 2}}) == "a value of type set"


class Shifty(dict):
    """Reads one way when the check looks and another afterwards."""

    reads = 0

    def items(self):
        Shifty.reads += 1
        return [("a", 1 if Shifty.reads == 1 else 2)]


def test_the_session_gets_the_copy_that_was_checked_not_the_plugin_s_object(enable):
    registry = enable(deep=VALUE_CODE)
    module = sys.modules["nova_plugins.deep"]
    Shifty.reads = 0
    module.VALUE = Shifty(a=1)

    answer = asyncio.run(
        plugins.run_tool("give", {}, http=None, utterance="", state={}, default_timeout_s=5)
    )

    assert type(answer) is dict
    assert json.dumps(answer) == '{"a": 1}'
    assert registry.tool("give")


def test_a_plugin_changing_its_result_after_returning_it_changes_nothing(enable):
    enable(deep=VALUE_CODE)
    module = sys.modules["nova_plugins.deep"]
    module.VALUE = {"a": [1, 2], "t": (3, 4)}

    answer = asyncio.run(
        plugins.run_tool("give", {}, http=None, utterance="", state={}, default_timeout_s=5)
    )
    module.VALUE["a"].append(99)
    module.VALUE["b"] = 1

    assert answer == {"a": [1, 2], "t": [3, 4]}


def test_say_later_publishes_a_copy_of_what_was_checked(enable):
    registry = enable(deep=VALUE_CODE)
    loaded, _ = registry.tool("give")
    live = {"a": [1], "t": (2,)}
    taken = []
    async_results.subscribe(lambda k, r: taken.append(r))
    try:
        asyncio.run(plugins.app_context(loaded).say_later("timer", live))
    finally:
        async_results._subs.clear()
    live["a"].append(99)

    assert taken == [{"a": [1], "t": [2]}]


@pytest.mark.parametrize("name", ACCEPTED)
def test_what_the_check_accepts_passes_through_the_real_encoders(name):
    copy = plugin_result.vet_result(ACCEPTED[name])
    assert isinstance(copy, dict)
    encodes_like_the_session(copy)


ODD = [
    "\ud800",
    "\udfff",
    "\x00",
    "\u2028",
    "\U0010ffff",
    "\\",
    '"',
    10**4299,
    10**4300,
    -(10**4300),
    1e308,
    5e-324,
    -0.0,
    True,
    [[[[]]]],
    (),
    {"": ""},
    {"a b": "c:d"},
    {"}{": ",", "\n": "\r"},
    float("nan"),
    float("inf"),
    {"a": 1},
    b"x",
    object(),
    1 + 2j,
]


@pytest.mark.parametrize("value", ODD, ids=range(len(ODD)))
def test_whatever_the_check_accepts_the_real_encoders_accept(value):
    result = {"v": value, value if isinstance(value, str) else "k": 1}
    copy = plugin_result.vet_result(result)
    if isinstance(copy, str):
        return
    encodes_like_the_session(copy)


@pytest.mark.parametrize(
    ("kind", "result"),
    [
        ("timer", {1: "x"}),
        ("timer", {"at": datetime.datetime(2026, 1, 1)}),
        ("", {"a": 1}),
        ("two words", {"a": 1}),
        (3, {"a": 1}),
    ],
)
def test_say_later_refuses_what_a_session_could_not_take_and_the_next_call_is_delivered(
    enable, kind, result, caplog
):
    registry = enable(demo=PLUGIN_CODE)
    (loaded, _), *_ = registry.handlers("session_start")
    ctx = plugins.app_context(loaded)
    taken = []
    async_results.subscribe(lambda k, r: taken.append((k, r)))

    async def scenario():
        return await ctx.say_later(kind, result), await ctx.say_later("timer", {"ok": 1})

    try:
        refused, accepted = asyncio.run(scenario())
    finally:
        async_results._subs.clear()

    assert (refused, accepted) == (0, 1)
    assert taken == [("timer", {"ok": 1})]
    assert any(r.name.endswith(".demo") and "say_later" in r.getMessage() for r in caplog.records)


def test_slot_lookup_returns_the_provider_or_none(enable):
    registry = enable(demo=PLUGIN_CODE)
    ((loaded, _),) = [registry.provider("lists")]

    ctx = plugins.app_context(loaded)

    first = ctx.slot("lists")
    assert callable(first.list_add)
    assert plugins.app_context(loaded).slot("lists") is first
    assert ctx.slot("notify") is None


def test_secret_returns_only_names_the_manifest_lists(tmp_path, monkeypatch):
    write_plugin(tmp_path / "p", "demo", PLUGIN_CODE, secrets='["LISTED_KEY"]')
    registry = plugins.load(
        [tmp_path / "p"],
        {"demo": {"enabled": True}},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    monkeypatch.setenv("LISTED_KEY", "one")
    monkeypatch.setenv("UNLISTED_KEY", "two")
    loaded, _ = registry.provider("lists")

    ctx = plugins.app_context(loaded)

    assert (ctx.secret("LISTED_KEY"), ctx.secret("UNLISTED_KEY")) == ("one", "")


def test_data_dir_is_created_on_first_use(enable, monkeypatch, tmp_path):
    registry = enable(demo=PLUGIN_CODE)
    monkeypatch.setattr(
        config, "CFG", dataclasses.replace(config.CFG, plugin_data_dir=str(tmp_path / "data"))
    )
    ctx = plugins.app_context(registry.provider("lists")[0])
    assert not (tmp_path / "data").exists()

    assert ctx.data_dir == tmp_path / "data" / "demo"
    assert ctx.data_dir.is_dir()


def test_disabled_plugin_tool_called_anyway_is_unavailable():
    result = run_in_session(lambda s: s._run_tool(reply(), "demo_echo", {}))

    assert result == {"status": "unavailable"}


def test_server_start_and_stop_events_fire(enable, monkeypatch, capsys):
    enable(demo=PLUGIN_CODE)
    monkeypatch.setattr(plugins, "start", lambda reserved_tools: plugins.current())
    args = SimpleNamespace(stub=True, host="h", port=1, **NO_CLAUDE_FLAGS)
    monkeypatch.setattr(server, "ARGS", args)

    asyncio.run(server.on_startup(None))
    asyncio.run(server.on_cleanup(None))

    assert demo_log() == [("server_start", "demo"), ("server_stop", "demo")]
    assert "plugins: demo on" in capsys.readouterr().out


@pytest.mark.parametrize("tool", ["demo_when", "demo_set", "demo_keys"])
def test_result_the_session_cannot_encode_is_replaced_and_the_reply_goes_on(enable, tool):
    enable(demo=PLUGIN_CODE)
    events = []

    async def scenario(s):
        s.send = events.append
        return await s._run_tool(reply(), tool, {})

    result = run_in_session(scenario)

    assert result == {"error": "returned a result that is not a dict or cannot be sent as JSON"}
    assert json.loads(json.dumps(result)) == result
    assert [e["result"] for e in events if e.get("type") == "tool"] == [result]


def test_a_timeout_raised_inside_the_tool_is_not_the_time_limit(enable):
    enable(demo=PLUGIN_CODE)

    result = run_in_session(lambda s: s._run_tool(reply(), "demo_inner_timeout", {}))

    assert result == plugins.UNREACHABLE


def test_bad_arguments_are_only_those_the_signature_cannot_bind(enable):
    enable(demo=PLUGIN_CODE)

    async def scenario(s):
        missing = await s._run_tool(reply(), "demo_need", {})
        inside = await s._run_tool(reply(), "demo_type", {})
        return missing, inside

    missing, inside = run_in_session(scenario)

    assert missing == {"error": "bad arguments"}
    assert inside == {"error": "failed"}


def test_hanging_session_start_handler_does_not_delay_start(enable, monkeypatch, event_limit):
    enable(demo=hang("session_start"))
    event_limit(0.2)
    monkeypatch.setattr(cascade.Session, "start", quiet)

    async def scenario(s):
        began = time.monotonic()
        await s.start()
        took = time.monotonic() - began
        await s.close()
        return took

    took = run_in_session(scenario)

    assert took < 0.1
    assert "session_start hang ended" in demo_log()


def test_hanging_session_end_handler_ends_at_the_limit_and_close_finishes(
    enable, monkeypatch, event_limit
):
    enable(demo=hang("session_end", after="after end"))
    event_limit(0.1)
    monkeypatch.setattr(cascade.Session, "start", quiet)

    async def scenario(s):
        await s.start()
        await asyncio.wait_for(s.close(), 3)

    run_in_session(scenario)

    assert "session_end hang ended" in demo_log()
    assert "after end" not in demo_log()  # the shared limit had passed


def hang_three(event: str = "session_end") -> str:
    """Plugin code: three handlers for `event` that never finish."""
    code = PLUGIN_CODE
    for n in range(3):
        code += (
            f'\n@plugin.on("{event}")\nasync def stuck_{n}(ctx, transcript):\n'
            "    await asyncio.sleep(30)\n"
        )
    return code


def test_close_waits_one_deadline_for_all_session_end_handlers(
    enable, monkeypatch, event_limit, caplog
):
    enable(demo=hang_three())
    event_limit(0.2)
    monkeypatch.setattr(cascade.Session, "start", quiet)

    async def scenario(s):
        await s.start()
        began = time.monotonic()
        await s.close()
        return time.monotonic() - began

    took = run_in_session(scenario)

    assert took < 0.6
    skipped = [r.getMessage() for r in caplog.records if "skipped" in r.getMessage()]
    assert any("stuck_1" in m and "stuck_2" in m for m in skipped)


def test_a_second_close_while_the_first_runs_emits_session_end_once(enable, monkeypatch):
    enable(demo=PLUGIN_CODE)
    monkeypatch.setattr(cascade.Session, "start", quiet)

    async def scenario(s):
        await s.start()
        await asyncio.gather(s.close(), s.close())

    run_in_session(scenario)

    kinds = [entry[0] for entry in demo_log()]
    assert kinds.count("end") == 1
    assert kinds.count("reset") == 1


INNER_TIMEOUT = """
@plugin.on("server_stop")
async def times_out_itself(ctx):
    raise TimeoutError("inside the handler")
"""


def test_a_handler_own_timeout_is_logged_as_a_failure_not_as_the_limit(enable, event_limit, caplog):
    enable(demo=PLUGIN_CODE + INNER_TIMEOUT)
    event_limit(5)

    asyncio.run(plugins.emit("server_stop"))

    messages = [r.getMessage() for r in caplog.records if "times_out_itself" in r.getMessage()]
    assert messages == ["server_stop handler times_out_itself failed"]


def test_a_handler_that_outlives_the_limit_is_logged_as_not_finished(enable, event_limit, caplog):
    enable(demo=hang("server_stop"))
    event_limit(0.1)

    asyncio.run(plugins.emit("server_stop"))

    messages = [r.getMessage() for r in caplog.records if "hang_server_stop" in r.getMessage()]
    assert len(messages) == 1
    assert re.fullmatch(
        r"server_stop handler hang_server_stop did not finish in the 0\.\d+ s left of the "
        r"0\.1 s event limit",
        messages[0],
    )


STUCK = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.on("session_end")
async def stuck(ctx, transcript):
    await asyncio.sleep(30)


@plugin.on("server_stop")
async def stuck_stop(ctx):
    await asyncio.sleep(30)
"""
NOTES = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []


@plugin.on("session_end")
def first(ctx, transcript):
    LOG.append(("first", dict(ctx.state)))


@plugin.on("session_end")
async def second(ctx, transcript):
    LOG.append(("second", dict(ctx.state)))


@plugin.on("server_stop")
def stopped(ctx):
    LOG.append(("stopped", ctx.name))
"""


def run_session_end(event_limit, enable, monkeypatch, **sources):
    registry = enable(**sources)
    event_limit(0.2)
    conversation = plugins.Conversation(lambda: None, plugins.Work())
    conversation.state("notes")["n"] = 1
    began = time.monotonic()
    asyncio.run(plugins.emit_session("session_end", conversation, ["hi"]))
    return registry, time.monotonic() - began


def test_a_plugin_that_hangs_in_session_end_does_not_deny_the_next_plugin_its_own(
    enable, event_limit, monkeypatch, caplog
):
    _, took = run_session_end(event_limit, enable, monkeypatch, stuck=STUCK, notes=NOTES)

    notes = sys.modules["nova_plugins.notes"].LOG
    assert notes == [("first", {"n": 1}), ("second", {"n": 1})]
    assert took < 0.4
    assert any(
        "of the 0.2 s event limit" in r.getMessage() and r.name.endswith(".stuck")
        for r in caplog.records
    )


def test_a_plugin_that_hangs_in_server_stop_does_not_delay_the_next_beyond_the_limit(
    enable, event_limit
):
    enable(stuck=STUCK, stuck_too=STUCK, notes=NOTES)
    event_limit(0.6)
    began = time.monotonic()

    asyncio.run(plugins.emit("server_stop"))

    assert sys.modules["nova_plugins.notes"].LOG == [("stopped", "notes")]
    # One after the other the two hung plugins would take 1.2 s.
    assert time.monotonic() - began < 1.0


CANCELLING = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.on("server_stop")
async def cancels_itself(ctx):
    raise asyncio.CancelledError()
"""
SLOW = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []


@plugin.on("server_stop")
async def slow(ctx):
    await asyncio.sleep(0.05)
    LOG.append("done")
"""


def test_a_handler_that_cancels_itself_does_not_orphan_the_other_plugins(
    enable, event_limit, caplog
):
    enable(cancelling=CANCELLING, slow=SLOW)
    event_limit(5)

    async def scenario():
        await plugins.emit("server_stop")
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    left = asyncio.run(scenario())

    assert left == []
    assert sys.modules["nova_plugins.slow"].LOG == ["done"]
    assert any(
        "cancelling" in r.getMessage() and "server_stop" in r.getMessage() for r in caplog.records
    )


def test_cancelling_the_caller_of_an_emit_cancels_every_plugin_handler(enable, event_limit):
    enable(demo=hang("server_stop"))
    event_limit(5)

    async def scenario():
        emitting = asyncio.ensure_future(plugins.emit("server_stop"))
        await asyncio.sleep(0.05)
        emitting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await emitting
        return [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]

    assert asyncio.run(scenario()) == []
    assert "server_stop hang ended" in demo_log()


def test_hanging_server_stop_handler_returns_after_the_limit_and_skips_its_plugin_s_later_handlers(
    enable, event_limit
):
    enable(demo=hang("server_stop", after="after stop"))
    event_limit(0.1)
    began = time.monotonic()

    asyncio.run(asyncio.wait_for(server.on_cleanup(None), 3))

    assert 0.1 <= time.monotonic() - began < 2
    assert "server_stop hang ended" in demo_log()
    assert (
        "after stop" not in demo_log()
    )  # the same plugin's next handler waits behind the hung one


def test_session_end_handlers_see_the_conversation_state(enable, monkeypatch):
    enable(demo=PLUGIN_CODE)
    monkeypatch.setattr(cascade.Session, "start", quiet)

    async def scenario(s):
        await s.start()
        await s._run_tool(reply(), "demo_echo", {})
        await s.close()

    run_in_session(scenario)

    (ended,) = [entry for entry in demo_log() if entry[0] == "end"]
    assert ended[2] == {"n": 1}


def test_reset_handler_still_running_at_close_is_finished_before_http_closes(enable, event_limit):
    enable(demo=hang("conversation_reset"))
    event_limit(0.3)

    async def scenario(s):
        async def closed():
            demo_log().append("http closed")

        s.http = SimpleNamespace(close=closed)
        s._do_reset()
        await asyncio.sleep(0.05)
        assert "conversation_reset hang ended" not in demo_log()
        await s.close()
        return s

    s = run_in_session(scenario)

    log = demo_log()
    assert log.index("conversation_reset hang ended") < log.index("http closed")
    assert not s._plugin_tasks


def test_session_end_is_not_emitted_for_a_session_whose_start_failed(enable, monkeypatch):
    enable(demo=PLUGIN_CODE)

    async def failing(self):
        raise RuntimeError("no asr")

    monkeypatch.setattr(cascade.Session, "start", failing)

    async def scenario(s):
        with pytest.raises(RuntimeError):
            await s.start()
        await s.close()

    run_in_session(scenario)

    assert not [entry for entry in demo_log() if entry[0] in ("start", "end")]


def test_summary_names_the_plugins_that_are_on_or_skipped():
    registry = plugins.Registry()
    registry.statuses = [
        plugins.Status("calendar", "on", "", None),
        plugins.Status("demo", "skipped", "no such plugin", None),
        plugins.Status("quiet", "off", "", None),
    ]

    assert plugins.summary(registry) == "plugins: calendar on; demo skipped (no such plugin)"
    registry.statuses = [plugins.Status("quiet", "off", "", None)]
    assert plugins.summary(registry) == ""


def test_going_to_sleep_ends_the_plugin_conversation(enable):
    from speakrail.harness import wake

    enable(demo=PLUGIN_CODE)

    async def scenario(s):
        gate = wake.WakeGate(s)
        gate.awake = True
        await s._run_tool(reply(), "demo_echo", {})
        gate._sleep("test")
        await asyncio.sleep(0.05)
        return (await s._run_tool(reply(), "demo_echo", {}))["n"]

    after = run_in_session(scenario)

    assert after == 1
    assert ("reset", {"n": 1}) in demo_log()


SHIPPED_PLUGINS = Path(__file__).resolve().parent.parent / "plugins"
CALENDAR_SETTINGS = {
    "calendar": {"enabled": True, "user": "u", "calendars": ["Sam Calendar", "Home"]}
}


@pytest.fixture
def shipped_calendar(monkeypatch):
    """The calendar plugin from the clone, loaded as the server loads it, with the account faked."""
    from speakrail.harness.core_tools import CORE_TOOL_NAMES

    monkeypatch.setenv("ICLOUD_APP_PASSWORD", "pw")
    registry = plugins.load(
        [SHIPPED_PLUGINS],
        CALENDAR_SETTINGS,
        reserved_tools=CORE_TOOL_NAMES,
        context=plugins.app_context,
    )
    assert {s.name: s.state for s in registry.statuses}["calendar"] == "on", registry.statuses
    module = sys.modules["nova_plugins.calendar"]

    async def listing(self, http):
        return {n.lower(): (n, "https://x/" + n) for n in ("Sam Calendar", "Home")}

    async def report(self, http, url, start, end):
        return [{"title": "Dentist", "start": start, "end": end, "all_day": True}]

    monkeypatch.setattr(module.Calendar, "_list_account", listing)
    monkeypatch.setattr(module.Calendar, "_report", report)
    plugins.activate(registry)
    yield registry
    plugins.activate(plugins.Registry())


def test_the_shipped_calendar_plugin_loads_with_the_real_reserved_names(shipped_calendar):
    (status,) = [s for s in shipped_calendar.statuses if s.name == "calendar"]
    assert status.state == "on"
    assert shipped_calendar.tool_names() == ["get_calendar"]


HOME_ASSISTANT_SETTINGS = {"home_assistant": {"enabled": True, "url": "http://ha.invalid:8123"}}


def test_the_shipped_home_assistant_plugin_loads_with_the_real_reserved_names(monkeypatch):
    """its four tools were core's before the move: they must no longer be reserved"""
    from speakrail.harness.core_tools import CORE_TOOL_NAMES

    monkeypatch.setenv("HA_TOKEN", "invented-token")
    tools = ["home_status", "home_control", "todo_list", "todo_done"]
    assert not set(tools) & CORE_TOOL_NAMES
    registry = plugins.load(
        [SHIPPED_PLUGINS],
        HOME_ASSISTANT_SETTINGS,
        reserved_tools=CORE_TOOL_NAMES,
        context=plugins.app_context,
    )
    assert {s.name: s.state for s in registry.statuses}["home_assistant"] == "on", registry.statuses
    assert registry.tool_names() == tools
    from speakrail.plugin_api import slots

    provided = [s for s in slots.SLOTS if registry.provider(s)]
    assert sorted(provided) == ["home_position", "lists", "notify"]


def test_sleep_and_reset_forget_the_pick(shipped_calendar):
    """The pick lives in the plugin's conversation state; core drops it on reset and on sleep."""
    from speakrail.harness import wake

    async def scenario(s):
        gate = wake.WakeGate(s)
        gate.awake = True
        answers = []
        for end in (s._do_reset, lambda: gate._sleep("test")):
            await s._run_tool(reply(), "get_calendar", {"calendar": "home"})
            answers.append(
                "ask" in await s._run_tool(reply(), "get_calendar", {})
            )  # the pick sticks
            end()
            await asyncio.sleep(0.05)
            answers.append("ask" in await s._run_tool(reply(), "get_calendar", {}))
        return answers

    assert run_in_session(scenario) == [False, True, False, True]


# ---- call_slot, ctx.spawn, ctx.assistant_name

SLOT_PROVIDER = """
import asyncio

from speakrail.plugin_api import Plugin, SlotUnavailable

plugin = Plugin()
LOG = []


class Notify:
    async def notify(self, http, text, *, title=""):
        mode = text.split()[0]
        LOG.append(("notify", mode))
        if mode == "ok":
            return True
        if mode == "sync":
            return "sync-result"
        if mode == "raise":
            raise RuntimeError("secret-detail " + text)
        if mode == "exit":
            raise SystemExit(3)
        if mode == "down":
            raise SlotUnavailable("home assistant is down")
        if mode == "hang":
            try:
                await asyncio.sleep(30)
            finally:
                LOG.append("hang cancelled")
        if mode == "badtype":
            raise TypeError("nope")


@plugin.provides("notify")
def notify(ctx):
    return Notify()


class Position:
    def home_position(self, http):
        return (1.0, 2.0)


@plugin.provides("home_position")
def position(ctx):
    return Position()
"""


@pytest.fixture
def slot_limit(monkeypatch):
    def apply(seconds: float) -> None:
        monkeypatch.setattr(
            config, "CFG", dataclasses.replace(config.CFG, plugin_slot_timeout_s=seconds)
        )

    return apply


def slot_logs(caplog):
    return [r for r in caplog.records if r.name == "speakrail.plugins" and "slot" in r.getMessage()]


def test_the_slot_timeout_is_a_config_field_with_its_variable():
    assert config.Config().plugin_slot_timeout_s == 8.0
    assert config.load({"NOVA_HOME": "/nonexistent-nova-home"}).plugin_slot_timeout_s == 8.0
    env = {"NOVA_HOME": "/nonexistent-nova-home", "SPEAKRAIL_PLUGIN_SLOT_TIMEOUT_S": "2.5"}
    assert config.load(env).plugin_slot_timeout_s == 2.5


def test_call_slot_returns_what_the_provider_returned_unchecked(enable):
    enable(demo=SLOT_PROVIDER)
    assert asyncio.run(plugins.call_slot("notify", "notify", "http", "ok go")) is True
    # Not a tool result: core consumes it, so it is not vetted or copied.
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "sync")) == "sync-result"


def test_call_slot_accepts_a_sync_method(enable):
    enable(demo=SLOT_PROVIDER)
    assert asyncio.run(plugins.call_slot("home_position", "home_position", None)) == (1.0, 2.0)


def test_call_slot_passes_keyword_arguments(enable):
    enable(demo=SLOT_PROVIDER)
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "ok", title="t")) is True


def test_call_slot_returns_the_default_when_nobody_provides_the_slot():
    plugins.activate(plugins.Registry())
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "x", default="d")) == "d"
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "x")) is None


@pytest.mark.parametrize(
    ("slot", "method"),
    [("listz", "notify"), ("notify", "nope"), ("notify", "__init__"), ("notify", "_x")],
)
def test_call_slot_returns_the_default_for_a_slot_or_method_that_does_not_exist(
    enable, slot, method
):
    enable(demo=SLOT_PROVIDER)
    assert asyncio.run(plugins.call_slot(slot, method, None, "ok", default="d")) == "d"


@pytest.mark.parametrize("mode", ["raise", "exit", "badtype", "down"])
def test_call_slot_never_raises_whatever_the_provider_does(enable, mode):
    enable(demo=SLOT_PROVIDER)
    assert asyncio.run(plugins.call_slot("notify", "notify", None, mode, default="d")) == "d"


def test_call_slot_with_wrong_arguments_returns_the_default(enable):
    enable(demo=SLOT_PROVIDER)
    assert asyncio.run(plugins.call_slot("notify", "notify", default="d")) == "d"


def test_call_slot_logs_plugin_slot_method_and_kind_but_not_arguments_or_exception_text(
    enable, caplog
):
    enable(demo=SLOT_PROVIDER)
    caplog.set_level("DEBUG", logger="speakrail.plugins")
    asyncio.run(plugins.call_slot("notify", "notify", None, "raise my-private-text"))
    (record,) = slot_logs(caplog)
    text = record.getMessage()
    assert record.levelname == "ERROR"
    assert all(word in text for word in ("demo", "notify", "RuntimeError"))
    assert "my-private-text" not in caplog.text
    assert "secret-detail" not in caplog.text
    assert record.exc_info is None


def test_call_slot_unavailable_is_a_quieter_event_and_its_message_is_debug_only(enable, caplog):
    enable(demo=SLOT_PROVIDER)
    caplog.set_level("DEBUG", logger="speakrail.plugins")
    asyncio.run(plugins.call_slot("notify", "notify", None, "down private-arg"))
    info, debug = slot_logs(caplog)
    assert info.levelno < logging.WARNING
    assert info.levelno > logging.DEBUG
    assert all(w in info.getMessage() for w in ("unavailable", "demo", "notify", "SlotUnavailable"))
    assert "home assistant is down" not in info.getMessage()
    assert debug.levelno == logging.DEBUG
    assert "home assistant is down" in debug.getMessage()
    assert "private-arg" not in caplog.text


def test_call_slot_does_not_log_a_return_value(enable, caplog):
    enable(demo=SLOT_PROVIDER)
    caplog.set_level("DEBUG", logger="speakrail.plugins")
    asyncio.run(plugins.call_slot("notify", "notify", None, "sync"))
    assert "sync-result" not in caplog.text


def test_call_slot_cuts_a_hanging_method_at_the_limit_and_cancels_its_coroutine(
    enable, slot_limit, caplog
):
    enable(demo=SLOT_PROVIDER)
    slot_limit(0.1)
    began = time.monotonic()
    result = asyncio.run(plugins.call_slot("notify", "notify", None, "hang", default="d"))
    assert result == "d"
    assert time.monotonic() - began < 1
    assert "hang cancelled" in demo_log()
    (record,) = slot_logs(caplog)
    assert "timed out" in record.getMessage() and "0.1" in record.getMessage()


def test_call_slot_timeout_argument_beats_the_config_default(enable, slot_limit):
    enable(demo=SLOT_PROVIDER)
    slot_limit(30)
    began = time.monotonic()
    asyncio.run(plugins.call_slot("notify", "notify", None, "hang", timeout_s=0.1))
    assert time.monotonic() - began < 1


def test_call_slot_cuts_a_never_finishing_awaitable_returned_by_a_sync_method(enable, slot_limit):
    code = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []


class Notify:
    def notify(self, http, text, *, title=""):
        async def never():
            try:
                await asyncio.Event().wait()
            finally:
                LOG.append("cancelled")

        return never()


@plugin.provides("notify")
def notify(ctx):
    return Notify()
"""
    enable(demo=code)
    slot_limit(0.1)
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "x", default="d")) == "d"
    assert demo_log() == ["cancelled"]


def test_call_slot_cannot_cut_a_sync_method_that_blocks_and_says_so(enable, slot_limit):
    code = """
import time
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Notify:
    def notify(self, http, text, *, title=""):
        time.sleep(0.3)
        return "late"


@plugin.provides("notify")
def notify(ctx):
    return Notify()
"""
    enable(demo=code)
    slot_limit(0.05)
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "x", default="d")) == "late"
    doc = " ".join(plugins.call_slot.__doc__.split())
    assert "blocks the event loop" in doc
    assert "tool-result check" in doc


def test_cancelling_the_caller_of_call_slot_propagates(enable, slot_limit):
    enable(demo=SLOT_PROVIDER)
    slot_limit(30)

    async def scenario():
        task = asyncio.ensure_future(plugins.call_slot("notify", "notify", None, "hang"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return "hang cancelled" in demo_log()

    assert asyncio.run(scenario()) is True


def test_call_slot_does_not_swallow_keyboard_interrupt(enable):
    code = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Notify:
    async def notify(self, http, text, *, title=""):
        raise KeyboardInterrupt


@plugin.provides("notify")
def notify(ctx):
    return Notify()
"""
    enable(demo=code)

    async def scenario():
        await plugins.call_slot("notify", "notify", None, "x")

    with pytest.raises(KeyboardInterrupt):
        asyncio.run(scenario())


def test_a_provider_that_raises_cancelled_error_itself_is_a_failure_not_a_cancellation(enable):
    code = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Notify:
    async def notify(self, http, text, *, title=""):
        raise asyncio.CancelledError


@plugin.provides("notify")
def notify(ctx):
    return Notify()
"""
    enable(demo=code)
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "x", default="d")) == "d"


def test_call_slot_is_the_runtime_function_re_exported_by_the_package():
    from speakrail.plugins import runtime

    assert plugins.call_slot is runtime.call_slot
    assert "call_slot" in plugins.__all__


SPAWNER = """
import asyncio

from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []
KEEP = []
SPEC = {"description": "d", "args": {}}


async def loop(label):
    LOG.append((label, "started"))
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        LOG.append((label, "cancelled"))
        raise


async def boom():
    raise RuntimeError("spawn-private-text")


STOP = []


async def stubborn():
    while not STOP:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            LOG.append("ignored cancel")


@plugin.on("server_start")
async def started(ctx):
    KEEP.append(ctx.spawn(MAKE))


@plugin.on("server_stop")
async def stopping(ctx):
    LOG.append(("server_stop handler", [t.done() for t in KEEP]))


@plugin.tool("demo_spawn", SPEC)
async def demo_spawn(ctx):
    KEEP.append(ctx.spawn(loop(ctx.utterance)))
    return {"ok": True}


@plugin.tool("demo_boom", SPEC)
async def demo_boom(ctx):
    KEEP.append(ctx.spawn(boom()))
    await asyncio.sleep(0.05)
    return {"ok": True}


@plugin.tool("demo_stubborn", SPEC)
async def demo_stubborn(ctx):
    KEEP.append(ctx.spawn(stubborn()))
    return {"ok": True}


@plugin.tool("demo_bad", SPEC)
async def demo_bad(ctx):
    ctx.spawn(loop)
    return {}
"""
APP_LOOP = SPAWNER.replace("MAKE", 'loop("app")')
APP_STUBBORN = SPAWNER.replace("MAKE", "stubborn()")


async def release_stubborn():
    """Let the task that ignores cancellation end, or asyncio.run would wait for it forever."""
    demo = sys.modules["nova_plugins.demo"]
    demo.STOP.append(1)
    for task in demo.KEEP:
        task.cancel()
    await asyncio.sleep(0.01)


def tool_call(s, name, utterance="u"):
    return plugins.run_tool(
        name,
        {},
        http=s.http,
        utterance=utterance,
        state={},
        default_timeout_s=5,
        work=s.plugin_work,
    )


def test_spawn_from_a_server_handler_is_cancelled_by_server_stop_after_the_stop_handlers(enable):
    enable(demo=APP_LOOP)

    async def scenario():
        await plugins.emit("server_start")
        (task,) = sys.modules["nova_plugins.demo"].KEEP
        await asyncio.sleep(0)
        assert not task.done()
        await plugins.emit("server_stop")
        return task.cancelled()

    assert asyncio.run(scenario()) is True
    log = demo_log()
    assert log.index(("server_stop handler", [False])) < log.index(("app", "cancelled"))


def test_spawn_from_a_tool_is_cancelled_when_that_session_closes(enable):
    enable(demo=APP_LOOP)

    async def main():
        s = make_session()
        assert await tool_call(s, "demo_spawn") == {"ok": True}
        (task,) = sys.modules["nova_plugins.demo"].KEEP
        await asyncio.sleep(0)
        assert not task.done()
        await s.close()
        return task

    assert asyncio.run(main()).cancelled()
    assert ("u", "cancelled") in demo_log()


def test_two_sessions_closing_do_not_cancel_each_others_spawned_tasks(enable):
    enable(demo=APP_LOOP)

    async def main():
        a, b = make_session(), make_session()
        await tool_call(a, "demo_spawn", "a")
        await tool_call(b, "demo_spawn", "b")
        task_a, task_b = sys.modules["nova_plugins.demo"].KEEP
        await asyncio.sleep(0)
        await a.close()
        assert (task_a.cancelled(), task_b.done()) == (True, False)
        await b.close()
        return task_b.cancelled()

    assert asyncio.run(main()) is True


def test_a_session_task_survives_a_conversation_reset_and_ends_with_the_session(enable):
    enable(demo=APP_LOOP)

    async def main():
        s = make_session()
        await tool_call(s, "demo_spawn")
        (task,) = sys.modules["nova_plugins.demo"].KEEP
        s.end_plugin_conversation()
        await asyncio.sleep(0.01)
        alive = not task.done()
        await s.close()
        return alive, task.cancelled()

    assert asyncio.run(main()) == (True, True)


def test_a_spawned_coroutine_that_raises_is_logged_once_with_the_plugin_name_only(enable, caplog):
    enable(demo=APP_LOOP)

    async def main():
        s = make_session()
        result = await tool_call(s, "demo_boom")
        await s.close()
        return result

    assert asyncio.run(main()) == {"ok": True}
    failures = [r for r in caplog.records if "spawned" in r.getMessage()]
    assert len(failures) == 1
    assert failures[0].levelname == "ERROR"
    assert "demo" in failures[0].getMessage()
    assert "RuntimeError" in failures[0].getMessage()
    assert "spawn-private-text" not in caplog.text


def test_a_spawned_coroutine_that_raises_leaves_no_unretrieved_exception(enable):
    enable(demo=APP_LOOP)
    seen = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda loop, ctx: seen.append(ctx))
        s = make_session()
        await tool_call(s, "demo_boom")
        task = None
        await s.close()
        del task
        import gc

        gc.collect()
        await asyncio.sleep(0)

    asyncio.run(main())
    assert seen == []


def test_spawn_with_something_that_is_not_a_coroutine_raises_type_error_to_the_author(enable):
    enable(demo=APP_LOOP)

    async def main():
        s = make_session()
        try:
            return await tool_call(s, "demo_bad")
        finally:
            await s.close()

    # The tool failed with the fixed answer; the TypeError is in the plugin's log.
    assert asyncio.run(main()) == plugins.TOOL_FAILED


def test_spawning_after_the_owner_ended_closes_the_coroutine_and_logs(enable, caplog, recwarn):
    registry = enable(demo=APP_LOOP)
    loaded, _ = registry.tool("demo_spawn")

    async def late():
        pass

    async def main():
        await plugins.emit("server_stop")
        coro = late()
        plugins.app_context(loaded).spawn(coro)
        return coro.cr_frame

    assert asyncio.run(main()) is None  # closed: it never ran and will not warn
    assert not [w for w in recwarn if "never awaited" in str(w.message)]
    assert any("demo" in r.getMessage() and "ended" in r.getMessage() for r in caplog.records)


def test_spawning_into_an_ended_session_closes_the_coroutine(enable, caplog, recwarn):
    registry = enable(demo=APP_LOOP)
    loaded, _ = registry.tool("demo_spawn")

    async def late():
        pass

    async def main():
        s = make_session()
        ctx = plugins.tool_context(loaded, http=None, utterance="", state={}, work=s.plugin_work)
        await s.close()
        coro = late()
        ctx.spawn(coro)
        return coro.cr_frame

    assert asyncio.run(main()) is None
    assert not [w for w in recwarn if "never awaited" in str(w.message)]
    assert any("ended" in r.getMessage() for r in caplog.records)


def test_a_task_that_ignores_cancellation_does_not_hang_session_close(enable, event_limit, caplog):
    enable(demo=APP_LOOP)
    event_limit(0.2)

    async def main():
        s = make_session()
        await tool_call(s, "demo_stubborn")
        await asyncio.sleep(0.01)
        began = time.monotonic()
        await asyncio.wait_for(s.close(), 3)
        took = time.monotonic() - began
        await release_stubborn()
        return took

    assert asyncio.run(main()) < 1
    assert "ignored cancel" in demo_log()
    assert any(
        "did not stop" in r.getMessage() and "demo" in r.getMessage() for r in caplog.records
    )


def test_a_task_that_ignores_cancellation_does_not_hang_server_stop(enable, event_limit, caplog):
    enable(demo=APP_STUBBORN)
    event_limit(0.2)

    async def main():
        await plugins.emit("server_start")
        await asyncio.sleep(0.01)
        began = time.monotonic()
        await asyncio.wait_for(plugins.emit("server_stop"), 3)
        took = time.monotonic() - began
        await release_stubborn()
        return took

    assert asyncio.run(main()) < 1
    assert any("did not stop" in r.getMessage() for r in caplog.records)


def test_a_spawned_task_is_held_until_it_is_done(enable):
    enable(demo=APP_LOOP)

    async def main():
        s = make_session()
        await tool_call(s, "demo_spawn")
        sys.modules["nova_plugins.demo"].KEEP.clear()
        import gc

        gc.collect()
        await asyncio.sleep(0.01)
        alive = ("u", "started") in demo_log() and ("u", "cancelled") not in demo_log()
        await s.close()
        return alive

    assert asyncio.run(main()) is True
    assert ("u", "cancelled") in demo_log()


def test_assistant_name_is_read_at_access_time_on_both_contexts(enable, monkeypatch):
    registry = enable(demo=APP_LOOP)
    loaded, _ = registry.tool("demo_spawn")
    app = plugins.app_context(loaded)
    tool = plugins.tool_context(loaded, http=None, utterance="", state={})
    assert app.assistant_name == tool.assistant_name == config.CFG.assistant_name
    monkeypatch.setattr(config, "CFG", dataclasses.replace(config.CFG, assistant_name="Juno"))
    assert app.assistant_name == tool.assistant_name == "Juno"


# ---- round 1

SWALLOWER = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []
SPEC = {"description": "d", "args": {}}


class Notify:
    async def notify(self, http, text, *, title=""):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            LOG.append("swallowed")
            await asyncio.sleep(0.6)
            if text == "raise":
                raise RuntimeError("late-private-text")
            return "late"


@plugin.provides("notify")
def notify(ctx):
    return Notify()


@plugin.tool("demo_swallow", SPEC, timeout_s=0.1)
async def demo_swallow(ctx):
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        LOG.append("swallowed")
        await asyncio.sleep(0.6)
        return {"late": True}
"""


def test_a_provider_that_swallows_cancellation_is_cut_at_the_limit_with_one_log_line(
    enable, slot_limit, caplog
):
    enable(demo=SWALLOWER)
    slot_limit(0.1)

    async def main():
        began = time.monotonic()
        result = await plugins.call_slot("notify", "notify", None, "x", default="d")
        return result, time.monotonic() - began

    result, took = asyncio.run(main())
    assert result == "d"
    assert took < 0.4
    assert len([r for r in slot_logs(caplog) if "timed out" in r.getMessage()]) == 1


def test_the_caller_cancelled_while_a_provider_swallows_cancellation_is_cancelled_promptly(
    enable, slot_limit
):
    enable(demo=SWALLOWER)
    slot_limit(30)

    async def main():
        task = asyncio.ensure_future(plugins.call_slot("notify", "notify", None, "x"))
        await asyncio.sleep(0.05)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.3)
        return bool(done) and task.cancelled()

    assert asyncio.run(main()) is True


def test_an_abandoned_provider_that_raises_later_is_logged_by_type_only(enable, slot_limit, caplog):
    enable(demo=SWALLOWER)
    slot_limit(0.1)

    async def main():
        await plugins.call_slot("notify", "notify", None, "raise", default="d")
        await asyncio.sleep(0.8)

    asyncio.run(main())
    assert any(
        "RuntimeError" in r.getMessage() and "demo" in r.getMessage() for r in caplog.records
    )
    assert "late-private-text" not in caplog.text


def test_a_tool_that_swallows_cancellation_is_cut_at_its_limit(enable, caplog):
    enable(demo=SWALLOWER)

    async def main():
        s = make_session()
        began = time.monotonic()
        result = await tool_call(s, "demo_swallow")
        took = time.monotonic() - began
        await s.close()
        return result, took

    result, took = asyncio.run(main())
    assert result == plugins.TIMED_OUT
    assert took < 0.4
    assert len([r for r in caplog.records if "did not finish" in r.getMessage()]) == 1


def test_the_caller_cancelled_while_a_tool_swallows_cancellation_is_cancelled_promptly(enable):
    enable(demo=SWALLOWER)

    async def main():
        s = make_session()
        task = asyncio.ensure_future(
            plugins.run_tool(
                "demo_swallow",
                {},
                http=None,
                utterance="",
                state={},
                default_timeout_s=30,
                work=s.plugin_work,
            )
        )
        await asyncio.sleep(0.02)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.05)
        cancelled = bool(done) and task.cancelled()
        await s.close()
        return cancelled

    assert asyncio.run(main()) is True


def test_call_slot_with_a_slot_or_method_that_is_not_text_returns_the_default_and_logs_once(
    enable, caplog
):
    enable(demo=SLOT_PROVIDER)
    for slot, method in ((["notify"], "notify"), ("notify", ["x"]), (None, None)):
        caplog.clear()
        assert asyncio.run(plugins.call_slot(slot, method, None, "ok", default="d")) == "d"
        assert len(caplog.records) == 1


def test_a_result_that_is_an_async_generator_is_a_provider_fault(enable, caplog):
    code = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Notify:
    async def notify(self, http, text, *, title=""):
        yield 1


@plugin.provides("notify")
def notify(ctx):
    return Notify()
"""
    enable(demo=code)
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "x", default="d")) == "d"
    assert any("async generator" in r.getMessage() for r in caplog.records)


def test_a_method_attribute_that_raises_at_call_time_returns_the_default(enable, caplog):
    code = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Notify:
    reads = 0

    @property
    def notify(self):
        Notify.reads += 1
        if Notify.reads > 1:
            raise SystemExit("attribute-private-text")
        return self._ok

    async def _ok(self, http, text, *, title=""):
        return True


@plugin.provides("notify")
def notify(ctx):
    return Notify()
"""
    enable(demo=code)
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "x", default="d")) == "d"
    assert "attribute-private-text" not in caplog.text
    assert any("demo" in r.getMessage() for r in slot_logs(caplog))


def test_a_method_raising_a_base_exception_of_its_own_returns_the_default(enable, caplog):
    """neither an Exception nor a SystemExit: the call is a failure like any other, never
    raised into the caller"""
    code = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Odd(BaseException):
    pass


class Notify:
    async def notify(self, http, text, *, title=""):
        raise Odd("odd-private-text")


@plugin.provides("notify")
def notify(ctx):
    return Notify()
"""
    enable(demo=code)
    assert asyncio.run(plugins.call_slot("notify", "notify", None, "x", default="d")) == "d"
    assert "odd-private-text" not in caplog.text
    assert any("demo" in r.getMessage() for r in slot_logs(caplog))


def test_server_stop_shares_one_deadline_between_handlers_and_spawned_tasks(enable, event_limit):
    code = (
        APP_STUBBORN
        + """
@plugin.on("server_stop")
async def slow_stop(ctx):
    await asyncio.sleep(30)
"""
    )
    enable(demo=code)
    event_limit(0.3)

    async def main():
        await plugins.emit("server_start")
        await asyncio.sleep(0.01)
        began = time.monotonic()
        await plugins.emit("server_stop")
        took = time.monotonic() - began
        await release_stubborn()
        return took

    assert asyncio.run(main()) < 0.5


def test_a_task_that_will_not_stop_is_logged_with_what_it_costs(enable, event_limit, caplog):
    enable(demo=APP_STUBBORN)
    event_limit(0.1)

    async def main():
        await plugins.emit("server_start")
        await asyncio.sleep(0.01)
        await plugins.emit("server_stop")
        await release_stubborn()

    asyncio.run(main())
    stuck = [r.getMessage() for r in caplog.records if "did not stop" in r.getMessage()]
    assert len(stuck) == 1
    assert "demo" in stuck[0] and "will not exit" in stuck[0]


def test_a_conversation_needs_the_work_of_its_session():
    with pytest.raises(TypeError):
        plugins.Conversation(lambda: None)


# ---- round 2: one abandoned call per tool or slot method

ABANDONER = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []
SPEC = {"description": "d", "args": {}}


async def ignore_cancellation():
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        await asyncio.sleep(0.5)


class Notify:
    async def notify(self, http, text, *, title=""):
        LOG.append("slot start")
        await ignore_cancellation()
        return "late"


@plugin.provides("notify")
def notify(ctx):
    return Notify()


@plugin.tool("demo_stuck", SPEC, timeout_s=0.05)
async def demo_stuck(ctx):
    LOG.append("tool start")
    await ignore_cancellation()
    return {"late": True}
"""


def test_a_tool_that_never_ends_has_at_most_one_abandoned_task(enable, caplog):
    enable(demo=ABANDONER)
    caplog.set_level("DEBUG")

    async def main():
        s = make_session()
        before = len(asyncio.all_tasks())
        results = [await tool_call(s, "demo_stuck") for _ in range(20)]
        grown = len(asyncio.all_tasks()) - before
        await asyncio.sleep(0.6)
        again = await tool_call(s, "demo_stuck")
        await s.close()
        return results, grown, again

    results, grown, again = asyncio.run(main())
    assert results == [plugins.TIMED_OUT] + [plugins.STILL_BUSY] * 19
    assert grown <= 1
    # Refused calls never started; once the first ended, a new call starts again.
    assert demo_log().count("tool start") == 2
    assert again == plugins.TIMED_OUT
    refusals = [r for r in caplog.records if "still running" in r.getMessage()]
    assert len(refusals) == 19
    assert all(r.levelno == logging.DEBUG for r in refusals)
    assert len([r for r in caplog.records if "did not finish" in r.getMessage()]) == 2


def test_a_slot_method_that_never_ends_has_at_most_one_abandoned_task(enable, slot_limit):
    enable(demo=ABANDONER)
    slot_limit(0.05)

    async def main():
        before = len(asyncio.all_tasks())
        results = [
            await plugins.call_slot("notify", "notify", None, "x", default="d") for _ in range(20)
        ]
        grown = len(asyncio.all_tasks()) - before
        return results, grown

    results, grown = asyncio.run(main())
    assert results == ["d"] * 20
    assert grown <= 1
    assert demo_log().count("slot start") == 1


def test_server_stop_names_the_calls_still_running_after_they_were_given_up_on(
    enable, event_limit, caplog
):
    enable(demo=ABANDONER)
    event_limit(0.1)

    async def main():
        s = make_session()
        await tool_call(s, "demo_stuck")
        await plugins.emit("server_stop")
        await s.close()
        await asyncio.sleep(0.6)

    asyncio.run(main())
    stuck = [r.getMessage() for r in caplog.records if "will not exit" in r.getMessage()]
    assert len(stuck) == 1
    assert "demo" in stuck[0] and "demo_stuck" in stuck[0]


def test_server_stop_says_nothing_when_no_abandoned_call_is_left(enable, caplog):
    enable(demo=ABANDONER)
    asyncio.run(plugins.emit("server_stop"))
    assert not [r for r in caplog.records if "will not exit" in r.getMessage()]


# ---- round 2: event handlers are bounded like tools

SWALLOWING_HANDLERS = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []


async def ignore_cancellation():
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        await asyncio.sleep(0.6)


@plugin.on("server_stop")
async def stop_first(ctx):
    await ignore_cancellation()


@plugin.on("server_stop")
async def stop_second(ctx):
    LOG.append("second ran")


@plugin.on("session_start")
async def started(ctx):
    await ignore_cancellation()


@plugin.on("session_end")
async def ended(ctx, transcript):
    await ignore_cancellation()
"""


def test_a_handler_that_swallows_cancellation_does_not_hold_server_stop_past_the_limit(
    enable, event_limit, caplog
):
    enable(demo=SWALLOWING_HANDLERS)
    event_limit(0.2)

    async def main():
        began = time.monotonic()
        await plugins.emit("server_stop")
        return time.monotonic() - began

    assert asyncio.run(main()) < 0.45
    assert any(
        "stop_first did not finish" in r.getMessage()
        and "of the 0.2 s event limit" in r.getMessage()
        for r in caplog.records
    )
    # The deadline passed with that handler, so the plugin's later handler was skipped.
    assert "second ran" not in demo_log()


@pytest.mark.parametrize(("event", "args"), [("session_start", ()), ("session_end", (["hi"],))])
def test_a_session_handler_that_swallows_cancellation_does_not_hold_emit_session(
    enable, event_limit, event, args
):
    enable(demo=SWALLOWING_HANDLERS)
    event_limit(0.2)

    async def main():
        conversation = plugins.Conversation(lambda: None, plugins.Work())
        began = time.monotonic()
        await plugins.emit_session(event, conversation, *args)
        return time.monotonic() - began

    assert asyncio.run(main()) < 0.45


def test_the_caller_of_emit_cancelled_while_a_handler_swallows_cancellation_ends_promptly(
    enable, event_limit
):
    enable(demo=SWALLOWING_HANDLERS)
    event_limit(30)

    async def main():
        task = asyncio.ensure_future(plugins.emit("server_stop"))
        await asyncio.sleep(0.05)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=0.3)
        return bool(done) and task.cancelled()

    assert asyncio.run(main()) is True


CANCELLING_HANDLERS = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []


@plugin.on("server_start")
async def raises_cancelled(ctx):
    raise asyncio.CancelledError


@plugin.on("server_start")
async def after(ctx):
    LOG.append("after ran")
"""


def test_a_handler_that_raises_cancelled_error_fails_alone(enable, caplog):
    enable(demo=CANCELLING_HANDLERS)

    async def main():
        await plugins.emit("server_start")
        return "done"

    assert asyncio.run(main()) == "done"
    assert demo_log() == ["after ran"]
    assert any(
        "raises_cancelled ended in a cancellation" in r.getMessage() and r.exc_info
        for r in caplog.records
    )


# ---- round 3

LEFT_OF = re.compile(r"did not finish in the (\d\.\d+) s left of the (\d\.\d+) s event limit")


def test_a_handler_timeout_names_the_time_it_had_and_the_configured_limit(
    enable, event_limit, caplog
):
    code = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.on("server_stop")
async def first(ctx):
    await asyncio.sleep(0.15)


@plugin.on("server_stop")
async def second(ctx):
    await asyncio.sleep(30)
"""
    enable(demo=code)
    event_limit(0.2)
    asyncio.run(plugins.emit("server_stop"))
    (found,) = [
        LEFT_OF.search(r.getMessage()) for r in caplog.records if LEFT_OF.search(r.getMessage())
    ]
    left, limit = float(found.group(1)), float(found.group(2))
    assert limit == 0.2
    assert 0 < left < 0.2
    assert "second" in found.string


def test_a_handler_raised_cancelled_error_keeps_its_own_message_and_traceback(enable, caplog):
    code = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()


def raise_here():
    raise asyncio.CancelledError("origin-text")


@plugin.on("server_start")
async def starts(ctx):
    raise_here()
"""
    enable(demo=code)
    asyncio.run(plugins.emit("server_start"))
    (record,) = [r for r in caplog.records if "not given" in r.getMessage()]
    error = record.exc_info[1]
    assert error.args == ("origin-text",)
    assert "raise_here" in "".join(traceback.format_tb(record.exc_info[2]))


PILING = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.on("session_start")
async def started(ctx):
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        await asyncio.sleep(0.4)
"""


def test_stuck_handlers_piling_up_are_warned_about_once_while_they_last(
    enable, event_limit, caplog
):
    enable(demo=PILING)
    event_limit(0.05)

    async def session_start():
        await plugins.emit_session(
            "session_start", plugins.Conversation(lambda: None, plugins.Work())
        )

    def piled():
        return [r for r in caplog.records if "more than one" in r.getMessage()]

    async def main():
        await session_start()
        assert piled() == []
        await session_start()
        await session_start()
        assert len(piled()) == 1
        await asyncio.sleep(0.6)
        await session_start()
        assert len(piled()) == 1
        await session_start()
        assert len(piled()) == 2
        await asyncio.sleep(0.6)

    asyncio.run(main())
    assert piled()[0].levelno == logging.WARNING
    assert "demo" in piled()[0].getMessage() and "started" in piled()[0].getMessage()


STAGGERED = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
CLEANUP_S = [0.1, 0.1, 1.0]


@plugin.on("session_start")
async def started(ctx):
    long_or_short = CLEANUP_S.pop(0) if CLEANUP_S else 0.1
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        await asyncio.sleep(long_or_short)
"""


def test_the_pile_up_warning_is_rearmed_only_when_every_abandoned_instance_has_ended(
    enable, event_limit, caplog
):
    enable(demo=STAGGERED)
    event_limit(0.05)

    async def session_start():
        await plugins.emit_session(
            "session_start", plugins.Conversation(lambda: None, plugins.Work())
        )

    def piled():
        return [r for r in caplog.records if "more than one" in r.getMessage()]

    async def main():
        for _ in range(3):  # two end soon, one keeps running for a second
            await session_start()
        assert len(piled()) == 1
        await asyncio.sleep(0.4)  # the pile is down to the one long instance
        await session_start()  # another one joins it: the same pile, already warned about
        assert len(piled()) == 1
        await asyncio.sleep(1.2)  # now none is left
        await session_start()
        await session_start()
        assert len(piled()) == 2  # a new pile is a new warning
        await asyncio.sleep(0.3)

    asyncio.run(main())


CLEANING = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []


@plugin.tool("demo_clean", {"description": "d", "args": {}})
async def demo_clean(ctx):
    try:
        await asyncio.sleep(30)
    finally:
        await asyncio.sleep(0.01)
        LOG.append("cleaned")
"""


def test_server_stop_waits_for_an_abandoned_call_that_is_finishing_its_cleanup(enable, caplog):
    enable(demo=CLEANING)

    async def main():
        s = make_session()
        task = asyncio.ensure_future(tool_call(s, "demo_clean"))
        await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.wait({task})
        await plugins.emit("server_stop")
        await s.close()

    asyncio.run(main())
    assert demo_log() == ["cleaned"]
    assert not [r for r in caplog.records if "will not exit" in r.getMessage()]


def test_spawned_and_abandoned_stuck_tasks_are_reported_once_each_on_separate_lines(
    enable, event_limit, caplog
):
    code = (
        ABANDONER
        + """
STOP = []
KEEP = []


async def stubborn():
    while not STOP:
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            pass


@plugin.on("server_start")
async def started(ctx):
    KEEP.append(ctx.spawn(stubborn()))
"""
    )
    code = code.replace("await asyncio.sleep(0.5)", "await asyncio.sleep(1.5)")
    enable(demo=code)
    event_limit(0.2)

    async def main():
        await plugins.emit("server_start")
        s = make_session()
        await tool_call(s, "demo_stuck")
        await plugins.emit("server_stop")
        demo = sys.modules["nova_plugins.demo"]
        demo.STOP.append(1)
        for task in demo.KEEP + list(plugins.bounded.abandoned):
            task.cancel()
        await asyncio.sleep(0.05)
        await s.close()

    asyncio.run(main())
    lines = [r.getMessage() for r in caplog.records if "will not exit" in r.getMessage()]
    assert len(lines) == 2
    assert sum("spawned task" in line for line in lines) == 1
    assert sum("demo_stuck" in line for line in lines) == 1


def test_a_call_refused_because_the_earlier_one_runs_gets_its_own_answer(enable):
    enable(demo=ABANDONER)

    async def main():
        s = make_session()
        first = await tool_call(s, "demo_stuck")
        second = await tool_call(s, "demo_stuck")
        await s.close()
        return first, second

    first, second = asyncio.run(main())
    assert first == plugins.TIMED_OUT
    assert second == plugins.STILL_BUSY != plugins.TIMED_OUT
    assert "busy" in second["error"] and "try again later" in second["error"]


LATE_SAYER = """
import asyncio
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []


@plugin.tool("demo_late", {"description": "d", "args": {}}, timeout_s=0.05)
async def demo_late(ctx):
    try:
        await asyncio.sleep(30)
    except asyncio.CancelledError:
        await asyncio.sleep(0.3)
        LOG.append(await ctx.say_later("timer", {"timer": "late"}))


@plugin.on("session_end")
async def ended(ctx, transcript):
    LOG.append(("end", await ctx.say_later("timer", {"timer": "end"})))
"""


def test_an_abandoned_call_cannot_say_later_once_its_session_has_closed(enable, caplog):
    enable(demo=LATE_SAYER)

    async def main():
        a, b = make_session(), make_session()
        await tool_call(a, "demo_late")
        await a.close()
        await asyncio.sleep(0.4)
        queued = list(b.inq)
        await b.close()
        return queued

    assert asyncio.run(main()) == []
    assert demo_log() == [0]


def test_say_later_from_a_session_end_handler_still_reaches_other_live_sessions(enable):
    enable(demo=LATE_SAYER)

    async def main():
        a, b = make_session(), make_session()
        a._plugins_started = True
        await a.close()
        queued = list(b.inq)
        await b.close()
        return queued

    queued = asyncio.run(main())
    assert demo_log() == [("end", 1)]
    assert queued == [("async", "timer", {"timer": "end"})]


# ---- plan 3b task 4: what a prompt fact and a session handler can see

STATE_FACT = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.prompt_fact
def state(ctx):
    return f"  resets={ctx.resets} summarised={ctx.summarised} name={ctx.name}\\n\\n  "
"""


@pytest.fixture
def started_session(monkeypatch):
    """Lets a scenario call `s.start()` and `s.close()` without starting engines."""
    monkeypatch.setattr(cascade.Session, "start", quiet)


def test_a_prompt_fact_sees_the_state_the_sessions_own_reset_and_summary_leave(enable):
    """The prompt is rebuilt by the real `_do_summarise` and `_do_reset`; the fact's text is read
    back from it."""
    enable(demo=STATE_FACT)

    def seen(s) -> str:
        return re.search(r"resets=\d+ summarised=\w+", s.system).group(0)

    async def scenario(s):
        states = [seen(s)]
        s.hist = ["User: hello", "Assistant: hi", "User: more", "Assistant: yes"]
        s._summ_ready = ("earlier talk", 2)
        s._do_summarise()
        states.append(seen(s))
        s.reset_due = ""
        s._do_reset()
        states.append(seen(s))
        return states

    fresh, summarised, reset_after_summary = run_in_session(scenario)

    assert fresh == "resets=0 summarised=False"
    assert summarised == "resets=0 summarised=True"
    assert reset_after_summary == "resets=1 summarised=False"


def test_a_prompt_fact_sees_a_reset_without_a_summary(enable):
    enable(demo=STATE_FACT)

    async def scenario(s):
        s.reset_due = ""
        s._do_reset()
        return s.system

    assert "resets=1 summarised=False" in run_in_session(scenario)


def test_a_fact_is_stripped_at_its_ends_and_kept_otherwise_as_written(enable):
    enable(
        demo=STATE_FACT.replace(
            'f"  resets={ctx.resets} summarised={ctx.summarised} name={ctx.name}\\n\\n  "',
            '"\\n One.\\n\\n  Two   three. \\n"',
        )
    )

    assert plugins.prompt_facts(resets=0, summarised=False) == ([], ["One.\n\n  Two   three."])


LONG_FACT = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.prompt_fact
def long_one(ctx):
    return "  " + "x" * 46 + "  "


@plugin.prompt_fact
def exact(ctx):
    return "y" * 45
"""
SHORT_FACT = STATE_FACT.replace('f"  resets', 'f"short resets')


def test_a_fact_over_the_size_cap_is_left_out_and_logged_once_per_plugin(
    enable, monkeypatch, caplog
):
    monkeypatch.setattr(config, "CFG", dataclasses.replace(config.CFG, plugin_fact_max_chars=45))
    enable(big=LONG_FACT, small=SHORT_FACT)

    first = plugins.prompt_facts(resets=0, summarised=False)
    second = plugins.prompt_facts(resets=0, summarised=False)

    assert first == second == ([], ["y" * 45, "short resets=0 summarised=False name=small"])
    messages = [r.getMessage() for r in caplog.records if r.name.endswith(".big")]
    assert len(messages) == 1
    assert "45" in messages[0] and "long_one" in messages[0] and "x" * 5 not in messages[0]
    assert not [r for r in caplog.records if r.name.endswith(".small")]


SESSION_SEES = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
LOG = []
CTX = []


@plugin.tool("demo_peek", {"description": "d", "args": {}})
async def peek(ctx):
    CTX.append(ctx)
    return {"id": ctx.session_id, "last": ctx.transcript(3), "all": ctx.transcript(100)}


@plugin.on("session_end")
def ended(ctx, transcript):
    LOG.append(
        (ctx.session_id, ctx.transcript(3), ctx.transcript(0), ctx.transcript(-1),
         ctx.transcript(100), transcript)
    )
    CTX.append(ctx)
"""


def test_a_tool_and_a_session_handler_read_the_session_id_and_the_last_lines(
    enable, started_session
):
    enable(demo=SESSION_SEES)

    async def scenario(s):
        await s.start()
        s.hist = ["a", "b", "c", "d"]
        s.conv_summary = "earlier talk"
        before = await s._run_tool(reply(), "demo_peek", {})
        s.hist.append("e")  # the tool's answer is a copy: the history is not shared
        before["last"].append("zz")
        after = await s._run_tool(reply(), "demo_peek", {})
        await s.close()
        return before, after

    before, after = run_in_session(scenario)

    assert before["id"] == after["id"] == "session"
    assert before["last"] == ["b", "c", "d", "zz"]
    assert after["last"] == ["c", "d", "e"]
    log = sys.modules["nova_plugins.demo"].LOG
    assert log[0][:4] == ("session", ["c", "d", "e"], [], [])


def test_the_transcript_is_the_history_without_the_summary_line(enable, started_session):
    enable(demo=SESSION_SEES)

    async def scenario(s):
        await s.start()
        s.hist = ["a", "b", "c", "d"]
        s.conv_summary = "earlier talk"
        peeked = await s._run_tool(reply(), "demo_peek", {})
        await s.close()
        return peeked

    peeked = run_in_session(scenario)

    assert peeked["all"] == ["a", "b", "c", "d"]
    *_, everything, given = sys.modules["nova_plugins.demo"].LOG[0]
    assert everything == ["a", "b", "c", "d"]
    # core's own `session_end` argument does carry the summary line, so the two differ
    assert given[1:] == everything and "earlier talk" in given[0]


def test_a_sleep_leaves_the_transcript_and_clears_the_conversation_state(enable):
    from speakrail.harness.wake import WakeGate

    enable(demo=SESSION_SEES)

    async def scenario(s):
        s.hist = ["a", "b"]
        s.plugin_conversation.state("demo")["k"] = 1
        gate = WakeGate(s)
        gate.awake = True
        gate._sleep("test")
        return await s._run_tool(reply(), "demo_peek", {}), s.plugin_conversation.state("demo")

    peeked, state = run_in_session(scenario)

    assert peeked["all"] == ["a", "b"]
    assert state == {}


def test_a_kept_context_does_not_keep_the_session_alive(enable, started_session):
    enable(demo=SESSION_SEES)

    async def main():
        s = make_session()
        await s.start()
        s.hist = ["a", "b"]
        await s._run_tool(reply(), "demo_peek", {})
        kept = sys.modules["nova_plugins.demo"].CTX[0]
        await s.close()
        return weakref.ref(s), kept

    ref, kept = asyncio.run(main())
    gc.collect()

    assert ref() is None
    assert kept.transcript(3) == []


def test_the_session_id_is_the_name_of_the_log_folder(enable, tmp_path):
    enable(demo=SESSION_SEES)

    async def main():
        s = ms.MicroSession(
            cascade.Cfg(search="searxng"),
            Hub(),
            lambda event: None,
            log_dir=str(tmp_path / "2026-11-23_run"),
            mcfg=ms.MicroCfg(bias={}),
        )
        s.llm.warm = quiet
        s.http = SimpleNamespace(close=quiet)
        try:
            return await s._run_tool(reply(), "demo_peek", {})
        finally:
            await s.close()

    assert asyncio.run(main())["id"] == "2026-11-23_run"


def test_the_transcript_is_the_new_history_after_a_reset(enable):
    enable(demo=SESSION_SEES)

    async def scenario(s):
        s.hist = ["old1", "old2"]
        s.reset_due = ""
        s._do_reset()
        s.hist = ["new1"]
        return await s._run_tool(reply(), "demo_peek", {})

    assert run_in_session(scenario)["last"] == ["new1"]


def test_the_transcript_is_empty_once_the_session_has_closed(enable, started_session):
    enable(demo=SESSION_SEES)

    async def scenario(s):
        await s.start()
        s.hist = ["a", "b"]
        await s._run_tool(reply(), "demo_peek", {})
        tool_ctx = sys.modules["nova_plugins.demo"].CTX[0]
        live = tool_ctx.transcript(3)
        await s.close()
        return live, tool_ctx.transcript(3)

    live, closed = run_in_session(scenario)

    assert live == ["a", "b"]
    assert closed == []
    # session_end ran before the Work ended: its handler saw the lines (see the test above).
    assert sys.modules["nova_plugins.demo"].LOG[0][1] == ["a", "b"]  # as the handler read it


# ------------------------------------------------------------------ the agent slot: the hand-off
AGENT_PLUGIN = """
import asyncio

from speakrail.plugin_api import Plugin

plugin = Plugin()
JOBS, FORGOT, FORGET_RAISES = [], [], []
ARGS = {"task": "string", "context?": "string"}


class Agent:
    tool = "__TOOL__"
    spec = {"description": "Hand {name} a task.", "args": ARGS}
    fact = "{name} can hand tasks to an agent."
    limit_s = 1

    async def run(self, job):
        JOBS.append(job)
        if job.task == "hang":
            await asyncio.sleep(30)
        if job.task == "boom":
            raise RuntimeError("zz_marked_value")
        if job.task == "junk":
            return {"answer": 5, "extra": "zz_marked_value"}
        job.show("working on it")
        return {"answer": "did " + job.task}

    def forget(self, key):
        FORGOT.append(key)
        if FORGET_RAISES:
            raise RuntimeError("zz_marked_value")


@plugin.provides("agent")
def agent(ctx):
    return Agent()
"""
AGENT_FACT = "Assistant can hand tasks to an agent."
CLAUDE_FACT = (
    "You can ask Claude, an AI agent that works on the user's computer but thinks with a hosted "
    "model in the cloud, questions or hand it tasks."
)
FRONTIER_FACT = "For hard questions you can ask a bigger, smarter model."


def agent_module():
    return sys.modules["nova_plugins.agent"]


@pytest.fixture
def agent(enable, monkeypatch):
    """agent(tool, **more) enables the in-test agent provider (and more plugins) with core's
    names reserved; hand-offs run on a registry of their own, its margin short."""
    from speakrail.harness import core_tools, handoffs
    from speakrail.plugins import tasks

    monkeypatch.setattr(handoffs, "_registry", tasks.TaskRegistry(margin_s=0.5))
    monkeypatch.setattr(config, "CFG", dataclasses.replace(config.CFG, assistant_name="Assistant"))

    def go(tool: str = "claude_code", **more: str) -> None:
        code = AGENT_PLUGIN.replace("__TOOL__", tool)
        enable(reserved=core_tools.CORE_TOOL_NAMES, agent=code, **more)

    yield go
    asyncio.run(handoffs.stop_task_registry())


def in_agent_session(scenario, send=lambda event: None, **fields):
    """Run `scenario(session)` on a fresh session with these MicroCfg fields, and close it."""

    async def main():
        s = ms.MicroSession(
            cascade.Cfg(search="searxng"), Hub(), send, mcfg=ms.MicroCfg(bias={}, **fields)
        )
        s.llm.warm = quiet
        s.http = SimpleNamespace(close=quiet)
        try:
            return await scenario(s)
        finally:
            await s.close()

    return asyncio.run(main())


def facts_of(s: ms.MicroSession) -> str:
    """The session's own facts as the system prompt numbers them, from 4."""
    return s._extra_facts(4)


async def until(check, wait_s: float = 3.0) -> None:
    deadline = time.monotonic() + wait_s
    while not check() and time.monotonic() < deadline:
        await asyncio.sleep(0.02)


def test_a_trusted_session_declares_the_agents_tool_where_the_hand_off_was(agent, monkeypatch):
    agent("claude_code")
    # something must answer ask_frontier for it to be declared: a stand-in fills the slot
    stand_in = SimpleNamespace(limit_s=60.0)
    monkeypatch.setitem(plugins.current().built_slots, "frontier", stand_in)

    def look(s):
        names = declared(s)
        spec = next(d for d in s.decls if d["function"]["name"] == "claude_code")
        return asyncio.sleep(0, (names[names.index("reset_chat") :], spec, facts_of(s)))

    names, spec, facts = in_agent_session(look, trusted=True, frontier=True)
    assert names == ["reset_chat", "claude_code", "ask_frontier", "task_status", "cancel_task"]
    args = {"task": "string", "context?": "string"}
    described = {"description": "Hand Assistant a task.", "args": args}
    assert spec == protocol.tool_declaration("claude_code", described)
    reset_fact = "You can wipe this chat and start over when the user asks."
    assert facts.startswith(f" 4. {reset_fact} 5. {AGENT_FACT} 6. {FRONTIER_FACT}")


def test_an_untrusted_session_never_declares_the_hand_off(agent):
    agent("claude_code")

    async def look(s):
        names = ("claude_code", "task_status", "cancel_task")
        calls = [await s._run_tool(reply(), n, {"task": "x", "task_id": "c1"}) for n in names]
        return declared(s), facts_of(s), calls

    names, facts, calls = in_agent_session(look, trusted=False)
    assert not {"claude_code", "task_status", "cancel_task"} & set(names)
    assert AGENT_FACT not in facts
    assert calls == [{"status": "unavailable"}] * 3
    assert agent_module().JOBS == []


def test_a_session_built_without_settings_is_untrusted(agent):
    """the default a forgotten setting falls back to never declares the hand-off"""
    assert not ms.MicroCfg().trusted
    agent("claude_code")

    async def main():
        s = ms.MicroSession(cascade.Cfg(search="searxng"), Hub(), lambda event: None, mcfg=None)
        s.llm.warm = quiet
        s.http = SimpleNamespace(close=quiet)
        try:
            called = await s._run_tool(reply(), "claude_code", {"task": "x"})
            return declared(s), facts_of(s), called
        finally:
            await s.close()

    names, facts, called = asyncio.run(main())
    assert not {"claude_code", "task_status", "cancel_task"} & set(names)
    assert AGENT_FACT not in facts
    assert called == {"status": "unavailable"}
    assert agent_module().JOBS == []


def server_args(monkeypatch):
    """The ARGS the server's session code reads, the hand-off flag off: only the slot offers it."""
    fields = {
        "mt_url": "http://127.0.0.1:8001/v1/completions",
        "undo_words": 2,
        "persona": "nova",
        "persona_default": "nova",
        "no_interject": False,
        "notes": False,
        "no_phrase_cache": True,
        "safety_yield_s": 1.5,
        "claude": False,
        "claude_model": "",
        "claude_mode": "auto",
        "claude_cwd": "~",
        "frontier": False,
        "barge": "1",
        "voice": "v",
        "silence_ms": 1000,
        "search": "searxng",
        "sessions_dir": None,
    }
    monkeypatch.setattr(server, "ARGS", SimpleNamespace(**fields))
    monkeypatch.setattr(server, "HUB", Hub())


def test_only_the_access_key_makes_a_server_session_trusted(agent, monkeypatch):
    agent("claude_code")
    server_args(monkeypatch)
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")

    async def built(q):
        # as the server's websocket handler builds a page session
        cfg = server.session_cfg(q)
        s = ms.MicroSession(cfg, Hub(), lambda event: None, mcfg=server.micro_cfg(q, cfg))
        try:
            return s.m.trusted, "claude_code" in declared(s)
        finally:
            await s.close()

    seen = [asyncio.run(built(q)) for q in ({}, {"ck": "wrong"}, {"ck": "right-key"})]
    assert seen == [(False, False), (False, False), (True, True)]


def told_key_needed(q) -> tuple[bool, bool]:
    """(the session's facts hold the 'key needed' sentence, its tools hold the hand-off)"""
    from speakrail.harness import handoffs

    async def go():
        cfg = server.session_cfg(q)
        s = ms.MicroSession(cfg, Hub(), lambda event: None, mcfg=server.micro_cfg(q, cfg))
        try:
            return handoffs.KEY_NEEDED_FACT in facts_of(s), "claude_code" in declared(s)
        finally:
            await s.close()

    return asyncio.run(go())


def test_an_untrusted_session_is_told_why_the_agent_is_off(agent, monkeypatch):
    server_args(monkeypatch)
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")
    agent("claude_code")
    assert told_key_needed({}) == (True, False)  # told, and still no tool
    assert told_key_needed({"ck": "wrong"}) == (True, False)
    assert told_key_needed({"ck": "right-key"}) == (False, True)  # trusted: the agent's own fact


def test_with_no_agent_provider_nothing_is_said_about_a_key(enable, monkeypatch):
    from speakrail.harness import core_tools

    server_args(monkeypatch)
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")
    enable(reserved=core_tools.CORE_TOOL_NAMES)
    assert told_key_needed({}) == (False, False)
    assert told_key_needed({"ck": "right-key"}) == (False, False)


def test_a_page_session_whose_start_fails_is_closed_and_leaves_no_owner_behind(agent, monkeypatch):
    """the websocket handler's failed start: the registry and the async results forget it"""
    from speakrail.harness import async_results, cascade, handoffs

    agent("claude_code")
    server_args(monkeypatch)
    monkeypatch.setattr(server.ARGS, "stub", False, raising=False)
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")
    monkeypatch.setattr(async_results, "_subs", [])

    async def no_asr(self):
        raise ConnectionError("asr down")

    monkeypatch.setattr(cascade.Session, "start", no_asr)

    class Ws:
        closed = False

        async def close(self):
            self.closed = True

    async def go():
        ws, sent = Ws(), []
        wtask = asyncio.ensure_future(asyncio.sleep(0))
        await server.serve_ws(ws, {"ck": "right-key"}, sent.append, wtask)
        registry = handoffs.task_registry()
        errors = [e["where"] for e in sent if e and e.get("type") == "error"]
        return ws.closed, errors, registry._deliver, async_results._subs

    assert asyncio.run(go()) == (True, ["asr connect"], {}, [])


@pytest.mark.parametrize("ck", ["\udcff", "right-key\udcff", "\ud800"])
def test_a_key_that_is_not_valid_utf8_builds_an_untrusted_page_session(monkeypatch, ck):
    """the websocket's query reaches check_key as text that may hold lone surrogates"""
    server_args(monkeypatch)
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")
    page = server.micro_cfg({"ck": ck}, SimpleNamespace(silence_ms=1000))
    assert (page.trusted, page.adopt_tasks) == (False, False)


def test_an_api_session_never_declares_the_hand_off(agent, monkeypatch):
    from speakrail.harness import access

    agent("claude_code")
    server_args(monkeypatch)
    monkeypatch.setattr(
        access, "check_key", lambda given, request=None: True
    )  # even if a key had passed

    async def built(default_tools):
        s = server.make_live_session(lambda event: None, default_tools=default_tools)
        try:
            return s.m.trusted, "claude_code" in declared(s), AGENT_FACT in facts_of(s)
        finally:
            await s.close()

    assert [asyncio.run(built(d)) for d in (True, False)] == [(False, False, False)] * 2


def test_the_slot_gives_the_one_hand_off_under_its_tool_name(agent):
    """before Task 10 core had a hand-off of its own as well (--claude with delegate = hermes),
    which the slot won over; now the slot is the only one"""
    agent("claude_code")

    async def look(s):
        result = await s._run_tool(reply(), "claude_code", {"task": "tidy up"})
        await until(lambda: agent_module().JOBS)
        return declared(s).count("claude_code"), facts_of(s), result

    count, facts, result = in_agent_session(look, trusted=True)
    assert count == 1
    assert AGENT_FACT in facts and CLAUDE_FACT not in facts
    assert result == {"task_id": "c1"}
    assert [job.task for job in agent_module().JOBS] == ["tidy up"]


def test_without_the_slot_a_trusted_session_has_no_hand_off(enable):
    """core's old path is gone: no setting of core's gives a hand-off any more (before Task 10:
    --claude with delegate = hermes declared one through core's Hermes runner)"""

    def look(s):
        return asyncio.sleep(0, (declared(s), facts_of(s)))

    names, facts = in_agent_session(look, trusted=True)
    assert names.count("claude_code") == 0 and CLAUDE_FACT not in facts


SAME_NAME_TOOL = ONE_TOOL.format(name="helper_agent").replace("helper_agent_tool", "helper_agent")


def test_a_plugin_tool_with_the_agents_name_leaves_the_hand_off_out_with_one_log_line(
    agent, caplog
):
    agent("helper_agent", other=SAME_NAME_TOOL)
    caplog.set_level(logging.INFO)

    def look(s):
        return asyncio.sleep(0, (declared(s), facts_of(s)))

    names, facts = in_agent_session(look, trusted=True)
    assert names.count("helper_agent") == 1
    assert not {"task_status", "cancel_task"} & set(names)
    assert AGENT_FACT not in facts
    lines = [r.getMessage() for r in caplog.records if "hand-off" in r.getMessage()]
    assert lines == [
        "plugin 'agent' answers the hand-off under a plugin tool's name: the hand-off is left out"
    ]


def test_reset_forgets_the_conversation_and_close_the_session(agent):
    agent("claude_code")

    async def scenario(s):
        s.reset_due = ""
        s._do_reset()
        await s.close()
        return s.session_key

    key = in_agent_session(scenario, trusted=True)
    assert agent_module().FORGOT[:2] == [f"{key}#0", key]


def test_a_forget_that_raises_is_logged_by_type_and_the_session_goes_on(agent, caplog):
    agent("claude_code")
    agent_module().FORGET_RAISES.append(True)
    caplog.set_level(logging.INFO)

    async def scenario(s):
        s.reset_due = ""
        s._do_reset()
        await s.close()
        return s.closed

    assert in_agent_session(scenario, trusted=True) is True
    assert "zz_marked_value" not in caplog.text
    assert [r.getMessage() for r in caplog.records if "forget" in r.getMessage()] == [
        "plugin 'agent': the agent's forget raised RuntimeError"
    ] * 2


def handed_off(task: str, wait_s: float, tool: str = "claude_code") -> tuple[list, list]:
    """Hand `task` to the in-test agent: what reaches the model, and the tool events sent."""
    sent = []

    async def scenario(s):
        started = await s._run_tool(reply(), tool, {"task": task})
        assert started == {"task_id": "c1"}
        await until(lambda: s.inq, wait_s)
        return list(s.inq)

    queued = in_agent_session(scenario, send=sent.append, trusted=True)
    return queued, [e["result"] for e in sent if e.get("type") == "tool" and e["turn"] is None]


@pytest.mark.parametrize(
    "task,answer",
    [
        ("tidy up", {"task_id": "c1", "answer": "did tidy up"}),
        ("boom", {"task_id": "c1", "error": "failed"}),
        ("junk", {"task_id": "c1", "error": "returned no usable answer"}),
        ("hang", {"task_id": "c1", "error": "timed out"}),
    ],
    ids=["answer", "raises", "junk", "hangs"],
)
def test_a_providers_run_gets_the_registrys_fixed_answers(agent, task, answer):
    from speakrail.harness import handoff_jobs

    agent("claude_code")
    # a hang ends at limit_s 1 + margin 0.5; 2 s more for a slow machine
    queued, delivered = handed_off(task, wait_s=3.5)
    assert queued == [("async", "claude_code", answer)]
    assert delivered == [answer]
    (job,) = agent_module().JOBS
    assert (job.task, job.task_id, job.label) == (task, "c1", task)
    assert job.instructions == handoff_jobs.HANDOFF_INSTRUCTIONS


def test_a_provider_under_another_tool_name_gets_its_answer(agent):
    """the slot allows any tool name: the call and the delivery follow it"""
    agent("helper_agent")
    answer = {"task_id": "c1", "answer": "did tidy up"}
    queued, delivered = handed_off("tidy up", wait_s=3.5, tool="helper_agent")
    assert queued == [("async", "helper_agent", answer)]
    assert delivered == [answer]
    (job,) = agent_module().JOBS
    assert (job.task, job.task_id) == ("tidy up", "c1")

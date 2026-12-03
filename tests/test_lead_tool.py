"""The lead tool: one plugin tool declared first in the block, in core's own web_search's place,
with a spec that may depend on the session; and its call recorded as the turn's search (the
fields, counters, events and log line core keeps for web_search)."""

import asyncio
import contextlib
import dataclasses
import json
import logging
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import plugins, verify
from speakrail.harness import cascade, handoffs
from speakrail.harness import protocol as P
from speakrail.harness import session as ms
from speakrail.plugin_api import Plugin, PluginError

# A lead tool whose spec is a callable that names the hand-off when the session has one.
LOOK_UP = """
import asyncio

from speakrail.plugin_api import Plugin

plugin = Plugin()
SEEN = []  # each SpecContext the spec was given
CALLS = []
SO_FAR = []  # what ctx.turn_results gave each call
STARTED = []  # ctx.tasks.turn_started before and after each dig
BEHAVE = {
    "raise": False,
    "bad": False,
    "first": None,
    "found": None,
    "dig": False,
    "gate": None,
    "fail": None,
}


def spec(sc):
    SEEN.append(sc)
    if BEHAVE["raise"]:
        raise RuntimeError("/private/place")
    if BEHAVE["bad"] and sc.handoff:  # valid at load (no hand-off), not in a session with one
        return {"description": "Look it up.", "args": {"q": "string"}}
    hint = f" To dig deeper, use {sc.handoff}." if sc.handoff else ""
    return {"description": "Look it up on the web for {name}." + hint, "args": {"query": "string"}}


@plugin.prompt_fact(lead=True)
def lead_fact(ctx):
    return "You can look things up on the web."


@plugin.tool("look_up", spec, lead=True)
async def look_up(ctx, query=""):
    CALLS.append({"query": query, "turn": ctx.turn})
    SO_FAR.append(ctx.turn_results)
    if BEHAVE["gate"] is not None:
        await BEHAVE["gate"].wait()
        CALLS.append({"after": ctx.turn})
    for said in (BEHAVE["first"], BEHAVE["found"]):  # an earlier found(), then the one that counts
        if said is not None:
            results, flags = said
            ctx.found(results, **flags)
    if BEHAVE["fail"] == "raise":
        raise RuntimeError("the search broke")
    if BEHAVE["fail"] == "hang":
        await asyncio.Event().wait()  # until the runtime's timeout gives up on it
    out = {"results": [], "query": query}
    if BEHAVE["dig"]:
        STARTED.append(ctx.tasks.turn_started)
        out["dig"] = await ctx.tasks.start_handoff("Research this: " + query)
        STARTED.append(ctx.tasks.turn_started)
    return out
"""

# A later claim on the lead whose spec callable fails in a session: left out of the band there.
THIRD = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
CALLS = []
BEHAVE = {"raise": False}


def spec(sc):
    if BEHAVE["raise"]:
        raise RuntimeError("no spec today")
    return {"description": "Dig it up.", "args": {"query": "string"}}


@plugin.tool("dig_up", spec, lead=True)
async def dig_up(ctx, query=""):
    CALLS.append(query)
    return {"dug": True}
"""

# A second claim on the lead, and a plain tool that calls found.
SECOND = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


@plugin.tool("find_out", {"description": "Find it out.", "args": {"query": "string"}}, lead=True)
async def find_out(ctx, query=""):
    return {"ok": True}


SAVED = []


@plugin.tool("save_it", {"description": "Save it.", "args": {"text": "string"}}, stateful=True)
async def save_it(ctx, text=""):
    SAVED.append(ctx.turn)
    return {"saved": True}


NOTED = []  # what ctx.turn_results gave note_it


@plugin.tool("note_it", {"description": "Note it.", "args": {"text": "string"}})
async def note_it(ctx, text=""):
    NOTED.append(ctx.turn_results)
    ctx.found([{"title": "t", "snippet": "s", "url": "u"}])
    return {"ok": True}
"""

AGENT = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Agent:
    tool = "claude_code"
    spec = {"description": "Hand a task off.", "args": {"task": "string", "context": "string"}}
    fact = "You can hand tasks off."
    limit_s = 60

    async def run(self, job):
        return {"answer": "done"}

    def forget(self, key):
        pass


@plugin.provides("agent")
def agent(ctx):
    return Agent()
"""


ROOT = Path(__file__).resolve().parent.parent
APP_JS = ROOT / "nova_core" / "src" / "speakrail" / "harness" / "web" / "app.js"
VERIFY = ROOT / "nova_core" / "src" / "speakrail" / "verify.py"
WAIT_S = 5.0  # how long a test waits for what must happen


def write_plugin(root: Path, name: str, code: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(
        f'name = "{name}"\ndescription = "d"\nversion = "1"\ncontacts = []\n'
        "hosted_model = false\nsecrets = []\npython_requires = []\n[config]\n",
        encoding="utf-8",
    )
    (folder / "plugin.py").write_text(code, encoding="utf-8")


def module(name: str):
    return sys.modules[f"{plugins.NAMESPACE}.{name}"]


@pytest.fixture
def load(tmp_path, monkeypatch, cfg):
    """load(*names): those test plugins, in that order, as the active registry"""
    cfg(assistant_name="Juniper")
    root = tmp_path / "plugins"
    written = {"look_up": LOOK_UP, "second": SECOND, "agent_stub": AGENT, "third": THIRD}
    for name, code in written.items():
        write_plugin(root, name, code)
    monkeypatch.setattr(handoffs, "_registry", None)

    def made(*names, root=root):
        registry = plugins.load(
            [root],
            {name: {"enabled": True} for name in names},
            reserved_tools=set(),
            context=plugins.app_context,
        )
        plugins.activate(registry)
        return registry

    yield made
    plugins.activate(plugins.Registry())


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


@pytest.fixture
def blocks(monkeypatch):
    """every tool block a session started with, in order"""
    seen = []
    start = P.Context.start

    def started(self, system, tools):
        seen.append(tools)
        return start(self, system, tools)

    monkeypatch.setattr(P.Context, "start", started)
    return seen


def in_session(scenario=None, *, backend="searxng", **mcfg):
    """`scenario(session)` on a fresh session (its events in `session.sent`), which is then
    closed with the registry stopped; the session"""

    async def go():
        sent = []
        m = ms.MicroCfg(bias={}, **mcfg)
        s = ms.MicroSession(cascade.Cfg(search=backend), Hub(), sent.append, mcfg=m)
        s.sent = sent
        s.llm.warm = quiet
        s.http = SimpleNamespace(close=quiet)
        try:
            if scenario is not None:
                await scenario(s)
        finally:
            await s.close()
            await handoffs.stop_task_registry()
        return s

    return asyncio.run(go())


def names(tools) -> list[str]:
    return [d["function"]["name"] for d in tools]


def reply(turn=7) -> SimpleNamespace:
    return SimpleNamespace(turn=cascade.Turn(id=turn), held=False)


def call(name, args, R=None):
    """a scenario: the model calls `name` with `args` in reply `R`; R gets the result"""
    R = R or reply()

    async def scenario(s):
        R.result = await s._run_tool(R, name, args)

    return R, scenario


# ---------------------------------------------------------------- declaration


def test_lead_tool_replaces_core_search_at_the_head(load, blocks):
    load()
    in_session()
    load("look_up")
    in_session()
    without, with_lead = blocks
    # core has no search of its own since web search became a plugin (3c-b Task 5)
    assert "web_search" not in names(without) + names(with_lead)
    assert names(with_lead)[0] == "look_up"
    assert json.dumps(with_lead[1:]) == json.dumps(without)
    assert with_lead[0] == P.tool_declaration(
        "look_up",
        {"description": "Look it up on the web for Juniper.", "args": {"query": "string"}},
    )


def test_lead_spec_callable_sees_the_handoff(load, blocks):
    load("agent_stub", "look_up")
    seen = module("look_up").SEEN
    seen.clear()
    in_session(trusted=True)
    assert (seen[-1].handoff, seen[-1].assistant_name) == ("claude_code", "Juniper")
    description = blocks[-1][0]["function"]["description"]
    assert description == "Look it up on the web for Juniper. To dig deeper, use claude_code."
    in_session(trusted=False)
    assert seen[-1].handoff is None and len(seen) == 2


def test_lead_spec_callable_that_raises_leaves_the_tool_out_and_logs_once(load, blocks, caplog):
    load()
    in_session()
    load("look_up")
    module("look_up").BEHAVE["raise"] = True
    with caplog.at_level(logging.WARNING):
        in_session()
        in_session()
    without, *left_out = blocks
    assert [json.dumps(b) for b in left_out] == [json.dumps(without)] * 2
    said = [r.getMessage() for r in caplog.records if "look_up" in r.getMessage()]
    assert said == [
        "plugin look_up: the spec of tool 'look_up' failed (RuntimeError): left out of the session"
    ]
    assert "/private/place" not in caplog.text


def test_lead_spec_invalid_with_a_handoff_leaves_the_tool_out_and_logs_once(load, blocks, caplog):
    """a spec callable valid at load (handoff=None) but not with the session's hand-off is left
    out of that session, so the head keeps its trained {"query"} shape (3c-b Task 3 review M1)"""
    load("agent_stub")
    in_session(trusted=True)
    load("agent_stub", "look_up")
    module("look_up").BEHAVE["bad"] = True
    with caplog.at_level(logging.WARNING):
        in_session(trusted=True)
        in_session(trusted=True)
        in_session(trusted=False)
    without, *left_out, untrusted = blocks
    assert [json.dumps(b) for b in left_out] == [json.dumps(without)] * 2
    assert names(untrusted)[0] == "look_up"
    said = [r.getMessage() for r in caplog.records if "look_up" in r.getMessage()]
    assert said == [
        "plugin look_up: the spec of tool 'look_up' is not valid (lead tool 'look_up' must declare"
        " exactly args {'query': 'string'}): left out of the session"
    ]


@pytest.mark.parametrize(
    "setting",
    [{"raise": True}, {"backend": "off"}, {"mcfg": {"search": False}}],
    ids=["spec-left-out", "page-search-off", "profile-search-off"],
)
def test_an_undeclared_lead_tool_called_by_name_is_refused(load, setting):
    """a lead tool not in the session's block is refused when the model calls it by name, as any
    undeclared tool is, and nothing is recorded (3c-b Task 3 review M4)"""
    load("look_up")
    module("look_up").BEHAVE["raise"] = setting.get("raise", False)
    R, scenario = call("look_up", {"query": "tides"})
    s = in_session(scenario, backend=setting.get("backend", "searxng"), **setting.get("mcfg", {}))
    assert R.result == {"status": "unavailable"} and module("look_up").CALLS == []
    assert s.counters["searches"] == 0 and s.lead_tool is None
    assert [e for e in s.sent if e.get("type") in ("search", "search_done", "tool")] == []


@pytest.mark.parametrize("fails", [False, True], ids=["declared", "spec-fails"])
def test_a_later_lead_claim_left_out_by_its_spec_is_not_callable_by_name(load, blocks, fails):
    """a later lead claim sits in the band; when its spec callable fails in a session it is left
    out of that session's block, and a call of it by name is refused as any undeclared tool's
    (3c-b Task 4 review: the M4 gap)"""
    load("look_up", "third")
    module("third").BEHAVE["raise"] = fails
    R, scenario = call("dig_up", {"query": "tides"})
    in_session(scenario)
    assert ("dig_up" in names(blocks[0])) is not fails
    if fails:
        assert R.result == {"status": "unavailable"} and module("third").CALLS == []
    else:
        assert R.result == {"dug": True} and module("third").CALLS == ["tides"]


def test_second_lead_claim_goes_to_the_band(load, blocks):
    registry = load("look_up", "second")
    in_session()
    listed = names(blocks[0])
    assert listed[0] == "look_up"
    band = listed.index("find_out")
    assert listed[band : band + 3] == ["find_out", "save_it", "note_it"]
    assert listed[1:band] == list(ms.BUILTIN_TOOLS)
    (status,) = [s for s in registry.statuses if s.name == "second"]
    assert (status.state, status.note) == (
        "on",
        "tool 'find_out' claims the lead, which plugin 'look_up' holds: it is declared with the "
        "other plugin tools",
    )
    R, scenario = call("find_out", {"query": "tides"})
    in_session(scenario)
    assert R.result == {"ok": True} and R.turn.search_query is None


@pytest.mark.parametrize(
    "spec",
    [
        "{'description': 'd', 'args': {'q': 'string'}}",
        "{'description': 'd', 'args': {'query': 'string', 'n?': 'number'}}",
        "{'description': 'd'}",
        "{'description': 'd', 'args': {'query': 'string'}, 'parameters': {}}",
        "lambda sc: {'description': 'd', 'args': {'q': 'string'}}",
        "lambda sc: ['not', 'a', 'spec']",
    ],
    ids=["other-arg", "extra-arg", "no-args", "parameters", "callable-other-arg", "callable-list"],
)
def test_lead_tool_needs_a_query_argument(load, tmp_path, spec):
    code = (
        "from speakrail.plugin_api import Plugin\nplugin = Plugin()\n"
        f"@plugin.tool('ask_it', {spec}, lead=True)\n"
        "async def ask_it(ctx, query='', q='', n=0):\n    return {}\n"
    )
    write_plugin(tmp_path / "other", "ask_it", code)
    registry = load("ask_it", root=tmp_path / "other")
    (status,) = registry.statuses
    assert (status.state, status.reason) == (
        "skipped",
        "lead tool 'ask_it' must declare exactly args {'query': 'string'}",
    )


def test_a_lead_spec_callable_that_raises_at_load_skips_the_plugin(load, tmp_path):
    code = (
        "from speakrail.plugin_api import Plugin\nplugin = Plugin()\n"
        "def spec(sc):\n    raise KeyError('/private/place')\n"
        "@plugin.tool('ask_it', spec, lead=True)\n"
        "async def ask_it(ctx, query=''):\n    return {}\n"
    )
    write_plugin(tmp_path / "other", "ask_it", code)
    (status,) = load("ask_it", root=tmp_path / "other").statuses
    assert (status.state, status.reason) == (
        "skipped",
        "the spec of lead tool 'ask_it' failed at load (KeyError)",
    )


def test_only_a_lead_tool_may_have_a_spec_callable():
    with pytest.raises(PluginError, match="tool 'x': a spec callable needs lead=True"):
        Plugin().tool("x", lambda sc: {"description": "d", "args": {"query": "string"}})


def test_a_lead_tool_function_must_take_query():
    with pytest.raises(PluginError, match="declares argument 'query' but its function lacks it"):

        @Plugin().tool("x", lambda sc: {}, lead=True)
        async def x(ctx, q=""):
            return {}


@pytest.mark.parametrize(
    "setting",
    [{"backend": "off"}, {"backend": "searxng", "mcfg": {"search": False}}],
    ids=["page-search-off", "profile-search-off"],
)
def test_lead_tool_off_for_a_search_off_session(load, blocks, setting):
    load("look_up")
    R, scenario = call("look_up", {"query": "tides"})
    in_session(scenario, backend=setting["backend"], **setting.get("mcfg", {}))
    assert "look_up" not in names(blocks[0]) and "web_search" not in names(blocks[0])
    if setting["backend"] == "off":
        assert R.result == {"status": "unavailable"} and module("look_up").CALLS == []


def test_lead_tool_runs_without_m_tools(load, blocks):
    load("look_up", "second")
    R, scenario = call("look_up", {"query": "tides"})
    other, scenario_2 = call("note_it", {"text": "x"})

    async def both(s):
        await scenario(s)
        await scenario_2(s)

    in_session(both, tools=False)
    assert names(blocks[0]) == ["look_up"]
    assert R.result == {"results": [], "query": "tides"}
    assert module("look_up").CALLS == [{"query": "tides", "turn": 7}]
    assert other.result == {"status": "unavailable"}


# ---------------------------------------------------------------- the search record

FOUND = [
    {"title": "T" * 130, "snippet": "S" * 210, "url": "https://example.org/a"},
    {"title": "second", "snippet": "two", "url": "https://example.org/b"},
]
KEPT = [
    {"title": "T" * 120, "snippet": "S" * 200, "url": "https://example.org/a"},
    {"title": "second", "snippet": "two", "url": "https://example.org/b"},
]


def search_events(s) -> list[dict]:
    return [e for e in s.sent if isinstance(e, dict) and e.get("type") in ("search", "search_done")]


def counted(s) -> dict:
    return {k: s.counters[k] for k in ("searches", "search_failed", "search_cached", "search_digs")}


@pytest.mark.parametrize("failed", [False, True], ids=["found", "failed"])
def test_found_fills_the_turn_and_sends_search_events(load, failed):
    load("look_up")
    module("look_up").BEHAVE["found"] = (FOUND, {"failed": failed, "cached": True})
    R, scenario = call("look_up", {"query": "tides"})
    s = in_session(scenario)
    tr = R.turn
    n, results = (-1, []) if failed else (2, KEPT)
    assert (tr.search_query, tr.search_n, tr.search_results) == ("tides", n, results)
    assert tr.t_search_sent is not None and tr.t_search_done >= tr.t_search_sent
    assert counted(s) == {
        "searches": 1,
        "search_failed": int(failed),
        "search_cached": 1,
        "search_digs": 0,
    }
    started, done = search_events(s)
    assert started == {"type": "search", "turn": 7, "name": "look_up", "query": "tides",
                       "t": started["t"]}  # fmt: skip
    assert done == {"type": "search_done", "turn": 7, "name": "look_up", "n": n,
                    "results": results, "ms": done["ms"]}  # fmt: skip
    assert isinstance(started["t"], float) and isinstance(done["ms"], int)
    assert [line for line in s.tl if "TOOL" in line][0].endswith(
        f"    TOOL look_up('tides') -> {n} results"
    )
    assert R.result == {"results": [], "query": "tides"}  # the tool's own result, untouched
    assert s.counters["tools"] == 0  # a search, not a tool call (3c-b Task 3 review M1)


@pytest.mark.parametrize("second_fails", [False, True], ids=["found", "failed"])
def test_two_searches_in_one_turn_keep_both_result_lists_as_core_does(load, second_fails):
    """two lead calls in one turn: the turn keeps the results of both, as core's own search does
    (`search_results` grows; `search_n` is the last call's, -1 when it failed, and a failed call
    leaves the earlier results); each search_done carries the turn's list (3c-b Task 3 review M2)"""
    load("look_up")
    behave = module("look_up").BEHAVE
    R = reply()
    first, scenario_1 = call("look_up", {"query": "tides"}, R)
    second, scenario_2 = call("look_up", {"query": "tides tomorrow"}, R)

    async def both(s):
        behave["found"] = ([FOUND[0]], {})
        await scenario_1(s)
        behave["found"] = ([FOUND[1]], {"failed": second_fails})
        await scenario_2(s)

    s = in_session(both)
    n = -1 if second_fails else 1
    assert (R.turn.search_query, R.turn.search_n, R.turn.search_results) == (
        "tides tomorrow",
        n,
        KEPT[:1] if second_fails else KEPT,
    )
    done = [e for e in search_events(s) if e["type"] == "search_done"]
    assert [(e["n"], e["results"]) for e in done] == [
        (1, KEPT[:1]),
        (n, KEPT[:1] if second_fails else KEPT),
    ]
    assert counted(s)["searches"] == 2 and counted(s)["search_failed"] == int(second_fails)


def test_the_lead_tool_gets_its_turns_results_so_far(load):
    """core keeps the turn's search record (3c-b Task 5 review C1): each lead call gets a copy of
    what the turn's earlier lead calls kept, a speculative reply's from its own scratch turn (never
    another reply's), and once adopted the real turn's, which the adoption copied"""
    load("look_up")
    m = module("look_up")
    first = SimpleNamespace(turn=cascade.Turn(id=-1), held=True)
    second = SimpleNamespace(turn=cascade.Turn(id=-1), held=True)

    async def scenario(s):
        for R, found in ((first, 0), (first, 1), (second, 1)):
            m.BEHAVE["found"] = ([FOUND[found]], {})
            await s._run_tool(R, "look_up", {"query": "tides"})
        real = cascade.Turn(id=5)  # the adoption, as the session's: the scratch's fields copied
        real.search_results = second.turn.search_results
        second.turn, second.held = real, False
        m.BEHAVE["found"] = ([FOUND[0]], {})
        await s._run_tool(second, "look_up", {"query": "tides tomorrow"})

    in_session(scenario)
    given = m.SO_FAR
    assert given == [[], KEPT[:1], [], KEPT[1:]]
    given[1].append({"title": "x"})  # a copy: the turn's own list is not the tool's to change
    assert first.turn.search_results == KEPT
    assert second.turn.search_results == [KEPT[1], KEPT[0]]


def test_another_tool_gets_no_turn_results(load):
    load("look_up", "second")
    R = reply()

    async def scenario(s):
        module("look_up").BEHAVE["found"] = ([FOUND[0]], {})
        await s._run_tool(R, "look_up", {"query": "tides"})
        await s._run_tool(R, "note_it", {"text": "x"})

    in_session(scenario)
    assert module("second").NOTED == [[]] and R.turn.search_results == KEPT[:1]


def test_the_lead_tool_cannot_change_its_turns_record(load):
    """each item of ctx.turn_results is a copy too: a lead tool that edits one leaves core's turn
    record (what search_done, the adoption and verify read) as it was (3c-b Task 6 review m6)"""
    load("look_up")
    m = module("look_up")
    R = reply()

    async def scenario(s):
        for found in (0, 1):
            m.BEHAVE["found"] = ([FOUND[found]], {})
            await s._run_tool(R, "look_up", {"query": "tides"})

    in_session(scenario)
    m.SO_FAR[1][0]["title"] = "changed by the tool"
    assert R.turn.search_results == KEPT


def test_the_lead_tool_sees_whether_its_turn_already_dug(load):
    """`ctx.tasks.turn_started`: whether the turn already asked for a dig, as core's own search
    kept per turn (3c-b Task 5 review C1); a new turn starts without one"""
    load("agent_stub", "look_up")
    m = module("look_up")
    m.BEHAVE["dig"] = True
    R, later = reply(), reply(8)

    async def scenario(s):
        for each in (R, R, later):
            await s._run_tool(each, "look_up", {"query": "tides"})

    in_session(scenario, trusted=True, adopt_tasks=True)
    assert m.STARTED == [False, True, True, True, False, True]


def test_the_last_found_call_is_the_one_kept(load):
    """found() twice: the last call counts, failed and cached with it (3c-b Task 3 review M1)"""
    load("look_up")
    behave = module("look_up").BEHAVE
    behave["first"] = ([FOUND[1]], {"failed": True, "cached": True})
    behave["found"] = (FOUND, {})
    R, scenario = call("look_up", {"query": "tides"})
    s = in_session(scenario)
    assert (R.turn.search_n, R.turn.search_results) == (2, KEPT)
    assert counted(s) == {"searches": 1, "search_failed": 0, "search_cached": 0, "search_digs": 0}
    assert search_events(s)[1]["n"] == 2


@pytest.mark.parametrize(
    ("fail", "said"),
    [
        ("hang", "timed out"),
        ("raise", "failed"),
        ("raise-after-found", "failed"),
        ("hang-after-found", "timed out"),
    ],
)
def test_a_lead_tool_that_times_out_or_raises_records_a_failed_search(
    load, monkeypatch, fail, said
):
    """the runtime's timeout or a raise is a failed search, as core's own search failing is:
    -1 and search_failed, even after a found() (3c-b Task 3 review M3), and never a cached one,
    whatever that found() said (Task 4 review m2)"""
    monkeypatch.setattr(ms, "CFG", dataclasses.replace(ms.CFG, plugin_tool_timeout_s=0.2))
    load("look_up")
    behave = module("look_up").BEHAVE
    behave["fail"] = fail.split("-")[0]
    if fail.endswith("-after-found"):
        behave["found"] = (FOUND, {"cached": True})
    R, scenario = call("look_up", {"query": "tides"})
    s = in_session(scenario)
    assert said in R.result["error"]  # the model is told it failed
    assert (R.turn.search_n, R.turn.search_results) == (-1, [])
    assert counted(s) == {"searches": 1, "search_failed": 1, "search_cached": 0, "search_digs": 0}
    assert search_events(s)[1]["n"] == -1
    assert [line for line in s.tl if "TOOL" in line][0].endswith(
        "TOOL look_up('tides') -> -1 results"
    )


@pytest.mark.parametrize("refusal", ["bad-arguments", "still-busy"])
def test_a_lead_call_the_runtime_refuses_records_a_failed_search(load, monkeypatch, refusal):
    """a call the runtime refuses (arguments that do not fit, or an earlier call still running)
    is a failed search, as the model gets an error (3c-b Task 4 review m3)"""
    from speakrail.plugins import bounded, runtime

    load("look_up")
    module("look_up").BEHAVE["found"] = (FOUND, {"cached": True})
    if refusal == "bad-arguments":
        monkeypatch.setattr(runtime, "filter_args", lambda spec, args: {"not_an_argument": 1})
    else:  # an earlier call of the tool was given up on and still runs
        key = ("tool", "look_up")
        monkeypatch.setitem(bounded.abandoned, object(), (key, "look_up", "tool look_up"))
    R, scenario = call("look_up", {"query": "tides"})
    s = in_session(scenario)
    assert (
        R.result
        == {"bad-arguments": runtime.BAD_ARGUMENTS, "still-busy": runtime.STILL_BUSY}[refusal]
    )
    assert module("look_up").CALLS == []  # the tool never ran
    assert (R.turn.search_n, R.turn.search_results) == (-1, [])
    assert counted(s) == {"searches": 1, "search_failed": 1, "search_cached": 0, "search_digs": 0}
    assert search_events(s)[1]["n"] == -1


def test_a_lead_tool_that_records_nothing_says_no_results(load):
    load("look_up")
    R, scenario = call("look_up", {"query": "tides"})
    s = in_session(scenario)
    assert (R.turn.search_n, R.turn.search_results) == (0, [])
    assert [e["type"] for e in search_events(s)] == ["search", "search_done"]


def test_a_lead_dig_counts_as_search_digs(load):
    load("agent_stub", "look_up")
    module("look_up").BEHAVE["dig"] = True
    R, scenario = call("look_up", {"query": "tides"})
    s = in_session(scenario, trusted=True, adopt_tasks=True)
    assert R.result["dig"] == "c1" and s.counters["search_digs"] == 1


def test_found_from_another_tool_records_nothing_and_logs_once(load, caplog):
    load("look_up", "second")
    R, scenario = call("note_it", {"text": "x"})
    again, scenario_2 = call("note_it", {"text": "x"})

    async def both(s):
        await scenario(s)
        await scenario_2(s)

    with caplog.at_level(logging.WARNING):
        s = in_session(both)
    assert (R.turn.search_query, R.turn.search_n, R.turn.search_results) == (None, None, [])
    assert s.counters["searches"] == 0 and search_events(s) == []
    said = [r.getMessage() for r in caplog.records if "found()" in r.getMessage()]
    assert said == ["found() called by tool 'note_it', which is not the lead tool: ignored"]


def test_core_has_no_search_of_its_own(load):
    """with no plugin's lead tool, a search call is unavailable and nothing is kept as a search
    (3c-b Task 5: the web_search plugin's events are in tests/test_web_search_in_session.py)"""
    load()
    R, scenario = call("web_search", {"query": "tides"})
    s = in_session(scenario)
    assert R.result == {"status": "unavailable"}
    assert search_events(s) == [] and R.turn.search_n is None


def test_page_and_verify_name_no_tool_literal():
    for path in (APP_JS, VERIFY):
        assert '"web_search' not in path.read_text(encoding="utf-8"), path.name


def test_verify_counts_a_search_under_the_name_it_carries():
    tape = {"tape": "t", "seconds": 10.0, "speech": [(0.0, 1.0, "q")],
            "labels": [{"kind": "reply", "at": 1.0, "within": 4.0, "text": "q",
                        "tools_any": ["look_up"]}]}  # fmt: skip

    def record(name):
        events = [{"type": "reply_start", "utt": 1, "turn": 0, "_t": 1.5},
                  {"type": "search", "turn": 0, "name": name, "query": "x", "_t": 1.2}]  # fmt: skip
        audio = {1: {"first": 1.7, "last": 1.8, "samples": 24000}}
        return {"events": events, "audio": audio}

    def tool_check(name):
        return [c["ok"] for c in verify.judge(tape, record(name)) if c["check"] == "tool"]

    assert (tool_check("look_up"), tool_check("web_search")) == ([True], [False])


async def until(predicate, timeout=WAIT_S) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


def adopt(R, turn):
    """what the session does when a speculative reply is adopted: its scratch turn's search
    fields go to the real turn, which the reply then holds (session.py `_spec_promote`)"""
    for key in ("search_query", "t_search_sent", "t_search_done", "search_n", "search_results"):
        setattr(turn, key, getattr(R.turn, key))
    R.turn, R.held = turn, False


def test_a_held_reply_s_lead_call_is_kept_on_the_turn_it_is_adopted_into(load):
    """a speculative reply's call reads turn -1; once adopted, ctx.turn and the record are the
    real turn's (3c-b review M3)"""
    load("look_up")
    behave, calls = module("look_up").BEHAVE, module("look_up").CALLS
    behave["found"] = (FOUND, {})
    R = SimpleNamespace(turn=cascade.Turn(id=-1), held=True)
    real = cascade.Turn(id=7)

    async def scenario(s):
        behave["gate"] = asyncio.Event()
        call = asyncio.ensure_future(s._run_tool(R, "look_up", {"query": "tides"}))
        assert await until(lambda: calls)
        adopt(R, real)
        behave["gate"].set()
        R.result = await call

    s = in_session(scenario)
    assert calls == [{"query": "tides", "turn": -1}, {"after": 7}]
    assert (real.search_query, real.search_n, real.search_results) == ("tides", 2, KEPT)
    assert real.t_search_done >= real.t_search_sent
    started, done = search_events(s)
    assert (started["turn"], done["turn"]) == (-1, 7)


@pytest.mark.parametrize("then", ["adopted", "discarded"])
def test_a_held_reply_s_search_is_done_before_its_dig_waits(load, then):
    """a speculative reply whose dig waits for its adoption: search_done and the TOOL line go out
    before the wait, as upstream's did, on its scratch turn, whose record the adoption copies; a
    reply discarded while it waits has sent them too (3c-b Task 6 review m7)"""
    load("agent_stub", "look_up")
    m = module("look_up")
    m.BEHAVE["found"] = (FOUND, {})
    m.BEHAVE["dig"] = True
    R = SimpleNamespace(turn=cascade.Turn(id=-1), held=True)
    real = cascade.Turn(id=7)
    seen = {}

    async def scenario(s):
        call = asyncio.ensure_future(s._run_tool(R, "look_up", {"query": "tides"}))
        seen["done while held"] = await until(lambda: len(search_events(s)) == 2)
        seen["line while held"] = [line for line in s.tl if "TOOL" in line]
        if then == "adopted":
            adopt(R, real)
            R.result = await call
        else:
            call.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await call

    s = in_session(scenario, trusted=True, adopt_tasks=True)
    assert seen["done while held"] and R.held == (then == "discarded")
    assert seen["line while held"][0].endswith("    TOOL look_up('tides') -> 2 results")
    started, done = search_events(s)
    assert done == {"type": "search_done", "turn": -1, "name": "look_up", "n": 2,
                    "results": KEPT, "ms": done["ms"]}  # fmt: skip
    assert [line for line in s.tl if "TOOL" in line] == seen["line while held"]
    if then == "adopted":
        assert R.result["dig"] == "c1" and s.counters["search_digs"] == 1
        assert (real.search_query, real.search_n, real.search_results) == ("tides", 2, KEPT)
    else:
        assert s.counters["search_digs"] == 0 and s._lead_dig_turns == set()


def test_a_held_reply_s_stateful_tool_reads_the_adopted_turn(load):
    load("look_up", "second")
    saved = module("second").SAVED
    R = SimpleNamespace(turn=cascade.Turn(id=-1), held=True)

    async def scenario(s):
        call = asyncio.ensure_future(s._run_tool(R, "save_it", {"text": "x"}))
        await asyncio.sleep(0.1)
        assert saved == []  # held: it waits for the adoption
        adopt(R, cascade.Turn(id=8))
        R.result = await call

    s = in_session(scenario)
    assert R.result == {"saved": True} and saved == [8]
    (event,) = [e for e in s.sent if isinstance(e, dict) and e.get("type") == "tool"]
    assert event["turn"] == 8


# ---------------------------------------------------------------- the lead fact


def unnumbered(text: str) -> str:
    return re.sub(r" \d+\. ", " N. ", text)


def facts(s) -> str:
    """the Facts part of the session's system prompt"""
    return "Facts:" + s.system.split("Facts:", 1)[1].split("\n", 1)[0]


def test_lead_fact_is_fact_one_only_when_lead_tool_declared(load):
    """the lead fact is fact 1 when the lead tool is declared; a session that declares no search
    tool says nothing of searching (3c-b H6; core has no search fact of its own since Task 5)"""
    load()
    core = facts(in_session())
    load("look_up")
    lead = facts(in_session())
    off = facts(in_session(backend="off"))
    profile_off = facts(in_session(search=False))
    module("look_up").BEHAVE["raise"] = True  # the spec fails: the tool is left out
    left_out = facts(in_session())
    assert lead.startswith("Facts: 1. You can look things up on the web. 2. The user lives in ")
    assert core == off == profile_off == left_out
    assert off.startswith("Facts: 1. The user lives in ")
    assert unnumbered(off) == unnumbered(lead).replace(
        " N. You can look things up on the web.", "", 1
    )
    assert "search the web" not in off and "look things up" not in off


def test_lead_fact_left_out_with_the_tool_when_its_spec_is_invalid_with_a_handoff(load):
    """a spec valid at load but not with the session's hand-off leaves the tool out of that
    session (Task 3 review M1), and its lead fact with it (3c-b Task 4 review m4)"""
    load("agent_stub", "look_up")
    off = facts(in_session(trusted=True, backend="off"))
    module("look_up").BEHAVE["bad"] = True
    invalid = facts(in_session(trusted=True))
    still = facts(in_session(trusted=False))  # no hand-off: the spec is valid, the fact is back
    assert invalid == off and "look things up" not in invalid
    assert still.startswith("Facts: 1. You can look things up on the web. 2. The user lives in ")


def test_the_lead_fact_numbers_the_other_facts_on(load, cfg):
    load("agent_stub", "look_up")
    cfg(extra_facts="The house has a blue door")
    said = facts(in_session(trusted=True))
    assert said.startswith("Facts: 1. You can look things up on the web. 2. The user lives in ")
    assert " 4. You can hand tasks off. 5. The house has a blue door." in said


@pytest.mark.parametrize(
    ("before", "tool", "reason"),
    [
        ((), "", "prompt fact lead_fact is a lead fact, but the plugin has no lead tool"),
        (
            ("look_up",),
            "@plugin.tool('find_out', {'description': 'd', 'args': {'query': 'string'}}, "
            "lead=True)\nasync def find_out(ctx, query=''):\n    return {}\n",
            "prompt fact lead_fact is a lead fact, but plugin 'look_up' holds the lead tool",
        ),
    ],
    ids=["no-lead-tool", "lead-held-elsewhere"],
)
def test_lead_fact_without_lead_tool_refused(load, tmp_path, before, tool, reason):
    code = (
        "from speakrail.plugin_api import Plugin\nplugin = Plugin()\n"
        "@plugin.prompt_fact(lead=True)\ndef lead_fact(ctx):\n    return 'I lead.'\n" + tool
    )
    root = tmp_path / "plugins"
    write_plugin(root, "claims", code)
    registry = load(*before, "claims")
    (status,) = [s for s in registry.statuses if s.name == "claims"]
    assert (status.state, status.reason) == ("skipped", reason)


def test_a_plain_prompt_fact_is_still_registered_as_before():
    plugin = Plugin()

    @plugin.prompt_fact
    def plain(ctx):
        return "x"

    @plugin.prompt_fact(lead=True)
    def first(ctx):
        return "y"

    assert (plugin.prompt_facts, plugin.lead_facts) == ([plain], [first])

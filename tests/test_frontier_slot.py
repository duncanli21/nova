"""The `frontier` slot (plugin_api/slots.py `Frontier`) and core's ask_frontier from it
(harness/handoffs.py): what the loader checks of a provider, the first table in config order
keeping the slot, and a provider's question run through the same registry path as core's own
runner (handoff_jobs.start_question), so a provider that hangs, raises or returns junk gets the
registry's fixed answers. Every provider is a plugin written into the test's folder. Result dicts
are compared with their key order: the trained model saw that shape."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import Live, eventually, server_args  # noqa: E402
from speakrail import plugins  # noqa: E402
from speakrail.harness import async_results, drawer, handoffs  # noqa: E402
from speakrail.harness import protocol as P  # noqa: E402
from speakrail.harness.core_tools import CORE_TOOL_NAMES  # noqa: E402
from speakrail.harness.handoff_jobs import FRONTIER_SPEC_LIVE  # noqa: E402

CALL = SimpleNamespace(held=False, turn=SimpleNamespace(id=7))  # an adopted reply's tool call
MARKER = "frontier-value-marker"
FACT = "For hard questions you can ask a bigger, smarter model."
MANIFEST = """\
name = "{name}"
description = "A test plugin: a frontier model."
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
"""
# The test sets REPLY: a dict to return, an exception to raise, or "hang". READS counts how often
# core read limit_s.
PROVIDER = """\
import asyncio

from speakrail.plugin_api import Plugin

plugin = Plugin()
REPLY = {"answer": "Forty-two.", "confidence": "high"}
ASKED = []
READS = []


class Frontier:
    @property
    def limit_s(self):
        READS.append(1)
        return LIMIT

    async def ask(self, job):
        ASKED.append(job)
        if REPLY == "hang":
            await asyncio.Event().wait()
        if isinstance(REPLY, BaseException):
            raise REPLY
        return REPLY


@plugin.provides("frontier")
def frontier(ctx):
    return Frontier()
"""


def provider(limit="120.0", ask_def="async def ask"):
    return PROVIDER.replace("LIMIT", limit).replace("async def ask", ask_def)


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(home=str(tmp_path / "home"), plugin_data_dir=str(tmp_path / "data"))
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(handoffs, "_registry", None)
    yield tmp_path
    plugins.activate(plugins.Registry())


def load(env, **codes):
    """the plugins named in `codes` (name -> plugin.py), enabled in this order, as the server
    loads them at start-up; the registry is active"""
    for name, code in codes.items():
        folder = env / "plugins" / name
        folder.mkdir(parents=True)
        (folder / "plugin.toml").write_text(MANIFEST.format(name=name), encoding="utf-8")
        (folder / "plugin.py").write_text(code, encoding="utf-8")
    registry = plugins.load(
        [env / "plugins"],
        {name: {"enabled": True} for name in codes},
        reserved_tools=CORE_TOOL_NAMES,
        context=plugins.app_context,
    )
    plugins.activate(registry)
    return registry


def module(name="front"):
    return sys.modules[f"nova_plugins.{name}"]


def reason(registry, name="front"):
    (status,) = [s for s in registry.statuses if s.name == name]
    assert status.state == "skipped"
    return status.reason


def ask(env, *, frontier=True, question="is it worth it", after=None):
    """one ask_frontier call in a fresh session -> (session's runner, declared names, the
    immediate result, the later result or None); the session is closed in a finally"""

    async def go():
        lv = Live(env / "session-7", frontier=frontier)
        try:
            runner = lv.s.handoff_runners.get("ask_frontier")
            declared = [t["function"]["name"] for t in lv.s.decls]
            if runner is None:
                return runner, declared, None, None
            now = await lv.s._run_tool(CALL, "ask_frontier", {"question": question})
            done = None
            if after is None:
                await eventually(lambda: [e for e in lv.types("tool") if e["turn"] is None])
                done = [e["result"] for e in lv.types("tool") if e["turn"] is None]
            return runner, declared, now, done
        finally:
            await lv.s.close()

    return asyncio.run(go())


# ------------------------------------------------------------------ what the loader checks
def test_a_frontier_provider_is_read_once_at_load_and_kept(env):
    registry = load(env, front=provider())
    kept = registry.built_slots["frontier"]
    assert kept.limit_s == 120.0
    assert module().READS == [1]
    ask(env)
    assert module().READS == [1]  # a property cannot answer differently later


@pytest.mark.parametrize(
    "limit",
    ["0.5", "3601", "float('nan')", "float('inf')", "True", repr(MARKER), "None"],
)
def test_a_limit_out_of_range_or_not_a_number_is_refused_without_its_value(env, limit):
    why = reason(load(env, front=provider(limit=limit)))
    assert why == "provider of slot 'frontier': its limit_s must be a number from 1 to 3600"
    assert "frontier" not in plugins.current().built_slots


@pytest.mark.parametrize("limit", ["1", "3600", "1809"])
def test_a_limit_at_the_bounds_and_fireworks_own_is_accepted(env, limit):
    registry = load(env, front=provider(limit=limit))
    assert registry.built_slots["frontier"].limit_s == float(limit)


def test_an_ask_that_is_not_async_is_refused(env):
    sync = "def ask(self, job):\n        return {}\n\n    async def _ask"
    why = reason(load(env, front=provider(ask_def=sync)))
    assert why == "provider of slot 'frontier': its ask must be async"


def test_a_limit_that_raises_when_read_is_refused_by_its_type_only(env):
    code = PROVIDER.replace("        return LIMIT", f"        raise KeyError({MARKER!r})")
    why = reason(load(env, front=code))
    assert why == "provider of slot 'frontier': reading its limit_s raised KeyError"


def test_an_open_command_is_kept_when_given_and_none_without_one(env):
    assert load(env, front=provider()).built_slots["frontier"].open_command is None
    plugins.activate(plugins.Registry())
    given = "class Frontier:\n    open_command = 'ask {session}'\n"
    registry = load(env, other=provider().replace("class Frontier:\n", given))
    assert registry.built_slots["frontier"].open_command == "ask {session}"


@pytest.mark.parametrize("value", [repr(MARKER), repr(MARKER + " {session} {x}"), "3"])
def test_an_open_command_without_session_as_its_one_field_is_refused_without_it(env, value):
    given = f"class Frontier:\n    open_command = {value}\n"
    why = reason(load(env, front=provider().replace("class Frontier:\n", given)))
    must = "its open_command must be text whose one field is {session}"
    assert why == "provider of slot 'frontier': " + must


@pytest.mark.parametrize(
    "ask_def",
    [
        "async def answer",  # none
        f"@property\n    def ask(self):\n        raise KeyError({MARKER!r})\n\n    async def _ask",
    ],
)
def test_a_provider_without_a_readable_ask_is_refused(env, ask_def):
    why = reason(load(env, front=provider(ask_def=ask_def)))
    assert why == "provider of slot 'frontier' lacks method(s): ask"


def test_the_first_table_in_config_order_keeps_the_frontier_slot(env):
    registry = load(env, zeta=provider(limit="300.0"), alpha=provider(limit="600.0"))
    assert registry.owner_of_slot("frontier") == "zeta"
    assert registry.built_slots["frontier"].limit_s == 300.0
    assert [s.state for s in registry.statuses] == ["on", "on"]
    assert module("alpha").READS == []  # never built: nothing would ask it


# ------------------------------------------------------------------ core's ask_frontier from it
def test_a_session_with_frontier_on_declares_ask_frontier_from_the_provider(env):
    registry = load(env, front=provider())
    runner, declared, now, done = ask(env)
    assert runner is registry.built_slots["frontier"]
    assert declared.count("ask_frontier") == 1
    assert [n for n in declared if n in handoffs.TASK_TOOLS] == ["task_status", "cancel_task"]

    async def tools():
        lv = Live(env / "s2", frontier=True)
        try:
            return lv.s.decls, lv.s.system
        finally:
            await lv.s.close()

    tools_declared, system = asyncio.run(tools())
    (spec,) = [t for t in tools_declared if t["function"]["name"] == "ask_frontier"]
    assert spec == P.tool_declaration("ask_frontier", FRONTIER_SPEC_LIVE)
    assert system.count(FACT) == 1


def test_the_providers_answer_comes_back_through_the_registry_with_its_key_order(env):
    load(env, front=provider())
    _, _, now, done = ask(env, question="  is a pension worth it ")
    assert list(now.items()) == [("task_id", "f1")]
    assert [list(r.items()) for r in done] == [
        [("task_id", "f1"), ("answer", "Forty-two."), ("confidence", "high")]
    ]
    (job,) = module().ASKED
    assert (job.question, job.depth, job.task_id, job.session_id) == (
        "is a pension worth it",
        "standard",
        "f1",
        "session-7",
    )
    assert job.prompt.endswith("Question: is a pension worth it")


@pytest.mark.parametrize(
    "reply, error",
    [
        (f"RuntimeError({MARKER!r})", "failed"),
        ("{'answer': 5}", "returned no usable answer"),
        ("{'answer': 'yes', 'source': 'x'}", "returned no usable answer"),
        ("'just text'", "returned no usable answer"),
        ("{'error': ''}", "returned no usable answer"),
    ],
)
def test_a_provider_that_raises_or_returns_junk_gets_the_registrys_fixed_answer(env, reply, error):
    load(env, front=provider())
    module().REPLY = eval(reply)  # noqa: S307 -- the test's own literals
    _, _, _, done = ask(env)
    assert [list(r.items()) for r in done] == [[("task_id", "f1"), ("error", error)]]
    assert MARKER not in repr(done)


def test_the_providers_limit_s_reaches_the_registry(env, monkeypatch):
    load(env, front=provider(limit="77.0"))
    module().REPLY = "hang"
    registry, limits = handoffs.task_registry(), []
    start = registry.start

    def spy(work, **kw):
        limits.append(kw["limit_s"])
        return start(work, **kw)

    monkeypatch.setattr(registry, "start", spy)
    ask(env, after="no wait")
    assert limits == [77.0]


def test_a_session_without_frontier_has_no_ask_frontier_even_with_a_provider(env):
    load(env, front=provider())
    runner, declared, _, _ = ask(env, frontier=False)
    assert runner is None and "ask_frontier" not in declared
    assert module().ASKED == []


# ------------------------------------------------------------------ who may have it (server.py)
@pytest.mark.parametrize("filled", [True, False])
def test_an_api_session_with_the_default_tools_gets_ask_frontier_only_when_a_provider_exists(
    env, monkeypatch, filled
):
    """--frontier off and no key: the provider alone decides; the access key plays no part"""
    from speakrail.harness import server
    from speakrail.harness import session as MS

    if filled:
        load(env, front=provider())
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY", raising=False)
    server_args(monkeypatch)
    built = []
    monkeypatch.setattr(
        MS, "MicroSession", lambda cfg, hub, send, log_dir=None, mcfg=None: built.append(mcfg)
    )
    for default_tools in (True, False):
        server.make_live_session(lambda *_: None, default_tools=default_tools)
    assert [m.frontier for m in built] == [filled, False]
    page = server.micro_cfg({}, SimpleNamespace(silence_ms=1000))  # no key presented
    assert (page.frontier, page.trusted) == (filled, False)

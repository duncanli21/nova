"""`ctx.tasks`, the hand-off view a plugin tool is given: core starts the job exactly as its own
hand-off does, behind the same access-key gate, and only once a held reply is adopted; `ctx.slot`
gives no plugin the `agent` or `frontier` provider. Also the bounds the registry puts on what a
plugin's job hands it back (3c-a's M1 and M6)."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail import plugins
from speakrail.harness import cascade, handoffs
from speakrail.harness import session as ms
from speakrail.harness.handoff_jobs import HANDOFF_INSTRUCTIONS, start_job, start_question
from speakrail.plugin_api import TaskRefused
from speakrail.plugin_api.testing import FakeTasks
from speakrail.plugins import bounded
from speakrail.plugins.tasks import LABEL_MAX_CHARS, TaskRegistry
from speakrail.plugins.tasks_store import TasksFile

WAIT_S = 5.0  # how long a test waits for what must happen
SETTLE_S = 2.0  # how long it waits to see that what must not happen does not

# An agent and a frontier of a test plugin: the agent records each job and answers at once.
AGENT_PLUGIN = """
from speakrail.plugin_api import Plugin

plugin = Plugin()
JOBS = []


class Agent:
    tool = "claude_code"
    spec = {"description": "Hand a task off.", "args": {"task": "string", "context": "string"}}
    fact = "You can hand tasks off."
    limit_s = 60

    async def run(self, job):
        JOBS.append(job)
        return {"answer": "done"}

    def forget(self, key):
        pass


class Frontier:
    limit_s = 60

    async def ask(self, job):
        return {"answer": "yes"}


@plugin.provides("agent")
def agent(ctx):
    return Agent()


@plugin.provides("frontier")
def frontier(ctx):
    return Frontier()
"""

# A plugin tool that asks for a dig, as the web search plugin will.
LOOK_UP = """
from speakrail.plugin_api import Plugin, TaskRefused

plugin = Plugin()
SEEN = []


@plugin.tool("look_up", {"description": "d", "args": {"query": "string"}})
async def look_up(ctx, query=""):
    seen = {"handoff": ctx.tasks.handoff, "turn": ctx.turn}
    seen |= {"agent": ctx.slot("agent"), "frontier": ctx.slot("frontier")}
    SEEN.append(seen)
    try:
        return {"task_id": await ctx.tasks.start_handoff("Research this: " + query)}
    except TaskRefused:
        return {"refused": True}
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


def plugin_module(name: str):
    return sys.modules[f"{plugins.NAMESPACE}.{name}"]


@pytest.fixture
def enabled(tmp_path, monkeypatch):
    """the agent plugin and `look_up` as the active registry, on a task registry of the test's"""
    root = tmp_path / "plugins"
    write_plugin(root, "agent_stub", AGENT_PLUGIN)
    write_plugin(root, "look_up", LOOK_UP)
    registry = plugins.load(
        [root],
        {"agent_stub": {"enabled": True}, "look_up": {"enabled": True}},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    assert all(s.state == "on" for s in registry.statuses), registry.statuses
    plugins.activate(registry)
    monkeypatch.setattr(handoffs, "_registry", None)
    yield SimpleNamespace(jobs=plugin_module("agent_stub").JOBS, seen=plugin_module("look_up").SEEN)
    plugins.activate(plugins.Registry())


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


async def quiet(*args, **kwargs):
    return None


def session(trusted: bool) -> ms.MicroSession:
    """A session with the model, ASR and TTS left out: a page with or without the access key,
    40 lines into its conversation."""
    m = ms.MicroCfg(bias={}, trusted=trusted, adopt_tasks=trusted)
    s = ms.MicroSession(cascade.Cfg(search="searxng"), Hub(), lambda event: None, mcfg=m)
    s.llm.warm = quiet
    s.http = SimpleNamespace(close=quiet)
    s.hist = [f"line {n}" for n in range(40)]
    return s


def reply(turn=7, held=False) -> SimpleNamespace:
    return SimpleNamespace(turn=SimpleNamespace(id=turn, text=lambda: "look it up"), held=held)


async def until(predicate, timeout=WAIT_S) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


def in_session(trusted, scenario):
    """`scenario(session)` on a fresh session, which is then closed with the registry stopped"""

    async def go():
        s = session(trusted)
        try:
            return await scenario(s)
        finally:
            await s.close()
            await handoffs.stop_task_registry()

    return asyncio.run(go())


def test_tasks_view_refuses_an_untrusted_session(enabled):
    """the agent slot is filled, but the page gave no access key"""

    async def scenario(s):
        result = await s._run_tool(reply(), "look_up", {"query": "tides"})
        return result, s.task_registry.running(), s.task_registry.status(s.session_key)

    result, running, listed = in_session(False, scenario)
    assert enabled.seen[0]["handoff"] is None
    assert result == {"refused": True}
    assert running == [] and listed == {"tasks": []} and enabled.jobs == []


def test_tasks_view_starts_one_handoff_under_the_agent_tool(enabled):
    async def scenario(s):
        result = await s._run_tool(reply(turn=7), "look_up", {"query": "tides"})
        assert await until(lambda: enabled.jobs)
        return result, s.task_registry.status(s.session_key), s.session_key

    result, listed, key = in_session(True, scenario)
    (seen,) = enabled.seen
    assert (seen["handoff"], seen["turn"]) == ("claude_code", 7)
    (entry,) = listed["tasks"]
    assert result == {"task_id": entry["task_id"]} == {"task_id": "c1"}
    assert entry["kind"] == "claude_code"
    (job,) = enabled.jobs
    assert (job.task, job.context, job.instructions) == (
        "Research this: tides",
        "",
        HANDOFF_INSTRUCTIONS,
    )
    assert job.conversation == "\n".join(f"line {n}" for n in range(10, 40))
    assert (job.session_key, job.conversation_key, job.asker_private) == (key, f"{key}#0", False)


def test_handoff_waits_for_adoption_and_a_discard_starts_nothing(enabled):
    """a speculative reply's call waits; its discard (the call cancelled, as the session cancels
    a discarded reply's tool calls) starts nothing; an adopted one starts exactly one"""

    async def scenario(s):
        discarded = reply(held=True)
        call = asyncio.ensure_future(s._run_tool(discarded, "look_up", {"query": "tides"}))
        assert await until(lambda: enabled.seen)
        while_held = s.task_registry.status(s.session_key)
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
        assert await until(lambda: not bounded.abandoned)  # the tool's own task has unwound
        discarded.held = False  # a wait that outlived the discard would start now
        await asyncio.sleep(SETTLE_S)
        after_discard = s.task_registry.status(s.session_key)
        adopted = reply(held=True)
        again = asyncio.ensure_future(s._run_tool(adopted, "look_up", {"query": "tides"}))
        assert await until(lambda: len(enabled.seen) == 2)
        still_held = s.task_registry.status(s.session_key)
        adopted.held = False
        result = await again
        assert await until(lambda: enabled.jobs)
        listed = s.task_registry.status(s.session_key)
        return while_held, after_discard, still_held, result, listed

    while_held, after_discard, still_held, result, listed = in_session(True, scenario)
    assert while_held == after_discard == still_held == {"tasks": []}
    assert result == {"task_id": "c1"}
    assert [t["task_id"] for t in listed["tasks"]] == ["c1"]
    assert len(enabled.jobs) == 1


def test_plugin_slot_never_returns_agent_or_frontier(enabled):
    async def scenario(s):
        await s._run_tool(reply(), "look_up", {"query": "tides"})

    in_session(True, scenario)
    built = plugins.current().built_slots
    assert built.get("agent") is not None and built.get("frontier") is not None
    (seen,) = enabled.seen
    assert (seen["agent"], seen["frontier"]) == (None, None)
    app = plugins.app_context(plugins.current().loaded()[0])
    assert (app.slot("agent"), app.slot("frontier")) == (None, None)


def test_a_kept_view_refuses_once_its_session_has_closed(enabled):
    """a plugin that keeps `ctx.tasks` past the session starts nothing nobody would hear"""

    async def go():
        s = session(trusted=True)
        view = handoffs.plugin_view(s, reply())
        await s.close()
        try:
            with pytest.raises(TaskRefused):
                await view.start_handoff("Research this: tides")
            return s.task_registry.running()
        finally:
            await handoffs.stop_task_registry()

    assert asyncio.run(go()) == [] and enabled.jobs == []


def test_fake_tasks_records_each_start_and_refuses_without_a_handoff():
    tasks, refusing = FakeTasks(), FakeTasks(handoff=None)

    async def go():
        ids = [await tasks.start_handoff("one"), await tasks.start_handoff("two")]
        for task in ("three", ""):
            with pytest.raises(TaskRefused):
                await (refusing if task else tasks).start_handoff(task)
        return ids

    assert asyncio.run(go()) == ["c1", "c2"]
    assert (tasks.handoff, tasks.started, refusing.started) == ("claude_code", ["one", "two"], [])


@pytest.mark.parametrize("ref", ["s" * 20_000, "a b", "-x"], ids=["long", "space", "dash"])
def test_found_session_ignores_a_value_that_is_not_a_session_ref(tmp_path, ref):
    path = tmp_path / "tasks.json"

    async def go():
        reg = TaskRegistry()
        reg.keep_in(TasksFile(path))
        reg.attach("s1", lambda *got: None, adopts=True)
        release, seen = asyncio.Event(), {}

        async def run(hooks):
            seen["before"] = path.read_text(encoding="utf-8")
            hooks.found_session(ref)
            seen["session"] = hooks.session
            seen["after"] = path.read_text(encoding="utf-8")
            await release.wait()
            return {"answer": "done"}

        reg.start(run, tool="t", prefix="c", label="check", owner="s1", limit_s=60)
        assert await until(lambda: "after" in seen)
        listed = reg.status("s1")
        release.set()
        await reg.stop()
        return seen, listed

    seen, listed = asyncio.run(go())
    assert seen["session"] is None
    assert seen["after"] == seen["before"]
    assert listed["tasks"][0]["session"] == ""


def test_label_whitespace_collapses_before_the_cut(tmp_path):
    """the held notice and tasks.json read the label as one line of single spaces, cut after"""
    label = 'check  the\n"backup"\t\tdisk ' * 6
    one_line = " ".join(label.split())[:LABEL_MAX_CHARS]
    path = tmp_path / "tasks.json"

    async def go():
        reg, notes, release = TaskRegistry(), [], asyncio.Event()
        reg.keep_in(TasksFile(path))
        reg.attach("s1", lambda *got: None, adopts=True)

        async def run(hooks):
            await release.wait()
            return {"answer": "done"}

        reg.start(run, tool="t", prefix="c", label=label, owner="s1", limit_s=60)
        reg.detach("s1")
        release.set()
        assert await until(lambda: reg.running() == [])
        reg.attach("s2", lambda *got: None, notify=lambda *n: notes.append(n), adopts=True)
        reg.adopt("s2", {"t"})
        await reg.stop()
        return notes

    (note,) = asyncio.run(go())
    assert len(one_line) == LABEL_MAX_CHARS
    assert note[2]["answer"].startswith(f'The task "{one_line}" finished')
    (entry,) = json.loads(path.read_text(encoding="utf-8"))
    assert entry["label"] == one_line


@pytest.mark.parametrize("kind", ["handoff", "question"])
def test_a_handoff_label_collapses_before_the_cut(tmp_path, kind):
    """core's own starts collapse the text before the 60-character cut, not after: the label
    the registry keeps and the job's label are the full 60 characters of one line"""
    text = "check  the\n\n\t\tbackup   disk " * 6
    one_line = " ".join(text.split())[:LABEL_MAX_CHARS]
    path, jobs = tmp_path / "tasks.json", []

    class Runner:
        limit_s = 60

        async def run(self, job):
            jobs.append(job)
            return {"answer": "done"}

    async def go():
        reg = TaskRegistry()
        reg.keep_in(TasksFile(path))
        reg.attach("s1", lambda *got: None, adopts=True)
        ids = {"session_id": "session", "asker_private": False}
        if kind == "handoff":
            keys = {"session_key": "s1", "conversation_key": "s1#0"}
            start_job(reg, Runner(), text, "", "", tool="claude_code", **ids, **keys)
        else:
            start_question(reg, Runner(), text, "", "standard", "", owner="s1", **ids)
        assert await until(lambda: jobs)
        await reg.stop()

    asyncio.run(go())
    (entry,) = json.loads(path.read_text(encoding="utf-8"))
    assert len(one_line) == LABEL_MAX_CHARS
    assert (entry["label"], jobs[0].label) == (one_line, one_line)


def test_the_handoff_is_read_only_and_the_gate_is_the_session_s(enabled):
    """a plugin cannot set `handoff`, and a view whose copy was forged is still refused, with
    TaskRefused, by the session's own gate read after the held wait (3c-b review M1)"""

    async def scenario(s):
        view = handoffs.plugin_view(s, reply(held=True))
        with pytest.raises(AttributeError):
            view.handoff = "claude_code"
        view._handoff = "claude_code"  # forged past the property
        start = asyncio.ensure_future(view.start_handoff("Research this: tides"))
        await asyncio.sleep(0.1)
        assert not start.done()  # it waits for the adoption before it reads the gate
        view._reply.held = False
        with pytest.raises(TaskRefused):
            await start
        return s.task_registry.status(s.session_key)

    assert in_session(False, scenario) == {"tasks": []}
    assert enabled.jobs == []

"""The hand-offs of the live session (claude_code, ask_frontier and the task tools), as functions
that take the session. A claude_code hand-off and an ask_frontier question run on the server's
task registry: core builds the job (handoff_jobs.py), the session's runner for the tool does it,
the registry hands the result back."""

from __future__ import annotations

import asyncio
import functools
import itertools
import json
import time
import weakref
from typing import TYPE_CHECKING

from .. import config, plugins
from ..plugin_api import TaskRefused
from ..plugin_api.slots import SESSION_REF
from ..plugins import TaskRegistry
from ..plugins.code_jobs import SessionTasks
from ..plugins.registry import log
from ..plugins.tasks import NOT_FOUND, RegistryStopped
from ..plugins.tasks_store import TasksFile
from . import protocol as P
from .core_tools import FRONTIER_TOOL, TASK_TOOLS
from .handoff_jobs import FRONTIER_SPEC_LIVE, start_job, start_question
from .tools import CAT

if TYPE_CHECKING:
    from .session import Reply

AGENT_SLOT = "agent"
FRONTIER_SLOT = "frontier"
CONVERSATION_LINES = 30  # what a hand-off is given of the conversation
HELD_POLL_S = 0.02  # how often a held reply's start looks again whether it was adopted

_registry: TaskRegistry | None = None
_session_keys = itertools.count(1)


def task_registry() -> TaskRegistry:
    """The server's registry of long tasks, made when its life first needs one."""
    global _registry
    if _registry is None:
        _registry = TaskRegistry()
    return _registry


def open_task_registry() -> None:
    """At the server's start: a registry kept in `tasks.json`, which reads what the last life
    left there (it reports what a restart stopped; it runs nothing again)."""
    global _registry
    _registry = TaskRegistry()
    if config.CFG.tasks_file:
        _registry.keep_in(TasksFile(config.CFG.tasks_file))


async def stop_task_registry() -> None:
    """At the server's clean-up: cancel what still runs. A later life gets a new registry."""
    global _registry
    registry, _registry = _registry, None
    if registry is not None:
        await registry.stop()


def _agent(session):
    """The agent slot's provider, for a session that presented the access key."""
    return plugins.current().built_slots.get(AGENT_SLOT) if session.m.trusted else None


def _clashes(session, agent) -> bool:
    """The agent's tool has the name of a plugin tool this session declares."""
    return bool(session.m.tools and plugins.current().tool(agent.tool))


def handoff_tool(session) -> str | None:
    """The name this session's hand-off is declared under, or None: the agent slot's tool when
    the session may have it."""
    agent = _agent(session)
    return None if agent is None or _clashes(session, agent) else agent.tool


def declare(session, tools):
    session.handoff_runners = {}  # tool -> what does this session's tasks of it
    session.session_key = f"live-{next(_session_keys)}"
    session.task_registry = task_registry()
    session.handoff_tool, session.handoff_fact = handoff_tool(session), ""
    agent = _agent(session)
    if agent is not None and session.handoff_tool is None:
        owner = plugins.current().owner_of_slot(AGENT_SLOT)
        log.warning(
            "plugin %r answers the hand-off under a plugin tool's name: the hand-off is left out",
            owner,
        )
    elif agent is not None:
        tools.append(P.tool_declaration(agent.tool, agent.spec))
        session.handoff_runners[agent.tool], session.handoff_fact = agent, agent.fact
    if session.m.frontier:
        frontier = plugins.current().built_slots.get(FRONTIER_SLOT)
        if frontier is not None:
            tools.append(P.tool_declaration(FRONTIER_TOOL, FRONTIER_SPEC_LIVE))
            session.handoff_runners[FRONTIER_TOOL] = frontier
    if session.handoff_runners:
        done, notice = (functools.partial(f, session) for f in (task_done, task_notice))
        adopts = session.m.adopt_tasks  # only such a session's orphans are ever handed over
        session.task_registry.attach(session.session_key, done, notify=notice, adopts=adopts)
        tools += [P.tool_declaration(name, CAT[name]) for name in TASK_TOOLS]


# Nova: without it the model, asked about its agent, says it has none. No tool goes with it.
KEY_NEEDED_FACT = (
    "Hand-offs to the computer agent are off on this device because it has not entered the "
    "access key; if the user asks for one, say so in one sentence."
)


def add_facts(session, extra):
    if session.handoff_fact:
        extra.append(session.handoff_fact)
    elif not session.m.trusted and plugins.current().built_slots.get(AGENT_SLOT) is not None:
        extra.append(KEY_NEEDED_FACT)
    if FRONTIER_TOOL in session.handoff_runners:
        extra.append("For hard questions you can ask a bigger, smarter model.")


def start(session, task, context="", conversation=""):
    key, n, sid = session.session_key, session.n_resets, session._session_id()
    ids = {"session_id": sid, "session_key": key, "conversation_key": f"{key}#{n}"}
    tool = session.handoff_tool
    runner = session.handoff_runners[tool]
    ids["asker_private"] = not session.m.adopt_tasks  # as ask's
    return start_job(session.task_registry, runner, task, context, conversation, tool=tool, **ids)


class _PluginView(SessionTasks):
    """`ctx.tasks` of one plugin tool call in a reply. It holds the session weakly: a plugin
    that keeps its context after the session closed does not keep the session. Its code jobs
    are refused, as every session's are."""

    def __init__(self, session, R: Reply):
        self._session, self._reply = weakref.ref(session), R
        self._handoff = session.handoff_tool

    turn_started = False  # kept for the lead tool only (_CountedView)

    @property
    def handoff(self) -> str | None:
        """What the session's gate said when the call started: read only (the gate itself is
        read again in start_handoff, from the session)."""
        return self._handoff

    async def start_handoff(self, task: str) -> str:
        if not isinstance(task, str) or not task.strip():
            raise TaskRefused("no hand-off starts")
        while self._reply.held:  # a speculative reply starts a task only once adopted
            await asyncio.sleep(HELD_POLL_S)
        session = self._session()
        if session is None or session.closed:
            raise TaskRefused("the session has closed")
        if session.handoff_tool is None:  # the gate is the session's, read here only
            raise TaskRefused("no hand-off starts")
        conversation = "\n".join(session.hist[-CONVERSATION_LINES:])
        try:
            return session._start_handoff(task.strip(), "", conversation)
        except RegistryStopped:
            raise TaskRefused("the task registry has stopped") from None


def plugin_view(session, R: Reply) -> _PluginView:
    """The hand-off a plugin tool may start: the session's, gated as the model's own call is
    (`handoff_tool`, read through `_agent`, at the session's start)."""
    return _PluginView(session, R)


def ask(session, question, context, depth, conversation):
    runner, sid = session.handoff_runners[FRONTIER_TOOL], session._session_id()
    args = (session.task_registry, runner, question, context, depth, conversation)
    # only a page with the access key may see where its question is kept, as only it adopts
    private = not session.m.adopt_tasks
    return start_question(*args, session_id=sid, owner=session.session_key, asker_private=private)


class _CountedView(SessionTasks):
    """A plugin view that calls `asked()` before each hand-off it is asked for (the lead tool's
    dig: the search is recorded before a speculative reply waits for its adoption) and `started()`
    after each it starts (counted as `search_digs`), and keeps in `turns` each turn one was asked
    for in, once the reply is adopted."""

    def __init__(self, view, R: Reply, started, turns: set, asked):
        self._view, self._reply, self._started, self._turns = view, R, started, turns
        self._asked = asked

    @property
    def handoff(self):
        return self._view.handoff

    @property
    def turn_started(self) -> bool:
        return not self._reply.held and self._reply.turn.id in self._turns

    async def start_handoff(self, task: str) -> str:
        self._asked()
        try:
            tid = await self._view.start_handoff(task)  # waits until a speculative reply is adopted
        finally:
            if not self._reply.held:  # asked for in the real turn, started or refused
                self._turns.add(self._reply.turn.id)
        self._started()
        return tid


def counted_view(session, R: Reply, started, turns: set, asked) -> _CountedView:
    """`plugin_view(session, R)`, calling `asked()` before each hand-off it is asked for and
    `started()` after each it starts, and keeping the turns one was asked for in in `turns`."""
    return _CountedView(plugin_view(session, R), R, started, turns, asked)


async def lead_tool(session, R: Reply, found, name: str, args: dict):
    """Nova: the lead tool's call, kept as the turn's search, as upstream's web search was
    (fields, counters, events, line). Each is written to the turn the reply holds then: a
    speculative reply's turn becomes the real one when it is adopted."""
    query = str(args.get("query") or "")
    t0 = time.monotonic()
    recorded = []
    R.turn.search_query = query
    R.turn.t_search_sent = t0
    session.counters["searches"] += 1
    session.send(
        {"type": "search", "turn": R.turn.id, "name": name, "query": query, "t": session._rel()}
    )

    def record(results, *, failed=False, cached=False):
        recorded[:] = [(plugins.found_items(results), bool(failed), bool(cached))]

    def dug():
        session.counters["search_digs"] += 1

    sent = []

    def done(result=None):  # once: when the tool asks for a dig, else when its call ends
        if sent:
            return
        sent.append(True)
        tr = R.turn
        items, failed, cached = recorded[0] if recorded else ([], False, False)
        if result is not None and plugins.run_failed(result):
            # timed out, raised, refused: a failed search, never cached (whatever ctx.found
            # said)
            failed, cached = True, False
        if cached:
            session.counters["search_cached"] += 1
        if failed:
            session.counters["search_failed"] += 1
        if failed:
            tr.search_n = -1  # the turn keeps what earlier searches found, as core's does
        else:
            tr.search_n = len(items)
            tr.search_results.extend(items)
        tr.t_search_done = time.monotonic()
        # a copy: the turn's list grows with its next search
        session.send(
            {
                "type": "search_done",
                "turn": tr.id,
                "name": name,
                "n": tr.search_n,
                "results": list(tr.search_results),
                "ms": round((tr.t_search_done - t0) * 1000),
            }
        )
        session._line(f"    TOOL {name}({query!r}) -> {tr.search_n} results")

    # Nova: core keeps the turns that dug; the search is done before a dig waits for the
    # adoption, as upstream's
    tasks = counted_view(session, R, dug, session._lead_dig_turns, done)
    result = await session._plugin_tool(R, R.turn, found, name, args, record=record, tasks=tasks)
    done(result)
    return result


def _forget(session, key):
    runner = session.handoff_runners.get(session.handoff_tool)
    if runner is None:
        return
    try:
        runner.forget(key)
    except Exception as error:  # noqa: BLE001 -- a plugin's; its text may hold a path or a key
        owner = plugins.current().owner_of_slot(AGENT_SLOT)
        log.warning("plugin %r: the agent's forget raised %s", owner, type(error).__name__)


def reset(session):
    """reset_chat, once the new conversation is counted: the next hand-off starts afresh"""
    _forget(session, f"{session.session_key}#{session.n_resets - 1}")


def adopt(session):
    """At the session's start: a page session that presented the access key takes over the
    hand-offs and questions of sessions that closed, for the tools it declares."""
    if session.m.adopt_tasks and session.handoff_runners:
        session.task_registry.adopt(session.session_key, set(session.handoff_runners))


def close(session):
    """The session ends: its running hand-offs and questions go on as orphans, the registry
    forgets its finished ones, and the agent forgets the session."""
    session.task_registry.detach(session.session_key)
    _forget(session, session.session_key)


def serves(session, name) -> bool:
    """a hand-off tool this session has, or a task tool of a session that has one"""
    runners = session.handoff_runners
    return name in runners or (name in TASK_TOOLS and bool(runners))


async def task_tool(session, R: Reply, name: str, args: dict):
    while R.held:  # a speculative reply starts a task only once adopted
        await asyncio.sleep(HELD_POLL_S)
    t0 = time.monotonic()
    conv = "\n".join(session.hist[-CONVERSATION_LINES:])
    if name in (session.handoff_tool, FRONTIER_TOOL):
        text = str(args.get("task") or args.get("question") or "").strip()
        context, depth = str(args.get("context") or ""), str(args.get("depth") or "standard")
        if not text:
            result = {"error": "empty " + ("task" if name == session.handoff_tool else "question")}
        else:
            try:
                if name == session.handoff_tool:
                    result = {"task_id": session._start_handoff(text, context, conv)}
                else:
                    result = {"task_id": ask(session, text, context, depth, conv)}
            except RegistryStopped:  # the server is shutting down: as a tool nobody serves
                result = dict(plugins.UNAVAILABLE)
    elif name == "task_status":
        tid = args.get("task_id")
        key = session.session_key
        result = session.task_registry.status(key, tid) if tid else {"tasks": all_tasks(session)}
    else:
        result = session.task_registry.cancel(session.session_key, args.get("task_id"))
    session.send(
        {
            "type": "tool",
            "turn": R.turn.id,
            "name": name,
            "args": args,
            "result": result,
            "t": session._rel(),
            "ms": round((time.monotonic() - t0) * 1000),
            "store": {},
        }
    )
    args_text = json.dumps(args, ensure_ascii=False)
    session._line(f"    TOOL {name}{args_text} -> {json.dumps(result, ensure_ascii=False)}")
    return result


def all_tasks(session):
    """the session's tasks, its hand-offs before its questions (the registry lists by prefix)"""
    return session.task_registry.status(session.session_key)["tasks"]


def task_done(session, name, tid, result, elapsed_s):
    session.send(
        {
            "type": "tool",
            "turn": None,
            "name": name,
            "args": {"task_id": tid},
            "result": result,
            "t": session._rel(),
            "ms": round(elapsed_s * 1000),
            "store": {},
        }
    )
    session._line(
        f"    ({name} task {tid} finished: {json.dumps(result, ensure_ascii=False)[:300]})"
    )
    session._push([("async", name, result)])


def task_notice(session, name, tid, result):
    """A task this session adopted ended with its asker gone: shown and rung on the page, then
    the short result ({task_id, answer: the notice}) for this session alone; never its answer."""
    session._line(f"    ({name} task {tid} ended after its session closed: notice given)")
    session._on_async_result(name, result, notice=result["answer"])


def _running(session) -> list[dict]:
    if not getattr(session, "handoff_runners", None):
        return []
    return [r for r in session.task_registry.running() if r["owner"] == session.session_key]


def tasks_running(session) -> list[str]:
    """live_status: each running task as kind:id and its age in whole seconds"""
    return [f"{r['kind']}:{r['task_id']} {r['age_s']:.0f}s" for r in _running(session)]


def drawer_cancel(session, task_id: str) -> dict | None:
    """The drawer's Cancel of one of this session's tasks, as `cancel_task` does it (the runner's
    kill policy ends the child's group; nothing is spoken): the registry's answer, or None when
    the session has no such task."""
    if session is None or not getattr(session, "handoff_runners", None):
        return None
    out = session.task_registry.cancel(session.session_key, task_id)
    return None if out == NOT_FOUND else out


def _row(session, task: dict, status: str, model: str, age_s) -> dict:
    row = {"task_id": str(task["task_id"]), "kind": str(task["kind"]), "model": model}
    row |= {"age_s": age_s, "status": status}
    if getattr(session.m, "trusted", False):  # where a job's session is: the owner's, not a guest's
        row["open"] = _open(session, row["kind"], task.get("session"))
    return row


def _open(session, kind, ref) -> str:
    """The runner's open_command filled with the task's session, or "" (a hidden job, an id that
    is not a SESSION_REF, a runner without one)."""
    command = getattr(session.handoff_runners.get(kind), "open_command", None)
    if command is None or not (isinstance(ref, str) and SESSION_REF.fullmatch(ref)):
        return ""
    return command.format(session=ref)


def drawer_rows(session) -> list[dict]:
    """The drawer's rows: each running task with what its run last showed (empty before it shows
    anything), then each expired one this session took over (its answer is gone), then each a
    restart stopped that this session was told of (its age: from its start to that restart).
    In a session that presented the access key each row ends with `open`: where the owner can
    open the task's own session, or ""."""
    rows = [_row(session, r, "running", r["detail"], round(r["age_s"])) for r in _running(session)]
    if getattr(session, "handoff_runners", None):
        rows += [
            _row(session, t, "expired", "", round(t["elapsed_s"]))
            for t in all_tasks(session)
            if t["status"] == "expired"
        ]
        rows += [
            _row(session, t, "interrupted", "", t["age_s"])
            for t in session.task_registry.interrupted(session.session_key)
        ]
    return rows

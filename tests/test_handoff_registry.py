"""The hand-offs and frontier questions on the core task registry (harness/handoffs.py and
handoff_jobs.py): the job core builds for a runner, the session's place in the registry, the
server's clean-up, and the drawer's text for a task from the run's first step. The behaviour
itself is pinned by nova_core/tests/test_handoff_*.py.
"""

import asyncio
import dataclasses
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "nova_core" / "tests"))
from handoff_fakes import (  # noqa: E402
    FakeCLI,
    FakeHttp,
    FakeResponse,
    Live,
    client_sessions,
    drop_markers,
    eventually,
    gone,
    group_members,
    hermes_stream,
    no_sockets,
    run,
    server_args,
)
from speakrail import config, plugins  # noqa: E402
from speakrail.harness import async_results, drawer, handoff_jobs, handoffs, server  # noqa: E402
from speakrail.harness.core_tools import CORE_TOOL_NAMES  # noqa: E402
from speakrail.harness.tools import CAT  # noqa: E402
from speakrail.plugin_api import AgentJob, FrontierJob  # noqa: E402

CALL = SimpleNamespace(held=False, turn=SimpleNamespace(id=7))  # an adopted reply's tool call
SHIPPED = Path(__file__).resolve().parents[1] / "plugins"
OPUS = "claude-opus-5-5"
# How long a server stop may take while a hand-off's child is still starting: the registry's own
# margin is 30 s, so this is a bound on the wait, not a race.
STOP_S = 10.0
FIREWORKS_MODEL = "accounts/fireworks/models/glm-5p3-flash"
HOSTED_KEY = "fw-registry-test-marker"  # stands in for FIREWORKS_API_KEY
# the fireworks runner's limits by depth (plugins/fireworks/ask.py TIMEOUT_S), copied
TIMEOUT_S = {"quick": 90, "standard": 240, "deep": 600}
# the hand-off's instructions as the pin tests copy them
INSTRUCTIONS = (
    "You were called by a voice assistant on behalf of its user, who is talking to it out loud; "
    "the user will hear a short summary of your final message. Do the task. Make your FINAL "
    "message 1-4 short plain sentences with the outcome: what you did, what you found, anything "
    "the user must decide. No markdown, no code blocks, no lists, no long paths or ids unless "
    "they are the answer. Don't ask questions back unless you cannot go on; if you need a "
    "decision, say so in the final message. Never delete or overwrite the user's data, push "
    "code, spend money, rent machines or stop running services unless the task explicitly asks "
    "for it. You may use the terminal to inspect this computer; read and diagnose freely, but "
    "change things only when the task asks for it. Commands flagged as dangerous are blocked "
    "here: if one is needed, say what you would run and why."
)


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    def settings(**changes):
        cfg(
            home=str(tmp_path / "home"),
            **drop_markers(tmp_path, monkeypatch),
            **changes,
        )

    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    made = []

    def fake(name, *runs):
        made.append(FakeCLI(tmp_path, name, *runs).on_path(monkeypatch))
        return made[-1]

    yield SimpleNamespace(path=tmp_path, settings=settings, fake=fake, cfg=cfg, mp=monkeypatch)
    for each in made:
        each.kill_leftovers()
    plugins.activate(plugins.Registry())


def enable_hermes(env, *, fireworks=False, **entry):
    """the hermes plugin's agent enabled (working in the test's folder, its data folder under it) as
    the active registry, as the server loads it at start-up; the fake `hermes` must be on PATH. With
    `fireworks`, the fireworks plugin too, its table first"""
    dirs = config.CFG.plugin_dirs
    env.cfg(plugin_dirs=f"{SHIPPED}{os.pathsep}{dirs}", plugin_data_dir=str(env.path / "data"))
    settings = {"enabled": True, "agent": True, "agent_cwd": str(env.path), **entry}
    tables = {"fireworks": {"enabled": True}} if fireworks else {}
    registry = plugins.load(
        [SHIPPED],
        {**tables, "hermes": settings},
        reserved_tools=CORE_TOOL_NAMES,
        context=plugins.app_context,
    )
    plugins.activate(registry)


def enable_fireworks(env):
    """the fireworks plugin enabled (with an invented key; its data folder under the test's) as the
    active registry, as the server loads it at start-up: the hosted ask_frontier"""
    env.mp.setenv("FIREWORKS_API_KEY", HOSTED_KEY)
    env.cfg(plugin_data_dir=str(env.path / "data"))
    registry = plugins.load(
        [SHIPPED],
        {"fireworks": {"enabled": True}},
        reserved_tools=CORE_TOOL_NAMES,
        context=plugins.app_context,
    )
    plugins.activate(registry)
    return registry


def answered_by(lv, run):
    """the session's hand-off answered by `run` instead of the agent's own"""
    agent = lv.s.handoff_runners["claude_code"]
    lv.s.handoff_runners["claude_code"] = dataclasses.replace(agent, run=run)


def asked_by(lv, ask):
    """the session's ask_frontier answered by `ask` instead of the provider's own"""
    frontier = lv.s.handoff_runners["ask_frontier"]
    lv.s.handoff_runners["ask_frontier"] = dataclasses.replace(frontier, ask=ask)


def finished(lv, tid="c1"):
    done = {"task_id": tid}
    return lambda: any(e["turn"] is None and e["args"] == done for e in lv.types("tool"))


def test_core_builds_the_job_a_runner_gets(env):
    env.settings()
    env.fake("hermes", run(stdout=hermes_stream("unused")))
    enable_hermes(env)
    jobs = []

    async def answer(job):
        jobs.append(job)
        return {"answer": "fine"}

    async def go():
        lv = Live(env.path / "session-7", trusted=True)
        answered_by(lv, answer)
        lv.s.hist = ["User: hi"]
        await lv.s._run_tool(CALL, "claude_code", {"task": "check the disk", "context": "ctx "})
        assert await eventually(finished(lv))
        lv.s.reset_due = ""
        lv.s._do_reset()
        await lv.s._run_tool(CALL, "claude_code", {"task": "and the memory?"})
        assert await eventually(finished(lv, "c2"))
        key = lv.s.session_key
        await lv.s.close()
        return lv, key

    lv, key = asyncio.run(go())
    first, second = jobs
    assert isinstance(first, AgentJob)
    assert (first.task, first.context, first.conversation) == ("check the disk", "ctx ", "User: hi")
    assert first.prompt == (
        "check the disk\n\nContext: ctx\n\nThe conversation so far (speech recognition, may "
        "contain errors):\nUser: hi"
    )
    assert first.instructions == INSTRUCTIONS == handoff_jobs.HANDOFF_INSTRUCTIONS
    assert (first.session_id, first.session_key, first.conversation_key) == (
        "session-7",
        key,
        key + "#0",
    )
    assert (first.task_id, first.label, second.task_id) == ("c1", "check the disk", "c2")
    assert (second.prompt, second.conversation_key) == ("and the memory?", key + "#1")
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.prompt = "x"
    done = [e["result"] for e in lv.types("tool") if e["turn"] is None]
    assert done == [{"task_id": "c1", "answer": "fine"}, {"task_id": "c2", "answer": "fine"}]


def test_close_leaves_the_sessions_handoff_running_as_an_orphan_until_the_server_stops(env):
    env.settings()
    fake = env.fake("hermes", run(stdout=hermes_stream("late"), hold=True))
    enable_hermes(env)

    async def go():
        lv = Live(env.path / "session", trusted=True)
        try:
            await lv.s._run_tool(CALL, "claude_code", {"task": "check the disk"})
            assert await eventually(lambda: fake.runs(), 20)
            registry, key = lv.s.task_registry, lv.s.session_key
            before = [r["task_id"] for r in registry.running() if r["owner"] == key]
        finally:
            await lv.s.close()
        (r,) = fake.runs()
        on = not await gone(r["pid"], timeout=0.2)
        after = (registry.status(key), [(x["owner"], x["task_id"]) for x in registry.running()])
        await handoffs.stop_task_registry()
        return before, on, after, await gone(r["pid"], r["kid"], timeout=20)

    before, on, after, killed = asyncio.run(go())
    assert before == ["c1"] and on
    assert after == ({"tasks": []}, [(None, "c1")])
    assert killed


def test_the_server_stops_the_task_registry_at_clean_up(monkeypatch):
    monkeypatch.setattr(handoffs, "_registry", None)
    cancelled = []

    async def wait(hooks):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(hooks.task_id)
            raise

    async def go():
        registry = handoffs.task_registry()
        registry.start(wait, tool="claude_code", prefix="c", label="x", owner="k", limit_s=900)
        await asyncio.sleep(0)  # the run starts
        await server.on_cleanup(None)
        with pytest.raises(RuntimeError):
            registry.start(wait, tool="claude_code", prefix="c", label="x", owner="k", limit_s=9)
        return registry, handoffs.task_registry()

    registry, next_life = asyncio.run(go())
    assert cancelled == ["c1"]
    assert next_life is not registry


def test_the_drawer_shows_the_named_model_from_the_runs_first_step(env):
    env.settings()
    env.fake("hermes", run(stdout=hermes_stream("late"), hold=True))
    enable_hermes(env)

    async def go():
        lv = Live(env.path / "session", trusted=True)
        drawer.attach(lv.s)
        await lv.s._run_tool(CALL, "claude_code", {"task": "ask opus to check the disk"})
        await asyncio.sleep(0)  # one step: the run's first, before anything it awaits
        rows = drawer._handoffs()
        drawer.detach(lv.s)
        await lv.s.close()
        await handoffs.stop_task_registry()  # the hand-off outlives the session: end it
        return rows

    (row,) = asyncio.run(go())
    assert (row["task_id"], row["model"]) == ("c1", OPUS)


def test_a_server_stop_while_a_hand_off_is_starting_finishes_and_leaves_nothing(env, monkeypatch):
    """The stop cancels the run in the window where its child's pipes are connected: the child is
    up with a `sleep` in its group and has not been fed its prompt. The stop must not wait out the
    registry's margin, and nothing of the run may be left (the loop then ends as aiohttp's does)."""
    env.settings()
    fake = env.fake("hermes", run(stdout=hermes_stream("late"), hold=True))
    enable_hermes(env)

    async def go():
        loop = asyncio.get_running_loop()
        up = asyncio.Event()

        async def held(protocol_factory, pipe):
            up.set()  # the child is up, with the `sleep` it started in its group
            await asyncio.Event().wait()  # no pipe is connected: the stop lands here

        monkeypatch.setattr(loop, "connect_read_pipe", held)
        lv = Live(env.path / "session", trusted=True)
        await lv.s._run_tool(CALL, "claude_code", {"task": "check the disk"})
        assert await asyncio.wait_for(up.wait(), 10)
        # its note before it reads its prompt, then the `sleep` it starts at once
        t0 = time.monotonic()
        while not fake.early() and time.monotonic() - t0 < 10:
            await asyncio.sleep(0.02)
        (started,) = fake.early()
        pid = started["pid"]
        while len(group_members(pid)) < 2 and time.monotonic() - t0 < 10:
            await asyncio.sleep(0.02)
        t0 = time.monotonic()
        await handoffs.stop_task_registry()
        took = time.monotonic() - t0
        await lv.s.close()
        return took, pid, await gone(pid, timeout=3), group_members(pid)

    took, pid, ended, left = asyncio.run(go())
    assert took < STOP_S, f"the stop waited {took:.1f} s for the run"
    assert ended, "the child outlived the stop"
    assert left == [], "what the child started outlived the stop"


def held_handoffs(env, monkeypatch):
    """claude_code runs (the hermes plugin's agent) that wait until cancelled; the fake on PATH
    is never run"""

    async def hold(job):
        await asyncio.Event().wait()

    env.settings()
    env.fake("hermes", run(stdout=hermes_stream("unused")))
    enable_hermes(env)
    agent = plugins.current().built_slots["agent"]
    monkeypatch.setitem(
        plugins.current().built_slots, "agent", dataclasses.replace(agent, run=hold)
    )


def rows(result):
    return [(t["task_id"], t["kind"], t["status"]) for t in result["tasks"]]


def test_two_sessions_count_on_from_one_server_count_and_touch_only_their_own(env, monkeypatch):
    held_handoffs(env, monkeypatch)

    async def go():
        one = Live(env.path / "one", trusted=True)
        two = Live(env.path / "two", trusted=True)
        open_ = [one, two]
        try:
            args = {"task": "check the disk"}
            ids = [await lv.s._run_tool(CALL, "claude_code", args) for lv in (one, two)]
            status = await one.s._run_tool(CALL, "task_status", {})
            cancel = await one.s._run_tool(CALL, "cancel_task", {"task_id": "c1"})
            theirs = await two.s._run_tool(CALL, "cancel_task", {"task_id": "c1"})
            after_cancel = await two.s._run_tool(CALL, "task_status", {"task_id": "c2"})
            open_.remove(one)
            await one.s.close()
            key = two.s.session_key
            running = [r["task_id"] for r in two.s.task_registry.running() if r["owner"] == key]
            after_close = await two.s._run_tool(CALL, "task_status", {})
            return ids, status, cancel, theirs, after_cancel, running, after_close
        finally:
            for lv in open_:
                await lv.s.close()

    ids, status, cancel, theirs, after_cancel, running, after_close = asyncio.run(go())
    c1, c2 = ("c1", "claude_code", "running"), ("c2", "claude_code", "running")
    assert ids == [{"task_id": "c1"}, {"task_id": "c2"}]
    assert (rows(status), cancel, theirs) == ([c1], {"ok": True}, {"error": "not found"})
    assert rows(after_cancel) == [c2]
    assert (running, rows(after_close)) == (["c2"], [c2])


def test_task_status_lists_every_running_handoff_and_names_one_by_its_id(env, monkeypatch):
    held_handoffs(env, monkeypatch)

    async def go():
        lv = Live(env.path / "session", trusted=True)
        try:
            for task in ("check the disk", "and the memory?"):
                await lv.s._run_tool(CALL, "claude_code", {"task": task})
            ask = [{}, {"task_id": "c2"}, {"task_id": "c1"}]
            return [await lv.s._run_tool(CALL, "task_status", args) for args in ask]
        finally:
            await lv.s.close()

    every, second, first = asyncio.run(go())
    shape = ["task_id", "kind", "status", "elapsed_s", "session"]
    assert [list(t) for t in every["tasks"]] == [shape] * 2
    c1, c2 = ("c1", "claude_code", "running"), ("c2", "claude_code", "running")
    assert (rows(every), rows(second), rows(first)) == ([c1, c2], [c2], [c1])


@pytest.mark.parametrize("budget", [float("inf"), -1.0, float("nan")], ids=["inf", "neg", "nan"])
def test_a_budget_setting_without_a_usable_bound_offers_no_handoff(env, budget):
    """the agent slot takes a limit from 1 to 3600 s only: with such a budget the hermes plugin
    fills no slot and the session declares no hand-off (before the move, core put a limit the
    registry accepts in its place)"""
    env.settings()
    env.fake("hermes", run(stdout=hermes_stream("Done.")))
    enable_hermes(env, agent_budget_s=budget)

    async def go():
        lv = Live(env.path / "session", trusted=True)
        result = await lv.s._run_tool(CALL, "claude_code", {"task": "check the disk"})
        await lv.s.close()
        return result

    assert plugins.current().built_slots.get("agent") is None
    assert asyncio.run(go()) == {"status": "unavailable"}


def hosted(monkeypatch, *responses):
    """the hosted frontier model answers from a FakeHttp; no socket may connect"""
    monkeypatch.setenv("FIREWORKS_API_KEY", HOSTED_KEY)
    sockets = no_sockets(monkeypatch)
    http = client_sessions(monkeypatch, FakeHttp({"/chat/completions": list(responses)}))
    return http, sockets


def glm(content):
    """a chat-completions body as the hosted model answers"""
    return FakeResponse(body={"choices": [{"message": {"content": content}}]})


def test_core_builds_the_question_a_frontier_runner_gets(env):
    env.settings()
    enable_fireworks(env)
    jobs = []

    async def answer(job):
        jobs.append(job)
        return {"answer": "fine", "confidence": "high"}

    async def go():
        lv = Live(env.path / "session-7", frontier=True)
        try:
            asked_by(lv, answer)
            lv.s.hist = ["User: hi"]
            question = {"question": " is it worth it ", "context": " they are 40 "}
            await lv.s._run_tool(CALL, "ask_frontier", {**question, "depth": "bogus"})
            assert await eventually(finished(lv, "f1"))
            await lv.s._run_tool(CALL, "ask_frontier", {"question": "and now", "depth": "deep"})
            assert await eventually(finished(lv, "f2"))
        finally:
            await lv.s.close()
        return lv

    lv = asyncio.run(go())
    first, second = jobs
    assert isinstance(first, FrontierJob)
    assert (first.question, first.context, first.depth, first.conversation) == (
        "is it worth it",
        " they are 40 ",
        "standard",
        "User: hi",
    )
    assert first.prompt == (
        "The conversation so far:\nUser: hi\n\nQuestion: is it worth it\n\nContext: they are 40"
    )
    assert (first.session_id, first.label, first.task_id) == ("session-7", "is it worth it", "f1")
    assert (second.depth, second.task_id) == ("deep", "f2")
    assert second.prompt == "The conversation so far:\nUser: hi\n\nQuestion: and now"
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.prompt = "x"
    done = [list(e["result"].items()) for e in lv.types("tool") if e["turn"] is None]
    assert done == [
        [("task_id", "f1"), ("answer", "fine"), ("confidence", "high")],
        [("task_id", "f2"), ("answer", "fine"), ("confidence", "high")],
    ]


def test_a_held_question_that_is_discarded_starts_nothing_and_sends_nothing(env, monkeypatch):
    """the Fireworks path costs money per question: a speculative reply asks only once adopted"""
    env.settings()
    http, sockets = hosted(monkeypatch, glm("Yes."))
    enable_fireworks(env)

    async def go():
        lv = Live(env.path / "session", frontier=True)
        try:
            discarded = SimpleNamespace(held=True, turn=SimpleNamespace(id=8))
            args = {"question": "the discarded one"}
            dropped = asyncio.ensure_future(lv.s._run_tool(discarded, "ask_frontier", args))
            await asyncio.sleep(0.2)
            waiting = not dropped.done()
            dropped.cancel()
            await lv.s._run_tool(CALL, "ask_frontier", {"question": "the adopted one"})
            assert await eventually(finished(lv, "f1"), 20)
            tasks = lv.s.task_registry.status(lv.s.session_key)["tasks"]
        finally:
            await lv.s.close()
        return waiting, [t["task_id"] for t in tasks]

    assert asyncio.run(go()) == (True, ["f1"])
    sent = [r["json"]["messages"][1]["content"] for r in http.requests]
    assert sent == ["Question: the adopted one"] and sockets == []


@pytest.mark.parametrize("backend", ["", "hermes"], ids=["hosted", "hermes"])
def test_the_frontier_run_shows_its_model_in_its_first_step(env, monkeypatch, backend):
    env.settings()
    http, _ = hosted(monkeypatch)
    http.routes["/chat/completions"] = lambda req: asyncio.Event().wait()  # never answers
    env.fake("hermes", run(stdout=hermes_stream("late"), hold=True))
    if backend:
        enable_hermes(env, agent=False, frontier=True)
    else:
        enable_fireworks(env)

    async def go():
        lv = Live(env.path / "session", frontier=True)
        try:
            await lv.s._run_tool(CALL, "ask_frontier", {"question": "is it worth it"})
            await asyncio.sleep(0)  # one step: the run's first, before anything it awaits
            rows = lv.s.task_registry.running()
            key = lv.s.session_key
        finally:
            await lv.s.close()
            await handoffs.stop_task_registry()  # the question outlives the session: end it
        return [(r["task_id"], r["detail"]) for r in rows if r["owner"] == key]

    assert asyncio.run(go()) == [("f1", "hermes" if backend else FIREWORKS_MODEL)]


def test_close_leaves_the_sessions_question_running_until_the_server_stops(env, monkeypatch):
    env.settings()
    http, _ = hosted(monkeypatch)
    enable_fireworks(env)
    http.routes["/chat/completions"] = lambda req: asyncio.Event().wait()  # never answers

    async def go():
        lv = Live(env.path / "session", frontier=True)
        try:
            await lv.s._run_tool(CALL, "ask_frontier", {"question": "is it worth it"})
            assert await eventually(lambda: http.requests, 20)
            registry, key = lv.s.task_registry, lv.s.session_key
        finally:
            await lv.s.close()
        log = env.path / "data" / "fireworks" / "frontier_tasks.jsonl"
        after = (registry.status(key), [(x["owner"], x["task_id"]) for x in registry.running()])
        logged_at_close = log.exists()
        await handoffs.stop_task_registry()
        assert await eventually(log.exists, 20)
        return log.read_text(), after, logged_at_close

    log, after, logged_at_close = asyncio.run(go())
    assert after == ({"tasks": []}, [(None, "f1")]) and not logged_at_close
    assert '"cancelled": true' in log


async def _quiet(*args, **kwargs):
    return None


def test_only_a_page_session_with_the_key_adopts_an_orphaned_question(env, monkeypatch):
    """a page without the key and an API client both declare ask_frontier, yet neither takes
    over a closed session's question: its answer must never reach them"""
    from speakrail.harness import cascade
    from speakrail.harness import session as MS

    env.settings()
    http, _ = hosted(monkeypatch)
    enable_fireworks(env)
    http.routes["/chat/completions"] = lambda req: asyncio.Event().wait()  # never answers
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY", raising=False)
    server_args(monkeypatch)
    built = []
    with monkeypatch.context() as m:
        m.setattr(MS, "MicroSession", lambda *a, mcfg=None, **k: built.append(mcfg))
        server.make_live_session(lambda *_: None, default_tools=True)
    keyless = server.micro_cfg({}, SimpleNamespace(silence_ms=1000))
    monkeypatch.setattr(cascade.Session, "start", _quiet)
    as_made = [(c.trusted, c.adopt_tasks) for c in (built[0], keyless)] + [(True, True)]

    async def go():
        # a page with the key asks: the only asker whose orphans may be adopted
        asker = Live(env.path / "asker", frontier=True, trusted=True, adopt_tasks=True)
        try:
            await asker.s._run_tool(CALL, "ask_frontier", {"question": "is it worth it"})
            assert await eventually(lambda: http.requests, 20)
        finally:
            await asker.s.close()
        owners = []
        try:
            for n, (trusted, adopt) in enumerate(as_made):
                lv = Live(env.path / f"s{n}", frontier=True, trusted=trusted, adopt_tasks=adopt)
                lv.s.llm.warm = _quiet
                try:
                    await lv.s.start()
                    declared = "ask_frontier" in lv.s.handoff_runners
                    key, running = lv.s.session_key, lv.s.task_registry.running()
                    owners.append((declared, [r["task_id"] for r in running if r["owner"] == key]))
                finally:
                    await lv.s.close()
        finally:
            await handoffs.stop_task_registry()
        return owners

    assert asyncio.run(go()) == [(True, []), (True, []), (True, ["f1"])]


def test_question_ids_count_per_server_apart_from_handoffs_and_list_after_them(env):
    env.settings()
    env.fake("hermes", run(stdout=hermes_stream("unused")))
    env.mp.setenv("FIREWORKS_API_KEY", HOSTED_KEY)
    enable_hermes(env, fireworks=True)

    async def hold(job):
        await asyncio.Event().wait()

    async def go():
        seen = []
        for name in ("one", "two"):
            lv = Live(env.path / name, frontier=True, trusted=True)
            try:
                asked_by(lv, hold)
                answered_by(lv, hold)
                for tool, args in (
                    ("ask_frontier", {"question": "is it worth it"}),
                    ("claude_code", {"task": "check the disk"}),
                    ("ask_frontier", {"question": "and now"}),
                ):
                    seen.append((await lv.s._run_tool(CALL, tool, args))["task_id"])
                status = await lv.s._run_tool(CALL, "task_status", {})
                seen.append([(t["task_id"], t["kind"]) for t in status["tasks"]])
            finally:
                await lv.s.close()
        return seen

    one = [("c1", "claude_code"), ("f1", "ask_frontier"), ("f2", "ask_frontier")]
    two = [("c2", "claude_code"), ("f3", "ask_frontier"), ("f4", "ask_frontier")]
    assert asyncio.run(go()) == ["f1", "c1", "f2", one, "f3", "c2", "f4", two]


def started_limits(env, monkeypatch, backend):
    """the limit_s the registry is given for a quick question with this frontier backend"""
    env.settings()
    if backend:
        enable_hermes(env, agent=False, frontier=True)
    else:
        enable_fireworks(env)
    monkeypatch.setattr(handoffs, "_registry", None)
    registry, limits = handoffs.task_registry(), []
    start = registry.start

    def spy(work, **kw):
        limits.append(kw["limit_s"])
        return start(work, **kw)

    monkeypatch.setattr(registry, "start", spy)

    async def hold(job):
        await asyncio.Event().wait()

    async def go():
        lv = Live(env.path / "session", frontier=True)
        try:
            asked_by(lv, hold)
            args = {"question": "is it worth it", "depth": "quick"}
            await lv.s._run_tool(CALL, "ask_frontier", args)
        finally:
            await lv.s.close()

    asyncio.run(go())
    return limits


def test_a_hosted_question_is_bounded_by_three_deepest_posts_and_the_pauses_between(
    env, monkeypatch
):
    hosted(monkeypatch)
    assert started_limits(env, monkeypatch, "") == [3 * TIMEOUT_S["deep"] + 3 + 6]


def test_a_hermes_question_is_bounded_by_one_run_at_the_deepest_limit(env, monkeypatch):
    env.fake("hermes", run(stdout=hermes_stream("unused")))
    assert started_limits(env, monkeypatch, "hermes") == [TIMEOUT_S["deep"]]


def test_the_frontier_depths_are_the_catalogs_and_the_hosted_tables_have_each(env):
    enable_fireworks(env)
    ask = sys.modules["nova_plugins.fireworks.ask"]
    assert ask.TIMEOUT_S == TIMEOUT_S
    assert handoff_jobs.FRONTIER_DEPTHS == ("quick", "standard", "deep")
    declared = CAT["ask_frontier"]["args"]["depth?"]
    assert declared == "enum:" + "|".join(handoff_jobs.FRONTIER_DEPTHS)
    tables = (ask.EFFORT, ask.MAX_TOKENS, ask.TIMEOUT_S)
    assert [tuple(table) for table in tables] == [handoff_jobs.FRONTIER_DEPTHS] * 3

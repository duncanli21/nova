"""The claude_code hand-off in a live session: the claude_code plugin (plugins/claude_code, enabled
and filling the agent slot) and its wiring in harness/session.py, drawer.py. Moved from
nova_core/tests/test_handoff_claude.py with the runner; the runner's own pins went with it to
plugins/claude_code/tests. A fake `claude` (handoff_fakes.FakeCLI) is first on the PATH the plugin
finds the program by (shutil.which when it is loaded) and the child inherits; every test checks the
fake's own record of the run, so the refusing stand-in that check runs put on PATH can never be what
answered. Result dicts are compared with their key order: the trained model saw that shape."""

import asyncio
import dataclasses
import itertools
import json
import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import (  # noqa: E402
    FakeCLI,
    FakeHttp,
    FakeResponse,
    Live,
    claude_answer,
    client_sessions,
    eventually,
    gone,
    hermes_stream,
    run,
    server_args,
)
from speakrail import plugins  # noqa: E402
from speakrail.harness import async_results, cascade, drawer, handoffs  # noqa: E402
from speakrail.harness.core_tools import CORE_TOOL_NAMES  # noqa: E402
from speakrail.plugin_api.testing import FakeAgent  # noqa: E402
from speakrail.plugins import TaskRegistry  # noqa: E402
from speakrail.plugins.held import HELD_FAILED, HELD_FINISHED, ORPHAN_KEEP_S  # noqa: E402

SHIPPED = Path(__file__).resolve().parents[1] / "plugins"

ANSWER = claude_answer("The disk is 41% full.")
CALL = SimpleNamespace(
    held=False, turn=SimpleNamespace(id=7)
)  # the reply a tool call came from (adopted)
PAGES = itertools.count(1)  # each page session's own log folder
# handoff_jobs.py, copied
CONVERSATION = "\n\nThe conversation so far (speech recognition, may contain errors):\n"


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(
        home=str(tmp_path / "home"),
        plugin_data_dir=str(tmp_path / "data"),
        plugin_dirs=str(SHIPPED),
    )
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    # the parent's variables the scenario checks a Claude Code child does not see, and one it must
    # (every kind the child loses is pinned at the plugin: plugins/claude_code/tests/test_runner.py)
    for k in ("ANTHROPIC_API_KEY", "CLAUDECODE"):
        monkeypatch.setenv(k, "marker")
    monkeypatch.setenv("NOVA_TEST_VISIBLE", "yes")
    yield tmp_path
    plugins.activate(plugins.Registry())


@pytest.fixture
def claude(env, monkeypatch):
    """claude(*runs): the fake `claude`, first on PATH; a held run left behind by a failing test is
    killed after it"""
    made = []

    def make(*runs):
        made.append(
            FakeCLI(env, "claude", *runs, show_env=("NOVA_TEST_VISIBLE",)).on_path(monkeypatch)
        )
        return made[-1]

    yield make
    for fake in made:
        fake.kill_leftovers()


def enable_claude_code(tmp_path, fireworks=None, **settings):
    """the claude_code plugin enabled (working in tmp_path) as the active registry, as the server
    loads it at start-up; with `fireworks`, that plugin's table too"""
    entry = {"enabled": True, "cwd": str(tmp_path), **settings}
    tables = {"claude_code": entry, **({"fireworks": fireworks} if fireworks else {})}
    registry = plugins.load(
        [SHIPPED],
        tables,
        reserved_tools=CORE_TOOL_NAMES,
        context=plugins.app_context,
    )
    assert [s.state for s in registry.statuses if s.name == "claude_code"] == ["on"], (
        registry.statuses
    )
    plugins.activate(registry)


def live(tmp_path, **settings):
    """a page session that presented the access key, with the plugin loaded now (it finds `claude`
    on PATH as it loads); before anything can run, the runner must have found the fake under
    tmp_path (never a real claude)"""
    enable_claude_code(tmp_path, **settings)
    lv = Live(tmp_path / "session", trusted=True, adopt_tasks=True)
    assert runner_of(lv).bin == str(tmp_path / "fake-claude" / "claude")
    return lv


async def call(lv, name, **args):
    return await lv.s._run_tool(CALL, name, args)


def done_of(lv, tid="c1"):
    return lambda: tasks_of(lv)[tid]["status"] != "running"


def runner_of(lv):
    """the session's claude_code runner (the plugin's provider behind what core read of it at load),
    or None"""
    agent = lv.s.handoff_runners.get("claude_code")
    return agent.run.__self__ if agent is not None else None


def resume_of(lv):
    """the Claude Code session the session's current conversation resumes, or None"""
    return runner_of(lv).sessions.get(f"{lv.s.session_key}#{lv.s.n_resets}")


def tasks_of(lv):
    """the session's hand-offs as the task registry lists them, by id"""
    return {t["task_id"]: t for t in lv.s.task_registry.status(lv.s.session_key)["tasks"]}


def logged_tasks(tmp_path):
    """after close(), which makes the registry forget the session's tasks: how each logged task
    ended, by id"""
    return {
        r["task_id"]: {
            "status": "cancelled"
            if r.get("cancelled")
            else "failed"
            if "error" in r["result"]
            else "done"
        }
        for r in log_records(tmp_path)
    }


def tool_events(lv):
    return lv.types("tool")


def log_records(tmp_path):
    f = tmp_path / "data" / "claude_code" / "claude_tasks.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def ran_the_fake(fake, n):
    """the fake (not the stand-in, not a real claude) ran exactly n times"""
    runs = fake.runs()
    assert [r["argv"][0] for r in runs] == [str(fake.bin)] * n
    return runs


# ------------------------------------------------------------------ the scenario (was
# test_session.py's scenario_claude)
def test_scenario_claude(claude, env):
    """a spoken request becomes a claude_code call: its task_id at once and the reply goes on; the
    result arrives later as an async result in the user stream, a decision follows and the model
    reports it; the child gets no API key and no parent Claude Code variables; the next task resumes
    the same Claude session"""
    fake = claude(run(stdout=ANSWER, hold=True), run(stdout=ANSWER))

    async def go():
        lv = live(env)
        lv.start()
        await lv.turn("Ask", "Claude", "about", "the", "disk.")
        assert await lv.until(
            lambda: "Asking Claude." in lv.s.ctx.render() and lv.s.R is None
        )  # its reply played out
        fake.release()
        assert await lv.until(lambda: "Claude says the disk is fine." in lv.s.ctx.render())
        first = resume_of(lv)
        lv.s._start_handoff("and the memory?")  # a second task resumes the Claude session
        assert await eventually(done_of(lv, "c2"))
        ctx = lv.s.ctx.render()
        await lv.s.close()
        return lv, ctx, first

    lv, ctx, first = asyncio.run(go())
    runs = ran_the_fake(fake, 2)
    # the task_id response
    assert 'response:claude_code{task_id:<|"|>c1<|"|>}<tool_response|>Asking Claude.' in ctx
    # the trained async-result shape, in the user stream
    assert (
        '<|turn>user\n<|tool_response>response:claude_code{answer:<|"|>The disk is 41% full.<|"|>,'
        'task_id:<|"|>c1<|"|>}'
        "<tool_response|>"
    ) in ctx.replace(" [->listen]", "")
    # the report
    assert "<|turn>model\nClaude says the disk is fine.<turn|>" in ctx
    tools = tool_events(lv)
    assert [(t["turn"], t["name"], t["result"]) for t in tools[:2]] == [
        (0, "claude_code", {"task_id": "c1"}),
        (None, "claude_code", {"task_id": "c1", "answer": "The disk is 41% full."}),
    ]
    # the prompt: the task the model gave, then the conversation so far (session.hist, as the user
    # said it)
    assert (
        runs[0]["argv"][2] == "check the disk" + CONVERSATION + "User: Ask Claude about the disk."
    )
    # no API key and no parent Claude Code variables in the child
    assert "ANTHROPIC_API_KEY" not in runs[0]["env"] and "CLAUDECODE" not in runs[0]["env"]
    # the second task resumes s-test
    assert first == "s-test"
    assert "--resume" not in runs[0]["argv"] and runs[1]["argv"][-2:] == ["--resume", "s-test"]
    # claude_tasks.jsonl written
    assert [r["task_id"] for r in log_records(env)] == ["c1", "c2"]


def test_a_result_that_arrives_while_a_reply_plays_goes_in_after_it(claude, env):
    """the async result waits for the reply that is playing, then goes into the user stream and the
    history"""
    fake = claude(run(stdout=ANSWER, hold=True))

    async def go():
        lv = live(env)
        lv.start()
        lv.hub.worker.gate = asyncio.Event()  # "Asking Claude." plays until the result is in
        await lv.turn("Ask", "Claude", "about", "the", "disk.")
        assert await lv.until(lambda: lv.s.R is not None and lv.played and fake.runs())
        fake.release()
        assert await lv.until(
            lambda: any("(claude_code task c1 finished" in x for x in lv.s.tl), timeout=20
        )
        lv.hub.worker.gate.set()
        assert await lv.until(lambda: "Claude says the disk is fine." in lv.s.ctx.render())
        ctx, hist, tl = lv.s.ctx.render(), list(lv.s.hist), [x[10:] for x in lv.s.tl]
        await lv.s.close()
        return ctx, hist, tl

    ctx, hist, tl = asyncio.run(go())
    finished = tl.index(
        '    (claude_code task c1 finished: {"task_id": "c1", "answer": "The disk is 41% full."})'
    )
    assert finished < tl.index("(reply ends)") < tl.index("tool result claude_code (async)")
    assert (
        'Asking Claude.<turn|>\n<|turn>user\n<|tool_response>response:claude_code{answer:<|"|>'
        "The disk is 41% full."
        '<|"|>,task_id:<|"|>c1<|"|>}<tool_response|>'
    ) in ctx.replace(" [->listen]", "")
    assert 'Result of claude_code: {"task_id": "c1", "answer": "The disk is 41% full."}' in hist


def test_only_a_valid_access_key_gives_a_session_the_handoff(claude, env, monkeypatch):
    """server.micro_cfg: a session is trusted only with the access key (?ck=); with the claude_code
    plugin enabled, only a trusted session declares the hand-off"""
    from speakrail.harness import server

    claude(run(stdout=ANSWER))
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")
    args = SimpleNamespace(
        mt_url="http://127.0.0.1:8001/v1/completions",
        undo_words=2,
        persona="nova",
        persona_default="nova",
        no_interject=False,
        notes=False,
        no_phrase_cache=True,
        safety_yield_s=1.5,
    )
    monkeypatch.setattr(server, "ARGS", args)

    def micro(q):
        return server.micro_cfg(q, SimpleNamespace(silence_ms=1000))

    assert [
        micro({}).trusted,
        micro({"ck": "wrong"}).trusted,
        micro({"ck": "right-key"}).trusted,
    ] == [False, False, True]
    on, off = micro({"ck": "right-key"}), micro({"ck": "wrong"})
    monkeypatch.delenv("SPEAKRAIL_ACCESS_KEY")
    assert micro({"ck": "right-key"}).trusted is False  # no key on the server refuses every key
    enable_claude_code(env)

    async def go():
        made = []
        for m in (on, off):
            lv = Live(
                env / f"session-{len(made)}",
                **{f.name: getattr(m, f.name) for f in dataclasses.fields(m) if f.name != "bias"},
            )
            made.append(
                (
                    runner_of(lv) is not None,
                    "declaration:claude_code{" in lv.s.ctx.render(),
                    [await call(lv, name, task_id="c1") for name in ("task_status", "cancel_task")],
                )
            )
            await lv.s.close()
        return made

    unavailable = {"status": "unavailable"}  # off has neither the hand-off nor ask_frontier
    assert asyncio.run(go()) == [
        (True, True, [{"error": "not found"}] * 2),
        (False, False, [unavailable] * 2),
    ]


def test_without_the_plugin_no_handoff_and_with_it_exactly_one(claude, env):
    """Claude Code is the plugin now, and core has no hand-off of its own to fall through to
    (before Task 10: the old --claude switch alone declared none); with the plugin enabled the
    session has its one hand-off"""
    claude(run(stdout=ANSWER))

    async def declared(name):
        lv = Live(env / name, trusted=True)
        try:
            return lv.s.ctx.render().count("declaration:claude_code{"), runner_of(lv)
        finally:
            await lv.s.close()

    async def go():
        before = await declared("old")
        enable_claude_code(env)
        return before, await declared("both")

    (before, no_runner), (after, runner) = asyncio.run(go())
    assert (before, no_runner) == (0, None)
    assert after == 1 and type(runner).__name__ == "ClaudeTasks"


# ------------------------------------------------------------------ the child process
def test_the_conversation_sent_is_the_last_30_lines_after_the_task_and_its_context(claude, env):
    fake = claude(run(stdout=ANSWER))
    lines = [f"User: line {i}" for i in range(31)]

    async def go():
        lv = live(env)
        lv.s.hist = list(lines)
        await call(lv, "claude_code", task="check the disk", context="the big one")
        assert await eventually(done_of(lv))
        await lv.s.close()

    asyncio.run(go())
    (r,) = ran_the_fake(fake, 1)
    assert r["argv"][2] == (
        "check the disk\n\nContext: the big one\n\nThe conversation so far (speech recognition, "
        "may contain errors):\n" + "\n".join(f"User: line {i}" for i in range(1, 31))
    )
    assert "User: line 0\n" not in r["argv"][2]  # the 31st-oldest line is not sent


def test_an_empty_task_starts_nothing(claude, env):
    fake = claude(run(stdout=ANSWER))

    async def go():
        lv = live(env)
        result = await call(lv, "claude_code", task="  ")
        await asyncio.sleep(0.1)  # a wrongly started run would have recorded by now
        await lv.s.close()
        return lv, result

    lv, result = asyncio.run(go())
    assert list(result.items()) == [("error", "empty task")]
    assert fake.runs() == [] and fake.early() == [] and logged_tasks(env) == {}


def test_a_held_speculative_reply_starts_the_task_only_once_adopted(claude, env):
    """a call from a speculative reply waits until the reply is adopted; a discarded one (its tool
    task cancelled) never starts a run"""
    fake = claude(run(stdout=ANSWER))

    async def go():
        lv = live(env)
        held = SimpleNamespace(held=True, turn=SimpleNamespace(id=7))
        waiting = asyncio.ensure_future(
            lv.s._run_tool(held, "claude_code", {"task": "check the disk"})
        )
        await asyncio.sleep(0.2)
        before = (fake.early(), dict(tasks_of(lv)))
        held.held = False  # adopted
        result = await waiting
        assert await eventually(done_of(lv))
        discarded = SimpleNamespace(held=True, turn=SimpleNamespace(id=8))
        dropped = asyncio.ensure_future(
            lv.s._run_tool(discarded, "claude_code", {"task": "and the memory?"})
        )
        await asyncio.sleep(0.1)
        dropped.cancel()  # what discarding a speculative reply does
        await asyncio.sleep(0.2)
        await lv.s.close()
        return lv, before, result

    lv, before, result = asyncio.run(go())
    assert before == ([], {})
    assert list(result.items()) == [("task_id", "c1")]
    assert len(ran_the_fake(fake, 1)) == 1 and list(logged_tasks(env)) == ["c1"]


# ------------------------------------------------------------------ results, key order included
def test_an_answer_comes_back_as_task_id_then_answer_on_the_page_the_timeline_and_the_queue(
    claude, env
):
    fake = claude(run(stdout=ANSWER, hold=True))

    async def go():
        lv = live(env)
        drawer.attach(lv.s)
        first = await call(lv, "claude_code", task="check the disk")
        assert await eventually(lambda: fake.runs())  # the run has shown its text in the drawer
        running = (
            lv.s.live_status()["tasks_running"],
            drawer.snapshot()["handoffs"],
            list(lv.s.inq),
        )
        fake.release()
        assert await eventually(done_of(lv))
        after = (lv.s.live_status()["tasks_running"], drawer.snapshot()["handoffs"])
        drawer.detach(lv.s)
        await lv.s.close()
        return lv, first, running, after

    lv, first, (tasks_running, handoffs, inq_before), after = asyncio.run(go())
    ran_the_fake(fake, 1)
    assert list(first.items()) == [("task_id", "c1")]
    # while it runs (no model setting: the drawer says the CLI's default)
    assert tasks_running == ["claude_code:c1 0s"]
    assert [list(h.items()) for h in handoffs] == [
        [
            ("task_id", "c1"),
            ("kind", "claude_code"),
            ("model", "Claude Code's default model"),
            ("age_s", 0),
            ("status", "running"),
            ("open", ""),  # a keyed page's row; Claude Code names no session to open
        ]
    ]
    assert inq_before == []
    assert after == ([], [])
    result = {"task_id": "c1", "answer": "The disk is 41% full."}
    call_ev, done_ev = tool_events(lv)
    assert list(call_ev) == ["type", "turn", "name", "args", "result", "t", "ms", "store"]
    assert (call_ev["turn"], call_ev["args"], call_ev["result"], call_ev["store"]) == (
        7,
        {"task": "check the disk"},
        first,
        {},
    )
    assert list(done_ev) == ["type", "turn", "name", "args", "result", "t", "ms", "store"]
    assert (done_ev["turn"], done_ev["name"], done_ev["args"], done_ev["store"]) == (
        None,
        "claude_code",
        {"task_id": "c1"},
        {},
    )
    assert list(done_ev["result"].items()) == list(result.items())
    assert isinstance(done_ev["ms"], int)
    lines = [x[10:] for x in lv.s.tl]  # after the "%8.2f  " session time
    assert '    TOOL claude_code{"task": "check the disk"} -> {"task_id": "c1"}' in lines
    assert (
        '    (claude_code task c1 finished: {"task_id": "c1", "answer": "The disk is 41% full."})'
        in lines
    )
    assert lv.s.inq == [("async", "claude_code", result)]
    (rec,) = log_records(env)
    assert list(rec) == [
        "task_id",
        "asked_in",
        "task",
        "resume",
        "t_start",
        "rc",
        "cost_usd",
        "turns",
        "session_id",
        "stderr",
        "result",
        "elapsed_s",
    ]
    assert rec["asked_in"] == "session"  # the session's id: its log folder's name
    assert (
        rec["task"],
        rec["resume"],
        rec["rc"],
        rec["turns"],
        rec["session_id"],
        rec["result"],
    ) == ("check the disk", None, 0, 2, "s-test", result)


@pytest.mark.parametrize(
    "behaviour,error,detail",
    [
        (run(stderr="boom\n", exit=1), "failed", "boom"),
        (run(exit=1), "failed", "exit code 1"),
        (
            run(stdout="this is not json"),
            "returned no usable answer",
            "this is not json",
        ),  # unreadable, exit 0
        (
            run(
                stdout=claude_answer(
                    "Credit balance is too low", session_id="s-err", is_error=True
                ),
                exit=1,
            ),
            "failed",
            "Credit balance is too low",
        ),
        (
            run(stderr="a" * 700 + "b" * 300 + "\n", exit=1),
            "failed",
            "b" * 300,
        ),  # stderr's last 300
        (
            run(stdout=claude_answer("c" * 1000, is_error=True), exit=1),
            "failed",
            "c" * 400,
        ),  # cut at 400
    ],
    ids=["exit-1", "exit-1-silent", "unreadable", "is-error", "long-stderr", "long-error"],
)
def test_a_failed_run_comes_back_as_task_id_then_error(claude, env, behaviour, error, detail):
    """the model gets the fixed wording of the kind of failure; the raw text goes only to the log
    record"""
    fake = claude(behaviour)

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        assert await eventually(done_of(lv))
        status = await call(lv, "task_status", task_id="c1")
        await lv.s.close()
        return lv, status

    lv, status = asyncio.run(go())
    ran_the_fake(fake, 1)
    (_, done_ev) = tool_events(lv)[:2]
    assert list(done_ev["result"].items()) == [("task_id", "c1"), ("error", error)]
    assert lv.s.inq == [("async", "claude_code", done_ev["result"])]
    assert status["tasks"][0]["status"] == "failed"
    (rec,) = log_records(env)
    assert (rec["error_detail"], rec["result"]) == (detail, done_ev["result"])


def test_a_long_answer_is_cut_at_1500_characters(claude, env):
    fake = claude(run(stdout=claude_answer("d" * 2000)))

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        assert await eventually(done_of(lv))
        await lv.s.close()
        return lv

    lv = asyncio.run(go())
    ran_the_fake(fake, 1)
    assert list(tool_events(lv)[1]["result"].items()) == [("task_id", "c1"), ("answer", "d" * 1500)]


def test_a_run_over_its_time_limit_is_killed_with_its_group_and_says_timed_out(claude, env):
    fake = claude(run(stdout=ANSWER, hold=True))

    async def go():
        # the limit_s setting; 3 s leaves the fake more than 2 s past its Python start to record its
        # run and install its
        # SIGTERM handler before the kill
        lv = live(env, limit_s=3.0)
        assert lv.s.handoff_runners["claude_code"].limit_s == runner_of(lv).timeout_s == 3.0
        await call(lv, "claude_code", task="check the disk")
        assert await eventually(done_of(lv), 20)
        (r,) = ran_the_fake(fake, 1)
        killed = await gone(r["pid"], r["kid"], timeout=20)
        await lv.s.close()
        return lv, killed

    lv, killed = asyncio.run(go())
    assert killed
    assert fake.terminated(fake.runs()[0]["pid"])  # SIGTERM, not SIGKILL
    assert list(tool_events(lv)[1]["result"].items()) == [("task_id", "c1"), ("error", "timed out")]
    assert logged_tasks(env)["c1"]["status"] == "failed"


def test_a_claude_that_cannot_start_comes_back_as_an_error(claude, env):
    """the `claude` found when the plugin loaded can no longer be run (no fallback is tried)"""
    fake = claude(run(stdout=ANSWER))

    async def go():
        lv = live(env)
        fake.bin.chmod(0o644)
        await call(lv, "claude_code", task="check the disk")
        assert await eventually(done_of(lv))
        await lv.s.close()
        return lv

    lv = asyncio.run(go())
    assert fake.runs() == []
    assert list(tool_events(lv)[1]["result"].items()) == [
        ("task_id", "c1"),
        ("error", "could not start"),
    ]
    (rec,) = log_records(env)
    assert rec["error_detail"] == f"PermissionError: [Errno 13] Permission denied: '{fake.bin}'"


# ------------------------------------------------------------------ task_status, cancel_task
def test_task_status_with_and_without_an_id_and_for_an_unknown_one(claude, env):
    fake = claude(run(stdout=ANSWER, hold=True))

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        running = [
            await call(lv, "task_status"),
            await call(lv, "task_status", task_id="c1"),
            await call(lv, "task_status", task_id="c9"),
            await call(lv, "task_status", task_id="zz"),
        ]
        fake.release()
        assert await eventually(done_of(lv))
        done = await call(lv, "task_status")
        await lv.s.close()
        return running, done

    running, done = asyncio.run(go())
    entry = {"task_id": "c1", "kind": "claude_code", "status": "running", "elapsed_s": 0}
    one = json.dumps({"tasks": [entry | {"session": ""}]})
    assert [json.dumps(r) for r in running] == [
        one,
        one,
        '{"error": "not found"}',
        '{"error": "not found"}',
    ]
    (t,) = done["tasks"]
    assert list(t) == ["task_id", "kind", "status", "elapsed_s", "session"]
    assert t["status"] == "done" and isinstance(t["elapsed_s"], float)


def test_cancel_task_kills_the_group_and_no_result_is_spoken(claude, env):
    fake = claude(run(stdout=ANSWER, hold=True))

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        assert await eventually(lambda: fake.runs())
        answers = [
            await call(lv, "cancel_task", task_id="c1"),
            await call(lv, "cancel_task", task_id="c1"),
            await call(lv, "cancel_task", task_id="c9"),
            await call(lv, "cancel_task", task_id="zz"),
        ]
        (r,) = fake.runs()
        killed = await gone(r["pid"], r["kid"])
        await asyncio.sleep(0.1)  # a result would be queued by now
        status = await call(lv, "task_status", task_id="c1")
        await lv.s.close()
        return lv, answers, killed, status

    lv, answers, killed, status = asyncio.run(go())
    assert [json.dumps(a) for a in answers] == [
        '{"ok": true}',
        '{"error": "already done"}',
        '{"error": "not found"}',
        '{"error": "not found"}',
    ]
    assert killed
    assert fake.terminated(fake.runs()[0]["pid"])  # SIGTERM, not SIGKILL
    assert lv.s.inq == [] and [e for e in tool_events(lv) if e["turn"] is None] == []
    assert not any("finished" in x for x in lv.s.tl)
    assert status["tasks"][0]["status"] == "cancelled"
    (rec,) = log_records(env)
    assert rec["cancelled"] is True and "result" not in rec


def test_a_drawer_cancel_kills_the_group_and_nothing_is_spoken(claude, env, monkeypatch):
    """the drawer's Cancel (POST /api/tasks/cancel with the access key) stops the hand-off the
    same way cancel_task does"""
    fake = claude(run(stdout=ANSWER, hold=True))
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "drawer-key")

    async def go():
        lv = live(env)
        drawer.attach(lv.s)
        app = web.Application()
        drawer.add_routes(app)
        try:
            await call(lv, "claude_code", task="check the disk")
            assert await eventually(lambda: fake.runs())
            async with TestClient(TestServer(app)) as client:
                url = "/api/tasks/cancel?ck=drawer-key"
                answers = []
                for tid in ("c1", "c1", "c9"):
                    r = await client.post(url, json={"task_id": tid})
                    answers.append((r.status, await r.json()))
            (r,) = fake.runs()
            killed = await gone(r["pid"], r["kid"])
            await asyncio.sleep(0.1)  # a result would be queued by now
            status = await call(lv, "task_status", task_id="c1")
        finally:
            drawer.detach(lv.s)
            await lv.s.close()
        return lv, answers, killed, status

    lv, answers, killed, status = asyncio.run(go())
    assert answers == [
        (200, {"ok": True}),
        (200, {"error": "already done"}),
        (404, {"error": "no such task"}),
    ]
    assert killed and fake.terminated(fake.runs()[0]["pid"])  # SIGTERM to the group
    assert lv.s.inq == [] and [e for e in tool_events(lv) if e["turn"] is None] == []
    assert not any("finished" in x for x in lv.s.tl)
    assert status["tasks"][0]["status"] == "cancelled"
    (rec,) = log_records(env)
    assert rec["cancelled"] is True and "result" not in rec


# ------------------------------------------------------------------ close, reload, server stop
async def quiet(*args, **kwargs):
    return None


async def opened(lv, monkeypatch) -> list:
    """the session's start() as the server calls it (no ASR, no vLLM warm-up) -> what it queues
    for the model, as it is queued"""
    pushed = []
    monkeypatch.setattr(cascade.Session, "start", quiet)
    lv.s.llm.warm = quiet
    lv.s._push = pushed.append
    await lv.s.start()
    return pushed


def page(env, key=True):
    """a page session as the server makes it: with the access key it may adopt orphans"""
    return Live(env / f"page-{next(PAGES)}", trusted=key, adopt_tasks=key)


MARKER = "MARKER-41-percent"  # the fake's answer: never spoken or shown unasked
MARKED = claude_answer(f"{MARKER} of the disk is used.")


def held_notice(failed=False, task_id="c1", label="check the disk"):
    """the one async result an adopter is given: the trained {task_id, answer} shape"""
    text = (HELD_FAILED if failed else HELD_FINISHED).format(label=label)
    return {"task_id": task_id, "answer": text}


def heard_and_shown(lv, pushed) -> str:
    """everything the model was given and the page was sent, as text"""
    return json.dumps([pushed, lv.events, lv.s.tl], default=str)


@pytest.mark.parametrize("lookup", ["c1", "THE DISK"])
def test_a_reload_during_a_handoff_gives_one_notice_then_the_answer_on_request(
    claude, env, monkeypatch, lookup
):
    """closing the page stops nothing: the child runs on, once; the next session with the key
    adopts the task and, when it ends, hears a notice without the answer; one without the key and
    an API session open at the same time, each offered ask_frontier (so each has a notice
    channel), hear nothing; the answer comes when asked for"""
    fake = claude(run(stdout=MARKED, hold=True))
    client_sessions(monkeypatch, FakeHttp({}))  # the frontier is never asked here
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw-test-key")
    enable_claude_code(env, fireworks={"enabled": True})
    cfgs = server_cfgs(monkeypatch)

    async def go():
        lv = session_of(env, cfgs["key"])
        assert runner_of(lv).bin == str(env / "fake-claude" / "claude")
        try:
            await call(lv, "claude_code", task="check the disk")
            assert await eventually(lambda: fake.runs())
        finally:
            await lv.s.close()
        (r,) = fake.runs()
        alive_after_close = not await gone(r["pid"], timeout=0.2)
        new, keyless, api = (session_of(env, cfgs[k]) for k in ("key", "nokey", "api"))
        tools = [sorted(s.s.handoff_runners) for s in (new, keyless, api)]
        try:
            heard = [await opened(s, monkeypatch) for s in (new, keyless, api)]
            fake.release()
            assert await eventually(lambda: heard[0])
            await asyncio.sleep(0.1)  # a second notice would be queued by now
            unasked = heard_and_shown(new, heard[0])
            notices = new.types("notice")
            asked = await call(new, "task_status", task_id=lookup)
            theirs = [await call(s, "task_status", task_id=lookup) for s in (keyless, api)]
            others = [heard_and_shown(s, h) for s, h in ((keyless, heard[1]), (api, heard[2]))]
        finally:
            for s in (new, keyless, api):
                await s.s.close()
        return alive_after_close, tools, heard, unasked, notices, asked, theirs, others, lv

    alive_after_close, tools, heard, unasked, notices, asked, theirs, others, lv = asyncio.run(go())
    assert tools == [["ask_frontier", "claude_code"], ["ask_frontier"], ["ask_frontier"]]
    assert alive_after_close
    ran_the_fake(fake, 1)  # no re-run
    assert heard == [[[("async", "claude_code", held_notice())]], [], []]
    assert list(heard[0][0][0][2]) == ["task_id", "answer"]
    assert notices == [{"type": "notice", "text": held_notice()["answer"]}]
    assert MARKER not in unasked
    (entry,) = asked["tasks"]
    assert list(entry) == ["task_id", "kind", "status", "elapsed_s", "session", "answer"]
    assert (entry["task_id"], entry["status"]) == ("c1", "done") and MARKER in entry["answer"]
    assert theirs == [{"error": "not found"}] * 2
    assert all(MARKER not in text and HELD_FINISHED[:20] not in text for text in others)
    assert [e for e in tool_events(lv) if e["turn"] is None] == []
    assert "cancelled" not in log_records(env)[0]


def test_two_reloads_after_a_held_handoff_give_one_notice_and_keep_the_answer(
    claude, env, monkeypatch
):
    claude(run(stdout=MARKED))

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        await lv.s.close()  # at once: the answer comes with no one there
        assert await eventually(lambda: not lv.s.task_registry.running())
        first, second = page(env), page(env)
        heard = [await opened(first, monkeypatch)]
        await first.s.close()  # before the notice could be spoken
        heard.append(await opened(second, monkeypatch))
        await second.s.close()
        third = page(env)
        heard.append(await opened(third, monkeypatch))
        asked = await call(third, "task_status", task_id="disk")
        await third.s.close()
        return heard, asked

    heard, asked = asyncio.run(go())
    assert heard == [[[("async", "claude_code", held_notice())]], [], []]
    assert MARKER in asked["tasks"][0]["answer"]


def test_a_handoff_that_ends_with_no_page_open_gives_the_next_keyed_page_one_notice_only(
    claude, env, monkeypatch
):
    """the task ends while no page is open, then a page with the key opens: it is told once that
    the task ended, never what it said (not to the model, the page, the timeline or the
    broadcast); the answer comes only when the task is asked for by its id"""
    claude(run(stdout=MARKED))
    published = []
    async_results.subscribe(lambda kind, result: published.append((kind, result)))

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        await lv.s.close()
        assert await eventually(lambda: not lv.s.task_registry.running())
        new = page(env)
        heard = await opened(new, monkeypatch)
        await asyncio.sleep(0.1)  # a second notice or the answer would be queued by now
        unasked = heard_and_shown(new, heard)
        listed = await call(new, "task_status")
        asked = await call(new, "task_status", task_id="c1")
        await new.s.close()
        return heard, new, unasked, listed, asked

    heard, new, unasked, listed, asked = asyncio.run(go())
    assert heard == [[("async", "claude_code", held_notice())]]
    assert new.types("notice") == [{"type": "notice", "text": held_notice()["answer"]}]
    assert [e for e in tool_events(new) if e["turn"] is None] == []
    assert MARKER not in unasked and MARKER not in json.dumps(listed) and published == []
    (entry,) = asked["tasks"]
    assert (entry["task_id"], entry["status"]) == ("c1", "done") and MARKER in entry["answer"]


def test_a_failed_held_handoff_is_announced_as_failed_and_its_error_given_on_request(
    claude, env, monkeypatch
):
    claude(run(stderr=f"{MARKER}\n", exit=1))

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        await lv.s.close()
        assert await eventually(lambda: not lv.s.task_registry.running())
        new = page(env)
        heard = await opened(new, monkeypatch)
        unasked = heard_and_shown(new, heard)
        asked = await call(new, "task_status", task_id="c1")
        await new.s.close()
        return heard, unasked, asked

    heard, unasked, asked = asyncio.run(go())
    assert heard == [[("async", "claude_code", held_notice(failed=True))]]
    assert MARKER not in unasked and '"failed"' not in json.dumps(heard)
    (entry,) = asked["tasks"]
    assert list(entry) == ["task_id", "kind", "status", "elapsed_s", "session", "error"]
    assert (entry["status"], entry["error"]) == ("failed", "failed")


QUESTION = "what did the guest ask about"  # an ask_frontier question: its first words label it


def server_cfgs(monkeypatch) -> dict:
    """the settings the server gives a page with the access key, one without it and an API
    client (asking for our tools)"""
    from speakrail.harness import server
    from speakrail.harness import session as MS

    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")
    server_args(monkeypatch)
    built = []
    with monkeypatch.context() as m:
        m.setattr(MS, "MicroSession", lambda *a, mcfg=None, **k: built.append(mcfg))
        server.make_live_session(lambda *_: None, default_tools=True)

    def page_cfg(q):
        return server.micro_cfg(q, SimpleNamespace(silence_ms=1000))

    return {"key": page_cfg({"ck": "right-key"}), "nokey": page_cfg({}), "api": built[0]}


def session_of(env, mcfg):
    fields = {f.name: getattr(mcfg, f.name) for f in dataclasses.fields(mcfg) if f.name != "bias"}
    return Live(env / f"page-{next(PAGES)}", **fields)


@pytest.mark.parametrize("ends", ["before", "after"])
@pytest.mark.parametrize("asker", ["nokey", "api", "key"])
def test_only_a_keyed_pages_orphan_is_adopted_another_askers_is_dropped_unseen(
    env, monkeypatch, caplog, asker, ends
):
    """a question asked by an API client or a page without the key, that ends after its asker
    closed (before or after a keyed page opens): the keyed page is told nothing of it and finds
    it by no id or label; the drop is logged by its id alone. A keyed page's own: one notice"""
    release = []

    async def answer(request):
        await release[0].wait()
        return FakeResponse(body={"choices": [{"message": {"content": MARKER}}]})

    client_sessions(monkeypatch, FakeHttp({"/chat/completions": answer}))
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw-test-key")
    tables = {"fireworks": {"enabled": True}}
    ctx = plugins.app_context
    plugins.activate(plugins.load([SHIPPED], tables, reserved_tools=CORE_TOOL_NAMES, context=ctx))
    cfgs = server_cfgs(monkeypatch)
    flags = [(c.adopt_tasks, c.frontier) for c in cfgs.values()]
    assert flags == [(True, True), (False, True), (False, True)]

    async def go():
        release.append(asyncio.Event())
        first = session_of(env, cfgs[asker])
        started = await call(first, "ask_frontier", question=QUESTION)
        await first.s.close()
        if ends == "before":
            release[0].set()
            assert await eventually(lambda: not first.s.task_registry.running())
        keyed = session_of(env, cfgs["key"])
        heard = await opened(keyed, monkeypatch)
        early = [t["status"] for t in (await call(keyed, "task_status"))["tasks"]]
        if ends == "after":
            release[0].set()
            assert await eventually(lambda: not first.s.task_registry.running())
        await asyncio.sleep(0.1)  # a notice would be queued by now
        unasked = heard_and_shown(keyed, heard)
        asked = [await call(keyed, "task_status", task_id=t) for t in ("guest", "f1")]
        listed = await call(keyed, "task_status")
        await keyed.s.close()
        return started, heard, keyed.types("notice"), unasked, early, asked, listed

    with caplog.at_level(logging.DEBUG):
        started, heard, notices, unasked, early, asked, listed = asyncio.run(go())
    assert started == {"task_id": "f1"} and MARKER not in unasked
    logged = "\n".join(r.getMessage() for r in caplog.records)
    if asker == "key":
        note = {"task_id": "f1", "answer": HELD_FINISHED.format(label=QUESTION)}
        assert heard == [[("async", "ask_frontier", note)]] and len(notices) == 1
        assert early == [{"before": "done", "after": "running"}[ends]]
        assert MARKER in asked[0]["tasks"][0]["answer"] and "dropped" not in logged
        return
    assert heard == [] and notices == [] and "guest" not in unasked and early == []
    assert asked == [{"error": "not found"}] * 2 and listed == {"tasks": []}
    drops = [r.getMessage() for r in caplog.records if "dropped" in r.getMessage()]
    assert drops == ["task f1 ended after its asker closed; its result is dropped"]
    assert "guest" not in logged and MARKER not in logged


def test_a_day_later_nothing_is_announced_and_task_status_says_expired(claude, env, monkeypatch):
    claude(run(stdout=MARKED))
    clock = [1000.0]
    monkeypatch.setattr(handoffs, "_registry", TaskRegistry(clock=lambda: clock[0]))

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        await lv.s.close()
        assert await eventually(lambda: not lv.s.task_registry.running())
        clock[0] += ORPHAN_KEEP_S
        new = page(env)
        heard = await opened(new, monkeypatch)
        unasked = heard_and_shown(new, heard)
        drawer.attach(new.s)
        rows = drawer.snapshot()["handoffs"]
        drawer.detach(new.s)
        asked = [await call(new, "task_status", task_id=t) for t in ("c1", "disk")]
        await new.s.close()
        return heard, unasked, rows, asked

    heard, unasked, rows, asked = asyncio.run(go())
    assert heard == [] and MARKER not in unasked
    row = {"task_id": "c1", "kind": "claude_code", "model": "", "age_s": 0, "status": "expired"}
    assert [list(r.items()) for r in rows] == [list((row | {"open": ""}).items())]
    expired = {"task_id": "c1", "kind": "claude_code", "status": "expired", "elapsed_s": 0.0}
    expired["session"] = ""
    assert asked == [{"tasks": [expired]}, {"error": "not found"}]


def test_a_handoff_a_crash_stopped_is_reported_once_to_a_keyed_page_and_never_run_again(
    claude, env, monkeypatch, cfg
):
    """after a crash, the file says a hand-off was running: the first page with the key that
    declares the tool is told once that a restart stopped it, and sees its row in the drawer; a
    page without the key and a later keyed page hear nothing; the fake never runs"""
    fake = claude(run(stdout=MARKED))
    path = env / "tasks.json"
    cfg(tasks_file=str(path))
    left = {"task_id": "c1", "tool": "claude_code", "label": "check the disk", "asked_in": "s"}
    left |= {"status": "running", "started": int(time.time()) - 30, "ended": None}
    path.write_text(json.dumps([left]), encoding="utf-8")

    async def go():
        handoffs.open_task_registry()
        enable_claude_code(env)
        keyless, new, later = page(env, key=False), page(env), page(env)
        heard = [await opened(s, monkeypatch) for s in (keyless, new, later)]
        rows = []
        for s in (keyless, new, later):
            drawer.attach(s.s)
            rows.append(drawer.snapshot()["handoffs"])
            drawer.detach(s.s)
        for s in (keyless, new, later):
            await s.s.close()
        await handoffs.stop_task_registry()
        return heard, rows, new

    heard, rows, new = asyncio.run(go())
    stopped = {"task_id": "c1", "error": "stopped by a restart"}
    assert heard == [[], [[("async", "claude_code", stopped)]], []]
    assert new.types("notice") == [] and fake.runs() == []
    assert rows[0] == rows[2] == []
    (row,) = rows[1]
    assert list(row) == ["task_id", "kind", "model", "age_s", "status", "open"]
    assert (row["task_id"], row["kind"], row["model"], row["status"]) == (
        "c1",
        "claude_code",
        "",
        "interrupted",
    )
    assert 30 <= row["age_s"] < 600  # from its start to the restart that found it running
    assert [e["status"] for e in json.loads(path.read_text(encoding="utf-8"))] == ["reported"]


def test_server_stop_kills_the_group_of_a_handoff_whose_session_closed(claude, env):
    fake = claude(run(stdout=ANSWER, hold=True))

    async def go():
        lv = live(env)
        try:
            await call(lv, "claude_code", task="check the disk")
            assert await eventually(lambda: fake.runs())
        finally:
            await lv.s.close()
        (r,) = fake.runs()
        await handoffs.stop_task_registry()
        return await gone(r["pid"], r["kid"]), lv

    killed, lv = asyncio.run(go())
    assert killed
    assert fake.terminated(fake.runs()[0]["pid"])  # SIGTERM, through the plugin's kill_group
    assert [e for e in tool_events(lv) if e["turn"] is None] == []
    assert log_records(env)[0]["cancelled"] is True


def test_a_handoff_after_the_server_stopped_its_tasks_is_unavailable(claude, env):
    """the server's clean-up stopped the registry while a session was still open: the tool
    answers as one nobody serves, rather than raising out of the session's tool call"""
    fake = claude(run(stdout=ANSWER))

    async def go():
        lv = live(env)
        try:
            await handoffs.stop_task_registry()
            return await call(lv, "claude_code", task="check the disk")
        finally:
            await lv.s.close()

    assert list(asyncio.run(go()).items()) == [("status", "unavailable")]
    assert fake.runs() == []


def test_after_reset_chat_the_next_claude_task_has_no_resume(claude, env):
    fake = claude(run(stdout=ANSWER))

    async def go():
        lv = live(env)
        await call(lv, "claude_code", task="check the disk")
        assert await eventually(done_of(lv))
        before = resume_of(lv)
        lv.s.reset_due = ""
        lv.s._do_reset()  # what a confirmed reset_chat does when its reply ends
        await call(lv, "claude_code", task="and the memory?")
        assert await eventually(done_of(lv, "c2"))
        await lv.s.close()
        return before

    assert asyncio.run(go()) == "s-test"
    runs = ran_the_fake(fake, 2)
    assert "--resume" not in runs[1]["argv"]


# ------------------------------------------------------------------ a question from a guest
# A session without `adopt_tasks` (a page without the access key, an API client) asks as a
# private asker: its question is never kept with the owner's Hermes sessions, and no session id
# reaches it. Each case has a keyed page open beside the asker, so the fact is the asker's own.
EARLY, FINAL = "20261125_140500_ab12cd", "20261125_140501_ef34gh"
PRIVATE_ASKERS = ("nokey", "api")
FRONT_MANIFEST = """\
name = "front"
description = "A test plugin: a frontier that names a session for every question."
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []

[config]
"""
FRONT_PROVIDER = f"""\
from speakrail.plugin_api import Plugin

plugin = Plugin()
ASKED = []


class Frontier:
    limit_s = 120.0
    open_command = "front --open {{session}}"

    async def ask(self, job):
        ASKED.append(job.asker_private)
        job.found_session({FINAL!r})
        return {{"answer": "Forty-two."}}


@plugin.provides("frontier")
def frontier(ctx):
    return Frontier()
"""


def hermes_frontier(env, monkeypatch, mode):
    """the hermes plugin answering ask_frontier (`session_frontier` = mode) through a fake that
    names a session on stderr and in its result"""
    home = env / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))  # the frontier starts its child in ~
    said = run(
        stdout=hermes_stream("Yes.\nConfidence: high", session_id=FINAL),
        stderr=f"Session: {EARLY}\nsession_id: {FINAL}\n",
    )
    fake = FakeCLI(env, "hermesfake", said)
    table = {"enabled": True, "command": str(fake.bin), "frontier": True, "session_frontier": mode}
    ctx = plugins.app_context
    plugins.activate(
        plugins.load([SHIPPED], {"hermes": table}, reserved_tools=CORE_TOOL_NAMES, context=ctx)
    )
    return fake


def front_frontier(env):
    """a frontier plugin that tells found_session of every question, whoever asked"""
    folder = env / "own" / "front"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(FRONT_MANIFEST, encoding="utf-8")
    (folder / "plugin.py").write_text(FRONT_PROVIDER, encoding="utf-8")
    ctx = plugins.app_context
    loaded = plugins.load(
        [env / "own"], {"front": {"enabled": True}}, reserved_tools=CORE_TOOL_NAMES, context=ctx
    )
    plugins.activate(loaded)
    return sys.modules["nova_plugins.front"].ASKED


def ask_beside_a_keyed_page(env, cfg):
    """one ask_frontier from a session with the server's settings `cfg`, a keyed page open
    beside it; every event goes to the page and to an API client that set `events: true`"""
    from speakrail.gateway.live import LiveSession

    async def go():
        keyed = session_of(env, cfg["key"])
        lv = session_of(env, cfg["asker"])
        client = LiveSession(None, None)
        client.ext = {"events": True}
        page = lv.s._send_out
        lv.s._send_out = lambda obj: (page(obj), client.on_harness(obj))
        started = await call(lv, "ask_frontier", question="is a pension worth it")
        rows = [handoffs.drawer_rows(lv.s)]
        assert await eventually(lambda: not lv.s.task_registry.running(), timeout=10)
        await asyncio.sleep(0.2)  # the result is queued by now
        listed = await call(lv, "task_status")
        one = await call(lv, "task_status", task_id="f1")
        rows.append(handoffs.drawer_rows(lv.s))
        await lv.s.close()
        await keyed.s.close()
        sent = []
        while not client.out.empty():
            sent.append(client.out.get_nowait())
        return SimpleNamespace(
            started=started,
            listed=listed,
            one=one,
            rows=rows,
            events=lv.events,
            tl=lv.s.tl,
            sent=sent,
        )

    return asyncio.run(go())


def shows(seen, *ids) -> bool:
    """any of the ids anywhere the asker can see"""
    text = json.dumps(
        [seen.started, seen.listed, seen.one, seen.rows, seen.events, seen.tl, seen.sent],
        default=str,
    )
    return any(i in text for i in ids)


@pytest.mark.parametrize("mode", ["tracked", "hidden"])
@pytest.mark.parametrize("asker", [*PRIVATE_ASKERS, "key"])
def test_a_question_without_the_key_runs_hidden_and_no_session_id_reaches_its_asker(
    env, monkeypatch, asker, mode
):
    fake = hermes_frontier(env, monkeypatch, mode)
    cfgs = server_cfgs(monkeypatch)
    try:
        seen = ask_beside_a_keyed_page(env, {"key": cfgs["key"], "asker": cfgs[asker]})
    finally:
        fake.kill_leftovers()
    (r,) = fake.runs()
    argv = r["argv"]
    source = argv[argv.index("--source") + 1]
    assert seen.started == {"task_id": "f1"}
    entry = seen.listed["tasks"][0]
    assert seen.one == seen.listed and list(entry)[:4] == ["task_id", "kind", "status", "elapsed_s"]
    assert [e["type"] for e in seen.sent if e["type"] == "speakrail.tool"]  # the client got them
    if asker == "key" and mode == "tracked":
        assert source == "cli" and "-c" in argv
        assert entry["session"] == FINAL
        return
    assert source == "tool" and "-c" not in argv
    assert list(entry) == ["task_id", "kind", "status", "elapsed_s", "session"]
    assert entry["session"] == ""
    assert not shows(seen, EARLY, FINAL)


@pytest.mark.parametrize("adopts", [True, False])
def test_core_tells_a_handoff_who_asked_and_gives_a_private_asker_no_found_session(
    claude, env, adopts
):
    """a session that takes over no tasks (today only a trusted session without adopt_tasks,
    which the server never makes) asks as a private asker, as its questions do"""
    claude()
    enable_claude_code(env)
    lv = Live(env / "session", trusted=True, adopt_tasks=adopts)
    jobs = []

    async def run_job(job):
        jobs.append(job)
        job.found_session(FINAL)
        return {"answer": "done"}

    agent = lv.s.handoff_runners["claude_code"]
    lv.s.handoff_runners["claude_code"] = dataclasses.replace(agent, run=run_job)

    async def go():
        started = await call(lv, "claude_code", task="check the disk")
        assert await eventually(done_of(lv))
        entry = tasks_of(lv)["c1"]
        await lv.s.close()
        return started, entry

    started, entry = asyncio.run(go())
    assert started == {"task_id": "c1"}
    assert [job.asker_private for job in jobs] == [not adopts]
    assert entry["session"] == (FINAL if adopts else "")


def test_handoff_job_is_purpose_answer(claude, env):
    """the model's hand-off is an answer job with the provider's own model, folder and limit"""
    claude()
    enable_claude_code(env)
    lv = Live(env / "session", trusted=True, adopt_tasks=True)
    fake = FakeAgent(purposes=("answer", "code"))
    agent = lv.s.handoff_runners["claude_code"]
    lv.s.handoff_runners["claude_code"] = dataclasses.replace(agent, run=fake.run)

    async def go():
        started = await call(lv, "claude_code", task="check the disk")
        assert await eventually(done_of(lv))
        await lv.s.close()
        return started

    assert asyncio.run(go()) == {"task_id": "c1"}
    (job,) = fake.jobs
    assert (job.purpose, job.tier, job.workdir, job.limit_s) == ("answer", "default", "", 0.0)


@pytest.mark.parametrize("asker", [*PRIVATE_ASKERS, "key"])
def test_core_tells_the_job_who_asked_and_gives_a_private_asker_no_found_session(
    env, monkeypatch, asker
):
    """a provider that names a session for every question: only a keyed page's is kept"""
    asked = front_frontier(env)
    cfgs = server_cfgs(monkeypatch)
    seen = ask_beside_a_keyed_page(env, {"key": cfgs["key"], "asker": cfgs[asker]})
    entry = seen.listed["tasks"][0]
    assert asked == [asker != "key"]
    if asker == "key":
        assert entry["session"] == FINAL
        return
    assert list(entry) == ["task_id", "kind", "status", "elapsed_s", "session"]
    assert entry["session"] == ""
    assert not shows(seen, FINAL)

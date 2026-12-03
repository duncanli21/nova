"""What a failed claude_code hand-off or ask_frontier question tells the model: one fixed short
wording per kind of failure, the same for every runner, as {task_id, error} in that order. The raw
text behind it (exception, exit code, stderr, HTTP status and body, unreadable output) goes only to
the runner's log record on disk: never to a result, a page event, the timeline, the drawer, what
the model reads, the context of its next turn, the prompt of an escalated run, a Python log
record, stdout or stderr, or any other file of the session.
"""

import asyncio
import json
import logging
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "nova_core" / "tests"))
from handoff_fakes import (  # noqa: E402
    AsyncioSpy,
    FakeCLI,
    FakeHttp,
    FakeResponse,
    Live,
    claude_answer,
    client_sessions,
    drop_markers,
    eventually,
    hermes_stream,
    no_sockets,
    run,
)
from speakrail import config, plugins  # noqa: E402
from speakrail.harness import async_results, drawer  # noqa: E402
from speakrail.harness.core_tools import CORE_TOOL_NAMES  # noqa: E402

CALL = SimpleNamespace(held=False, turn=SimpleNamespace(id=7))  # an adopted reply's tool call
MARKER = "raw-text-marker-7f3a"
COULD_NOT_START = "could not start"
NO_ANSWER = "returned no usable answer"
TIMED_OUT = "timed out"
REFUSED = "refused by the service"
UNREACHABLE = "could not reach the service"
FAILED = "failed"
NAMED = "ask opus to check the disk"  # a named model: its run is final, no escalation
SHIPPED = Path(__file__).resolve().parents[1] / "plugins"
CLAUDE_RUNNER = "nova_plugins.claude_code.runner"  # the claude_code plugin's runner, once loaded
HERMES_AGENT = "nova_plugins.hermes.agent"  # the hermes plugin's agent, once loaded
HERMES_LAUNCH = "nova_plugins.hermes.launch"  # and how it starts Hermes
FIREWORKS_ASK = "nova_plugins.fireworks.ask"  # the fireworks plugin's runner, once loaded
HERMES_FRONTIER = "nova_plugins.hermes.frontier"  # the hermes plugin's frontier, once loaded


@pytest.fixture
def env(tmp_path, monkeypatch, cfg, caplog):
    def settings():
        cfg(home=str(tmp_path / "home"), **drop_markers(tmp_path, monkeypatch))

    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setenv("FIREWORKS_API_KEY", "fw-failures-test-key")
    (tmp_path / "user").mkdir()  # the Hermes frontier runs in the home folder: it must exist
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    spy = AsyncioSpy()  # the back-off pauses are noted, not waited
    caplog.set_level(logging.DEBUG)
    sockets = no_sockets(monkeypatch)
    http = client_sessions(monkeypatch, FakeHttp({"/chat/completions": []}))
    made = []

    def fake(name, *runs):
        made.append(FakeCLI(tmp_path, name, *runs).on_path(monkeypatch))
        return made[-1]

    yield SimpleNamespace(
        path=tmp_path, settings=settings, fake=fake, http=http, mp=monkeypatch, cfg=cfg, spy=spy
    )
    for each in made:
        each.kill_leftovers()
    plugins.activate(plugins.Registry())
    assert sockets == []


def raises(error):
    def fail(*args, **kwargs):
        raise error

    return fail


# Each case sets up one failing hand-off or question and gives (tool, args, the session's settings).
def enable(env, name, entry):
    """the shipped plugin `name` enabled with `entry` (its data folder under the test's) as the
    active registry, as the server loads it at start-up"""
    dirs = config.CFG.plugin_dirs
    env.cfg(plugin_dirs=f"{SHIPPED}{os.pathsep}{dirs}", plugin_data_dir=str(env.path / "data"))
    registry = plugins.load(
        [SHIPPED],
        {name: {"enabled": True, **entry}},
        reserved_tools=CORE_TOOL_NAMES,
        context=plugins.app_context,
    )
    plugins.activate(registry)


def claude(env, *runs, cwd=None):
    """the claude_code plugin enabled (its data folder under the test's), for a session with the
    access key"""
    env.settings()
    env.fake("claude", *runs)
    enable(env, "claude_code", {"cwd": str(cwd or env.path)})
    return "claude_code", {"task": "check the disk"}, {"trusted": True}


def claude_runner():
    return sys.modules[CLAUDE_RUNNER]


def hermes(env, *runs, task=NAMED, cwd=None):
    """the hermes plugin's agent enabled, for a session with the access key"""
    env.settings()
    env.fake("hermes", *runs)
    enable(env, "hermes", {"agent": True, "agent_cwd": str(cwd or env.path)})
    return "claude_code", {"task": task}, {"trusted": True}


def hermes_launch():
    return sys.modules[HERMES_LAUNCH]


def hosted(env, *responses):
    """the fireworks plugin enabled: the hosted ask_frontier, answering from the fake service"""
    env.settings()
    enable(env, "fireworks", {})
    env.mp.setattr(sys.modules[FIREWORKS_ASK], "asyncio", env.spy)
    env.http.routes["/chat/completions"] = list(responses)
    return "ask_frontier", {"question": "is it worth it"}, {"frontier": True}


def hosted_runner():
    """the fireworks provider's runner object, as the plugin built it"""
    return plugins.current().built_slots["frontier"].ask.__self__


def hermes_frontier(env, *runs):
    """the hermes plugin's frontier enabled: ask_frontier through Hermes"""
    env.settings()
    env.fake("hermes", *runs)
    enable(env, "hermes", {"frontier": True})
    env.mp.setattr(sys.modules[HERMES_FRONTIER], "asyncio", env.spy)
    return "ask_frontier", {"question": "is it worth it"}, {"frontier": True}


def glm(content, finish="stop"):
    choice = {"message": {"content": content}, "finish_reason": finish}
    return FakeResponse(body={"choices": [choice]})


def no_hermes(env, home_name):
    """no `hermes` on PATH, and the hand-off's agent, which found its program at start-up, runs
    ~/.local/bin/hermes under a home named home_name, which does not exist: `nice` starts and
    cannot run it (exit 127, its message naming the path)"""
    home = env.path / home_name
    home.mkdir()
    env.mp.setenv("HOME", str(home))
    empty = env.path / "empty-bin"
    empty.mkdir()
    env.mp.setenv("PATH", f"{empty}{os.pathsep}/usr/bin{os.pathsep}/bin")  # `nice` only
    assert shutil.which("hermes") is None
    agent = plugins.current().built_slots.get("agent")
    if agent is not None:  # the program found at start-up is gone since
        env.mp.setattr(agent.run.__self__, "bin", str(home / ".local" / "bin" / "hermes"))


def fake_runs(env):
    """every run of every fake program of the test, as each recorded it"""
    return [r for each in env.path.glob("fake-*") for r in FakeCLI.runs(SimpleNamespace(dir=each))]


def drive(env, tool, args, live):
    """one call in a live session until its result is in, then its result put into the context as
    the next turn gets it; gives the session, the result, the drawer rows read as the run writes
    its log record (it is still running then) and the rendered context"""
    rows = []
    loaded = [sys.modules[CLAUDE_RUNNER].ClaudeTasks] if CLAUDE_RUNNER in sys.modules else []
    loaded += [sys.modules[HERMES_AGENT].HermesTasks] if HERMES_AGENT in sys.modules else []
    loaded += [sys.modules[FIREWORKS_ASK].FrontierTasks] if FIREWORKS_ASK in sys.modules else []
    loaded += (
        [sys.modules[HERMES_FRONTIER].HermesFrontier] if HERMES_FRONTIER in sys.modules else []
    )
    for runner in loaded:
        logged = runner._log

        def log_and_read_rows(self, rec, logged=logged):
            rows.extend(drawer._handoffs())
            logged(self, rec)

        env.mp.setattr(runner, "_log", log_and_read_rows)

    async def go():
        lv = Live(env.path / "session", **live)
        drawer.attach(lv.s)
        try:
            await lv.s._run_tool(CALL, tool, args)
            done = lambda: [e for e in lv.types("tool") if e["turn"] is None]  # noqa: E731
            assert await eventually(done, 20)
            lv.s.async_pending.extend(x for x in lv.s.inq if x[0] == "async")
            lv.s._flush_async()  # as the decide loop does before the next turn
            return lv, done()[0]["result"], rows, lv.s.ctx.render()
        finally:
            drawer.detach(lv.s)
            await lv.s.close()

    return asyncio.run(go())


def log_record(env, tool):
    if tool == "claude_code":  # the agent plugin's data folder
        owner = plugins.current().owner_of_slot("agent")
        folder, name = env.path / "data" / owner, "claude_tasks.jsonl"
    else:  # the data folder of the plugin that answers ask_frontier
        owner = plugins.current().owner_of_slot("frontier")
        folder, name = env.path / "data" / owner, "frontier_tasks.jsonl"
    (rec,) = [json.loads(x) for x in (folder / name).read_text().splitlines()]
    return rec


# A run that said it failed (exit status, an error flag) is `failed`, as is any other breakage; a
# token cap that left no text is `returned no usable answer`: the log record tells them apart.
EXACT = {
    "claude-cannot-start": (lambda env: claude(env, cwd=env.path / "gone"), COULD_NOT_START),
    "claude-exit": (lambda env: claude(env, run(stderr="boom\n", exit=1)), FAILED),
    "claude-silent-exit": (lambda env: claude(env, run(exit=1)), FAILED),
    # Claude is started without `nice`: its own 127 is a run that failed
    "claude-exit-127": (lambda env: claude(env, run(stderr="boom\n", exit=127)), FAILED),
    "claude-is-error": (
        lambda env: claude(env, run(stdout=claude_answer("Credit balance low", is_error=True))),
        FAILED,
    ),
    "claude-unreadable": (lambda env: claude(env, run(stdout="this is not json")), NO_ANSWER),
    "claude-no-text": (lambda env: claude(env, run(stdout=claude_answer(""))), NO_ANSWER),
    "claude-failed": (
        lambda env: (
            claude(env, run(stdout=claude_answer("unused"))),
            env.mp.setattr(claude_runner(), "_child_env", raises(RuntimeError("odd"))),
        )[0],
        FAILED,
    ),
    "hermes-cannot-start": (lambda env: hermes(env, cwd=env.path / "gone"), COULD_NOT_START),
    # `nice` exits 126 when the program it was given is there but cannot be run
    "hermes-nice-126": (
        lambda env: hermes(env, run(stderr="nice: cannot run\n", exit=126)),
        COULD_NOT_START,
    ),
    "hermes-exit": (lambda env: hermes(env, run(stderr="boom\n", exit=1)), FAILED),
    "hermes-result-exit-code": (
        lambda env: hermes(env, run(stdout=hermes_stream("half done", exit_code=1))),
        FAILED,
    ),
    # an empty answer: the plugin's {"answer": ""}, which the registry gives as no usable answer
    "hermes-no-text": (lambda env: hermes(env, run(stdout=hermes_stream(""))), NO_ANSWER),
    "hermes-unreadable": (lambda env: hermes(env, run(stdout="this is not json")), NO_ANSWER),
    "hermes-escalated-exit": (
        lambda env: hermes(env, run(stderr="boom\n", exit=1), task="check the disk"),
        FAILED,
    ),
    "hermes-failed": (
        lambda env: (
            hermes(env, run(stdout=hermes_stream("unused"))),
            env.mp.setattr(hermes_launch(), "spawn", raises(RuntimeError("odd"))),
        )[0],
        FAILED,
    ),
    "hosted-busy": (lambda env: hosted(env, *[FakeResponse(503, body="busy")] * 3), UNREACHABLE),
    "hosted-connection": (
        lambda env: hosted(env, aiohttp.ClientConnectionError("down")),
        UNREACHABLE,
    ),
    # an OSError aiohttp did not wrap: the hosted path starts no program, so it is the service
    "hosted-oserror": (lambda env: hosted(env, OSError("network is unreachable")), UNREACHABLE),
    "hosted-401": (lambda env: hosted(env, FakeResponse(401, body="unauthorized")), REFUSED),
    "hosted-400": (lambda env: hosted(env, FakeResponse(400, body="bad request")), REFUSED),
    # the one retry without the reasoning setting has no post left: still a refusal
    "hosted-reasoning-400-last": (
        lambda env: hosted(
            env,
            FakeResponse(503, body="busy"),
            FakeResponse(503, body="busy"),
            FakeResponse(400, body="reasoning_effort is not supported"),
        ),
        REFUSED,
    ),
    "hosted-not-json": (lambda env: hosted(env, FakeResponse(body="<html>gate</html>")), NO_ANSWER),
    "hosted-no-choices": (lambda env: hosted(env, FakeResponse(body={"error": "odd"})), NO_ANSWER),
    "hosted-empty": (lambda env: hosted(env, glm("", "stop")), NO_ANSWER),
    "hosted-length": (lambda env: hosted(env, glm("", "length")), NO_ANSWER),
    "hosted-timeout": (lambda env: hosted(env, TimeoutError()), TIMED_OUT),
    "hosted-failed": (
        lambda env: (
            hosted(env),
            env.mp.setattr(hosted_runner(), "key", raises(RuntimeError("odd"))),
        )[0],
        FAILED,
    ),
    "hermes-frontier-cannot-start": (
        lambda env: (
            hermes_frontier(env, run(stdout=hermes_stream("unused"))),
            env.mp.setattr(hermes_launch(), "spawn", raises(FileNotFoundError("gone"))),
        )[0],
        COULD_NOT_START,
    ),
    "hermes-frontier-exit": (
        lambda env: hermes_frontier(env, run(stderr="boom\n", exit=1)),
        FAILED,
    ),
    # exit status 0, but the result says the run failed
    "hermes-frontier-result-exit-code": (
        lambda env: hermes_frontier(env, run(stdout=hermes_stream("", exit_code=1))),
        FAILED,
    ),
    "hermes-frontier-no-text": (
        lambda env: hermes_frontier(env, run(stdout=hermes_stream(""))),
        NO_ANSWER,
    ),
    "hermes-frontier-unreadable": (
        lambda env: hermes_frontier(env, run(stdout="this is not json")),
        NO_ANSWER,
    ),
    "hermes-frontier-failed": (
        lambda env: (
            hermes_frontier(env, run(stdout=hermes_stream("unused"))),
            env.mp.setattr(hermes_launch(), "parse_stream", raises(RuntimeError("odd"))),
        )[0],
        FAILED,
    ),
}


@pytest.mark.parametrize("case", list(EXACT))
def test_a_failure_gives_the_task_id_then_its_fixed_wording(env, case):
    setup, wording = EXACT[case]
    tool, args, live = setup(env)
    _, result, _, _ = drive(env, tool, args, live)
    tid = "c1" if tool == "claude_code" else "f1"
    assert list(result.items()) == [("task_id", tid), ("error", wording)]


MARKED = {
    "claude-exception": lambda env: claude(env, cwd=env.path / MARKER),
    "claude-stderr": lambda env: claude(env, run(stderr=MARKER + "\n", exit=1)),
    "claude-result-text": lambda env: claude(
        env, run(stdout=claude_answer(MARKER, is_error=True), exit=1)
    ),
    "claude-unreadable-stdout": lambda env: claude(env, run(stdout=MARKER + " is not json")),
    "claude-other-exception": lambda env: (
        claude(env, run(stdout=claude_answer("unused"))),
        env.mp.setattr(claude_runner(), "_child_env", raises(RuntimeError(MARKER))),
    )[0],
    "hermes-exception": lambda env: hermes(env, cwd=env.path / MARKER),
    "hermes-stderr-escalated": lambda env: hermes(
        env, run(stderr=MARKER + "\n", exit=1), task="check the disk"
    ),
    "hermes-result-text-escalated": lambda env: hermes(
        env,
        run(stdout=hermes_stream(MARKER, exit_code=1)),
        run(stdout=hermes_stream("Done.")),
        task="check the disk",
    ),
    "hermes-unreadable-stdout": lambda env: hermes(env, run(stdout=MARKER + " is not json")),
    "hermes-nice-127-message": lambda env: (
        hermes(env, run(stdout=hermes_stream("unused"))),
        no_hermes(env, MARKER),
    )[0],
    "hermes-other-exception": lambda env: (
        hermes(env, run(stdout=hermes_stream("unused"))),
        env.mp.setattr(hermes_launch(), "spawn", raises(RuntimeError(MARKER))),
    )[0],
    "hosted-401-body": lambda env: hosted(env, FakeResponse(401, body=MARKER)),
    "hosted-400-body": lambda env: hosted(env, FakeResponse(400, body=MARKER)),
    "hosted-404-body": lambda env: hosted(env, FakeResponse(404, body=MARKER)),
    "hosted-429-body": lambda env: hosted(env, *[FakeResponse(429, body=MARKER)] * 3),
    "hosted-503-body": lambda env: hosted(env, *[FakeResponse(503, body=MARKER)] * 3),
    "hosted-exception": lambda env: hosted(env, aiohttp.ClientConnectionError(MARKER)),
    "hosted-oserror": lambda env: hosted(env, OSError(MARKER)),
    "hosted-finish-reason": lambda env: hosted(env, glm("", MARKER)),
    "hermes-frontier-stderr": lambda env: hermes_frontier(env, run(stderr=MARKER + "\n", exit=1)),
    "hermes-frontier-unreadable-stdout": lambda env: hermes_frontier(
        env, run(stdout=MARKER + " is not json")
    ),
    "hermes-frontier-exception": lambda env: (
        hermes_frontier(env, run(stdout=hermes_stream("unused"))),
        env.mp.setattr(hermes_launch(), "spawn", raises(OSError(MARKER))),
    )[0],
    "hermes-frontier-other-exception": lambda env: (
        hermes_frontier(env, run(stdout=hermes_stream("unused"))),
        env.mp.setattr(hermes_launch(), "parse_stream", raises(RuntimeError(MARKER))),
    )[0],
}


@pytest.mark.parametrize("case", list(MARKED))
def test_the_raw_text_of_a_failure_reaches_only_its_log_record(env, caplog, capfd, case):
    tool, args, live = MARKED[case](env)
    lv, result, rows, context = drive(env, tool, args, live)
    out, err = capfd.readouterr()
    runs = fake_runs(env)
    log_name = "claude_tasks.jsonl" if tool == "claude_code" else "frontier_tasks.jsonl"
    files = [f for f in (env.path / "session").rglob("*") if f.is_file() and f.name != log_name]
    tid = "c1" if tool == "claude_code" else "f1"
    # each place below can show the marker: the rows were read while the task ran, the context
    # holds the result (an escalated run may have answered), and the session wrote its other files
    said = result.get("error", result.get("answer"))
    assert [r["task_id"] for r in rows] == [tid] and said and said in context and files
    places = {
        "the result": json.dumps(result),
        "the page events": json.dumps(lv.events),
        "the timeline": "\n".join(lv.s.tl),
        "the drawer rows": json.dumps(rows),
        "what the model reads": json.dumps(lv.s.inq) + "\n".join(lv.s.hist),
        "the context of the next turn": context,
        "the escalated run's prompt": "\n".join(r["stdin"] for r in runs[1:]),
        "the Python log records": caplog.text + "".join(str(r.args) for r in caplog.records),
        "stdout and stderr": out + err,
        **{f"the session file {f.name}": f.read_text(errors="replace") for f in files},
    }
    assert MARKER in json.dumps(log_record(env, tool))
    assert [name for name, text in places.items() if MARKER in text] == []

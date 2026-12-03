"""A cancelled tracked hand-off asks Hermes' gateway to stop its turn (agent.py, stop.py): only
for a tracked run whose session Hermes has named, after the run's group is killed, bounded, and
logged in the run's record. The `hermes` is a fake script that names its session and holds; the
Python that would run stop_helper.py is a fake too (`helper_python`), which records how it was
started and prints what the test says. Neither Hermes nor its gateway is ever reached."""

import asyncio
import contextlib
import dataclasses
import importlib.util
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path

import pytest
from speakrail.plugin_api import FrontierJob
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
SID = "20261126_101500_abcd"
OTHER = "20261126_101400_ef01"
MARKER = "zq-private-41"
ROOT = "/opt/hermes-agent"  # Hermes' install folder, as `hermes_root` names it; never read
# A bound for what must happen soon; never a margin between two things.
SOON_S = 10.0
# `nice`'s level for the fake hermes here (launch.NICE): the normal one.
NORMAL_PRIORITY = "0"
# How long a run that names no session is given to have said all it says before the cancel, and
# a flooding one to have its session read before the flood.
SETTLE_S = 0.5
# One line past the launcher's 1 MiB line cap.
FLOOD_BYTES = 2 * 1024 * 1024


def line(stopped, reason):
    return json.dumps({"stopped": stopped, "reason": reason}) + "\n"


INTERRUPTED = line(True, "interrupted")

# The fake `hermes`: each run does what `said[n]` says (the last repeats): stdout shows it
# started (unless `refused`, which writes only its stderr line and exits 1), stderr names
# `session` (if any), then it answers `answer`, exits with `exit` without a
# result line, or, with `flood`, writes a line past the launcher's cap once the session was read,
# or holds until killed.
HOLDS = """import time
n = len(list(here.glob('run-*')))
(here / f'run-{{n}}').touch()
said = {said!r}[min(n, {last})]
if said['refused']:
    sys.stderr.write(said['refused'])
    sys.exit(1)
print(json.dumps({{'type': 'system', 'subtype': 'init'}}), flush=True)
if said['session']:
    sys.stderr.write('Session: ' + said['session'] + '\\n')
    sys.stderr.flush()
if said['answer']:
    result = {{'type': 'result', 'exit_code': 0, 'text': said['answer']}}
    print(json.dumps({{**result, 'session_id': said['session']}}), flush=True)
    sys.exit(0)
if said['exit']:
    sys.exit(said['exit'])
if said['flood']:
    time.sleep({settle})
    sys.stdout.write('x' * {flood})
    sys.stdout.flush()
(here / 'said').touch()
time.sleep(60)
"""

# The fake Python: notes how it was started, then does what spec.json says.
FAKE_PYTHON = """#!{python}
import json, os, subprocess, sys, time
from pathlib import Path

here = Path(__file__).resolve().parent
spec = json.loads((here / "spec.json").read_text())
kid = subprocess.Popen(["sleep", "60"]).pid if spec.get("kid") else None
record = {{"argv": sys.argv[1:], "env": sorted(os.environ), "pid": os.getpid(), "t": time.time(),
          "pgid": os.getpgid(0), "kid": kid,
          "values": {{k: os.environ.get(k) for k in spec.get("show", [])}}}}
with open(here / "runs.jsonl", "a") as f:
    f.write(json.dumps(record) + "\\n")
time.sleep(spec.get("sleep", 0))
sys.stdout.write(spec["stdout"])
sys.stdout.flush()
"""


def holds(*runs):
    """the fake hermes's body: one dict per run, `session` and `answer` each "" for none"""
    said = [
        {"session": "", "answer": "", "exit": 0, "flood": False, "refused": "", **r} for r in runs
    ]
    return HOLDS.format(said=said, last=len(said) - 1, settle=SETTLE_S, flood=FLOOD_BYTES)


def running_in(pid):
    """the process group of a running (not zombie) pid, else None"""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return None if fields[0] == "Z" else int(fields[2])


class FakePython:
    def __init__(self, folder: Path, stdout=INTERRUPTED, **spec):
        folder.mkdir()
        self.dir = folder
        self.bin = folder / "python3"
        (folder / "spec.json").write_text(json.dumps({"stdout": stdout, **spec}))
        self.bin.write_text(FAKE_PYTHON.format(python=sys.executable), encoding="utf-8")
        self.bin.chmod(0o755)

    def runs(self):
        f = self.dir / "runs.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def end_leftovers(self):
        """teardown: what a failed test left running, each only in the group it started in"""
        for r in self.runs():
            for pid in (r["pid"], r["kid"]):
                if pid and running_in(pid) == r["pgid"]:
                    with contextlib.suppress(OSError):
                        os.kill(pid, signal.SIGKILL)


@pytest.fixture
def stopping(tmp_path, fake_hermes, monkeypatch):
    """make(body, python=dict(spec) or None, **settings): the plugin, its context and the fake
    Python named by `helper_python` (None: helper_python is left out). The fake hermes runs at
    the normal priority: niced, on a busy machine it may not start before a short budget runs
    out (test_frontier.py and test_plugin.py pin the nice)"""
    made = []

    def make(body, python=None, **settings):
        command = fake_hermes(body)
        # the hand-off works in tmp_path: under the full test run `~` may not exist
        entry = {"command": str(command), "agent": True, "frontier": True, **settings}
        entry.setdefault("agent_cwd", str(tmp_path))
        fake = None
        if python is not None:
            fake = FakePython(tmp_path / f"py{len(made)}", **python)
            made.append(fake)
            entry.setdefault("helper_python", str(fake.bin))
            entry.setdefault("hermes_root", ROOT)
        data = tmp_path / "data"
        plugin = load_plugin(FOLDER, config=entry, data_dir=data)
        monkeypatch.setattr(sys.modules["nova_plugins.hermes.launch"], "NICE", NORMAL_PRIORITY)
        ctx = FakeContext.for_plugin(FOLDER, config=entry, data_dir=data)
        return Stopping(plugin, ctx, fake, data, fake_hermes.folder)

    yield make
    for fake in made:
        fake.end_leftovers()


async def eventually(cond, timeout=SOON_S):
    t0 = time.monotonic()
    while not cond():
        if time.monotonic() - t0 > timeout:
            return False
        await asyncio.sleep(0.02)
    return True


class Stopping:
    def __init__(self, plugin, ctx, python, data, hermes_dir):
        self.plugin, self.ctx, self.python, self.data = plugin, ctx, python, data
        self.hermes_dir = hermes_dir

    def records(self, file="claude_tasks.jsonl"):
        path = self.data / file
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    def cancel(self, job=None, *, named=True, provider="agent"):
        """run `job` (a hand-off by default), cancel it once the fake holds (and, when `named`,
        once its session was found), and see the cancel through; seconds the run took to end"""

        async def go():
            provided = self.plugin.providers[provider](self.ctx)
            work = job or self.ctx.agent_jobs("check the disk")[0]
            call = provided.run(work) if provider == "agent" else provided.ask(work)
            task = asyncio.ensure_future(call)
            assert await eventually(lambda: (self.hermes_dir / "said").exists())
            if named:
                assert await eventually(lambda: self.ctx.sessions == [SID])
            else:
                await asyncio.sleep(SETTLE_S)
            task.cancel()
            t0 = time.monotonic()
            with pytest.raises(asyncio.CancelledError):
                await task
            return time.monotonic() - t0

        return asyncio.run(go())


def stop_module():
    return sys.modules["nova_plugins.hermes.stop"]


def stop_lines(caplog):
    """what the stops logged, in order"""
    said = [r.getMessage() for r in caplog.records]
    return [x for x in said if x.startswith(("a Hermes turn (", "stop_failed"))]


# ------------------------------------------------------------------ the stop is asked for
# A run cancelled before its result line, its turn asked to stop: one order, however the stop came
CANCELLED_AND_STOPPED = [
    "task_id",
    "asked_in",
    "task",
    "resume",
    "t_start",
    "runner",
    "model",
    "cancelled",
    "elapsed_s",
    "session_id",
    "stop",
]


def test_a_cancelled_tracked_handoff_asks_hermes_to_stop_its_session(stopping):
    h = stopping(holds({"session": SID}), python={})
    h.cancel()
    (ran,) = h.python.runs()
    assert ran["argv"] == ["-I", str(FOLDER / "stop_helper.py"), "--root", ROOT, SID]
    (rec,) = h.records()
    assert (rec["cancelled"], rec["session_id"], rec["stop"]) == (True, SID, "interrupted")
    # a first run cancelled before its result line had no session_id: it comes before the stop
    assert list(rec) == CANCELLED_AND_STOPPED


def test_the_helper_runs_in_a_group_of_its_own_with_the_hand_offs_scrubbed_environment(
    stopping, monkeypatch
):
    """the same Hermes home as the run's, and no secret, plugin setting or Hermes session
    variable of Nova's"""
    for name in ("NOVA_PLUGIN_DEMO_TOKEN", "HERMES_SESSION_ID", "AI_AGENT"):
        monkeypatch.setenv(name, MARKER)
    monkeypatch.setenv("HERMES_HOME", "/srv/hermes-home")
    h = stopping(holds({"session": SID}), python={"show": ["HERMES_HOME"]})
    h.cancel()
    (ran,) = h.python.runs()
    assert ran["pgid"] == ran["pid"]
    assert ran["values"] == {"HERMES_HOME": "/srv/hermes-home"}
    assert not {"NOVA_PLUGIN_DEMO_TOKEN", "HERMES_SESSION_ID", "AI_AGENT"} & set(ran["env"])


def test_the_helpers_python_gets_no_python_path_or_home_of_novas(stopping, monkeypatch):
    """dropped as Hermes' own wrapper does, for anything the helper's Python starts"""
    monkeypatch.setenv("PYTHONPATH", f"/opt/{MARKER}/site")
    monkeypatch.setenv("PYTHONHOME", sys.base_prefix)  # one the fake hermes still starts with
    h = stopping(holds({"session": SID}), python={})
    h.cancel()
    (ran,) = h.python.runs()
    assert not {"PYTHONPATH", "PYTHONHOME"} & set(ran["env"])


def test_it_is_the_session_of_the_run_being_cancelled_never_an_earlier_runs(stopping):
    """Haiku's run named OTHER and escalated; Sonnet's run, cancelled, named SID"""
    first = {"session": OTHER, "answer": "ESCALATE: it is big"}
    h = stopping(holds(first, {"session": SID}), python={})

    async def go():
        provided = h.plugin.providers["agent"](h.ctx)
        task = asyncio.ensure_future(provided.run(h.ctx.agent_jobs("check the disk")[0]))
        assert await eventually(lambda: h.ctx.sessions == [OTHER, SID])
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert [r["argv"][-1] for r in h.python.runs()] == [SID]
    rec = h.records()[-1]
    # the escalation reset the session_id in its place; the stop names Sonnet's session there
    assert (rec["session_id"], rec["stop"]) == (SID, "interrupted")
    keys = list(rec)
    assert keys.index("rc") < keys.index("session_id") < keys.index("cancelled")
    assert keys[-1] == "stop"


def test_a_cancel_before_the_escalated_run_names_its_session_asks_nothing(stopping):
    first = {"session": OTHER, "answer": "ESCALATE: it is big"}
    h = stopping(holds(first, {}), python={})

    async def go():
        provided = h.plugin.providers["agent"](h.ctx)
        task = asyncio.ensure_future(provided.run(h.ctx.agent_jobs("check the disk")[0]))
        assert await eventually(lambda: (h.hermes_dir / "said").exists())
        await asyncio.sleep(SETTLE_S)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert h.ctx.sessions == [OTHER]
    assert h.python.runs() == []
    assert "stop" not in h.records()[-1]


# ------------------------------------------------------------------ and only then
def test_a_hidden_handoff_is_never_stopped(stopping):
    h = stopping(holds({"session": SID}), python={}, session_handoff="hidden")
    h.cancel(named=False)
    assert h.python.runs() == []
    assert "stop" not in h.records()[-1]


def test_a_private_askers_handoff_is_never_stopped(stopping):
    h = stopping(holds({"session": SID}), python={})
    (job,) = h.ctx.agent_jobs("check the disk", asker_private=True)
    h.cancel(job, named=False)
    assert h.python.runs() == []


def test_a_tracked_run_that_named_no_session_is_never_stopped(stopping):
    h = stopping(holds({}), python={})
    h.cancel(named=False)
    assert h.python.runs() == []
    (rec,) = h.records()
    assert rec["cancelled"] is True and "stop" not in rec


def test_with_stop_on_cancel_false_nothing_is_asked(stopping):
    h = stopping(holds({"session": SID}), python={}, stop_on_cancel=False)
    h.cancel()
    assert h.python.runs() == []
    # no stop asked: the record is as before, without the session the watch saw
    assert not {"stop", "session_id"} & set(h.records()[-1])


def test_a_cancelled_frontier_question_is_never_stopped(stopping, tmp_path, monkeypatch):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))  # the frontier starts its child in ~
    h = stopping(holds({"session": SID}), python={})
    question = FrontierJob(
        question="is a pension worth it",
        context="",
        depth="quick",
        conversation="",
        prompt="Question: is a pension worth it",
        session_id="session-7",
        label="is a pension worth it",
        task_id="f1",
        show=h.ctx.shown.append,
        found_session=h.ctx.sessions.append,
        asker_private=False,
    )
    h.cancel(question, named=False, provider="frontier")
    assert h.python.runs() == []


# ------------------------------------------------------------------ code jobs always stop
# A code job's record (code.py): the same keys in the same order whatever its outcome.
CODE_RECORD = ["task_id", "tier", "model", "t_start", "elapsed_s", "outcome"]


def code_job(h, tmp_path, **fields):
    (job,) = h.ctx.agent_jobs("fix the wake word")
    return dataclasses.replace(job, purpose="code", workdir=str(tmp_path), **fields)


@pytest.mark.parametrize("stop_on_cancel", [True, False])
def test_a_cancelled_code_job_asks_hermes_to_stop_its_session(stopping, tmp_path, stop_on_cancel):
    """a code job's turn could go on editing files: it is stopped whatever stop_on_cancel says"""
    h = stopping(holds({"session": SID}), python={}, stop_on_cancel=stop_on_cancel)
    h.cancel(code_job(h, tmp_path))
    (ran,) = h.python.runs()
    assert ran["argv"] == ["-I", str(FOLDER / "stop_helper.py"), "--root", ROOT, SID]
    (rec,) = h.records("code_tasks.jsonl")
    assert list(rec) == CODE_RECORD
    assert (rec["task_id"], rec["tier"], rec["outcome"]) == ("c1", "default", "cancelled")
    assert type(rec["elapsed_s"]) is float


def test_a_cancelled_code_job_that_named_no_session_asks_nothing_and_is_logged(stopping, tmp_path):
    h = stopping(holds({}), python={})
    h.cancel(code_job(h, tmp_path), named=False)
    assert h.python.runs() == []
    (rec,) = h.records("code_tasks.jsonl")
    assert list(rec) == CODE_RECORD and rec["outcome"] == "cancelled"


@pytest.mark.parametrize(
    "settings, fields",
    [({"session_improve": "hidden"}, {}), ({}, {"asker_private": True})],
    ids=["hidden-setting", "private-asker"],
)
def test_a_cancelled_hidden_code_job_is_stopped_and_shows_no_session(
    stopping, tmp_path, settings, fields
):
    """a hidden run's session is read for its stop only: nothing shows where to open it"""
    h = stopping(holds({"session": SID}), python={}, **settings)
    job = code_job(h, tmp_path, **fields)
    h.cancel(job, named=False)
    (ran,) = h.python.runs()
    assert ran["argv"][-1] == SID
    assert h.ctx.sessions == []
    (rec,) = h.records("code_tasks.jsonl")
    assert rec["outcome"] == "cancelled"


def test_the_hidden_rerun_of_a_code_job_whose_title_was_taken_is_stopped(stopping, tmp_path):
    taken = "Title 'x' is already in use by session " + OTHER + "\n"
    h = stopping(holds({"refused": taken}, {"session": SID}), python={})
    h.cancel(code_job(h, tmp_path), named=False)
    assert [r["argv"][-1] for r in h.python.runs()] == [SID]
    assert h.ctx.sessions == []


def test_a_hidden_code_job_killed_at_its_limit_is_stopped(stopping, tmp_path):
    h = stopping(holds({"session": SID}), python={}, session_improve="hidden")
    provided = h.plugin.providers["agent"](h.ctx)
    given = asyncio.run(provided.run(code_job(h, tmp_path, limit_s=BUDGET_S)))
    assert given == {"error": "timed out"}
    assert [r["argv"][-1] for r in h.python.runs()] == [SID]
    assert h.ctx.sessions == []


def test_a_cancel_during_a_code_jobs_kill_stop_asks_no_second_stop(stopping, tmp_path):
    """the stop asked at the limit is the session's only one, whatever comes after"""
    h = stopping(holds({"session": SID}), python={"sleep": 3})

    async def go():
        provided = h.plugin.providers["agent"](h.ctx)
        work = code_job(h, tmp_path, limit_s=BUDGET_S)
        task = asyncio.ensure_future(provided.run(work))
        assert await eventually(lambda: h.python.runs() != [])
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert [r["argv"][-1] for r in h.python.runs()] == [SID]
    (rec,) = h.records("code_tasks.jsonl")
    assert (list(rec), rec["outcome"]) == (CODE_RECORD, "cancelled")


def test_a_code_job_killed_at_its_limit_asks_hermes_to_stop_its_session(stopping, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    h = stopping(holds({"session": SID}), python={}, stop_on_cancel=False)
    provided = h.plugin.providers["agent"](h.ctx)
    given = asyncio.run(provided.run(code_job(h, tmp_path, limit_s=BUDGET_S)))
    assert given == {"error": "timed out"}
    (ran,) = h.python.runs()
    assert ran["argv"][-1] == SID
    assert stop_lines(caplog) == ["a Hermes turn (cause: budget): interrupted"]
    (rec,) = h.records("code_tasks.jsonl")
    assert list(rec) == CODE_RECORD and rec["outcome"] == "error"


def test_an_answered_handoff_is_never_stopped(stopping):
    h = stopping(holds({"session": SID, "answer": "The disk is fine."}), python={})
    provided = h.plugin.providers["agent"](h.ctx)
    answered = asyncio.run(provided.run(h.ctx.agent_jobs("check the disk")[0]))
    assert answered == {"answer": "The disk is fine."}
    assert h.python.runs() == []


# ------------------------------------------------------------------ a run out of its budget
# A budget the fake hermes, which holds for a minute, always runs past, and that leaves it more
# than the 2 s margin to name its session, answer or flood first: un-niced, it starts in under
# 0.1 s even with two busy loops per core.
BUDGET_S = 3.0
SONNET = "claude-sonnet-5-5"  # an agent_model that is final: no escalation
# What the model is given for a run killed at its budget, or for its output's size.
KILLED = {"budget": {"error": "timed out"}, "output": {"error": "returned no usable answer"}}


def run_out(h):
    """the hand-off run to its end (no cancel): what the model is given"""
    provided = h.plugin.providers["agent"](h.ctx)
    return asyncio.run(provided.run(h.ctx.agent_jobs("check the disk")[0]))


def test_a_tracked_run_killed_at_its_budget_asks_hermes_to_stop_its_session(stopping, caplog):
    caplog.set_level(logging.DEBUG)
    h = stopping(holds({"session": SID}), python={}, agent_budget_s=BUDGET_S, agent_model=SONNET)
    assert run_out(h) == {"error": "timed out"}
    (ran,) = h.python.runs()
    assert ran["argv"] == ["-I", str(FOLDER / "stop_helper.py"), "--root", ROOT, SID]
    (rec,) = h.records()
    assert (rec["session_id"], rec["stop"]) == (SID, "interrupted")
    assert list(rec)[-5:] == ["session_id", "stop", "error_detail", "result", "elapsed_s"]
    assert stop_lines(caplog) == ["a Hermes turn (cause: budget): interrupted"]
    assert SID not in caplog.text


@pytest.mark.parametrize(
    "said,settings",
    [
        ({}, {}),  # no session named
        ({"session": SID}, {"stop_on_cancel": False}),
        ({"session": SID}, {"session_handoff": "hidden"}),
    ],
    ids=["no-session", "stop-off", "hidden"],
)
@pytest.mark.parametrize("kill", ["budget", "output"])
def test_a_kill_asks_nothing_where_a_cancel_would_not(stopping, said, settings, kill):
    said = {**said, "flood": kill == "output"}
    if kill == "budget":
        settings = {**settings, "agent_budget_s": BUDGET_S}
    h = stopping(holds(said), python={}, agent_model=SONNET, **settings)
    assert run_out(h) == KILLED[kill]
    assert h.python.runs() == []
    assert "stop" not in h.records()[-1]


@pytest.mark.parametrize(
    "runs,model,given",
    [
        ([{"session": SID, "answer": "Fine."}], SONNET, {"answer": "Fine."}),
        ([{"session": SID, "exit": 1}], SONNET, {"error": "failed"}),
        (
            [{"session": OTHER, "exit": 1}, {"session": SID, "answer": "Fine."}],
            None,
            {"answer": "Fine."},
        ),
        (
            [{"session": OTHER, "answer": "ESCALATE: it is big"}, {"session": SID, "exit": 1}],
            None,
            {"error": "failed"},
        ),
    ],
    ids=["answered", "failed", "cheaper-failed-sonnet-answered", "escalated-sonnet-failed"],
)
def test_a_run_that_ends_by_itself_never_asks_a_stop(stopping, runs, model, given):
    """only a kill or a cancel leaves the gateway's turn running; an ended run's turn is over"""
    settings = {"agent_model": model} if model else {}
    h = stopping(holds(*runs), python={}, agent_budget_s=BUDGET_S * 10, **settings)
    assert run_out(h) == given
    assert h.python.runs() == []
    assert "stop" not in h.records()[-1]


def test_a_tracked_run_killed_for_its_output_asks_hermes_to_stop_its_session(stopping, caplog):
    caplog.set_level(logging.DEBUG)
    h = stopping(holds({"session": SID, "flood": True}), python={}, agent_model=SONNET)
    assert run_out(h) == KILLED["output"]
    (ran,) = h.python.runs()
    assert ran["argv"] == ["-I", str(FOLDER / "stop_helper.py"), "--root", ROOT, SID]
    (rec,) = h.records()
    assert (rec["session_id"], rec["stop"], rec["error_detail"]) == (
        SID,
        "interrupted",
        "output too large",
    )
    assert list(rec)[-5:] == ["session_id", "stop", "error_detail", "result", "elapsed_s"]
    assert stop_lines(caplog) == ["a Hermes turn (cause: output): interrupted"]
    assert SID not in caplog.text


def test_a_cheaper_run_killed_for_its_output_is_stopped_and_sonnet_still_answers(stopping, caplog):
    caplog.set_level(logging.DEBUG)
    h = stopping(
        holds({"session": OTHER, "flood": True}, {"session": SID, "answer": "The disk is fine."}),
        python={},
    )
    assert run_out(h) == {"answer": "The disk is fine."}
    assert [r["argv"][-1] for r in h.python.runs()] == [OTHER]
    (rec,) = h.records()
    assert (rec["escalate_reason"], rec["session_id"]) == ("returned no usable answer", SID)
    assert "stop" not in rec
    assert stop_lines(caplog) == ["a Hermes turn (cause: output): interrupted"]


def test_a_cheaper_run_out_of_its_budget_is_stopped_and_sonnet_still_answers(stopping, caplog):
    """Haiku's turn is stopped while Sonnet runs; the record is Sonnet's run's, as always, and
    the log line, by its cause, is the stop's only trace"""
    caplog.set_level(logging.DEBUG)
    h = stopping(
        holds({"session": OTHER}, {"session": SID, "answer": "The disk is fine."}),
        python={"stdout": line(False, "refused")},
        agent_budget_s=BUDGET_S,
    )
    assert run_out(h) == {"answer": "The disk is fine."}
    assert [r["argv"][-1] for r in h.python.runs()] == [OTHER]
    (rec,) = h.records()
    assert (rec["escalate_reason"], rec["session_id"]) == ("timed out", SID)
    assert "stop" not in rec
    assert stop_lines(caplog) == ["stop_failed (cause: budget): the turn may go on (refused)"]
    assert OTHER not in caplog.text


# How long the cheaper run's helper takes in the test below; Sonnet's run must start well before
# it ends, by at least the 2 s timing margin each way.
SLOW_HELPER_S = 5.0
SIDE_BY_SIDE_S = 2.5


def test_the_cheaper_runs_stop_runs_beside_sonnets_run_not_before_it(stopping):
    h = stopping(
        holds({"session": OTHER}, {"session": SID, "answer": "Fine."}),
        python={"sleep": SLOW_HELPER_S},
        agent_budget_s=BUDGET_S,
    )
    assert run_out(h) == {"answer": "Fine."}
    (ran,) = h.python.runs()
    sonnet_started = (h.hermes_dir / "run-1").stat().st_mtime
    assert sonnet_started - ran["t"] < SIDE_BY_SIDE_S


def test_when_both_runs_run_out_each_is_stopped_and_the_record_has_sonnets(stopping):
    h = stopping(holds({"session": OTHER}, {"session": SID}), python={}, agent_budget_s=BUDGET_S)
    assert run_out(h) == {"error": "timed out"}
    assert sorted(r["argv"][-1] for r in h.python.runs()) == sorted([OTHER, SID])
    (rec,) = h.records()
    assert (rec["session_id"], rec["stop"]) == (SID, "interrupted")


def test_a_cancel_during_a_budget_kills_stop_sees_that_stop_through_and_starts_no_other(
    stopping, caplog
):
    """one stop per session per run; the record is a cancelled one's, in a cancel's key order"""
    caplog.set_level(logging.DEBUG)
    h = stopping(
        holds({"session": SID}), python={"sleep": 3}, agent_budget_s=BUDGET_S, agent_model=SONNET
    )

    async def go():
        provided = h.plugin.providers["agent"](h.ctx)
        task = asyncio.ensure_future(provided.run(h.ctx.agent_jobs("check the disk")[0]))
        assert await eventually(lambda: h.python.runs() != [])
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert [r["argv"][-1] for r in h.python.runs()] == [SID]
    (rec,) = h.records()
    assert (rec["cancelled"], rec["session_id"], rec["stop"]) == (True, SID, "interrupted")
    assert list(rec) == CANCELLED_AND_STOPPED
    assert stop_lines(caplog) == ["a Hermes turn (cause: budget): interrupted"]


def test_a_cancel_while_sonnet_runs_still_sees_the_cheaper_runs_stop_through(stopping, caplog):
    """the cheaper run's stop, still going when Sonnet's run is cancelled, is awaited, not left:
    Sonnet names no session, so the cancel asks no stop of its own to wait for"""
    caplog.set_level(logging.DEBUG)
    h = stopping(holds({"session": OTHER}, {}), python={"sleep": 3}, agent_budget_s=BUDGET_S)

    async def go():
        provided = h.plugin.providers["agent"](h.ctx)
        task = asyncio.ensure_future(provided.run(h.ctx.agent_jobs("check the disk")[0]))
        assert await eventually(lambda: h.python.runs() != [])
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # nothing of the job's is left for asyncio.run's teardown to end
        assert [t for t in asyncio.all_tasks() if t is not asyncio.current_task()] == []

    asyncio.run(go())
    (ran,) = h.python.runs()
    assert (ran["argv"][-1], running_in(ran["pid"])) == (OTHER, None)
    assert "stop" not in h.records()[-1]
    assert stop_lines(caplog) == ["a Hermes turn (cause: budget): interrupted"]


# ------------------------------------------------------------------ what the helper says
@pytest.mark.parametrize(
    "stopped,reason",
    [
        (True, "interrupted"),
        (True, "no_turn"),
        (True, "not_running"),
        (True, "stale"),
        (False, "refused"),
        (False, "error:AttributeError"),
    ],
)
def test_each_answer_of_the_fixed_set_is_recorded_as_said(stopping, stopped, reason, caplog):
    caplog.set_level(logging.DEBUG)
    h = stopping(holds({"session": SID}), python={"stdout": line(stopped, reason)})
    h.cancel()
    assert h.records()[-1]["stop"] == reason
    assert stop_lines(caplog) == [
        f"a Hermes turn (cause: cancel): {reason}"
        if stopped
        else f"stop_failed (cause: cancel): the turn may go on ({reason})"
    ]
    assert SID not in caplog.text


@pytest.mark.parametrize(
    "stdout",
    [
        line(True, f"interrupted {MARKER}"),
        line(True, f"error:{MARKER} x"),
        line(True, "error:"),
        line(True, "refused"),  # refused is not stopped
        line(False, "interrupted"),
        line(1, "interrupted"),
        json.dumps({"reason": "interrupted", "stopped": True}) + "\n",  # another order
        json.dumps({"stopped": True, "reason": "interrupted", "note": MARKER}) + "\n",
        INTERRUPTED + INTERRUPTED,
        f"{MARKER}\n" + INTERRUPTED,
        "",
        f"not json {MARKER}\n",
        json.dumps(["interrupted"]) + "\n",
        json.dumps({"stopped": True, "reason": "x" * 5000}) + "\n",  # past the cap
    ],
)
def test_anything_else_it_prints_is_unreadable_and_never_recorded(stopping, stdout, caplog):
    caplog.set_level(logging.DEBUG)
    h = stopping(holds({"session": SID}), python={"stdout": stdout})
    h.cancel()
    rec = h.records()[-1]
    assert rec["stop"] == "unreadable"
    assert MARKER not in json.dumps(rec) and MARKER not in caplog.text


def test_a_helper_past_its_time_is_given_up_and_its_whole_group_killed(stopping, monkeypatch):
    h = stopping(holds({"session": SID}), python={"sleep": 60, "kid": True})
    monkeypatch.setattr(stop_module(), "STOP_LIMIT_S", 1.0)
    took = h.cancel()
    assert took < SOON_S
    (ran,) = h.python.runs()
    assert running_in(ran["pid"]) is None and running_in(ran["kid"]) is None
    assert h.records()[-1]["stop"] == "timed_out"


def test_a_helper_that_cannot_start_is_not_started_and_the_cancel_goes_on(stopping, tmp_path):
    missing = tmp_path / "no-such-python"
    h = stopping(holds({"session": SID}), python={}, helper_python=str(missing))
    h.cancel()
    assert h.records()[-1]["stop"] == "not_started"


def test_the_limit_leaves_the_servers_stop_its_margin_and_the_helper_room_to_answer():
    """the registry's stop waits 30 s for a run (TASK_MARGIN_S); the helper gives up first"""
    spec = importlib.util.spec_from_file_location("stop_helper_limit", FOLDER / "stop_helper.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    load_plugin(FOLDER, config={"command": sys.executable})
    assert helper.LIMIT_S < stop_module().STOP_LIMIT_S == 15
    assert stop_module().REASONS == helper.REASONS

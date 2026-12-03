"""What the move into a plugin changed: the worker is a code job on the agent, the tools' results
and texts are core's, each tool has a named limit, and every child gets `child_env`."""

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from speakrail.plugin_api import NO_SESSION_ID
from speakrail.plugin_api.testing import (
    DEFAULT_ASSISTANT_NAME,
    FakeAppTasks,
    FakeContext,
    core_secret_names,
)

FOLDER = Path(__file__).resolve().parent.parent

# the plugin's modules, set for each test by conftest.py (MODULES)
A = J = W = L = G = GE = SV = SP = MS = None


def _sh(*a, cwd):
    subprocess.run(
        a,
        cwd=cwd,
        check=True,
        capture_output=True,
        env={
            "PATH": "/usr/bin:/bin",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    )


@pytest.fixture
def job_wt(tmp_path, app):
    """a checkout on `live` at <tmp>/repo and a job's worktree on fix/j1 under the worktrees dir"""
    r = tmp_path / "repo"
    r.mkdir(exist_ok=True)
    _sh("git", "init", "-q", "-b", "live", cwd=r)
    (r / "a.py").write_text("x = 1\n")
    _sh("git", "add", "-A", cwd=r)
    _sh("git", "commit", "-qm", "base", cwd=r)
    wt = tmp_path / "wt" / "nova-fix-j1-1"
    wt.parent.mkdir()
    _sh("git", "worktree", "add", "-q", "-b", "fix/j1", str(wt), "HEAD", cwd=r)
    J.save({"id": "j1", "status": "queued", "issue": "please use opus for this fix", "created": 1})
    prompt = tmp_path / "prompt.md"
    prompt.write_text("the built prompt")
    return {"id": "j1", "branch": "fix/j1", "issue": "please use opus for this fix"}, wt, prompt


def _run(job, wt, prompt, tier="strong"):
    return asyncio.run(W._run_worker(job, str(wt), str(prompt), tier))


def test_worker_runs_through_start_code_job_with_the_job_fields(app, job_wt):
    job, wt, prompt = job_wt
    app.tasks.result = {"answer": "fixed it"}
    w = _run(job, wt, prompt)
    (sent,) = app.tasks.started
    assert (sent.task, sent.context, sent.conversation, sent.prompt, sent.instructions) == (
        job["issue"],
        "",
        "",
        "the built prompt",
        "",
    )
    assert (sent.session_id, sent.session_key, sent.conversation_key) == (
        NO_SESSION_ID,
        "improve:j1",
        "improve:j1",
    )
    assert (sent.label, sent.task_id, sent.asker_private) == (job["issue"][:60], "j1", False)
    assert (sent.purpose, sent.tier, sent.workdir, sent.limit_s) == (
        "code",
        "strong",
        str(wt),
        SV.current().worker_limit_s,
    )
    sent.show("ignored")  # a no-op: nobody watches the worker's progress
    sent.found_session("sess-1")
    assert J.load("j1")["session"] == "sess-1"
    assert {k: w[k] for k in ("rc", "timed_out", "text", "model")} == {
        "rc": 0,
        "timed_out": False,
        "text": "fixed it",
        "model": "strong",
    }
    assert w["result_event"] == {"session_id": ""} and isinstance(w["elapsed_s"], float)


@pytest.mark.parametrize(
    "out,rc,timed_out,error",
    [
        ({"error": "timed out"}, None, True, "timed out"),
        ({"error": "unsupported"}, 1, False, "unsupported"),
        ({"error": "failed"}, 1, False, "failed"),
        ({"error": "returned no usable answer"}, 1, False, "returned no usable answer"),
    ],
)
def test_a_code_jobs_error_maps_to_the_workers_record(app, job_wt, out, rc, timed_out, error):
    job, wt, prompt = job_wt
    app.tasks.result = out
    w = _run(job, wt, prompt)
    assert (w["rc"], w["timed_out"], w["text"], w["error"]) == (rc, timed_out, "", error)


def test_a_refused_code_job_fails_the_worker(app, job_wt):
    job, wt, prompt = job_wt
    app.tasks.refuse = "no agent"
    w = _run(job, wt, prompt)
    assert (w["rc"], w["timed_out"], w["text"], w["error"]) == (1, False, "", "refused")


@pytest.mark.parametrize("out", [{"error": "unsupported"}, None])
def test_a_job_without_an_agent_says_no_agent_can_run_it(app, job_wt, monkeypatch, out):
    job, wt, prompt = job_wt
    delivered = []

    async def deliver(svc, res, phone_text):
        delivered.append(res)

    monkeypatch.setattr(W, "deliver", deliver)
    monkeypatch.setattr(W, "build_prompt", lambda job: "p")
    if out is None:
        app.tasks.refuse = "no agent"
    else:
        app.tasks.result = out
    asyncio.run(W.run_job("j1"))
    assert J.load("j1")["status"] == "failed"
    assert delivered[0]["reason"] == "no agent here can run code jobs"


def test_cancel_cancels_the_running_code_job(app, job_wt):
    job, wt, prompt = job_wt

    class Slow(FakeAppTasks):
        async def start_code_job(self, job):
            self.started.append(job)
            await asyncio.sleep(30)

    app.tasks = Slow()

    async def go():
        run = asyncio.ensure_future(W._run_worker(job, str(wt), str(prompt), "default"))
        while not app.tasks.started:
            await asyncio.sleep(0.01)
        J.set_status("j1", "running")
        assert J.cancel("j1")["status"] == "cancelled"
        return await asyncio.wait_for(run, 5)

    w = asyncio.run(go())
    assert w["error"] == "cancelled" and SV.current().cur["task"] is None


# ---------------------------------------------------------------- server and session start
def _emit(event, ctx):
    """run the plugin's handlers of `event` as core does: a sync one called, an async one awaited"""
    for fn in MS.plugin.events[event]:
        out = fn(ctx)
        if asyncio.iscoroutine(out):
            asyncio.run(out)


def test_the_server_start_keeps_its_context_and_resumes_the_queue(tmp_path, core, monkeypatch):
    server = FakeContext.for_plugin(
        FOLDER, data_dir=tmp_path / "data", core=core, tasks=FakeAppTasks()
    )
    kicked = []
    SV.get(server)
    monkeypatch.setattr(SV.current(), "kick", lambda: kicked.append(1))
    J.save({"id": "j1", "status": "running", "issue": "an interrupted job", "created": 1})
    _emit("server_start", server)
    assert SV.current().ctx is server and kicked and J.load("j1")["status"] == "queued"


def test_waiting_announcements_are_said_at_a_sessions_start(tmp_path, core):
    session = FakeContext.for_plugin(
        FOLDER, data_dir=tmp_path / "data", core=core, session_id="live-1", trusted=True
    )
    SV.get(session)
    A.add_announcement({"job_id": "j1", "status": "installed", "say": "done"})
    _emit("session_start", session)
    assert session.said_now == [
        ("improve_yourself", {"job_id": "j1", "status": "installed", "say": "done"}, "")
    ]
    assert A.take_announcements() == []


def test_a_session_without_a_log_folder_takes_no_announcement(tmp_path, core):
    session = FakeContext.for_plugin(FOLDER, data_dir=tmp_path / "data", core=core, trusted=True)
    SV.get(session)
    A.add_announcement({"job_id": "j1", "status": "installed", "say": "done"})
    _emit("session_start", session)
    assert session.said_now == [] and len(A.take_announcements()) == 1


# ---------------------------------------------------------------- results equal core's
def items(d: dict) -> list:
    """the pairs in order: key order is part of what the model is given"""
    return list(d.items())


def test_tool_results_equal_mains(app, monkeypatch, tmp_path, update_script):
    """one literal per tool outcome, copied from core's self_improve.py at 6f43c59, in key order"""
    monkeypatch.setattr(SV.current(), "kick", lambda: None)
    assert items(J.submit("bad")) == [("error", "say what to fix or change")]
    assert items(J.status()) == [("jobs", []), ("note", "no self-improvement jobs yet")]
    assert items(J.status("nope")) == [("error", "not found")]
    assert items(J.cancel()) == [("error", "not found")]
    assert items(J.install()) == [("error", "no fix is waiting for approval")]
    a = J.submit("first issue here")
    assert items(a) == [("job_id", a["job_id"]), ("status", "queued")]
    assert list(J.status(a["job_id"])) == ["job_id", "status", "issue", "age_s"]
    assert items(J.install(a["job_id"], True)) == [("error", "job is queued, not ready")]
    assert items(J.cancel(a["job_id"])) == [
        ("ok", True),
        ("job_id", a["job_id"]),
        ("status", "cancelled"),
    ]
    assert items(J.cancel(a["job_id"])) == [("error", "already cancelled")]
    b = J.submit("second issue here")["job_id"]
    J.set_status(b, "ready")
    assert items(J.install(b, False)) == [
        ("job_id", b),
        ("status", "declined"),
        ("say", "Okay, I won't install it. The branch is kept."),
    ]
    J.set_status(b, "ready")
    assert items(J.install(b, True)) == [("error", "update script missing")]
    update_script()
    monkeypatch.setattr(J.subprocess, "Popen", lambda argv, **kw: None)
    assert items(J.install(b, True)) == [
        ("job_id", b),
        ("status", "installing"),
        ("say", "I'll restart myself as soon as I'm idle and tell you how it went when I'm back."),
    ]
    J.set_status(b, "ready")
    c = J.submit("third issue here")["job_id"]
    J.set_status(c, "installing")
    assert items(J.install(b, True)) == [("error", "another install is already running")]
    for i in range(SV.current().queue_max):
        J.submit(f"issue number {i}")
    assert items(J.submit("one more issue")) == [
        ("error", "too many self-improvement jobs waiting")
    ]


def test_specs_are_verbatim_with_name():
    """core's specs at 6f43c59, with its assistant name where {name} is"""
    spec = SP.SPECS["improve_yourself"]
    assert spec["description"].startswith(
        "File a request to fix, improve or change {name} herself."
    )
    assert spec["arg_descriptions"]["issue"].startswith(
        "what the user wants fixed or changed about {name},"
    )
    assert "{name}" not in json.dumps(
        {n: s for n, s in SP.SPECS.items() if n != "improve_yourself"}
    )
    assert (
        list(SP.SPECS)
        == list(SP.TOOLS)
        == [
            "improve_yourself",
            "improve_status",
            "improve_cancel",
            "improve_install",
        ]
    )
    tools = MS.plugin.tools
    named = {
        n: json.loads(json.dumps(SP.SPECS[n]).replace("{name}", DEFAULT_ASSISTANT_NAME))
        for n in SP.TOOLS
    }
    assert {n: dict(tools[n].spec) for n in SP.TOOLS} == named  # the loader fills {name}
    # improve_sort (declared only with confirm_sorting) is pinned in test_sorting.py
    assert {n for n, t in tools.items() if t.stateful} == SP.STATEFUL | {"improve_sort"}


def test_tool_timeouts_are_named():
    assert SP.TOOL_TIMEOUT_S == {
        "improve_yourself": 15.0,
        "improve_status": 5.0,
        "improve_cancel": 10.0,
        "improve_install": 30.0,
    }
    assert {n: t.timeout_s for n, t in MS.plugin.tools.items()} == {
        **SP.TOOL_TIMEOUT_S,
        "improve_sort": 5.0,
    }


# ---------------------------------------------------------------- child environments
PLANTED = ("HERMES_SESSION_ID", "_HERMES_X", "AI_AGENT", "NOVA_PLUGIN_DEMO_URL")


def _leaks(env):
    """names only, so a failure never prints an environment"""
    return [k for k in env if k in PLANTED or k in core_secret_names()]


def test_child_envs_are_child_env(app, monkeypatch, tmp_path, update_script):
    for k in (*PLANTED, *core_secret_names()):
        monkeypatch.setenv(k, "fake-marker")
    envs = []

    def fake_run(argv, **kw):
        envs.append(("git", kw.get("env")))
        return subprocess.CompletedProcess(argv, 0, "" if kw.get("text") else b"", "")

    monkeypatch.setattr(L.subprocess, "run", fake_run)
    L._git("status")
    L.live_snapshot()
    monkeypatch.setattr(SV.current(), "kick", lambda: None)
    j = J.submit("some issue to fix")["job_id"]
    J.set_status(j, "ready")
    update_script()
    monkeypatch.setattr(
        J.subprocess, "Popen", lambda argv, **kw: envs.append(("install", kw.get("env")))
    )
    J.install(j, True)
    envs.append(
        ("gate", GE.check_env(app, GE.gate_home(tmp_path / "job", 1), GE.standins(app.data_dir)))
    )
    assert [k for k, _ in envs] == ["git", "git", "git", "install", "gate"]
    assert [(k, e is None or _leaks(e)) for k, e in envs] == [(k, []) for k, _ in envs]

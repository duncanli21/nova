"""The parts the move wrote new rather than moved: the queue runner's start and stop, the leak
scan the supervisor's install calls, the phone push's limit, and the settings that size the queue
and the idle wait."""

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import FakeAppTasks, FakeContext

FOLDER = Path(__file__).resolve().parent.parent

# the plugin's modules, set for each test by conftest.py (MODULES)
A = C = G = J = L = W = SV = MS = None

# An invented key of a token's shape (the leak scanner finds it by shape, not by a known value).
LEAKY_DIFF = (
    "--- a/src/speakrail/harness/b.py\n+++ b/src/speakrail/harness/b.py\n@@ -0,0 +1 @@\n"
    '+TOKEN = "' + "a1b2c3d4e5f6" * 3 + '"\n'
)
CLEAN_DIFF = (
    "--- a/src/speakrail/harness/b.py\n+++ b/src/speakrail/harness/b.py\n@@ -0,0 +1 @@\n+x = 1\n"
)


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


def _server(tmp_path, core, **config):
    """a server_start context with these settings, kept by a fresh service"""
    ctx = FakeContext.for_plugin(
        FOLDER,
        config={"worktrees_dir": str(tmp_path / "wt"), **config},
        data_dir=tmp_path / "data",
        core=core,
        tasks=FakeAppTasks(),
    )
    SV.get(ctx).ctx = ctx
    return ctx


# ---------------------------------------------------------------- the supervisor's leak scan
@pytest.mark.parametrize("diff,rc", [(LEAKY_DIFF, 1), (CLEAN_DIFF, 0)])
def test_the_scan_command_fails_on_a_leak(command_context, monkeypatch, capsys, diff, rc):
    """supervisor.sh pipes the fix's diff to `scan` and refuses the install on a non-zero exit"""
    monkeypatch.setattr(sys, "stdin", io.StringIO(diff))
    assert MS.plugin.commands["scan"].fn(command_context(), []) == rc
    printed = capsys.readouterr().out.strip()
    assert bool(printed) is bool(rc)  # a reason for each finding, nothing for a clean diff


def test_a_leaking_fix_never_becomes_installable(tmp_path, app, monkeypatch):
    """the gate scans the diff: a leak fails the job, so install has nothing to approve"""
    r = app.core.repo_root  # the app fixture's checkout: already a repo on `live`
    (r / "a.py").write_text("x = 1\n")
    _sh("git", "add", "-A", cwd=r)
    _sh("git", "commit", "-qm", "base", cwd=r)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=r, capture_output=True, text=True
    ).stdout.strip()
    # the job's own worktree: the gate refuses the live checkout before it scans anything
    wt = tmp_path / "wt" / "nova-fix-x-1"
    wt.parent.mkdir()
    _sh("git", "worktree", "add", "-q", "-b", "fix/x", str(wt), base, cwd=r)
    p = wt / "src/speakrail/harness/b.py"
    p.parent.mkdir(parents=True)
    p.write_text('TOKEN = "' + "a1b2c3d4e5f6" * 3 + '"\n')
    _sh("git", "add", "-A", cwd=wt)
    _sh("git", "commit", "-qm", "fix", cwd=wt)
    # a full check that passes: only the secret scan can fail this fix
    server = FakeContext.for_plugin(
        FOLDER, config={"check_command": ["true"]}, data_dir=app.data_dir, core=app.core
    )
    monkeypatch.setattr(SV.current(), "ctx", server)
    res = asyncio.run(G.gate({"id": "x", "base": base, "branch": "fix/x"}, str(wt)))
    J.save({"id": "x", "status": res["status"], "issue": "a leaking fix", "created": 1})
    assert res["status"] == "failed" and "secret scan" in res["reason"]
    _sh("git", "checkout", "-q", "live", cwd=r)  # the server runs from live (live.readiness)
    assert J.install("x", approve=True) == {"error": "job is failed, not ready"}
    assert J.install(approve=True) == {"error": "no fix is waiting for approval"}


# ---------------------------------------------------------------- the queue runner
def test_kick_starts_the_runner_through_the_server_contexts_spawn(tmp_path, core, monkeypatch):
    """core cancels what a plugin spawned at server stop: the runner must be one of those"""
    ctx = _server(tmp_path, core)
    started = []

    async def fake_loop():
        started.append(1)
        await asyncio.sleep(30)

    monkeypatch.setattr(W, "_loop", fake_loop)

    async def go():
        SV.current().kick()
        SV.current().kick()  # the runner is alive: no second one
        await asyncio.sleep(0)
        assert len(ctx.spawned) == 1 and SV.current().runner is ctx.spawned[0]
        await ctx.cancel_spawned()

    asyncio.run(go())
    assert started == [1]


def test_kick_before_the_server_starts_starts_nothing(tmp_path, core):
    ctx = FakeContext.for_plugin(FOLDER, data_dir=tmp_path / "data", core=core)
    SV.get(ctx)
    SV.current().kick()
    assert SV.current().runner is None and ctx.spawned == []


def test_a_server_stop_leaves_the_running_job_for_the_next_start(tmp_path, app, monkeypatch):
    """a stop cancels the runner: unlike improve_cancel, the job is neither failed nor announced,
    and start() puts it back in the queue"""
    r = app.core.repo_root  # the app fixture's checkout: already a repo on `live`
    (r / "a.py").write_text("x = 1\n")
    _sh("git", "add", "-A", cwd=r)
    _sh("git", "commit", "-qm", "base", cwd=r)
    J.save({"id": "j1", "status": "queued", "issue": "an issue to work on", "created": 1})
    delivered = []

    async def deliver(svc, res, phone_text):
        delivered.append(res)

    class Slow(FakeAppTasks):
        async def start_code_job(self, job):
            self.started.append(job)
            await asyncio.sleep(30)

    monkeypatch.setattr(W, "deliver", deliver)
    monkeypatch.setattr(W, "build_prompt", lambda job: "p")
    app.tasks = Slow()

    async def go():
        run = asyncio.ensure_future(W.run_job("j1"))
        while not app.tasks.started:
            await asyncio.sleep(0.01)
        run.cancel()  # what the server's stop does to the runner
        with pytest.raises(asyncio.CancelledError):
            await run

    # bounded: a worker that never starts must fail the test, not hang the check
    asyncio.run(asyncio.wait_for(go(), 30))
    assert J.load("j1")["status"] == "running" and delivered == []
    assert not os.path.exists(os.path.join(J.jdir("j1"), "result.json"))
    monkeypatch.setattr(SV.current(), "kick", lambda: None)
    W.start()
    assert J.load("j1")["status"] == "queued"


# ---------------------------------------------------------------- the phone push
def test_the_phone_push_is_bounded(app, monkeypatch):
    assert A.NOTIFY_TIMEOUT_S == 12.0  # the limit core's house gave a push

    class Stuck:
        async def notify(self, http, text, *, title=""):
            await asyncio.sleep(30)

    app.slots["notify"] = Stuck()
    monkeypatch.setattr(A, "NOTIFY_TIMEOUT_S", 0.05)
    t0 = time.monotonic()
    assert asyncio.run(A._push("news")) is False
    assert time.monotonic() - t0 < 5


# ---------------------------------------------------------------- settings
def test_queue_max_is_the_setting(tmp_path, core, monkeypatch):
    # submit needs the server on the live checkout (live.readiness)
    core.repo_root.mkdir(parents=True, exist_ok=True)
    _sh("git", "init", "-q", "-b", "live", cwd=core.repo_root)
    _server(tmp_path, core, queue_max=2)
    monkeypatch.setattr(SV.current(), "kick", lambda: None)
    assert J.submit("first issue here")["status"] == "queued"
    assert J.submit("second issue here")["status"] == "queued"
    assert J.submit("third issue here") == {"error": "too many self-improvement jobs waiting"}


def test_idle_quiet_s_is_the_setting(tmp_path, core):
    _server(tmp_path, core, idle_quiet_s=1.0)
    d = tmp_path / "sessions" / "session-20261121-100000"
    d.mkdir(parents=True)
    (d / "timeline.live.txt").write_text("x user  hi\n")
    (d / "status.json").write_text(json.dumps({"awake": True}))
    now = time.time()
    os.utime(d / "timeline.live.txt", (now - 5, now - 5))
    assert L.idle_state(now=now)[0] is True  # 5 s quiet: idle at 1 s, not at the default 120 s

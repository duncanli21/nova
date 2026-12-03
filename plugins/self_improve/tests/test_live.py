"""The live worktree: `setup` makes it beside the dev checkout, jobs and installs refuse until the
server runs from it (and saves sessions), a code install needs the restart and status commands,
and each fix is cut from the live branch."""

import asyncio
import dataclasses
import json
import os
import subprocess
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import (
    FakeAppTasks,
    FakeCommandContext,
    FakeContext,
    call_tool,
    fake_core,
)

FOLDER = Path(__file__).resolve().parent.parent
NAME = "Juno"

# the plugin's modules, set for each test by conftest.py (MODULES)
J = W = L = C = SV = MS = None

NOT_SET_UP = {"error": "self-improvement is not set up yet"}
NO_RESTART = {"error": "code fixes need restart_command and status_command set"}
COMMANDS = {"restart_command": ["true"], "status_command": ["true"]}


def _sh(*a, cwd):
    return subprocess.run(
        a,
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": "/usr/bin:/bin",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    ).stdout


def _dev(tmp_path) -> Path:
    """the dev checkout: a repo on `main` with one commit"""
    r = tmp_path / "nova"
    r.mkdir()
    _sh("git", "init", "-q", "-b", "main", cwd=r)
    (r / "a.py").write_text("x = 1\n")
    _sh("git", "add", "-A", cwd=r)
    _sh("git", "commit", "-qm", "base", cwd=r)
    return r


def _branches(r: Path) -> list[str]:
    return _sh("git", "branch", "--format=%(refname:short)", cwd=r).split()


def _head(r: Path) -> str:
    return _sh("git", "symbolic-ref", "--short", "HEAD", cwd=r).strip()


def _core(tmp_path, repo: Path, **kw):
    return dataclasses.replace(fake_core(tmp_path), repo_root=repo, **kw)


def _server(tmp_path, core, **config):
    """the server's context, kept by the service as at server_start; a service made earlier in the
    test (by `setup`, which runs in a process of its own) is dropped"""
    SV._shared.clear()
    ctx = FakeContext.for_plugin(
        FOLDER,
        config={"worktrees_dir": str(tmp_path / "wt"), **config},
        data_dir=tmp_path / "data",
        core=core,
        tasks=FakeAppTasks(),
        assistant_name=NAME,
    )
    SV.get(ctx).ctx = ctx
    return ctx


def _command(tmp_path, core, **config):
    return FakeCommandContext(
        name="self_improve",
        config={**FakeContext.for_plugin(FOLDER).config, **config},
        data_dir=tmp_path / "data",
        core=core,
        assistant_name=NAME,
    )


def _setup(ctx, capsys) -> tuple[int, str]:
    rc = MS.plugin.commands["setup"].fn(ctx, [])
    return rc, capsys.readouterr().out.strip()


def _ready_job(jid: str, *, needs_restart: bool):
    J.save({"id": jid, "status": "ready", "issue": "an issue to fix", "created": 1})
    J._write(os.path.join(J.jdir(jid), "result.json"), {"needs_restart": needs_restart})


def test_dev_checkout_on_main_refuses_jobs(tmp_path, monkeypatch, update_script):
    """Review Focus 5: the service still runs from the dev checkout on main"""
    dev = _dev(tmp_path)
    app = _server(tmp_path, _core(tmp_path, dev), **COMMANDS)
    monkeypatch.setattr(SV.current(), "kick", lambda: pytest.fail("a job was queued"))
    r = asyncio.run(call_tool(MS.plugin, "improve_yourself", app, issue="the timer never rings"))
    assert list(r.items()) == list(NOT_SET_UP.items())
    assert J.all_jobs() == [] and _branches(dev) == ["main"] and _head(dev) == "main"
    _ready_job("j1", needs_restart=False)
    popen = []
    monkeypatch.setattr(J.subprocess, "Popen", lambda argv, **kw: popen.append(argv))
    update_script()
    r = asyncio.run(call_tool(MS.plugin, "improve_install", app, job_id="j1", approve=True))
    assert r == NOT_SET_UP and popen == [] and J.load("j1")["status"] == "ready"
    # declining always works
    assert J.install("j1", False)["status"] == "declined"


def test_setup_creates_the_live_worktree_and_is_idempotent(tmp_path, capsys):
    dev = _dev(tmp_path)
    ctx = _command(tmp_path, _core(tmp_path, dev))
    live = tmp_path / "nova-live"
    assert L.live_dir(ctx) == live
    assert _setup(ctx, capsys) == (0, f"live checkout ready at {live} on branch live")
    assert L.on_branch(live, "live") and (live / "a.py").read_text() == "x = 1\n"
    assert sorted(_branches(dev)) == ["live", "main"]
    assert _setup(ctx, capsys) == (0, f"already set up at {live}")
    # the setting wins over the default
    other = tmp_path / "elsewhere"
    assert L.live_dir(_command(tmp_path, _core(tmp_path, dev), live_dir=str(other))) == other


def test_setup_from_the_live_tree_is_already_set_up(tmp_path, capsys):
    dev = _dev(tmp_path)
    assert _setup(_command(tmp_path, _core(tmp_path, dev)), capsys)[0] == 0
    live = tmp_path / "nova-live"
    ctx = _command(tmp_path, _core(tmp_path, live))
    assert _setup(ctx, capsys) == (0, f"already set up at {live}")
    assert not (tmp_path / "nova-live-live").exists()


def test_setup_refuses_a_foreign_path_and_a_dirty_tree(tmp_path, capsys):
    dev = _dev(tmp_path)
    ctx = _command(tmp_path, _core(tmp_path, dev))
    live = tmp_path / "nova-live"
    live.mkdir()
    (live / "mine.txt").write_text("keep me")
    assert _setup(ctx, capsys) == (1, f"refused: {live} exists and is not the live worktree")
    assert (live / "mine.txt").read_text() == "keep me"
    ctx = _command(tmp_path, _core(tmp_path, dev), live_dir=str(tmp_path / "fresh"))
    assert _setup(ctx, capsys)[0] == 0
    (tmp_path / "fresh" / "a.py").write_text("x = 2\n")
    assert _setup(ctx, capsys) == (1, "refused: the live checkout has uncommitted changes")
    assert (tmp_path / "fresh" / "a.py").read_text() == "x = 2\n"


def test_setup_leaves_the_dev_checkout_on_main(tmp_path, capsys):
    dev = _dev(tmp_path)
    (dev / "a.py").write_text("x = 5\n")  # work in progress in the dev checkout stays put
    assert _setup(_command(tmp_path, _core(tmp_path, dev)), capsys)[0] == 0
    assert _head(dev) == "main" and (dev / "a.py").read_text() == "x = 5\n"
    assert L.on_branch(dev, "main") and not L.on_branch(dev, "live")


def test_setup_keeps_an_existing_live_branch(tmp_path, capsys):
    dev = _dev(tmp_path)
    _sh("git", "branch", "live", cwd=dev)
    (dev / "a.py").write_text("x = 2\n")
    _sh("git", "commit", "-qam", "main moves on", cwd=dev)
    assert _setup(_command(tmp_path, _core(tmp_path, dev)), capsys)[0] == 0
    assert (tmp_path / "nova-live" / "a.py").read_text() == "x = 1\n"


def test_on_branch_reads_files_only(tmp_path, capsys, monkeypatch):
    dev = _dev(tmp_path)
    assert _setup(_command(tmp_path, _core(tmp_path, dev)), capsys)[0] == 0
    live = tmp_path / "nova-live"
    assert (live / ".git").is_file()  # a linked worktree's gitdir file

    def no_process(*a, **kw):
        raise AssertionError("on_branch started a process")

    monkeypatch.setattr(subprocess, "run", no_process)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    assert L.on_branch(dev, "main") and L.on_branch(live, "live")
    assert not L.on_branch(dev, "live") and not L.on_branch(live, "main")
    assert not L.on_branch(tmp_path / "missing", "main")
    assert not L.on_branch(tmp_path, "main")  # no .git at all
    (dev / ".git" / "HEAD").write_text("0123456789abcdef0123456789abcdef01234567\n")  # detached
    assert not L.on_branch(dev, "main")


def test_no_sessions_dir_means_not_set_up(tmp_path, capsys):
    dev = _dev(tmp_path)
    assert _setup(_command(tmp_path, _core(tmp_path, dev)), capsys)[0] == 0
    live = tmp_path / "nova-live"
    app = _server(tmp_path, _core(tmp_path, live, sessions_dir=None), **COMMANDS)
    assert L.readiness(app, code=False) == NOT_SET_UP
    assert L.readiness(app, code=True) == NOT_SET_UP
    assert J.submit("the timer never rings") == NOT_SET_UP
    app = _server(tmp_path, _core(tmp_path, live), **COMMANDS)
    assert L.readiness(app, code=True) is None


def test_code_install_needs_both_commands_persona_install_does_not(
    tmp_path, capsys, monkeypatch, update_script
):
    dev = _dev(tmp_path)
    assert _setup(_command(tmp_path, _core(tmp_path, dev)), capsys)[0] == 0
    live = _core(tmp_path, tmp_path / "nova-live")
    for config in ({}, {"restart_command": ["true"]}, {"status_command": ["true"]}):
        app = _server(tmp_path, live, **config)
        assert L.readiness(app, code=True) == NO_RESTART, config
        assert L.readiness(app, code=False) is None
    popen = []
    monkeypatch.setattr(J.subprocess, "Popen", lambda argv, **kw: popen.append(argv))
    update_script()
    monkeypatch.setattr(SV.current(), "kick", lambda: None)
    _ready_job("code", needs_restart=True)
    assert list(J.install("code", True).items()) == list(NO_RESTART.items())
    assert popen == [] and J.load("code")["status"] == "ready"
    _ready_job("persona", needs_restart=False)
    assert J.install("persona", True)["status"] == "installing" and len(popen) == 1
    assert J.submit("make her a little warmer")["status"] == "queued"
    assert J.install("code", False)["status"] == "declined"


def test_job_branch_is_cut_from_live(tmp_path, capsys, monkeypatch):
    dev = _dev(tmp_path)
    assert _setup(_command(tmp_path, _core(tmp_path, dev)), capsys)[0] == 0
    live = tmp_path / "nova-live"
    (live / "b.py").write_text("y = 1\n")
    _sh("git", "add", "-A", cwd=live)
    _sh("git", "commit", "-qm", "a personal fix on live", cwd=live)
    (dev / "a.py").write_text("x = 3\n")
    _sh("git", "commit", "-qam", "main moves on", cwd=dev)
    _server(tmp_path, _core(tmp_path, live), **COMMANDS)
    seen = {}

    async def worker(job, wt, prompt_file, model):
        seen["files"] = sorted(p.name for p in Path(wt).glob("*.py"))
        seen["branch"] = _head(Path(wt))
        return {"rc": 1, "timed_out": False, "text": "", "model": model, "error": "failed"}

    async def deliver(svc, res, phone_text):
        seen["delivered"] = res

    monkeypatch.setattr(W, "_run_worker", worker)
    monkeypatch.setattr(W, "deliver", deliver)
    monkeypatch.setattr(SV.current(), "kick", lambda: None)
    jid = J.submit("the timer never rings")["job_id"]
    asyncio.run(W.run_job(jid))
    job = J.load(jid)
    assert job["base"] == _sh("git", "rev-parse", "live", cwd=dev).strip()
    assert seen["branch"] == f"fix/{jid}" and seen["files"] == ["a.py", "b.py"]
    wt_main = _sh("git", "show", f"fix/{jid}:a.py", cwd=dev)
    assert wt_main == "x = 1\n"  # not main's newer a.py
    assert json.loads(Path(J.jdir(jid), "issue.json").read_text())["branch"] == f"fix/{jid}"

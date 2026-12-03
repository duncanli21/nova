"""supervisor.sh keeping live current with main (sync), the sync, sync_note and rebase_fix
commands, and the changed files the gate keeps for sync's conflict note.

The scenarios run the real script in sandboxes (supervisor_sandbox.py), all at once; the tests read
their outcomes."""

import asyncio
import dataclasses
import fcntl
import signal
import sys
import time
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import (
    FakeCommandContext,
    FakeContext,
    fake_core,
)

sys.path.insert(0, str(Path(__file__).parent))
from supervisor_sandbox import (  # noqa: E402
    DOWN,
    FOLDER,
    NAME,
    NO_WAY_BACK,
    RUN_TIMEOUT_S,
    SCRIPT,
    Box,
    Run,
    Scenarios,
    fast,
    git,
    got,
    ident_env,
    make_template,
)

# the plugin's modules, set for each test by conftest.py (MODULES)
C = G = MS = None


scenario = Scenarios()
template = pytest.fixture(scope="module")(make_template)


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory, template):
    return scenario.run_all(tmp_path_factory, template)


def _main_moves(box: Box, files=None):
    box.commit(box.dev, files or {"other.txt": "from main\n"}, "main moves on")


# ================================================================ scenarios
@scenario
def sync_current(root, template):
    box = Box(root, template)
    return box.run("sync")


@scenario
def sync_gpu_busy_forever(root, template):
    box = Box(root, template)
    old = box.personal_fix()
    _main_moves(box)
    box.codes(restart="2")
    return box.run("sync", RESTART_RETRY_MAX_S="1.0"), old


@scenario
def sync_unhealthy(root, template):
    box = Box(root, template)
    old = box.personal_fix()
    _main_moves(box)
    box.codes(restart="0", status="1")
    box.codes(head=old, restart="0", status="0")
    return box.run("sync"), old


@scenario
def sync_killed_mid_restart(root, template):
    box = Box(root, template)
    old = box.personal_fix()
    _main_moves(box)
    box.codes(restart="2s")
    box.codes(head=old, restart="0", status="0")
    p = box.start("sync", RESTART_RETRY_S="0.5")
    deadline = time.monotonic() + RUN_TIMEOUT_S
    while not box.restarts() and time.monotonic() < deadline:
        time.sleep(0.05)
    p.send_signal(signal.SIGTERM)
    out, _ = p.communicate(timeout=RUN_TIMEOUT_S)
    return Run(p.returncode, out, 0.0, box), old


@scenario
def sync_conflict(root, template):
    box = Box(root, template)
    job = box.job(status="installed")
    box.git("merge", "-q", "--ff-only", job["branch"])
    box.job("j2", files={"notes.txt": "x\n"}, status="installed")
    old = box.head()
    _main_moves(box, {"app.txt": "one\ntwo from main\nthree\n"})
    return box.run("sync"), old


@scenario
def sync_conflict_abort_fails(root, template):
    box = Box(root, template)
    job = box.job(status="installed")
    box.git("merge", "-q", "--ff-only", job["branch"])
    old = box.head()
    _main_moves(box, {"app.txt": "one\ntwo from main\nthree\n"})
    return box.run("sync", PATH=box.git_failing("rebase --abort")), old


@scenario
def sync_reset_fails_nothing_restarted(root, template):
    """an abort that reports success but leaves the rebase, then a reset that fails"""
    box = Box(root, template)
    job = box.job(status="installed")
    box.git("merge", "-q", "--ff-only", job["branch"])
    _main_moves(box, {"app.txt": "one\ntwo from main\nthree\n"})
    path = box.git_failing("reset -q --hard", noop=("rebase --abort",))
    return box.run("sync", PATH=path)


@scenario
def sync_merge_base_errors(root, template):
    box = Box(root, template)
    old = box.personal_fix()
    _main_moves(box)
    return box.run("sync", PATH=box.git_failing("merge-base --is-ancestor")), old


@scenario
def sync_conflict_abort_fails_once(root, template):
    box = Box(root, template)
    job = box.job(status="installed")
    box.git("merge", "-q", "--ff-only", job["branch"])
    old = box.head()
    _main_moves(box, {"app.txt": "one\ntwo from main\nthree\n"})
    return box.run("sync", PATH=box.git_failing("rebase --abort", once=True)), old


# ================================================================ the tests
def _note(box: Box) -> tuple:
    s = box.sync_json()
    assert list(s) == ["status", "note", "time"]
    return s["status"], s["note"]


def test_sync_already_current_does_nothing(outcomes):
    r = got(outcomes, "sync_current")
    assert r.rc == 0, r.out
    assert _note(r.box) == ("current", "already current")
    assert r.box.calls() == [] and r.box.pushed() == []


def test_sync_gpu_busy_forever_is_rollback_failed(outcomes):
    r, old = got(outcomes, "sync_gpu_busy_forever")
    assert r.rc == 1, r.out
    assert _note(r.box) == ("rollback_failed", "not running: GPU busy or a game running")
    assert r.box.pushed() == [f"{NAME}: {DOWN}"]
    assert r.box.head() == old and {h == old for h, _ in r.box.restarts()} == {False, True}


def test_sync_unhealthy_rolls_back_without_a_push(outcomes):
    r, old = got(outcomes, "sync_unhealthy")
    assert r.rc == 1, r.out
    assert _note(r.box) == ("rolled_back", "rolled back: restart was unhealthy")
    assert r.box.pushed() == [] and r.box.head() == old


def test_sync_killed_mid_restart_goes_back_to_the_old_head(outcomes):
    r, old = got(outcomes, "sync_killed_mid_restart")
    assert r.rc != 0, r.out
    assert "stopped before the outcome" in r.out
    assert _note(r.box) == ("rolled_back", "rolled back: stopped before the outcome")
    assert r.box.head() == old and r.box.restarts()[-1] == (old, 0)
    assert r.box.pushed() == []


def test_a_second_sync_never_touches_a_running_syncs_copy(tmp_path, template, monkeypatch, capfd):
    """the lock is taken before the copy is replaced: a sync that finds it held changes nothing"""
    (tmp_path / "box").mkdir()
    box = Box(tmp_path / "box", template)
    _main_moves(box)
    for k, v in box.env().items():
        monkeypatch.setenv(k, v)
    core = dataclasses.replace(fake_core(tmp_path), repo_root=box.live, server_log=box.log)
    config = {
        **FakeContext.for_plugin(FOLDER).config,
        "restart_command": [str(box.bin / "restart")],
        "status_command": [str(box.bin / "status")],
    }
    ctx = FakeCommandContext(name="self_improve", config=config, data_dir=box.data, core=core)
    running = box.data / "sync" / "supervisor" / "the running sync's file"
    running.parent.mkdir(parents=True)
    running.write_text("in use\n")
    with open(box.data / "install.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert MS.plugin.commands["sync"].fn(ctx, []) == 3
    assert running.read_text() == "in use\n"
    assert "another install or sync is running" in capfd.readouterr().err
    assert box.calls() == [] and not (box.data / "sync.json").exists()


def test_sync_conflict_leaves_live_untouched_and_names_the_fixes(outcomes):
    r, old = got(outcomes, "sync_conflict")
    assert r.rc == 1, r.out
    assert _note(r.box) == ("conflict", "sync stopped: j1 conflict with main")
    assert r.box.head() == old and r.box.git("status", "--porcelain") == ""
    assert r.box.calls() == [] and r.box.pushed() == []


def test_a_sync_whose_rebase_cannot_be_aborted_is_rollback_failed(outcomes):
    """live left mid-rebase is not back on its branch, though a reset would put HEAD on OLD"""
    r, old = got(outcomes, "sync_conflict_abort_fails")
    assert r.rc == 1, r.out
    assert _note(r.box) == (
        "rollback_failed",
        "still running the old code; live is stuck mid-rebase",
    )
    assert r.box.pushed() == [f"{NAME}: {NO_WAY_BACK}"]
    assert r.box.restarts() == []


def test_a_sync_whose_reset_fails_before_a_restart_says_the_old_code_runs(outcomes):
    r = got(outcomes, "sync_reset_fails_nothing_restarted")
    assert r.rc == 1, r.out
    assert _note(r.box) == (
        "rollback_failed",
        "still running the old code; live could not be reset to it",
    )
    assert r.box.pushed() == [f"{NAME}: {NO_WAY_BACK}"] and r.box.restarts() == []


def test_a_merge_base_error_blocks_the_sync(outcomes):
    """an error is not "not current": no rebase, no restart"""
    r, old = got(outcomes, "sync_merge_base_errors")
    assert r.rc == 1, r.out
    assert "could not compare live with main" in r.out
    assert r.box.head() == old and r.box.restarts() == []
    assert not (r.box.data / "sync.json").exists()


def test_the_exit_trap_aborts_a_rebase_left_in_progress(outcomes):
    r, old = got(outcomes, "sync_conflict_abort_fails_once")
    assert r.rc == 1, r.out
    assert _note(r.box) == ("rolled_back", "rolled back: stopped before the outcome")
    assert r.box.head() == old and r.box.git("symbolic-ref", "--short", "HEAD") == "live"
    git_dir = Path(r.box.git("rev-parse", "--absolute-git-dir"))
    assert not (git_dir / "rebase-merge").exists() and r.box.pushed() == []


def test_sync_rebases_live_and_restarts(tmp_path, template, monkeypatch, capfd):
    """through the `sync` command, which writes the env file and the snapshot itself"""
    (tmp_path / "box").mkdir()
    box = Box(tmp_path / "box", template)
    box.personal_fix()
    _main_moves(box)
    for k, v in box.env().items():
        monkeypatch.setenv(k, v)
    core = dataclasses.replace(fake_core(tmp_path), repo_root=box.live, server_log=box.log)
    config = {
        **FakeContext.for_plugin(FOLDER).config,
        "restart_command": [str(box.bin / "restart")],
        "status_command": [str(box.bin / "status")],
    }
    ctx = FakeCommandContext(name="self_improve", config=config, data_dir=box.data, core=core)
    fast(monkeypatch, C)
    assert MS.plugin.commands["sync"].fn(ctx, []) == 0, capfd.readouterr()
    assert _note(box) == ("synced", "synced with main")
    assert (box.live / "other.txt").exists() and (box.live / "personal.txt").exists()
    assert box.git("merge-base", "--is-ancestor", "main", "HEAD") == ""
    assert [(n, h) for n, h, _ in box.calls()] == [("restart", box.head()), ("status", box.head())]
    assert (box.data / "sync" / "supervisor" / SCRIPT).is_file()


def test_rebase_fix_and_sync_note_refuse_bad_arguments(command_context):
    ctx = command_context()
    assert MS.plugin.commands["rebase_fix"].fn(ctx, ["only", "three", "args"]) == 2
    assert MS.plugin.commands["sync_note"].fn(ctx, ["nonsense", "main"]) == 2
    assert MS.plugin.commands["sync_note"].fn(ctx, []) == 2
    assert not (ctx.data_dir / "sync.json").exists()


class Notify:
    def __init__(self):
        self.sent = []

    async def notify(self, http, text, *, title=""):
        self.sent.append(text)
        return True


def test_sync_note_pushes_only_rollback_failed(tmp_path):
    phone = Notify()
    ctx = FakeCommandContext(
        name="self_improve",
        config=FakeContext.for_plugin(FOLDER).config,
        data_dir=tmp_path / "data",
        core=fake_core(tmp_path),
        assistant_name=NAME,
        slots={"notify": phone},
    )
    note = MS.plugin.commands["sync_note"].fn
    assert note(ctx, ["rolled_back", "main", "restart was unhealthy", "back on the old head"]) == 0
    assert phone.sent == []
    assert note(ctx, ["rollback_failed", "main", "GPU busy or a game running", DOWN]) == 0
    assert phone.sent == [f"{NAME}: {DOWN}"]


def test_the_gate_stores_the_changed_files(app, tmp_path):
    r = tmp_path / "repo"
    env = ident_env(tmp_path)
    (tmp_path / ".gitconfig").write_text("[user]\n\tname = t\n\temail = t@t\n")
    (r / "a.py").write_text("x = 1\n")
    git("add", "-A", cwd=r, env=env)
    git("commit", "-qm", "base", cwd=r, env=env)
    base = git("rev-parse", "HEAD", cwd=r, env=env)
    wt = tmp_path / "wt" / "nova-fix-x"
    wt.parent.mkdir()
    git("worktree", "add", "-q", "-b", "fix/x", str(wt), base, cwd=r, env=env)
    (wt / "a.py").write_text("x = 2\n")
    (wt / "b.py").write_text("y = 1\n")
    git("add", "-A", cwd=wt, env=env)
    git("commit", "-qm", "fix", cwd=wt, env=env)
    res = asyncio.run(G.gate({"id": "x", "base": base, "branch": "fix/x"}, str(wt)))
    assert res["files"] == ["a.py", "b.py"]

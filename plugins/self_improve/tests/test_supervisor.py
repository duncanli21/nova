"""supervisor.sh installing a fix, the snapshot it runs from, its env file and its launch.

The scenarios run the real script in sandboxes (supervisor_sandbox.py), all at once; the tests read
their outcomes. The last tests go through improve_install in this process."""

import asyncio
import dataclasses
import fcntl
import json
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import (
    FakeAppTasks,
    FakeContext,
    call_action,
    core_secret_names,
    fake_core,
)

sys.path.insert(0, str(Path(__file__).parent))
from supervisor_sandbox import (  # noqa: E402
    DOWN,
    FOLDER,
    NAME,
    RUN_TIMEOUT_S,
    SCRIPT,
    SUMMARY,
    TROUBLE,
    Box,
    Run,
    Scenarios,
    fast,
    got,
    make_template,
)

# the plugin's modules, set for each test by conftest.py (MODULES)
J = SV = MS = None

BUSY_BACK = (
    "I rolled my update back: I could not restart with it because the graphics card was busy or "
    "a game was running. I'm running my old self again."
)
UNHEALTHY_BACK = (
    "I tried to install my update but I came back unhealthy, so I rolled it back. I'm running my "
    "old self again. The details are in the install log."
)

scenario = Scenarios()
template = pytest.fixture(scope="module")(make_template)


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory, template):
    return scenario.run_all(tmp_path_factory, template)


# ================================================================ scenarios
@scenario
def gpu_busy_then_free(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="2 2 0")
    return box.run("install", job), job


@scenario
def gpu_busy_past_cap_old_starts(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="2")
    box.codes(head=job["base"], restart="0", status="0")
    return box.run("install", job, RESTART_RETRY_MAX_S="1.0"), job


@scenario
def gpu_busy_after_reset_then_free(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="0", status="1")
    box.codes(head=job["base"], restart="2 0", status="0")
    return box.run("install", job), job


@scenario
def gpu_busy_forever(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="2")
    return box.run("install", job, RESTART_RETRY_MAX_S="1.0"), job


@scenario
def unhealthy_restart(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="0t", status="0")
    box.codes(head=job["base"], restart="0", status="0")
    return box.run("install", job), job


@scenario
def old_head_unhealthy_too(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="1")
    box.codes(head=job["base"], restart="0", status="1")
    return box.run("install", job), job


@scenario
def preflight_always_refuses(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(preflight="1")
    pre = shlex.join([str(box.bin / "preflight")])
    return box.run("install", job, PREFLIGHT_CMD=pre, IDLE_MAX_S="3"), job


def _main_moves_and_live_follows(box: Box, files: dict):
    """main gains a commit and live is rebased onto it, as a sync does: the fix's base (live's
    old head) is no longer in live's history"""
    box.commit(box.dev, files, "main moves on")
    box.git("rebase", "-q", "main")


@scenario
def rebased_live(root, template):
    box = Box(root, template)
    box.personal_fix()
    job = box.job()
    _main_moves_and_live_follows(box, {"other.txt": "from main\n"})
    return box.run("install", job), job


@scenario
def rebase_conflict(root, template):
    box = Box(root, template)
    box.personal_fix()
    job = box.job()
    _main_moves_and_live_follows(box, {"app.txt": "one\ntwo from main\nthree\n"})
    head = box.head()
    return box.run("install", job), job, head


@scenario
def persona_only(root, template):
    box = Box(root, template)
    (box.persona / "nova.md").write_text("You are dry.\n")
    job = box.job(files={}, needs_restart=False, persona="You are warm.\n")
    box.codes(restart="1")
    return box.run("install", job), job


@scenario
def lock_held(root, template):
    box = Box(root, template)
    job = box.job()
    box.data.mkdir(parents=True, exist_ok=True)
    with open(box.data / "install.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return box.run("install", job), job


@scenario
def enabled_only_by_variable(root, template):
    box = Box(root, template, enable=False)
    job = box.job()
    return box.run("install", job), job


@scenario
def refused_plugin_run(root, template):
    box = Box(root, template)
    job = box.job()
    fake_py = box.bin / "py"
    fake_py.write_text("#!/bin/sh\necho 'plugin self_improve is not enabled' >&2\nexit 2\n")
    fake_py.chmod(0o755)
    return box.run("install", job, PY=str(fake_py)), job


@scenario
def crashing_plugin_run(root, template):
    box = Box(root, template)
    job = box.job()
    fake_py = box.bin / "py"
    fake_py.write_text("#!/bin/sh\necho 'Traceback (most recent call last):' >&2\nexit 1\n")
    fake_py.chmod(0o755)
    return box.run("install", job, PY=str(fake_py)), job


@scenario
def missing_notify(root, template):
    box = Box(root, template, notify=False)
    job = box.job()
    return box.run("install", job), job


@scenario
def killed_mid_restart(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="2s")
    box.codes(head=job["base"], restart="0")
    p = box.start("install", job, RESTART_RETRY_S="0.5")
    deadline = time.monotonic() + RUN_TIMEOUT_S
    while not box.restarts() and time.monotonic() < deadline:
        time.sleep(0.1)
    p.send_signal(signal.SIGTERM)
    out, _ = p.communicate(timeout=RUN_TIMEOUT_S)
    return Run(p.returncode, out, 0.0, box), job


@scenario
def never_pushes(root, template):
    box = Box(root, template)
    before = box.origin_refs()
    job = box.job()
    first = box.run("install", job)
    box.commit(box.dev, {"other.txt": "from main\n"}, "main moves on")
    return first, box.run("sync"), before


# ================================================================ the tests
def test_gpu_busy_then_free_installs(outcomes):
    r, job = got(outcomes, "gpu_busy_then_free")
    assert r.rc == 0, r.out
    assert r.box.final() == ("installed", "installed and healthy")
    new = r.box.head()
    assert new != job["base"] and r.box.restarts() == [(new, 2), (new, 2), (new, 0)]


def test_gpu_busy_past_cap_rolls_back_when_old_head_starts(outcomes):
    r, job = got(outcomes, "gpu_busy_past_cap_old_starts")
    assert r.rc == 1, r.out
    assert r.box.final() == ("rolled_back", "GPU busy or a game running")
    assert r.box.head() == job["base"]
    assert [a["say"] for a in r.box.announcements()] == [BUSY_BACK]
    assert r.box.pushed() == [f"{NAME}: {BUSY_BACK}"]
    restarts = r.box.restarts()
    assert {c for h, c in restarts if h != job["base"]} == {2} and len(restarts) >= 3
    assert restarts[-1] == (job["base"], 0)


def test_gpu_busy_after_reset_then_free_rolls_back(outcomes):
    r, job = got(outcomes, "gpu_busy_after_reset_then_free")
    assert r.rc == 1, r.out
    assert r.box.final() == ("rolled_back", "restart was unhealthy; rolled back and restarted fine")
    assert [a["say"] for a in r.box.announcements()] == [UNHEALTHY_BACK]
    started = [(h == job["base"], c) for h, c in r.box.restarts()]
    assert started == [(False, 0), (True, 2), (True, 0)]
    assert r.box.head() == job["base"]


def test_gpu_busy_forever_is_rollback_failed_and_pushes(outcomes):
    r, job = got(outcomes, "gpu_busy_forever")
    assert r.rc == 1, r.out
    assert r.box.final() == ("rollback_failed", "GPU busy or a game running; not running")
    assert [(a["status"], a["say"]) for a in r.box.announcements()] == [("rollback_failed", DOWN)]
    assert r.box.pushed() == [f"{NAME}: {DOWN}"]
    everything = r.out + json.dumps(r.box.announcements()) + "".join(r.box.pushed())
    assert "running my old self" not in everything
    assert {h == job["base"] for h, _ in r.box.restarts()} == {False, True}
    assert r.box.head() == job["base"]


def test_unhealthy_restart_rolls_back(outcomes):
    r, job = got(outcomes, "unhealthy_restart")
    assert r.rc == 1, r.out
    assert r.box.final() == ("rolled_back", "restart was unhealthy; rolled back and restarted fine")
    assert "Traceback in the server log" in r.out
    assert r.box.head() == job["base"]


def test_rollback_failed_when_the_old_head_is_unhealthy_too(outcomes):
    r, job = got(outcomes, "old_head_unhealthy_too")
    assert r.rc == 1, r.out
    assert r.box.final() == ("rollback_failed", "rolled back but restart still unhealthy")
    assert [a["say"] for a in r.box.announcements()] == [TROUBLE]
    assert r.box.pushed() == [f"{NAME}: {TROUBLE}"]


def test_preflight_that_always_refuses_blocks_within_idle_max(outcomes):
    r, job = got(outcomes, "preflight_always_refuses")
    assert r.rc == 1, r.out
    assert r.box.final() == ("ready", "install blocked: preflight refused")
    refusals = r.out.count("preflight refused (exit 1)")
    assert refusals >= 1 and refusals == len([n for n, _, _ in r.box.calls() if n == "preflight"])
    assert [a["say"] for a in r.box.announcements()] == [
        "I could not install my update because the preflight check refused. The fix is still ready."
    ]
    assert r.box.restarts() == [] and r.box.head() == job["base"]


def test_rebased_live_rebases_the_fix_first(outcomes):
    r, job = got(outcomes, "rebased_live")
    assert r.rc == 0, r.out
    assert r.box.final() == ("installed", "installed and healthy")
    assert "rebasing fix/j1" in r.out
    live = r.box.live
    assert (live / "app.txt").read_text() == "one\ntwo fixed\nthree\n"
    assert (live / "other.txt").exists() and (live / "personal.txt").exists()
    assert r.box.git("merge-base", "--is-ancestor", "main", "HEAD") == ""


def test_rebase_conflict_fails_outdated(outcomes):
    r, job, head = got(outcomes, "rebase_conflict")
    assert r.rc == 1, r.out
    assert r.box.final() == ("failed", "outdated")
    assert [a["say"] for a in r.box.announcements()] == [
        "I could not install my update: it conflicts with newer changes to my code."
    ]
    assert r.box.head() == head and r.box.restarts() == []
    wt = Path(job["worktree"])
    assert r.box.git("status", "--porcelain", cwd=wt) == ""
    git_dir = Path(r.box.git("rev-parse", "--absolute-git-dir", cwd=wt))
    assert not (git_dir / "rebase-merge").exists()


def test_persona_only_install_needs_no_restart(outcomes):
    r, job = got(outcomes, "persona_only")
    assert r.rc == 0, r.out
    assert r.box.final() == ("installed", "persona installed, no restart needed")
    assert (r.box.persona / "nova.md").read_text() == "You are warm.\n"
    assert r.box.calls() == [] and not Path(job["worktree"]).exists()
    assert [a["say"] for a in r.box.announcements()] == [
        "My personality text is updated. It applies from the next conversation. " + SUMMARY
    ]


def test_lock_held_exits_3(outcomes):
    r, job = got(outcomes, "lock_held")
    assert r.rc == 3, r.out
    assert r.box.final() == ("ready", "install blocked: another install or sync is running")
    assert [a["status"] for a in r.box.announcements()] == ["install_blocked"]
    assert r.box.calls() == []


def test_supervisor_works_with_the_plugin_enabled_only_by_variable(outcomes):
    r, job = got(outcomes, "enabled_only_by_variable")
    assert "self_improve" not in (r.box.nova / "nova.toml").read_text()
    assert r.rc == 0, r.out
    assert r.box.final() == ("installed", "installed and healthy")


def test_refused_plugin_run_is_logged_and_exits(outcomes):
    r, job = got(outcomes, "refused_plugin_run")
    assert r.rc == 1, r.out
    assert "self_improve command needs_restart refused (exit 2)" in r.out
    assert r.elapsed < 30 and r.box.calls() == [] and r.box.head() == job["base"]


def test_a_crashing_plugin_run_stops_the_install(outcomes):
    r, job = got(outcomes, "crashing_plugin_run")
    assert r.rc == 1, r.out
    assert "self_improve command needs_restart failed" in r.out
    assert r.elapsed < 30 and r.box.calls() == [] and r.box.head() == job["base"]


def test_missing_notify_is_logged_not_fatal(outcomes):
    r, job = got(outcomes, "missing_notify")
    assert r.rc == 0, r.out
    assert "phone push skipped: no notify provider" in r.out
    assert r.box.final() == ("installed", "installed and healthy")
    assert [a["status"] for a in r.box.announcements()] == ["installed"]


def test_killed_mid_restart_goes_back_to_the_old_head(outcomes):
    r, job = got(outcomes, "killed_mid_restart")
    assert r.rc != 0, r.out
    assert "stopped before the outcome" in r.out
    assert r.box.final() == ("failed", "install stopped before the outcome; back on the old head")
    assert r.box.head() == job["base"]
    assert r.box.restarts()[-1] == (job["base"], 0)


def test_supervisor_never_pushes(outcomes):
    first, second, before = got(outcomes, "never_pushes")
    assert (first.rc, second.rc) == (0, 0), first.out + second.out
    assert second.box.sync_json()["status"] == "synced"
    assert first.box.origin_refs() == before


# ================================================================ through improve_install
def server(tmp_path, box: Box, monkeypatch, **config):
    """the server's context on the sandbox's live checkout; children get the sandbox's homes"""
    for k, v in box.env().items():
        monkeypatch.setenv(k, v)
    core = dataclasses.replace(
        fake_core(tmp_path),
        repo_root=box.live,
        sessions_dir=box.sessions,
        server_log=box.log,
        persona_dir=box.persona,
    )
    ctx = FakeContext.for_plugin(
        FOLDER,
        config={
            "worktrees_dir": str(box.root / "wt"),
            "restart_command": [str(box.bin / "restart")],
            "status_command": [str(box.bin / "status")],
            **config,
        },
        data_dir=box.data,
        core=core,
        tasks=FakeAppTasks(),
        assistant_name=NAME,
    )
    SV._shared.clear()
    SV.get(ctx).ctx = ctx
    return ctx


def _wait_for_the_outcome(box: Box, jid="j1") -> dict:
    """the job once the supervisor has exited. Its announcement is written before its phone push,
    so the announcement alone does not say the push is done; the install lock does: the script
    holds it to its exit (its children close it), and it held it before it announced."""
    deadline = time.monotonic() + RUN_TIMEOUT_S

    def until(done):
        while not done():
            if time.monotonic() > deadline:
                raise AssertionError((box.data / "jobs" / jid / "install.log").read_text())
            time.sleep(0.1)

    def lock_free() -> bool:
        with open(box.data / "install.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    until(box.announcements)
    until(lock_free)
    return box.issue(jid)


def _box(tmp_path, template) -> Box:
    (tmp_path / "box").mkdir()
    return Box(tmp_path / "box", template)


def test_code_install_merges_restarts_and_announces(tmp_path, template, monkeypatch):
    box = _box(tmp_path, template)
    job = box.job(status="ready")
    server(tmp_path, box, monkeypatch)
    fast(monkeypatch, J)
    assert J.install("j1", True)["status"] == "installing"
    j = _wait_for_the_outcome(box)
    log = (box.data / "jobs" / "j1" / "install.log").read_text()
    assert (j["status"], j["note"]) == ("installed", "installed and healthy"), log
    assert (box.live / "app.txt").read_text() == "one\ntwo fixed\nthree\n"
    assert [(n, h) for n, h, _ in box.calls()] == [("restart", box.head()), ("status", box.head())]
    assert not Path(job["worktree"]).exists()
    say = f"My update is installed and I'm healthy. {SUMMARY}"
    assert [(a["status"], a["say"]) for a in box.announcements()] == [("installed", say)]
    assert box.pushed() == [f"{NAME}: {say}"]


def test_supervisor_runs_from_its_snapshot(tmp_path, template, monkeypatch):
    box = _box(tmp_path, template)
    box.job(status="ready")
    session = box.sessions / "session-20261128-120000"
    session.mkdir(parents=True)
    (session / "status.json").write_text(json.dumps({"awake": True, "in_user_turn": True}))
    server(tmp_path, box, monkeypatch)
    monkeypatch.setenv("SESSIONS_DIR", str(box.sessions))
    fast(monkeypatch, J)
    assert J.install("j1", True)["status"] == "installing"
    log = box.data / "jobs" / "j1" / "install.log"
    deadline = time.monotonic() + RUN_TIMEOUT_S
    while "waiting for idle" not in (log.read_text() if log.exists() else ""):
        assert time.monotonic() < deadline, log.read_text() if log.exists() else "no log"
        time.sleep(0.1)
    marker = tmp_path / "ran-the-live-tree"
    commands = box.live / "plugins" / "self_improve" / "commands.py"
    script = box.live / SCRIPT
    box.commit(
        box.live,
        {
            "plugins/self_improve/commands.py": commands.read_text()
            + f"\nopen({str(marker)!r}, 'a').write('commands\\n')\n",
            SCRIPT: script.read_text() + f"\necho script >> {shlex.quote(str(marker))}\n",
        },
        "changes the install must not run",
    )
    (session / "status.json").write_text(json.dumps({"closed": True}))
    j = _wait_for_the_outcome(box)
    assert (j["status"], j["note"]) == ("installed", "installed and healthy"), log.read_text()
    assert not marker.exists()


def test_supervisor_under_the_service_runs_in_a_scope_of_its_own(tmp_path, template, monkeypatch):
    """stopping nova.service ends its whole cgroup, so the supervisor that restarts it must not be
    in it: a transient scope keeps our environment, working folder and log descriptor"""
    box = _box(tmp_path, template)
    box.job(status="ready")
    server(tmp_path, box, monkeypatch)
    sv = SV.current()
    sv.core = dataclasses.replace(sv.core, service_unit="nova.service")
    launched, real = [], subprocess.Popen

    def popen(argv, **kw):
        if not any(str(a).endswith("supervisor.sh") for a in argv):
            return real(argv, **kw)
        launched.append((argv, kw))

    monkeypatch.setattr(J.subprocess, "Popen", popen)
    assert J.install("j1", True)["status"] == "installing"
    ((argv, kw),) = launched
    d = box.data / "jobs" / "j1"
    script = str(d / "supervisor" / SCRIPT)
    # a name of its own per launch: a scope of an earlier launch still running would block it
    assert re.fullmatch(r"--unit=nova-improve-j1-\d{10}", argv[3])
    assert argv[:3] + argv[4:] == [
        "systemd-run",
        "--user",
        "--collect",
        "--scope",
        "setsid",
        "nohup",
        "bash",
        script,
        "install",
        str(d / "supervise.env"),
    ]
    assert Path(kw["cwd"]) == box.live and kw["start_new_session"] and kw["close_fds"]


def _env_values(path: Path) -> dict:
    return dict(shlex.split(line)[0].split("=", 1) for line in path.read_text().splitlines())


def test_supervisor_launch_env_is_scrubbed(tmp_path, template, monkeypatch):
    box = _box(tmp_path, template)
    job = box.job(status="ready")
    ctx = server(
        tmp_path,
        box,
        monkeypatch,
        preflight_command=["pre flight", "x"],
        restart_retry_s=7.5,
        restart_retry_max_s=99.0,
        idle_quiet_s=33.0,
    )
    planted = ("NOVA_PLUGIN_X_TOKEN", "NOVA_PLUGIN_SELF_IMPROVE_QUEUE_MAX", "HERMES_SESSION_ID")
    for k in (*core_secret_names(), *planted):
        monkeypatch.setenv(k, "fake-marker")
    launched, real = [], subprocess.Popen

    def popen(argv, **kw):
        if not any(str(a).endswith("supervisor.sh") for a in argv):
            return real(argv, **kw)
        launched.append((argv, kw))

    monkeypatch.setattr(J.subprocess, "Popen", popen)
    assert J.install("j1", True)["status"] == "installing"
    ((argv, kw),) = launched
    d = box.data / "jobs" / "j1"
    snap = d / "supervisor"
    script = str(snap / SCRIPT)
    assert argv == ["setsid", "nohup", "bash", script, "install", str(d / "supervise.env")]
    assert (snap / SCRIPT).read_text() == (box.live / SCRIPT).read_text()
    assert (snap / "nova_core" / "src" / "speakrail" / "cli.py").is_file()
    assert Path(kw["cwd"]) == box.live and kw["start_new_session"] and kw["close_fds"]
    assert kw["stdin"] == subprocess.DEVNULL
    assert (d / "supervise.env").stat().st_mode & 0o777 == 0o600
    leaked = [k for k in kw["env"] if k in core_secret_names() or k in planted]
    assert leaked == []  # names only: a failure never prints a value
    assert _env_values(d / "supervise.env") == {
        "PY": ctx.core.python,
        "PYTHONPATH": str(snap / "nova_core" / "src"),
        "LIVE_DIR": str(box.live),
        "LIVE_BRANCH": "live",
        "BASE_BRANCH": "main",
        "DATA_DIR": str(box.data),
        "JOB": "j1",
        "WORKTREE": job["worktree"],
        "BRANCH": "fix/j1",
        "BASE": job["base"],
        "SERVER_LOG": str(box.log),
        "RESTART_CMD": str(box.bin / "restart"),
        "STATUS_CMD": str(box.bin / "status"),
        "PREFLIGHT_CMD": "'pre flight' x",
        "RESTART_RETRY_S": "7.5",
        "RESTART_RETRY_MAX_S": "99.0",
        "IDLE_QUIET_S": "33.0",
        "NOVA_PLUGIN_SELF_IMPROVE_ENABLED": "true",
    }


def test_an_install_whose_supervisor_is_gone_is_put_back_to_ready(
    tmp_path, template, monkeypatch, update_script
):
    """a supervisor that ended without an outcome (killed, or every command refused) leaves its
    job `installing`; with nobody holding the install lock, the next approval puts it back"""
    box = _box(tmp_path, template)
    box.job("j1", status="installing")
    box.job("j2", status="ready")
    server(tmp_path, box, monkeypatch)
    update_script()
    launched = []
    monkeypatch.setattr(J.subprocess, "Popen", lambda argv, **kw: launched.append(argv))
    J.set_status("j1", "installing", install_started=time.time())
    assert J.install("j2", True) == {"error": "another install is already running"}
    J.set_status("j1", "installing", install_started=time.time() - J.STALE_INSTALL_S - 1)
    with open(box.data / "install.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert J.install("j2", True) == {"error": "another install is already running"}
    assert J.load("j1")["status"] == "installing" and launched == []
    assert J.install("j2", True)["status"] == "installing" and len(launched) == 1
    j1 = J.load("j1")
    assert (j1["status"], j1["note"]) == ("ready", "install blocked: its install stopped early")


def _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script):
    """j1 SIGKILLed after its merge (prev_head written, live on the merge, no trap run), j2 ready;
    the server on the default config (live is the checkout it runs from)"""
    box = _box(tmp_path, template)
    box.job("j1", status="installing")
    box.job("j2", status="ready")
    prev = box.head()
    (box.data / "jobs" / "j1" / "prev_head").write_text(prev + "\n")
    box.git("merge", "-q", "--ff-only", "fix/j1")
    server(tmp_path, box, monkeypatch)
    update_script()
    launched, real = [], subprocess.Popen

    def popen(argv, **kw):  # the supervisor's launch is recorded; git runs
        return launched.append(argv) if "install" in argv else real(argv, **kw)

    monkeypatch.setattr(J.subprocess, "Popen", popen)
    J.set_status("j1", "installing", install_started=time.time() - J.STALE_INSTALL_S - 1)
    return box, prev, launched


def test_the_backstop_never_readies_a_job_whose_merge_is_still_live(
    tmp_path, template, monkeypatch, update_script
):
    """live is on the unproven merge: j1 is rollback_failed, and every approval is refused (not
    only the first) until live is back on the head j1 recorded"""
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    for _ in range(2):
        refused = J.install("j2", True)
        assert "left live on its merged head" in refused["error"] and launched == []
        j1 = J.load("j1")
        assert (j1["status"], j1["note"]) == ("rollback_failed", J.LEFT_ON_MERGE)
    box.git("reset", "-q", "--hard", prev)
    assert J.install("j2", True)["status"] == "installing" and len(launched) == 1
    j1 = J.load("j1")
    assert (j1["status"], j1["note"]) == ("failed", J.PUT_BACK)


def test_a_stopped_install_found_put_back_no_longer_blocks_once_live_moves_on(
    tmp_path, template, monkeypatch, update_script
):
    """the reviewer's probe: proven back on prev_head, then live moves past it (another fix)"""
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    assert "left live" in J.install("j2", True)["error"]
    box.git("reset", "-q", "--hard", prev)
    assert J.install("j2", True)["status"] == "installing"
    box.git("commit", "-q", "--allow-empty", "-m", "j2 merged")
    J.set_status("j2", "installed")
    box.job("j3", status="ready")
    assert J.install("j3", True)["status"] == "installing" and len(launched) == 2


def test_an_unreadable_live_head_never_counts_as_put_back(
    tmp_path, template, monkeypatch, update_script
):
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    box.git("reset", "-q", "--hard", prev)
    real = subprocess.run

    def run(argv, **kw):  # live's head cannot be read
        if "rev-parse" in argv:
            raise OSError("no git")
        return real(argv, **kw)

    monkeypatch.setattr(J.subprocess, "run", run)
    for _ in range(2):
        assert "left live on its merged head" in J.install("j2", True)["error"]
    assert launched == [] and J.load("j1")["status"] == "rollback_failed"


def _settle(ctx, *a) -> int:
    return MS.plugin.commands["settle"].fn(ctx, list(a))


def test_settle_kept_needs_the_merge_on_live_and_clears_the_block(
    tmp_path, template, monkeypatch, update_script, capsys
):
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    refused = J.install("j2", True)["error"]
    assert "settle j1 kept|reverted" in refused
    ctx = SV.current().ctx
    assert _settle(ctx, "j1", "reverted") == 1  # live is not on prev_head
    assert "live is not on the head j1 recorded" in capsys.readouterr().out
    assert J.load("j1")["status"] == "rollback_failed"
    assert _settle(ctx, "j1", "kept") == 0
    j1 = J.load("j1")
    assert (j1["status"], j1["note"]) == ("installed", "kept by hand")
    assert J.install("j2", True)["status"] == "installing" and len(launched) == 1
    assert _settle(ctx, "j1", "kept") == 1  # only a job that blocks is settled


def test_settle_reverted_needs_live_on_prev_head_and_clears_the_block(
    tmp_path, template, monkeypatch, update_script, capsys
):
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    assert "left live" in J.install("j2", True)["error"]
    ctx = SV.current().ctx
    box.git("reset", "-q", "--hard", prev)
    box.git("commit", "-q", "--allow-empty", "-m", "something else, not the fix")
    assert _settle(ctx, "j1", "kept") == 1  # the fix is not in live
    assert "live does not hold j1's merge" in capsys.readouterr().out
    assert _settle(ctx, "j1", "reverted") == 1  # nor is live on prev_head
    box.git("reset", "-q", "--hard", prev)
    assert _settle(ctx, "j1", "kept") == 1  # on prev_head there is no merge to keep
    assert _settle(ctx, "j1", "reverted") == 0
    j1 = J.load("j1")
    assert (j1["status"], j1["note"]) == ("failed", J.PUT_BACK_BY_HAND)
    assert _settle(ctx, "j1") == 2 and _settle(ctx, "j1", "maybe") == 2
    assert J.install("j2", True)["status"] == "installing" and len(launched) == 1


def test_the_backstop_readies_a_job_whose_live_is_back_on_its_old_head(
    tmp_path, template, monkeypatch, update_script
):
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    box.git("reset", "-q", "--hard", prev)
    assert J.install("j2", True)["status"] == "installing" and len(launched) == 1
    j1 = J.load("j1")
    assert (j1["status"], j1["note"]) == ("ready", "install blocked: its install stopped early")


def test_a_sync_is_refused_while_a_stopped_install_is_unsettled(
    tmp_path, template, monkeypatch, update_script, capfd
):
    """the reviewer's probe: a sync rebasing live would rewrite the fix's commits, leaving neither
    kept nor reverted provable; it is refused and touches nothing, so kept still works. The
    drawer's button is refused the same way."""
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    ctx = SV.current().ctx
    box.commit(box.dev, {"other.txt": "from main\n"}, "main moves on")
    head = box.head()
    refused = asyncio.run(call_action(MS.plugin, "sync", ctx, "live"))
    assert list(refused) == ["error"] and "left live on its merged head" in refused["error"]
    assert box.head() == head and not (box.data / "sync").exists()
    assert MS.plugin.commands["sync"].fn(ctx, []) == 1
    err = capfd.readouterr().err
    assert "left live on its merged head" in err and "settle j1 kept|reverted" in err
    assert box.head() == head and not (box.data / "sync").exists()
    assert J.load("j1")["status"] == "rollback_failed"
    assert _settle(ctx, "j1", "kept") == 0


def test_settle_refuses_a_job_not_blocked_by_a_stopped_merge(
    tmp_path, template, monkeypatch, update_script, capsys
):
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    J.set_status("j2", "rollback_failed", note="rolled back but restart still unhealthy")
    assert _settle(SV.current().ctx, "j2", "kept") == 1
    assert "j2 is not a stopped install waiting to be settled" in capsys.readouterr().out
    assert J.load("j2")["status"] == "rollback_failed"


def test_settle_is_refused_while_an_install_or_sync_holds_the_lock(
    tmp_path, template, monkeypatch, update_script, capsys
):
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    ctx = SV.current().ctx
    assert "left live" in J.install("j2", True)["error"]
    with open(box.data / "install.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert _settle(ctx, "j1", "kept") == 3
    assert "another install or sync is running" in capsys.readouterr().out
    assert J.load("j1")["status"] == "rollback_failed"
    assert _settle(ctx, "j1", "kept") == 0


def test_settle_kept_says_when_the_fix_branch_is_gone(
    tmp_path, template, monkeypatch, update_script, capsys
):
    box, prev, launched = _stopped_after_its_merge(tmp_path, template, monkeypatch, update_script)
    ctx = SV.current().ctx
    assert "left live" in J.install("j2", True)["error"]
    box.git("worktree", "remove", "--force", str(box.root / "wt" / "nova-fix-j1"), cwd=box.dev)
    box.git("branch", "-D", "fix/j1", cwd=box.dev)
    assert _settle(ctx, "j1", "kept") == 1
    assert "fix branch fix/j1 is gone" in capsys.readouterr().out
    assert J.load("j1")["status"] == "rollback_failed"

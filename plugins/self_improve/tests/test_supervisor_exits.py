"""supervisor.sh's install exit paths beyond the outcome table: a rollback whose reset fails, a kill
whose old head will not come back, a kill during the merge, a merge conflict, the usage error, and
runs that end before the merge (the job never stays `installing`).

The scenarios run the real script in sandboxes (supervisor_sandbox.py), all at once; the tests read
their outcomes."""

import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from supervisor_sandbox import (  # noqa: E402
    DOWN,
    NAME,
    NO_WAY_BACK,
    REPO,
    RUN_TIMEOUT_S,
    SCRIPT,
    TROUBLE,
    Box,
    Run,
    Scenarios,
    got,
    make_template,
)

scenario = Scenarios()
template = pytest.fixture(scope="module")(make_template)


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory, template):
    return scenario.run_all(tmp_path_factory, template)


def _kill_when(box: Box, p: subprocess.Popen, ready, *, wait=True) -> Run:
    deadline = time.monotonic() + RUN_TIMEOUT_S
    while not ready() and time.monotonic() < deadline:
        time.sleep(0.05)
    p.send_signal(signal.SIGTERM)
    if not wait:
        return Run(None, "", 0.0, box)
    out, _ = p.communicate(timeout=RUN_TIMEOUT_S)
    return Run(p.returncode, out, 0.0, box)


# ================================================================ scenarios
@scenario
def reset_fails(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="0l", status="1")
    return box.run("install", job), job


@scenario
def killed_old_head_busy(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="2s")
    p = box.start("install", job, RESTART_RETRY_S="0.5")
    return _kill_when(box, p, box.restarts), job


@scenario
def killed_old_head_unhealthy(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="2s")
    box.codes(head=job["base"], restart="0", status="1")
    p = box.start("install", job, RESTART_RETRY_S="0.5")
    return _kill_when(box, p, box.restarts), job


@scenario
def killed_during_the_merge(root, template):
    box = Box(root, template)
    job = box.job()
    marker = root / "merging"
    hook = box.dev / ".git" / "hooks" / "post-merge"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\nsleep 2\n")
    hook.chmod(0o755)
    p = box.start("install", job)
    return _kill_when(box, p, marker.exists), job


@scenario
def merge_conflict(root, template):
    box = Box(root, template)
    job = box.job()
    moved = box.commit(box.live, {"app.txt": "one\ntwo on live\nthree\n"}, "live moves on")
    return box.run("install", job), job, moved


@scenario
def needs_restart_crashes(root, template):
    box = Box(root, template)
    job = box.job()
    py = box.bin / "py"
    py.write_text(
        "#!/bin/sh\n"
        '[ "$6" = needs_restart ] && { echo Traceback >&2; exit 1; }\n'
        f'exec {sys.executable} "$@"\n'
    )
    py.chmod(0o755)
    return box.run("install", job, PY=str(py)), job


@scenario
def traceback_then_much_log(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="0T")
    box.codes(head=job["base"], restart="0")
    return box.run("install", job), job


@scenario
def status_fails(root, template):
    box = Box(root, template)
    job = box.job()
    return box.run("install", job, PATH=box.git_failing("status --porcelain")), job


@scenario
def head_unreadable(root, template):
    box = Box(root, template)
    job = box.job()
    return box.run("install", job, PATH=box.git_failing("rev-parse --verify -q HEAD")), job


@scenario
def diff_fails_after_the_rebase(root, template):
    box = Box(root, template)
    box.personal_fix()
    job = box.job()
    box.commit(box.dev, {"other.txt": "from main\n"}, "main moves on")
    box.git("rebase", "-q", "main")
    head = box.head()
    return box.run("install", job, PATH=box.git_failing("-U0")), job, head


@scenario
def reset_does_nothing(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(status="1")
    return box.run("install", job, PATH=box.git_failing("reset -q --hard", rc=0)), job


@scenario
def killed_reset_fails(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="2ls")
    p = box.start("install", job, RESTART_RETRY_S="0.5")
    return _kill_when(box, p, box.restarts), job


@scenario
def killed_twice(root, template):
    box = Box(root, template)
    job = box.job()
    box.codes(restart="2s")
    box.codes(head=job["base"], restart="0s")
    p = box.start("install", job, RESTART_RETRY_S="0.5")
    _kill_when(box, p, box.restarts, wait=False)
    return _kill_when(box, p, lambda: len(box.restarts()) >= 2), job


@scenario
def first_mark_fails(root, template):
    box = Box(root, template)
    job = box.job()
    py = box.bin / "py"
    once = root / "mark-failed"
    py.write_text(
        "#!/bin/sh\n"
        f'if [ "$6" = mark ] && [ ! -e {once} ]; then\n'
        f"  touch {once}; echo Traceback >&2; exit 1\n"
        "fi\n"
        f'exec {sys.executable} "$@"\n'
    )
    py.chmod(0o755)
    return box.run("install", job, PY=str(py)), job


@scenario
def lock_unopenable(root, template):
    box = Box(root, template)
    job = box.job()
    (box.data / "install.lock").mkdir(parents=True)
    return box.run("install", job), job


# ================================================================ the tests
def test_a_failed_rollback_reset_is_rollback_failed_never_rolled_back(outcomes):
    r, job = got(outcomes, "reset_fails")
    assert r.rc == 1, r.out
    assert r.box.final() == ("rollback_failed", "could not go back to the old code")
    assert [a["say"] for a in r.box.announcements()] == [NO_WAY_BACK]
    assert r.box.pushed() == [f"{NAME}: {NO_WAY_BACK}"]
    # the new head is never restarted as if it were the old one
    assert len(r.box.restarts()) == 1 and r.box.head() != job["base"]


def test_killed_while_the_old_head_stays_busy_is_rollback_failed_and_pushes(outcomes):
    r, job = got(outcomes, "killed_old_head_busy")
    assert r.rc != 0, r.out
    assert "stopped before the outcome" in r.out
    assert r.box.final() == ("rollback_failed", "GPU busy or a game running; not running")
    assert r.box.pushed() == [f"{NAME}: {DOWN}"]
    assert r.box.head() == job["base"] and r.box.restarts()[-1] == (job["base"], 2)


def test_killed_while_the_old_head_is_unhealthy_is_rollback_failed(outcomes):
    r, job = got(outcomes, "killed_old_head_unhealthy")
    assert r.rc != 0, r.out
    assert r.box.final() == ("rollback_failed", "rolled back but restart still unhealthy")
    assert r.box.pushed() == [f"{NAME}: {TROUBLE}"]
    assert r.box.head() == job["base"]


def test_killed_during_the_merge_goes_back_to_the_old_head(outcomes):
    r, job = got(outcomes, "killed_during_the_merge")
    assert r.rc != 0, r.out
    assert r.box.head() == job["base"] and r.box.restarts() == []
    assert r.box.final() == ("failed", "install stopped before the outcome; back on the old head")


def test_merge_conflict_fails_and_leaves_live_as_it_was(outcomes):
    r, job, moved = got(outcomes, "merge_conflict")
    assert r.rc == 1, r.out
    assert r.box.final() == ("failed", "merge conflict")
    assert [a["say"] for a in r.box.announcements()] == [
        "I could not install my update: it conflicts with newer changes to my code."
    ]
    assert r.box.head() == moved and r.box.git("status", "--porcelain") == ""
    assert r.box.restarts() == []


def test_a_crashed_needs_restart_puts_the_job_back_to_ready(outcomes):
    r, job = got(outcomes, "needs_restart_crashes")
    assert r.rc == 1, r.out
    assert r.box.final() == (
        "ready",
        "install blocked: self_improve command needs_restart failed",
    ), r.out
    assert r.box.calls() == [] and r.box.head() == job["base"]


def test_a_traceback_followed_by_much_log_is_still_unhealthy(outcomes):
    r, job = got(outcomes, "traceback_then_much_log")
    assert r.rc == 1, r.out
    assert r.box.final() == ("rolled_back", "restart was unhealthy; rolled back and restarted fine")
    assert r.box.head() == job["base"]


def test_a_failing_git_status_blocks(outcomes):
    r, job = got(outcomes, "status_fails")
    assert r.rc == 1, r.out
    assert r.box.final() == ("ready", "install blocked: could not read the live checkout's status")
    assert r.box.restarts() == [] and r.box.head() == job["base"]


def test_an_unreadable_live_head_blocks_before_any_change(outcomes):
    r, job = got(outcomes, "head_unreadable")
    assert r.rc == 1, r.out
    assert r.box.final() == ("ready", "install blocked: could not read the live checkout's head")
    assert [a["status"] for a in r.box.announcements()] == ["install_blocked"]
    assert r.box.restarts() == [] and r.box.head() == job["base"]


def test_a_failing_diff_after_the_rebase_fails_closed(outcomes):
    r, job, head = got(outcomes, "diff_fails_after_the_rebase")
    assert r.rc == 1, r.out
    assert r.box.final() == ("failed", "a safety check failed after the rebase")
    assert r.box.restarts() == [] and r.box.head() == head


def test_a_reset_that_does_not_land_on_the_old_head_is_rollback_failed(outcomes):
    r, job = got(outcomes, "reset_does_nothing")
    assert r.rc == 1, r.out
    assert r.box.final() == ("rollback_failed", "could not go back to the old code")
    assert len(r.box.restarts()) == 1 and r.box.head() != job["base"]


def test_killed_and_the_reset_fails_is_rollback_failed(outcomes):
    r, job = got(outcomes, "killed_reset_fails")
    assert r.rc != 0, r.out
    assert r.box.final() == ("rollback_failed", "could not go back to the old code")
    assert r.box.pushed() == [f"{NAME}: {NO_WAY_BACK}"]
    assert len(r.box.restarts()) == 1


def test_a_second_signal_does_not_cut_the_exit_trap_short(outcomes):
    r, job = got(outcomes, "killed_twice")
    assert r.rc != 0, r.out
    assert r.box.final() == ("failed", "install stopped before the outcome; back on the old head")
    assert r.box.head() == job["base"] and r.box.restarts()[-1] == (job["base"], 0)


def test_a_failed_mark_is_made_again_by_the_exit_trap(outcomes):
    r, job = got(outcomes, "first_mark_fails")
    assert r.rc == 0, r.out
    assert r.box.final() == ("installed", "installed and healthy")


def test_a_lock_that_cannot_be_opened_says_so(outcomes):
    r, job = got(outcomes, "lock_unopenable")
    assert r.rc == 1, r.out
    assert r.box.final() == ("ready", "install blocked: could not open the install lock")
    assert r.box.restarts() == []


@pytest.mark.parametrize("argv", [[], ["install"], ["bogus", "x.env"], ["install", "/no/such.env"]])
def test_usage_errors_exit_2(argv, tmp_path):
    r = subprocess.run(
        ["bash", str(REPO / SCRIPT), *argv],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 2 and "usage: supervisor.sh" in r.stderr

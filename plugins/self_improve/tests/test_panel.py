"""The drawer panel "Self-improve": one row per job, newest first, with the buttons that call the
four tools' functions (plan 3c-c M12; it replaces core's `/api/improve/*` routes)."""

import asyncio
import dataclasses
import fcntl
import json
import os
import re
import subprocess
import time

from speakrail.plugin_api.testing import call_action

# the plugin's modules, set for each test by conftest.py (MODULES)
J = MS = SN = SV = None

TITLE = "Self-improve"
# How long a test waits for the detached sync script to start or end: generous on a loaded machine.
WAIT_S = 30
# An invented address: the leak scanner finds an IPv4 address by its shape.
PLANTED = ".".join(("10", "9", "8", "7"))


def run(coro):
    return asyncio.run(coro)


def rows(app):
    return run(MS.plugin.panels[TITLE](app))


def job(jid, status, *, age_s=0.0, issue=None, **more):
    created = time.time() - age_s
    J.save(
        {
            "id": jid,
            "status": status,
            "issue": issue if issue is not None else f"fix number {jid}",
            "created": created,
            "updated": created,
            **more,
        }
    )


def synced(app, note):
    """sync.json as the sync_note command writes it"""
    app.data_dir.mkdir(parents=True, exist_ok=True)
    record = {"status": "synced", "note": note, "time": time.time()}
    (app.data_dir / "sync.json").write_text(json.dumps(record))


def live_row(detail=""):
    return {"id": "live", "text": "live branch", "detail": detail, "actions": ["sync"]}


SETUP_ROW = {
    "id": "setup",
    "text": "not set up",
    "detail": "run: python -m speakrail plugin run self_improve setup",
    "actions": [],
}


def test_panel_rows_exact(app):
    synced(app, "synced with main")
    job("j1", "ready", age_s=125, issue="x" * 300)
    job("j2", "running", age_s=100, session="sess-7")
    job("j3", "queued", age_s=90)
    job("j4", "gating", age_s=80)
    job(
        "j5",
        "ready",
        age_s=70,
        sort={"scope": "repo", "kind": "bug", "reason": "anyone hits it"},
        session="sess-9",
    )
    job("j6", "failed", age_s=10)
    job("j7", "installed", age_s=5)
    assert rows(app) == [
        {"id": "live", "text": "live branch", "detail": "synced with main", "actions": ["sync"]},
        {
            "id": "j7",
            "text": "fix number j7",
            "detail": "j7 · installed · 0 min old",
            "actions": [],
        },
        {"id": "j6", "text": "fix number j6", "detail": "j6 · failed · 0 min old", "actions": []},
        {
            "id": "j5",
            "text": "fix number j5",
            "detail": "j5 · ready · 1 min old · repo bug: anyone hits it · session sess-9",
            "actions": ["install", "decline"],
        },
        {
            "id": "j4",
            "text": "fix number j4",
            "detail": "j4 · gating · 1 min old",
            "actions": ["cancel"],
        },
        {
            "id": "j3",
            "text": "fix number j3",
            "detail": "j3 · queued · 1 min old",
            "actions": ["cancel"],
        },
        {
            "id": "j2",
            "text": "fix number j2",
            "detail": "j2 · running · 1 min old · session sess-7",
            "actions": ["cancel"],
        },
        {
            "id": "j1",
            "text": "x" * 160,
            "detail": "j1 · ready · 2 min old",
            "actions": ["install", "decline"],
        },
    ]


def test_a_long_sort_reason_is_cut_so_the_session_still_shows(app):
    reason = "r" * 200
    job("j1", "ready", sort={"scope": "repo", "kind": "bug", "reason": reason}, session="sess-9")
    _, row = rows(app)
    head = "j1 · ready · 0 min old · repo bug: "
    tail = " · session sess-9"
    assert row["detail"] == head + "r" * (200 - len(head) - len(tail)) + tail
    assert len(row["detail"]) == 200


def test_panel_shows_the_newest_eight_jobs(app):
    for n in range(10):
        job(f"j{n}", "declined", age_s=100 - n)
    assert [r["id"] for r in rows(app)] == ["live", *(f"j{n}" for n in range(9, 1, -1))]


def test_panel_with_no_jobs_and_no_sync_has_only_the_live_row(app):
    assert rows(app) == [live_row()]


def test_not_set_up_row_names_the_command(app, core):
    """the server not on the live branch: the setup command, in place of the live row and its
    Sync button (a sync would be refused), whatever the last sync said"""
    synced(app, "synced with main")
    job("j1", "failed")
    subprocess.run(
        ["git", "symbolic-ref", "HEAD", "refs/heads/main"], cwd=core.repo_root, check=True
    )
    assert rows(app) == [
        SETUP_ROW,
        {"id": "j1", "text": "fix number j1", "detail": "j1 · failed · 0 min old", "actions": []},
    ]


def test_not_set_up_when_no_sessions_are_saved(app, monkeypatch):
    monkeypatch.setattr(SV.current(), "core", dataclasses.replace(app.core, sessions_dir=None))
    assert rows(app) == [SETUP_ROW]


def test_a_sync_note_that_leaks_is_not_shown(app):
    """the note is the supervisor's free text (a restart's reason): scanned like a sort reason"""
    synced(app, f"rolled back: could not reach {PLANTED}")
    assert rows(app) == [live_row("the last sync's note held something private")]
    assert PLANTED not in json.dumps(rows(app))
    # the whole note is scanned, not only the 200 characters shown: one cut in half still counts
    straddling = "w " * 98 + PLANTED
    assert straddling.index(PLANTED) < 200 < len(straddling)
    synced(app, straddling)
    assert rows(app) == [live_row("the last sync's note held something private")]


def test_a_long_sync_note_is_cut_to_the_row(app):
    synced(app, "n" * 300)
    assert rows(app) == [live_row("n" * 200)]


def test_without_restart_commands_the_live_row_shows_and_sync_refuses(app, monkeypatch):
    """set up, but no way to restart: the live row (it is set up), and its button answers why
    nothing happens rather than starting a sync"""
    sv = SV.current()
    monkeypatch.setattr(sv, "config", {**sv.config, "restart_command": []})
    assert rows(app) == [live_row()]
    answer = run(call_action(MS.plugin, "sync", app, "live"))
    assert answer == {"error": "code fixes need restart_command and status_command set"}
    assert not (app.data_dir / "sync").exists()


def test_an_unreadable_sync_note_is_left_out(app):
    app.data_dir.mkdir(parents=True, exist_ok=True)
    (app.data_dir / "sync.json").write_text('{"status": "synced", "note": ["x"]}')
    assert rows(app) == [live_row()]
    (app.data_dir / "sync.json").write_text("not json")
    assert rows(app) == [live_row()]


def test_actions_registered_with_their_labels_and_confirms(self_improve_plugin):
    acts = self_improve_plugin.actions
    assert [(a.name, a.label, a.confirm) for a in acts.values()] == [
        ("install", "Install", "Install this fix? {name} restarts when idle."),
        ("decline", "Decline", ""),
        ("cancel", "Cancel", ""),
        ("sync", "Sync with main", "Bring the latest main into {name}? {name} restarts when idle."),
    ]


def _sync_script(monkeypatch):
    """snapshot.make stood in for: the copy holds a sync script that records its pid, then waits
    for a `go` file beside its env file (at most WAIT_S) and leaves a `finished` file"""

    def make(repo_root, dest):
        (dest / SN.SCRIPT).parent.mkdir(parents=True, exist_ok=True)
        (dest / SN.SCRIPT).write_text(
            'd=$(dirname "$2"); echo out line; echo err line >&2\n'
            'echo $$ > "$d/started.tmp"; mv "$d/started.tmp" "$d/started"\n'
            f'for _ in $(seq {WAIT_S * 10}); do [ -e "$d/go" ] && break; sleep 0.1; done\n'
            'touch "$d/finished"\n'
        )
        made.append(dest)
        return dest

    made = []
    monkeypatch.setattr(SN, "make", make)
    return made


def _locked(path) -> bool:
    with open(path, "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def _wait_for(check, limit_s=WAIT_S):
    deadline = time.monotonic() + limit_s
    while not check() and time.monotonic() < deadline:
        time.sleep(0.05)
    return check()


def test_sync_action_refuses_while_locked(app, monkeypatch):
    made = _sync_script(monkeypatch)
    lock_path = app.data_dir / "install.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        answer = run(call_action(MS.plugin, "sync", app, "live"))
    assert answer == {"error": "an install or sync is already running"}
    assert made == [] and not (app.data_dir / "sync" / "started").exists()


def test_sync_action_starts_the_sync_detached_and_answers_at_once(app, monkeypatch):
    """the drawer's request never waits for the sync: the script runs in a session of its own and
    holds the install lock to its end"""
    _sync_script(monkeypatch)
    d = app.data_dir / "sync"
    assert run(call_action(MS.plugin, "sync", app, "live")) == {"ok": True, "status": "syncing"}
    try:
        assert _wait_for((d / "started").exists)
        pid = int((d / "started").read_text())
        assert os.getsid(pid) != os.getsid(0)
        assert not (d / "finished").exists()
        assert _locked(app.data_dir / "install.lock")
    finally:
        (d / "go").touch()
    assert _wait_for((d / "finished").exists)
    assert _wait_for(lambda: not _locked(app.data_dir / "install.lock"))
    # the script's output, both streams, is kept where the README says
    assert (d / "sync.log").read_text().splitlines() == ["out line", "err line"]


def test_sync_under_the_service_runs_in_a_scope_and_keeps_the_lock_and_log(
    app, monkeypatch, tmp_path
):
    """under nova.service the sync (which restarts it) goes through `systemd-run --scope`: run by
    systemd-run itself, the script still gets the install lock's descriptor and the log"""
    _sync_script(monkeypatch)
    sv = SV.current()
    sv.core = dataclasses.replace(sv.core, service_unit="nova.service")
    # a stand-in that records its arguments and runs the command as --scope does, in place
    bin_dir, seen = tmp_path / "bin", tmp_path / "systemd-run-args"
    bin_dir.mkdir()
    (bin_dir / "systemd-run").write_text(
        f'#!/bin/sh\necho "$@" > "{seen}"\n'
        'while [ "${1#-}" != "$1" ]; do shift; done\nexec "$@"\n'
    )
    (bin_dir / "systemd-run").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    d = app.data_dir / "sync"
    assert run(call_action(MS.plugin, "sync", app, "live")) == {"ok": True, "status": "syncing"}
    try:
        assert _wait_for((d / "started").exists)
        assert _locked(app.data_dir / "install.lock")
    finally:
        (d / "go").touch()
    assert _wait_for((d / "finished").exists)
    args = seen.read_text().split()
    assert args[:2] == ["--user", "--collect"]
    assert re.fullmatch(r"--unit=nova-improve-sync-\d{10}", args[2])
    assert args[3:6] == ["--scope", "setsid", "nohup"]
    assert (d / "sync.log").read_text().splitlines() == ["out line", "err line"]


def test_sync_action_lets_the_lock_go_when_the_copy_fails(app, monkeypatch):
    """a copy that cannot be made must not leave install.lock held until the server restarts"""

    def make(repo_root, dest):
        raise OSError("no room")

    monkeypatch.setattr(SN, "make", make)
    answer = run(call_action(MS.plugin, "sync", app, "live"))
    assert answer == {"error": "could not copy the sync script"}
    assert not _locked(app.data_dir / "install.lock")


def test_actions_call_the_tools(app, monkeypatch):
    calls = []

    def install(job_id="", approve=False):
        calls.append(("install", job_id, approve))
        return {"job_id": job_id, "status": "installing", "say": "s"}

    def cancel(job_id=""):
        calls.append(("cancel", job_id))
        return {"ok": True, "job_id": job_id, "status": "cancelled"}

    monkeypatch.setattr(J, "install", install)
    monkeypatch.setattr(J, "cancel", cancel)
    plugin = MS.plugin
    assert run(call_action(plugin, "install", app, "j1")) == {
        "job_id": "j1",
        "status": "installing",
        "say": "s",
    }
    assert run(call_action(plugin, "decline", app, "j2"))["status"] == "installing"
    assert run(call_action(plugin, "cancel", app, "j3")) == {
        "ok": True,
        "job_id": "j3",
        "status": "cancelled",
    }
    assert calls == [("install", "j1", True), ("install", "j2", False), ("cancel", "j3")]


def test_actions_answer_as_the_tools_do(app):
    job("j1", "ready")
    job("j2", "queued")
    job("j3", "running")
    plugin = MS.plugin
    tool_decline = run(MS.improve_install(app, job_id="j9", approve=False))
    assert run(call_action(plugin, "decline", app, "j9")) == tool_decline
    assert run(call_action(plugin, "decline", app, "j1")) == {
        "job_id": "j1",
        "status": "declined",
        "say": "Okay, I won't install it. The branch is kept.",
    }
    assert J.load("j1")["status"] == "declined"
    assert run(call_action(plugin, "cancel", app, "j2")) == {
        "ok": True,
        "job_id": "j2",
        "status": "cancelled",
    }
    assert run(call_action(plugin, "install", app, "j3")) == {"error": "job is running, not ready"}
    assert J.load("j3")["status"] == "running"

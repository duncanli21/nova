"""Commands for the supervisor: python -m speakrail plugin run self_improve
idle [quiet_s] | mark <id> <status> [text] | announce <id> <kind> <text> | scan (secret scan of a
diff on stdin) | summary <id> | worker_idle | needs_restart <id> | persona_install <id> |
rebase_fix <worktree> <onto> <base> <branch> | sync_note <status> <base_branch> [<file>... |
<reason> [<push text>]]; and for the owner: setup (makes the live checkout), sync (rebases it
onto the base branch and restarts) and proposals (the installed fixes sorted repo). The
supervisor's values come in its arguments (from its env file), never from the settings."""

from __future__ import annotations

import asyncio
import fcntl
import os
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from speakrail.plugin_api import child_env, leaks

from . import jobs, live, service, snapshot
from .announce import _announce_outcome, _push
from .jobs import ACTIVE, _read, _write, all_jobs, jdir, set_status
from .live import idle_state
from .persona import install_persona, needs_restart
from .service import ENV_DROP, ENV_DROP_KEYS

# A rebase of a fix's few commits in a local worktree.
REBASE_TIMEOUT_S = 120
# How supervisor.sh starts a rollback_failed reason when nothing was restarted.
STILL_RUNNING = "still running"
# supervisor.sh's exit code when another install or sync holds the lock.
LOCK_HELD = 3
# What <data_dir>/sync.json may say of the last sync (the drawer shows its note).
SYNC_STATUSES = ("current", "synced", "conflict", "rolled_back", "rollback_failed")
# A sync refused because another install or sync holds the lock (the command exits LOCK_HELD).
SYNC_BUSY = {"error": "an install or sync is already running"}
# A sync whose copy of live's code could not be made (an install's "update script missing").
NO_SYNC_COPY = {"error": "could not copy the sync script"}


def idle(ctx, a: list[str]) -> int:
    service.get(ctx)
    ok, why = idle_state(quiet_s=float(a[0]) if a else None)
    print(("idle: " if ok else "busy: ") + why)
    return 0 if ok else 1


def mark(ctx, a: list[str]) -> int:
    service.get(ctx)
    a = ["mark", *a]
    if not len(a) >= 3:
        print(__doc__)
        return 2
    j = set_status(a[1], a[2], **({"note": a[3]} if len(a) > 3 else {}))
    if len(a) > 3:
        r = _read(os.path.join(jdir(a[1]), "result.json"), {}) or {}
        r.update(install_status=a[2], install_note=a[3], install_time=time.strftime("%F %T"))
        _write(os.path.join(jdir(a[1]), "result.json"), r)
    return 0 if j else 1


def announce(ctx, a: list[str]) -> int:
    service.get(ctx)
    a = ["announce", *a]
    if not len(a) >= 4:
        print(__doc__)
        return 2
    _announce_outcome(a[1], a[2], a[3])
    return 0


def worker_idle(ctx, a: list[str]) -> int:
    service.get(ctx)
    busy = [j["id"] for j in all_jobs() if j["status"] in ACTIVE]
    print(f"job {busy[0]} still running" if busy else "no worker running")
    return 1 if busy else 0


def needs_restart_(ctx, a: list[str]) -> int:
    service.get(ctx)
    a = ["needs_restart", *a]
    if not len(a) >= 2:
        print(__doc__)
        return 2
    r = needs_restart(a[1])
    print("yes" if r else "no")
    return 0 if r else 1


def persona_install(ctx, a: list[str]) -> int:
    service.get(ctx)
    a = ["persona_install", *a]
    if not len(a) >= 2:
        print(__doc__)
        return 2
    print("\n".join(install_persona(a[1])))
    return 0


def scan(ctx, a: list[str]) -> int:
    hits = leaks.find(sys.stdin.read(), diff=True)
    print("\n".join(hits))
    return 1 if hits else 0


def rebase_fix(ctx, a: list[str]) -> int:
    """the fix's commits (base..branch) moved onto `onto` in its worktree; a conflict is aborted,
    leaving the branch as it was"""
    service.get(ctx)
    if len(a) != 4:
        print(__doc__)
        return 2
    wt, onto, base, branch = a
    rc, out = live._git("rebase", "--onto", onto, base, branch, cwd=wt, timeout=REBASE_TIMEOUT_S)
    if rc:
        live._git("rebase", "--abort", cwd=wt)
        print(f"{branch} does not rebase onto {onto}: {out[-300:]}")
        return 1
    print(f"rebased {branch} onto {onto}")
    return 0


def settle(ctx, a: list[str]) -> int:
    """<job> kept|reverted: a stopped install that blocks approvals, settled once live is checked;
    kept needs live to hold its merge, reverted needs live back on the head it recorded"""
    service.get(ctx)
    if len(a) != 2 or a[1] not in ("kept", "reverted"):
        print(settle.__doc__)
        return 2
    # live must not move while it is judged: no install or sync meanwhile
    lock = os.open(ctx.data_dir / "install.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another install or sync is running")
            return LOCK_HELD
        r = jobs.settle(a[0], a[1], Path(ctx.core.repo_root))
    finally:
        os.close(lock)
    print(r.get("error") or f"{a[0]}: {r['status']} ({r['note']})")
    return 1 if "error" in r else 0


def prepare_sync(sv) -> tuple[list[str], int] | dict:
    """supervisor.sh's sync argv and the install lock's descriptor, taken (the caller hands it to
    the script, then closes its own), or the refusal; `sv` is the service or a command's context"""
    # a rebase of live would rewrite a stopped install's merge: neither kept nor reverted could be
    # shown after it, so a sync waits for it to be settled, as approvals do
    if refused := jobs._reclaim(Path(sv.core.repo_root)):
        return refused
    if refused := live.readiness(sv, code=True):
        return refused
    d = sv.data_dir / "sync"
    d.mkdir(parents=True, exist_ok=True)
    # The install lock, taken before the copy is replaced (a running sync runs from it) and handed
    # to the script, which then holds it to its end.
    lock = os.open(sv.data_dir / "install.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock)
            return SYNC_BUSY
        try:
            snap = snapshot.make(sv.core.repo_root, d / "supervisor")
        except (OSError, subprocess.SubprocessError, tarfile.TarError):
            os.close(lock)
            return NO_SYNC_COPY
        values = live.supervisor_env(sv.config, sv.core, sv.data_dir, snap)
        env_file = live.write_env(d / "supervise.env", {**values, "LOCK_FD": str(lock)})
    except BaseException:
        os.close(lock)
        raise
    return ["bash", str(snap / snapshot.SCRIPT), "sync", str(env_file)], lock


def sync(ctx, a: list[str]) -> int:
    """live rebased onto the base branch and the assistant restarted, by supervisor.sh run from a
    copy of live's code, in the foreground; its outcome is in sync.json"""
    service.get(ctx)
    prepared = prepare_sync(ctx)
    if prepared is SYNC_BUSY:
        print("another install or sync is running", file=sys.stderr)
        return LOCK_HELD
    if isinstance(prepared, dict):
        print(prepared["error"], file=sys.stderr)
        return 1
    argv, lock = prepared
    try:
        # No timeout: the script bounds each of its own steps, and a kill from here would skip
        # the exit trap that puts live back on its old head.
        return subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            cwd=ctx.core.repo_root,
            env=child_env(drop_prefixes=ENV_DROP, drop_keys=ENV_DROP_KEYS),
            pass_fds=(lock,),
            check=False,
        ).returncode
    finally:
        os.close(lock)


def start_sync(sv) -> dict:
    """the drawer's sync: the same sync as the command, started detached, so the request answers
    at once and the sync outlives it; its outcome is in sync.json"""
    prepared = prepare_sync(sv)
    if isinstance(prepared, dict):
        return dict(prepared)
    argv, lock = prepared
    # The child keeps its own copies of the lock's and the log's descriptors: ours close when it
    # has started.
    try:
        with open(sv.data_dir / "sync" / "sync.log", "ab") as log:
            subprocess.Popen(
                jobs.detached(argv, sv.core, "sync"),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
                pass_fds=(lock,),
                cwd=sv.core.repo_root,
                env=child_env(drop_prefixes=ENV_DROP, drop_keys=ENV_DROP_KEYS),
            )
    finally:
        os.close(lock)
    return {"ok": True, "status": "syncing"}


def _files(job: dict) -> set[str]:
    """the files a job's fix changed, as its gate stored them"""
    return set((_read(os.path.join(jdir(job["id"]), "result.json"), {}) or {}).get("files", []))


def sync_note(ctx, a: list[str]) -> int:
    """<data_dir>/sync.json for the last sync; only rollback_failed goes to the phone"""
    sv = service.get(ctx)
    if len(a) < 2 or a[0] not in SYNC_STATUSES:
        print(__doc__)
        return 2
    status, base, rest = a[0], a[1], a[2:]
    if status in ("rolled_back", "rollback_failed") and not rest:
        print(__doc__)
        return 2
    if status == "conflict":
        ids = [j["id"] for j in all_jobs() if j["status"] == "installed" and set(rest) & _files(j)]
        note = f"sync stopped: {', '.join(sorted(ids)) or 'local changes'} conflict with {base}"
    elif status == "rollback_failed":
        # a reason that says the old code still runs is the note; else it is not running
        note = rest[0] if rest[0].startswith(STILL_RUNNING) else f"not running: {rest[0]}"
    else:
        note = {
            "current": "already current",
            "synced": f"synced with {base}",
            "rolled_back": f"rolled back: {' '.join(rest[:1])}",
        }[status]
    record = {"status": status, "note": note, "time": time.time()}
    _write(os.path.join(sv.data_dir, "sync.json"), record)
    print(note)
    if status == "rollback_failed" and len(rest) > 1:
        try:
            asyncio.run(_push(f"{sv.assistant_name}: " + rest[1][:200]))
        except Exception as e:  # the note is written; a failed push must not hide it
            print(f"[self-improve] phone push failed: {e!r}", flush=True)
    return 0


def setup(ctx, a: list[str]) -> int:
    service.get(ctx)
    rc, line = live.setup(ctx)
    print(line)
    return rc


def summary(ctx, a: list[str]) -> int:
    service.get(ctx)
    a = ["summary", *a]
    if not len(a) >= 2:
        print(__doc__)
        return 2
    r = _read(os.path.join(jdir(a[1]), "result.json"), {}) or {}
    print((r.get("summary") or "")[:300].replace("\n", " "))
    return 0


def proposals(ctx, a: list[str]) -> int:
    """the installed fixes sorted `repo`, newest first: what could go to the main repo"""
    service.get(ctx)
    found = [
        j
        for j in all_jobs()
        if j["status"] == "installed" and (j.get("sort") or {}).get("scope") == "repo"
    ]
    for j in reversed(found):
        print(f"{j['id']}  {j['sort']['kind']}  {j['sort']['reason']}")
    if not found:
        print("no proposals")
    return 0

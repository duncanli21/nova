"""Git in the live checkout and the jobs' worktrees, the guards that keep a worker in its own
worktree, and whether the assistant is idle enough to restart."""

from __future__ import annotations

import os
import shlex
import subprocess
import time
from pathlib import Path

from speakrail.plugin_api import child_env

from . import service
from .jobs import ACTIVE, _read, all_jobs
from .service import ENV_DROP, ENV_DROP_KEYS

# Refusals of the tools that act on the checkout. A failing plugin check would skip the whole
# plugin, and tests and golden builds run from a dev tree, so these are refusals, not checks.
NOT_SET_UP = {"error": "self-improvement is not set up yet"}
NO_RESTART = {"error": "code fixes need restart_command and status_command set"}


# ------------------------------------------------------------------ the live worktree
def live_dir(ctx) -> Path:
    """the live checkout's folder: the setting, else <checkout>-live beside the checkout"""
    root = Path(ctx.core.repo_root)
    if ctx.config["live_dir"]:
        return Path(ctx.config["live_dir"]).expanduser()
    return root.parent / (root.name + "-live")


def on_branch(root: Path, branch: str) -> bool:
    """whether the checkout at `root` is on `branch`, from its files alone: a process here would
    run on every tool call"""
    dot = Path(root) / ".git"
    try:
        if dot.is_dir():
            gitdir = dot
        elif dot.is_file():
            first = dot.read_text().strip()
            if not first.startswith("gitdir:"):
                return False
            gitdir = Path(root) / first.removeprefix("gitdir:").strip()
        else:
            return False
        return (gitdir / "HEAD").read_text().strip() == f"ref: refs/heads/{branch}"
    except OSError:
        return False


def readiness(ctx, *, code: bool) -> dict | None:
    """NOT_SET_UP until the server runs from the live branch and saves sessions; for a code fix,
    NO_RESTART until both commands are set; else None. `ctx` is any context, or the service."""
    c = ctx.config
    if not on_branch(ctx.core.repo_root, c["live_branch"]) or ctx.core.sessions_dir is None:
        return NOT_SET_UP
    if code and not (c["restart_command"] and c["status_command"]):
        return NO_RESTART
    return None


def supervisor_env(config, core, data_dir: Path, snap: Path, job: dict | None = None) -> dict:
    """the values supervisor.sh runs with, resolved here: its children never see NOVA_PLUGIN_*
    (child_env drops them), and the enable variable lets `plugin run` work when only the
    environment enables the plugin"""
    job = job or {}
    return {
        "PY": str(core.python),
        "PYTHONPATH": str(snap / "nova_core" / "src"),
        "LIVE_DIR": str(core.repo_root),
        "LIVE_BRANCH": config["live_branch"],
        "BASE_BRANCH": config["base_branch"],
        "DATA_DIR": str(data_dir),
        "JOB": job.get("id", ""),
        "WORKTREE": job.get("worktree", ""),
        "BRANCH": job.get("branch", ""),
        "BASE": job.get("base", ""),
        "SERVER_LOG": str(core.server_log),
        "RESTART_CMD": shlex.join(config["restart_command"]),
        "STATUS_CMD": shlex.join(config["status_command"]),
        "PREFLIGHT_CMD": shlex.join(config["preflight_command"]),
        "RESTART_RETRY_S": str(config["restart_retry_s"]),
        "RESTART_RETRY_MAX_S": str(config["restart_retry_max_s"]),
        "IDLE_QUIET_S": str(config["idle_quiet_s"]),
        "NOVA_PLUGIN_SELF_IMPROVE_ENABLED": "true",
    }


def write_env(path: Path, values: dict) -> Path:
    """the file supervisor.sh sources: one NAME=<quoted value> per line, readable by the owner
    only (it names the commands that restart the assistant)"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)  # a file kept from an earlier run keeps its mode otherwise
    with os.fdopen(fd, "w") as f:
        f.write("".join(f"{k}={shlex.quote(v)}\n" for k, v in values.items()))
    return path


def _worktree_on(root: Path, path: Path, branch: str) -> bool:
    """whether `path` is a worktree of the repo at `root` with `branch` checked out"""
    rc, out = _git("worktree", "list", "--porcelain", cwd=str(root))
    want = os.path.realpath(path)
    for block in out.split("\n\n") if not rc else []:
        lines = block.splitlines()
        if (
            f"branch refs/heads/{branch}" in lines
            and lines
            and lines[0].startswith("worktree ")
            and os.path.realpath(lines[0].removeprefix("worktree ")) == want
        ):
            return True
    return False


def setup(ctx) -> tuple[int, str]:
    """make the live checkout: a linked worktree on the live branch at live_dir, never switching
    the dev checkout's branch -> (exit code, the line to print)"""
    root, c = Path(ctx.core.repo_root), ctx.config
    branch = c["live_branch"]
    if on_branch(root, branch):  # run from the live tree itself
        return 0, f"already set up at {root}"
    if _git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", cwd=str(root))[0]:
        _git("branch", branch, c["base_branch"], cwd=str(root), check=True)
    path = live_dir(ctx)
    if _worktree_on(root, path, branch):
        if _git("status", "--porcelain", "--untracked-files=no", cwd=str(path))[1]:
            return 1, "refused: the live checkout has uncommitted changes"
        return 0, f"already set up at {path}"
    if path.exists() or path.is_symlink():
        return 1, f"refused: {path} exists and is not the live worktree"
    _git("worktree", "add", "-q", str(path), branch, cwd=str(root), check=True)
    return 0, f"live checkout ready at {path} on branch {branch}"


# ------------------------------------------------------------------ git helpers
def _git(*a, cwd=None, check=False, timeout=60) -> tuple[int, str]:
    p = subprocess.run(
        ["git", *a],
        cwd=cwd or service.current().fork,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=child_env(drop_prefixes=ENV_DROP, drop_keys=ENV_DROP_KEYS),
    )
    if check and p.returncode:
        raise RuntimeError(f"git {' '.join(a)}: {p.stderr.strip()[:300]}")
    return p.returncode, (p.stdout + (p.stderr if p.returncode else "")).strip()


def head_of(branch: str, cwd=None) -> str:
    return _git("rev-parse", branch, cwd=cwd)[1]


# ------------------------------------------------------------------ isolation guards
def check_worktree(wt: str, branch: str) -> str | None:
    """-> a problem string unless wt is a real git worktree of the fork under WORKTREES, on its own
    branch, and not the live checkout"""
    FORK, WORKTREES = service.current().fork, service.current().worktrees
    rp, live, root = os.path.realpath(wt), os.path.realpath(FORK), os.path.realpath(WORKTREES)
    if rp == live or rp.startswith(live + os.sep):
        return "cwd is the live checkout"
    if not rp.startswith(root + os.sep):
        return f"cwd {wt} is not under the worktrees dir"
    rc, top = _git("rev-parse", "--show-toplevel", cwd=wt)
    if rc or os.path.realpath(top) != rp:
        return "cwd is not the top of a git worktree"
    rc, gd = _git("rev-parse", "--git-dir", cwd=wt)
    if rc or os.path.realpath(os.path.join(wt, gd)) == os.path.realpath(os.path.join(FORK, ".git")):
        return "cwd shares the live checkout's git dir as its main tree"
    rc, br = _git("symbolic-ref", "--short", "HEAD", cwd=wt)
    if rc or br != branch:
        return f"worktree is on {br!r}, not {branch!r}"
    return None


def live_snapshot() -> str:
    """fingerprint of the live checkout's uncommitted state: `git status --porcelain` + a hash of
    the tracked diff"""
    import hashlib

    st = _git("status", "--porcelain", "--untracked-files=no")[1]
    p = subprocess.run(
        ["git", "diff", "HEAD"],
        cwd=service.current().fork,
        capture_output=True,
        env=child_env(drop_prefixes=ENV_DROP, drop_keys=ENV_DROP_KEYS),
    )
    return hashlib.sha1(st.encode() + p.stdout).hexdigest() + (":dirty" if st else ":clean")


# ------------------------------------------------------------------ idle detection (supervisor)
def idle_state(
    sessions: str | None = None, now: float | None = None, quiet_s: float | None = None
) -> tuple[bool, str]:
    """is Nova idle enough to restart? newest session's status.json: closed -> yes;
    in_user_turn/speaking/replying -> no; asleep -> yes; awake -> only after IDLE_QUIET_S without
    timeline activity. Also no self-improve worker still running."""
    IDLE_QUIET_S = service.current().idle_quiet_s if quiet_s is None else quiet_s
    now = now or time.time()
    root = sessions or service.current().sessions_dir
    busy = [j["id"] for j in all_jobs() if j["status"] in ACTIVE]
    if busy:
        return False, f"job {busy[0]} still running"
    try:
        dirs = sorted(d for d in os.listdir(root) if d.startswith("session-"))
    except OSError:
        return True, "no sessions dir"
    if not dirs:
        return True, "no sessions"
    d = os.path.join(root, dirs[-1])
    st = _read(os.path.join(d, "status.json"))
    if st is None:
        return True, "no status.json"
    if st.get("closed"):
        return True, "session closed"
    try:
        age = now - os.stat(os.path.join(d, "status.json")).st_mtime
    except OSError:
        age = 0
    if age > 60:
        return True, f"status stale ({age:.0f}s): server not running a session"
    if st.get("in_user_turn") or st.get("speaking") or st.get("replying"):
        return False, "user turn / speaking / replying"
    if st.get("tasks_running"):
        return False, "tasks running"
    if not st.get("awake"):
        return True, "asleep and idle"
    try:
        q = now - os.stat(os.path.join(d, "timeline.live.txt")).st_mtime
    except OSError:
        q = IDLE_QUIET_S
    return (q >= IDLE_QUIET_S, f"awake, quiet for {q:.0f}s")

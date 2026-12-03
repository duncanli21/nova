"""The job store under <data_dir>/jobs/<id>/ (issue.json with the status, result.json, ...), the
results spoken for a finished job, and what the four tools do."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
import tarfile
import time
from pathlib import Path

from speakrail.plugin_api import child_env

from . import service, snapshot
from .service import ENV_DROP, ENV_DROP_KEYS

ACTIVE = ("running", "gating")
# One local git call in the server (live's head); the repo is local, so this is generous.
GIT_TIMEOUT_S = 30
# The note of a job whose supervisor died after its merge, with live not rolled back.
LEFT_ON_MERGE = "its install stopped after the merge; live was not rolled back"
# Such a job once live is found (or set by hand) back on the head it recorded.
PUT_BACK = "its install stopped after the merge; live was put back"
PUT_BACK_BY_HAND = "its install stopped after the merge; live was put back by hand"
# A supervisor takes the install lock within a second of its start: an install older than this
# with the lock free has no supervisor left (killed, or it could not record an outcome).
STALE_INSTALL_S = 60.0
# How a fix is filed: `repo` (a fix or feature anyone would want) or `personal` (this house only).
SCOPES = ("repo", "personal")
# The safe default for a report that did not sort itself (or sorted itself wrongly).
NOT_SORTED = {"scope": "personal", "kind": "feature", "reason": "not sorted"}
# The transient systemd unit of a supervisor started under the service: this, the job's id (or
# `sync`) and the launch's time, so `systemctl --user status 'nova-improve-*'` finds them.
UNIT_PREFIX = "nova-improve-"


# ------------------------------------------------------------------ state
def jdir(jid: str) -> str:
    return os.path.join(service.current().dir, jid)


def _write(path: str, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(data if isinstance(data, str) else json.dumps(data, indent=1, ensure_ascii=False))
    os.replace(tmp, path)


def _read(path: str, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def load(jid: str) -> dict | None:
    return _read(os.path.join(jdir(jid), "issue.json"))


def save(job: dict):
    _write(os.path.join(jdir(job["id"]), "issue.json"), job)


def set_status(jid: str, status: str, **kw) -> dict | None:
    job = load(jid)
    if job is None:
        return None
    job.update(status=status, updated=time.time(), **kw)
    save(job)
    return job


def all_jobs() -> list[dict]:
    out = []
    try:
        names = sorted(os.listdir(service.current().dir))
    except OSError:
        return out
    for n in names:
        j = load(n) if os.path.isdir(jdir(n)) else None
        if j:
            out.append(j)
    return sorted(out, key=lambda j: j.get("created", 0))


def _brief(j: dict) -> dict:
    d = {
        "job_id": j["id"],
        "status": j["status"],
        "issue": j["issue"][:120],
        "age_s": round(time.time() - j.get("created", time.time())),
    }
    r = _read(os.path.join(jdir(j["id"]), "result.json"))
    if r and r.get("summary"):
        d["summary"] = r["summary"]
    return d


def detached(argv: list[str], core, name: str) -> list[str]:
    """`argv` in a session of its own that outlives the server. Under a systemd unit
    (`core.service_unit`) a stop of the unit ends its whole cgroup, the supervisor restarting it
    included, so it also gets a transient scope of its own: a scope, not a service, because
    systemd-run runs it itself, keeping our environment, folder and descriptors (the log, a
    sync's install lock)."""
    argv = ["setsid", "nohup", *argv]
    if not core.service_unit:
        return argv
    # the launch's time in the name: a scope of an earlier launch still running (its restart child
    # outliving it) would make systemd-run refuse a name it reused, with nothing run
    unit = f"--unit={UNIT_PREFIX}{name}-{int(time.time())}"
    return ["systemd-run", "--user", "--collect", unit, "--scope", *argv]


def _new_id() -> str:
    base = "i" + time.strftime("%m%d%H%M%S")
    jid, n = base, 1
    while os.path.exists(jdir(jid)):
        n += 1
        jid = f"{base}-{n}"
    return jid


def _pick_tier(issue: str) -> str:
    return "strong" if re.search(r"\bopus\b", issue, re.I) else "default"


# With confirm_sorting: the ready result names the sort and asks the user to confirm it.
ASK_SORT = (
    " Tell the user how you filed it and ask whether that is right. If they want it the other way, "
    "call improve_sort with this job_id and scope repo or personal."
)


def _filed(sort: dict) -> str:
    """how the ready result says the job was sorted (run_job sorts every job it delivers)"""
    if sort["scope"] == "personal" and sort["reason"] == NOT_SORTED["reason"]:
        return " I filed this as a personal tweak: it was not sorted."
    # the reason is the worker's one line: its own full stop would be said twice
    reason = sort["reason"].rstrip(". ")
    if sort["scope"] == "repo":
        return f" I filed this as a fix for everyone because {reason}."
    return f" I filed this as a personal tweak because {reason}."


def _result_for_voice(job: dict, res: dict) -> dict:
    if res["status"] == "ready":
        confirm = service.current().config["confirm_sorting"] is True
        return {
            "job_id": job["id"],
            "status": "ready",
            "summary": res["summary"],
            "changes": res.get("diff_stat", ""),
            "say": "I have a fix ready: "
            + res["summary"]
            + (
                " The personality text would change like this. " + res["persona_say"]
                if res.get("persona_say")
                else ""
            )
            + (_filed(res["sort"]) if confirm else ""),
            **(
                {
                    "persona_change": res["persona_say"],
                    "restart_needed": res.get("needs_restart", True),
                }
                if res.get("persona_say")
                else {}
            ),
            "next": "Say what the fix does in one or two sentences and ask the user whether to "
            "install it now. "
            "If they say yes call improve_install with approve=true; if no, approve=false."
            + (
                " Read out the personality change too; installing it needs no restart."
                if res.get("persona_say") and not res.get("needs_restart", True)
                else ""
            )
            + (ASK_SORT if confirm else ""),
        }
    return {
        "job_id": job["id"],
        "status": "failed",
        "summary": res["summary"],
        "reason": res.get("reason", ""),
        "say": "I couldn't make that change: " + (res.get("reason") or res["summary"])[:240],
        "next": "Tell the user briefly that the self-improvement job failed and why.",
    }


# ------------------------------------------------------------------ tools (called by ToolBox)
def submit(issue: str, diagnosis: str = "") -> dict:
    # Imported here: the worker imports this module, and the live helpers import this one.
    from .live import readiness
    from .worker import session_timeline

    if refused := readiness(service.current(), code=False):
        return refused
    issue = str(issue or "").strip()
    if len(issue) < 8:
        return {"error": "say what to fix or change"}
    if (
        sum(1 for j in all_jobs() if j["status"] in ("queued",) + ACTIVE)
        >= service.current().queue_max
    ):
        return {"error": "too many self-improvement jobs waiting"}
    jid = _new_id()
    job = {
        "id": jid,
        "status": "queued",
        "issue": issue[:2000],
        "diagnosis": str(diagnosis or "").strip()[:600],
        "timeline": session_timeline(),
        "created": time.time(),
        "updated": time.time(),
        # the run it is on: each run has a worktree of its own (worker.run_job)
        "attempt": 1,
    }
    save(job)
    service.current().kick()
    return {"job_id": jid, "status": "queued"}


def _pick(job_id, statuses) -> dict | None:
    if job_id:
        return load(str(job_id))
    js = [j for j in all_jobs() if j["status"] in statuses]
    return js[-1] if js else None


def status(job_id: str = "") -> dict:
    if job_id:
        j = load(str(job_id))
        if j is None:
            return {"error": "not found"}
        d = _brief(j)
        if j["status"] in ACTIVE and j.get("started"):
            d["elapsed_s"] = round(time.time() - j["started"])
        return d
    js = all_jobs()[-5:]
    return (
        {"jobs": [_brief(j) for j in js]}
        if js
        else {"jobs": [], "note": "no self-improvement jobs yet"}
    )


def cancel(job_id: str = "") -> dict:
    j = _pick(job_id, ("queued",) + ACTIVE)
    if j is None:
        return {"error": "not found"}
    if j["status"] not in ("queued",) + ACTIVE:
        return {"error": f"already {j['status']}"}
    service.current().cancelled.add(j["id"])
    if j["status"] in ACTIVE:
        t = service.current().cur.get("task")
        if t is not None:
            t.cancel()
    set_status(j["id"], "cancelled")
    _archive(j)
    return {"ok": True, "job_id": j["id"], "status": "cancelled"}


def sort_job(job_id: str, scope: str) -> dict:
    """file a ready job as `repo` or `personal`: only its scope changes, in issue.json and
    result.json; an install never waits for it"""
    j = load(str(job_id)) if job_id else None
    if j is None:
        return {"error": "not found"}
    if j["status"] != "ready":
        return {"error": f"job is {j['status']}, not ready"}
    if scope not in SCOPES:
        return {"error": "scope must be repo or personal"}
    sort = {**(j.get("sort") or NOT_SORTED), "scope": scope}
    rpath = os.path.join(jdir(j["id"]), "result.json")
    if (r := _read(rpath)) is not None:
        _write(rpath, {**r, "sort": sort})
    set_status(j["id"], "ready", sort=sort)
    return {"job_id": j["id"], "status": "sorted", "scope": scope}


def _archive(j: dict):
    """drop the worktree, keep the branch and the job's files"""
    # Imported here: the git helpers import this module.
    from .live import _git

    wt = j.get("worktree")
    if wt and os.path.isdir(wt):
        with contextlib.suppress(Exception):
            _git("worktree", "remove", "--force", wt)


def _supervisor_gone(installing: list[dict]) -> bool:
    """whether no supervisor runs for these `installing` jobs: all past the start window, and
    nobody holds the install lock"""
    # every install records its start; a job without one is not judged
    started = [x.get("install_started") for x in installing]
    if any(t is None or time.time() - t < STALE_INSTALL_S for t in started):
        return False
    try:
        fd = os.open(service.current().data_dir / "install.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    finally:
        os.close(fd)  # closing it lets the lock go
    return True


def _live_git(live_dir: Path, *args: str) -> tuple[int | None, str]:
    """a git command in live: its exit code and output; None when it could not run"""
    try:
        p = subprocess.run(
            ["git", "-C", str(live_dir), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            env=child_env(drop_prefixes=ENV_DROP, drop_keys=ENV_DROP_KEYS),
        )
    except (OSError, subprocess.SubprocessError):
        return None, ""
    return p.returncode, p.stdout.strip()


def _live_head(live_dir: Path) -> str:
    """live's HEAD, or "" when it cannot be read (never taken as any job's head)"""
    rc, out = _live_git(live_dir, "rev-parse", "HEAD")
    return out if rc == 0 else ""


def _prev_head(x: dict) -> str:
    with contextlib.suppress(OSError):
        return (Path(jdir(x["id"])) / "prev_head").read_text().strip()
    return ""


def _merged_and_left(installing: list[dict], live_dir: Path) -> list[dict]:
    """the stopped installs whose merge live may still hold: past their merge (prev_head written)
    with live's head not back on it, or unreadable"""
    merged = [x for x in installing if _prev_head(x)]
    if not merged:
        return []
    head = _live_head(live_dir)
    return [x for x in merged if not head or _prev_head(x) != head]


def _blocking(live_dir: Path) -> list[dict]:
    """the stopped installs live may still hold the merge of. One found back on its prev_head is
    settled `failed` on the way: proven put back, it no longer blocks when live moves on."""
    left = [
        x for x in all_jobs() if x["status"] == "rollback_failed" and x.get("note") == LEFT_ON_MERGE
    ]
    still = _merged_and_left(left, live_dir)
    for x in left:
        if x not in still:
            set_status(x["id"], "failed", note=PUT_BACK)
    return still


def _reclaim(live_dir: Path) -> dict | None:
    """the jobs left `installing` by a supervisor that is gone, settled; a refusal while one still
    runs, or while live may hold a stopped install's merge"""
    installing = [x for x in all_jobs() if x["status"] == "installing"]
    if installing and not _supervisor_gone(installing):
        return {"error": "another install is already running"}
    merged = _merged_and_left(installing, live_dir)
    for x in installing:
        if x in merged:
            set_status(x["id"], "rollback_failed", note=LEFT_ON_MERGE)
        else:
            set_status(x["id"], "ready", note="install blocked: its install stopped early")
    # Never install on top of an unproven merge: refused, however many approvals come, until live
    # is found back on the head the job recorded or the job is settled by hand.
    if left := _blocking(live_dir):
        jid = left[0]["id"]
        return {
            "error": f"a stopped install ({jid}) left live on its merged head; check live, then "
            f"run `plugin run self_improve settle {jid} kept|reverted`"
        }
    return None


def settle(job_id: str, how: str, live_dir: Path) -> dict:
    """a stopped install that blocks approvals, settled by hand once live is checked: `kept` when
    live holds its merge (installed), `reverted` when live is back on the head it recorded"""
    j = load(job_id)
    if j is None or j["status"] != "rollback_failed" or j.get("note") != LEFT_ON_MERGE:
        return {"error": f"{job_id} is not a stopped install waiting to be settled"}
    head = _live_head(live_dir)
    if not head:
        return {"error": "could not read live's head"}
    if how == "reverted":
        if head != _prev_head(j):
            return {"error": f"live is not on the head {job_id} recorded ({_prev_head(j)[:12]})"}
        return {"job_id": job_id, **(set_status(job_id, "failed", note=PUT_BACK_BY_HAND) or {})}
    if _live_git(live_dir, "rev-parse", "--verify", "-q", j["branch"])[0] != 0:
        return {"error": f"the fix branch {j['branch']} is gone: recreate it, or settle reverted"}
    rc, _ = _live_git(live_dir, "merge-base", "--is-ancestor", j["branch"], "HEAD")
    if rc != 0:
        return {"error": f"live does not hold {job_id}'s merge ({j['branch']})"}
    return {"job_id": job_id, **(set_status(job_id, "installed", note="kept by hand") or {})}


def install(job_id: str = "", approve=False) -> dict:
    # Imported here: the persona module and the live helpers import this one.
    from . import live
    from .live import readiness
    from .persona import needs_restart

    ok = approve is True or str(approve).strip().lower() in ("true", "yes", "1")
    if ok and (refused := readiness(service.current(), code=False)):
        return refused
    j = _pick(job_id, ("ready",))
    if j is None:
        return {"error": "no fix is waiting for approval"}
    if j["status"] != "ready":
        return {"error": f"job is {j['status']}, not ready"}
    if ok and (refused := readiness(service.current(), code=needs_restart(j["id"]))):
        return refused
    if not ok:
        set_status(j["id"], "declined")
        _archive(j)
        return {
            "job_id": j["id"],
            "status": "declined",
            "say": "Okay, I won't install it. The branch is kept.",
        }
    # the checkout the supervisor runs against (its LIVE_DIR), not the setup path
    if refused := _reclaim(Path(service.current().core.repo_root)):
        return refused
    sv, d = service.current(), Path(jdir(j["id"]))
    # The install runs from a copy of the live checkout's HEAD (snapshot.py).
    try:
        snap = snapshot.make(sv.core.repo_root, d / "supervisor")
    except (OSError, subprocess.SubprocessError, tarfile.TarError):
        snap = None
    if snap is None or not (snap / snapshot.SCRIPT).is_file():
        return {"error": "update script missing"}
    env_file = live.write_env(
        d / "supervise.env", live.supervisor_env(sv.config, sv.core, sv.data_dir, snap, j)
    )
    set_status(j["id"], "installing", install_started=time.time())
    # The child keeps its own copy of the log's descriptor: ours closes when it has started.
    with open(d / "install.log", "ab") as log:
        subprocess.Popen(
            detached(
                ["bash", str(snap / snapshot.SCRIPT), "install", str(env_file)], sv.core, j["id"]
            ),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
            cwd=sv.core.repo_root,
            env=child_env(drop_prefixes=ENV_DROP, drop_keys=ENV_DROP_KEYS),
        )
    if not needs_restart(j["id"]):
        return {
            "job_id": j["id"],
            "status": "installing",
            "say": "Okay, I'm saving my new personality text. No restart needed: it applies from "
            "the next conversation.",
        }
    return {
        "job_id": j["id"],
        "status": "installing",
        "say": "I'll restart myself as soon as I'm idle and tell you how it went when I'm back.",
    }

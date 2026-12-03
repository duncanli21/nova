"""The automatic gate a worker's branch must pass before the user is asked to install it."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
from pathlib import Path

from speakrail.plugin_api import leaks

from . import service
from .gate_env import check_env, gate_home, standins
from .jobs import NOT_SORTED, SCOPES, jdir
from .live import _git, check_worktree, head_of
from .persona import _persist_persona, persona_changes, persona_say

# ------------------------------------------------------------------ gate
# Paths from the repo root that a job may never change (PROMPT.md names each area in words).
FORBIDDEN_PATTERNS = (
    # its own rails: this plugin (gate, prompt, installer) and the launcher that runs the worker
    r"^plugins/self_improve/",
    r"^plugins/hermes/(code|launch|sessions)\.py$",
    # settings and the secret scanner
    r"^nova_core/src/speakrail/(leaks|config|nova_config|config_moves)\.py$",
    # what keeps plugins apart, gates code jobs and checks the access key
    r"^nova_core/src/speakrail/plugin_api/",
    r"^nova_core/src/speakrail/plugins/(loader|runtime|code_jobs|commands)\.py$",
    r"^nova_core/src/speakrail/harness/access\.py$",
    # the checks and hooks, and what decides how tests and lint run
    r"^scripts/",
    r"^\.githooks/",
    r"^config/",
    r"(^|/)configs/",
    r"(^|/)pyproject\.toml$",
    r"(^|/)conftest\.py$",
    # pytest and ruff read these before pyproject.toml: a new one could switch the check's tests off
    r"(^|/)(pytest\.ini|tox\.ini|setup\.cfg|\.?ruff\.toml)$",
    # the engines, their installer and lifecycle
    r"^nova_core/src/speakrail/(installer|lifecycle|supervisor|resolver|containers|hardware|host"
    r"|service|run|benchmark|manifest|doctor|verify)\.py$",
    r"^nova_core/src/speakrail/(gateway|contracts)/",
    r"^nova_core/install\.sh$",
    # models, secrets, git's own files and the persona copy (installed apart from the commit)
    r"\.(gguf|vxth|safetensors)$",
    r"(^|/)\.env",
    r"(^|/)speakrail\.env",
    r"(^|/)\.git(/|$)",
    r"(^|/)\.persona/",
)
FORBIDDEN_RE = re.compile("|".join(FORBIDDEN_PATTERNS))


def diff_problems(names: list[str], diff: str) -> list[str]:
    bad = [
        f"touches forbidden file {n}"
        for n in names
        if FORBIDDEN_RE.search(n) or n.startswith("/") or ".." in n.split("/")
    ]
    return bad + [f"secret scan: {h}" for h in leaks.find(diff, diff=True)]


# ------------------------------------------------------------------ sort
# The three lines PROMPT.md asks the worker's report to end with, in this order.
SORT_LINES = (
    re.compile(rf"scope: ({'|'.join(SCOPES)})"),
    re.compile(r"kind: (bug|feature)"),
    re.compile(r"reason: (\S.*)"),
)
# Any line that looks like one of them, in any case and dressed in any markup (backticks, a
# bullet, bold, a full-width colon), wherever it is: never spoken.
SORT_LIKE = re.compile(r"[\W_]*(scope|kind|reason)[\W_]*[:：]", re.I)
# A reason is one line of a panel row and of `proposals`.
REASON_MAX = 200
# Said after "because" in place of a reason the leak scanner flags: the reason is shown in the
# drawer, printed by `proposals` and, with confirm_sorting, spoken.
PRIVATE_REASON = "its reason held something private"


def _reason(text: str) -> str | None:
    """the reason as it is kept: None when it has no word in it (nothing to say after "because")"""
    kept = text[:REASON_MAX]
    if not re.search(r"\w", kept):
        return None
    # the whole reason is scanned, so a token the cut would halve is still found
    return PRIVATE_REASON if leaks.find(text) else kept


def parse_sort(text: str, *, persona_only: bool) -> tuple[dict, str]:
    """the worker's report -> (its sort {scope, kind, reason}, the report without the lines that
    look like sort lines); NOT_SORTED unless its last three non-empty lines are the three sort
    lines in order; a persona-only job is always personal"""
    lines = text.splitlines()
    last = [ln.strip() for ln in lines if ln.strip()][-3:]
    found = [p.fullmatch(ln) for p, ln in zip(SORT_LINES, last, strict=False)]
    reason = _reason(found[2].group(1)) if len(found) == 3 and all(found) else None
    if reason is not None:
        sort = {"scope": found[0].group(1), "kind": found[1].group(1), "reason": reason}
    else:
        sort = dict(NOT_SORTED)
    if persona_only:
        sort["scope"] = "personal"
    kept = [ln for ln in lines if not SORT_LIKE.match(ln.strip())]
    if len(kept) < len(lines):
        text = "\n".join(kept).strip()
    return sort, text


async def _sh(argv, cwd, env=None, timeout=120) -> tuple[int, str]:
    p = await asyncio.create_subprocess_exec(
        *argv,
        cwd=cwd,
        env=env,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(OSError):
            os.killpg(p.pid, signal.SIGKILL)
        return 124, "timed out"
    return (p.returncode or 0), out.decode("utf-8", "replace")


# The ruff version the worktree's check.sh pins: the check fails at once without it in uv's cache.
RUFF_VERSION_RE = re.compile(r'^RUFF_VERSION="([^"]+)"$', re.M)
# `ruff --version` from the cache answers at once; anything slower is not a cache hit.
RUFF_PROBE_S = 60.0
# The reasons the gate gives; only these are spoken, never the check's output.
CHECK_FAILED = "the full check failed"
CHECK_TIMED_OUT = "the full check ran past its time limit"
RUFF_MISSING = "ruff is not in uv's cache"


async def _run_logged(argv, cwd: str, env: dict, log: Path, timeout: float) -> int | None:
    """the exit code, or None when it ran past `timeout`; its whole group is killed when it ran out
    of time or the gate was cancelled (the server stopping), so nothing of it outlives the gate"""
    with open(log, "ab") as out:
        p = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=out,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            return await asyncio.wait_for(p.wait(), timeout)
        except TimeoutError:
            return None
        finally:
            if p.returncode is None:
                with contextlib.suppress(OSError):
                    os.killpg(p.pid, signal.SIGKILL)
                await asyncio.shield(p.wait())


async def run_check(
    ctx, wt: str, job_dir: Path, *, attempt: int, checks: dict | None = None
) -> tuple[str, str]:
    """the whole check in the worktree -> ("passed", "") or ("failed", <a fixed reason>); what
    ran is noted in `checks["check"]`"""
    checks = {} if checks is None else checks
    env = check_env(ctx, gate_home(job_dir, attempt), standins(ctx.data_dir))
    try:
        script = (Path(wt) / "scripts" / "check.sh").read_text()
    except OSError:
        script = ""
    m = RUFF_VERSION_RE.search(script)
    if m:
        rc, _ = await _sh(
            ["uvx", "--offline", f"ruff@{m.group(1)}", "--version"], wt, env, RUFF_PROBE_S
        )
        if rc:
            checks["check"] = "not run: " + RUFF_MISSING
            return "failed", RUFF_MISSING
    argv = ["nice", "-n", "19", *ctx.config["check_command"]]
    rc = await _run_logged(argv, wt, env, job_dir / "gate.log", ctx.config["gate_limit_s"])
    if rc is None:
        checks["check"] = "timed out"
        return "failed", CHECK_TIMED_OUT
    if rc:
        checks["check"] = f"failed (exit {rc})"
        return "failed", CHECK_FAILED
    checks["check"] = "passed"
    return "passed", ""


async def gate(job: dict, wt: str) -> dict:
    """-> result {status: ready|failed, summary, diff_stat, commit, checks}"""
    base, checks = job["base"], {}
    res = {"status": "failed", "diff_stat": "", "commit": "", "checks": checks}
    bad = check_worktree(
        wt, job.get("branch") or _git("symbolic-ref", "--short", "HEAD", cwd=wt)[1]
    )
    if bad:
        res["reason"] = "refused: " + bad
        checks["worktree"] = res["reason"]
        return res
    commit = head_of("HEAD", cwd=wt)
    res["commit"] = commit
    pdiffs, ptexts, pprobs = persona_changes(wt)
    coded = commit != base
    res["needs_restart"] = coded
    if not coded and not pdiffs and not pprobs:
        res["reason"] = "the worker made no commit"
        return res
    if _git("status", "--porcelain", "--untracked-files=no", cwd=wt)[1]:
        res["reason"] = "uncommitted changes left in the worktree"
        return res
    probs = list(pprobs)
    if coded:
        rc, names = _git("diff", "--name-only", f"{base}..HEAD", cwd=wt)
        # kept: a sync that conflicts names the installed fixes that touched the files
        res["files"] = [n for n in names.splitlines() if n]
        diff = _git("diff", "-U0", f"{base}..HEAD", cwd=wt)[1]
        res["diff_stat"] = _git("diff", "--shortstat", f"{base}..HEAD", cwd=wt)[1]
        probs = diff_problems([n for n in names.splitlines() if n], diff) + probs
    if pdiffs:
        checks["persona"] = "refused" if pprobs else "changed: " + ", ".join(pdiffs)
    checks["diff"] = "refused: " + "; ".join(probs) if probs else "ok"
    if probs:
        res["reason"] = "; ".join(probs)
        return res
    if pdiffs:
        res["persona"] = pdiffs
        res["persona_say"] = persona_say(pdiffs)
        res["diff_stat"] = (
            res["diff_stat"] + ", " if res["diff_stat"] else ""
        ) + f"persona: {len(pdiffs)} file(s)"
    if not coded:  # personality text only: no code to check, and no restart on install
        checks["check"] = "skipped (persona-only job)"
        _persist_persona(job["id"], ptexts)
        res["status"] = "ready"
        return res
    status, reason = await run_check(
        service.current().ctx,
        wt,
        Path(jdir(job["id"])),
        attempt=job.get("attempt", 1),
        checks=checks,
    )
    if status != "passed":
        res["reason"] = reason
        return res
    _persist_persona(job["id"], ptexts)
    res["status"] = "ready"
    return res

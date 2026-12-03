"""The gate runs the whole check in the fix's worktree: niced, with core's python and tokenizer, a
temp home, refusing stand-ins for hermes and claude first on PATH, the real uv cache offline, and a
scrubbed environment. The check command and uvx are fake scripts that record what they got."""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import FakeContext, core_secret_names

FOLDER = Path(__file__).resolve().parent.parent
RUFF = "0.17.6"

# the plugin's modules, set for each test by conftest.py (MODULES)
G = GE = SV = None

RECORD = """#!{py}
import json, os, sys, time
home = os.path.expanduser("~")
hermes = os.path.expanduser("~/.local/bin/hermes")
nova = os.environ.get("NOVA_HOME", "")
rec = {{
    "argv": sys.argv[1:],
    "env": dict(os.environ),
    "cwd": os.getcwd(),
    "nice": os.nice(0),
    "home": home,
    "home_files": sorted(os.listdir(home)) if os.path.isdir(home) else None,
    "nova_files": sorted(os.listdir(nova)) if os.path.isdir(nova) else None,
    "hermes": hermes,
    "hermes_exists": os.path.exists(hermes),
    "pid": os.getpid(),
}}
if {child}:
    import subprocess
    rec["child"] = subprocess.Popen(["sleep", "60"]).pid
with open({out!r}, "w") as f:
    json.dump(rec, f)
print("check output")
time.sleep({sleep})
sys.exit({rc})
"""


def _script(path: Path, out: Path, *, rc=0, sleep=0, child=False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(RECORD.format(py=sys.executable, out=str(out), rc=rc, sleep=sleep, child=child))
    path.chmod(0o755)
    return path


@pytest.fixture
def gate_setup(tmp_path, core, monkeypatch):
    """-> make(rc=, sleep=, child=, uvx_rc=, ruff_line=, limit=): (ctx, wt, job_dir, records)"""

    def make(rc=0, sleep=0, child=False, uvx_rc=0, ruff_line=True, limit=60.0):
        bin_ = tmp_path / "fakebin"
        _script(bin_ / "uvx", tmp_path / "uvx.json", rc=uvx_rc)
        monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
        check = _script(
            tmp_path / "fake_check", tmp_path / "check.json", rc=rc, sleep=sleep, child=child
        )
        wt = tmp_path / "wt" / "nova-fix-x-1"
        (wt / "scripts").mkdir(parents=True)
        (wt / "scripts" / "check.sh").write_text(
            "#!/usr/bin/env bash\n" + (f'RUFF_VERSION="{RUFF}"\n' if ruff_line else "")
        )
        job_dir = tmp_path / "data" / "jobs" / "x"
        job_dir.mkdir(parents=True)
        ctx = FakeContext.for_plugin(
            FOLDER,
            config={"check_command": [str(check)], "gate_limit_s": limit},
            data_dir=tmp_path / "data",
            core=core,
        )
        return ctx, wt, job_dir, (tmp_path / "check.json", tmp_path / "uvx.json")

    return make


def _read(p: Path):
    return json.loads(p.read_text()) if p.exists() else None


def _run(ctx, wt, job_dir, checks=None, attempt=1):
    return asyncio.run(G.run_check(ctx, str(wt), job_dir, attempt=attempt, checks=checks))


def test_check_runs_niced_with_python_tokenizer_and_standins_first(gate_setup, core, monkeypatch):
    ctx, wt, job_dir, (check, uvx) = gate_setup()
    started, spawn = [], G.asyncio.create_subprocess_exec

    async def spy(*argv, **kw):
        started.append(list(argv))
        return await spawn(*argv, **kw)

    # the argv, not the measured niceness: a system renicer may move a running check
    monkeypatch.setattr(G.asyncio, "create_subprocess_exec", spy)
    checks = {}
    assert _run(ctx, wt, job_dir, checks) == ("passed", "")
    assert started[-1] == ["nice", "-n", "19", *ctx.config["check_command"]]
    rec = _read(check)
    assert rec["nice"] > 0 and rec["cwd"] == str(wt) and rec["argv"] == []
    env = rec["env"]
    assert env["PYTHON"] == core.python
    assert env["SPEAKRAIL_TOKENIZER_DIR"] == str(core.tokenizer_dir)
    assert env["PATH"].split(":")[0] == str(ctx.data_dir / "standins")
    assert env["UV_OFFLINE"] == "1"
    assert checks == {"check": "passed"}
    assert "check output" in (job_dir / "gate.log").read_text()
    u = _read(uvx)
    assert u["argv"] == ["--offline", f"ruff@{RUFF}", "--version"] and u["cwd"] == str(wt)
    assert u["env"]["UV_OFFLINE"] == "1" and u["env"]["HOME"] == str(job_dir / "gate_home-1")


def test_check_runs_with_a_temp_home_and_nova_home(gate_setup):
    ctx, wt, job_dir, (check, _) = gate_setup()
    (job_dir / "gate_home-1").mkdir()
    (job_dir / "gate_home-1" / "left-over").write_text("from the worker's own run\n")
    _run(ctx, wt, job_dir)
    rec = _read(check)
    home = job_dir / "gate_home-1"
    assert rec["home"] == str(home) and rec["env"]["NOVA_HOME"] == str(home / ".nova")
    assert rec["home_files"] == [".nova"] and rec["nova_files"] == []
    assert rec["hermes"] == str(home / ".local" / "bin" / "hermes") and not rec["hermes_exists"]


def test_each_attempt_has_its_own_temp_home(gate_setup):
    ctx, wt, job_dir, (check, _) = gate_setup()
    first = job_dir / "gate_home-1"
    first.mkdir()
    (first / "orphan.txt").write_text("an earlier attempt's worker may still be writing here\n")
    _run(ctx, wt, job_dir, attempt=2)
    assert _read(check)["home"] == str(job_dir / "gate_home-2")
    assert (first / "orphan.txt").exists()


@pytest.mark.parametrize(
    "set_vars,want",
    [
        ({"UV_CACHE_DIR": "/c/uv-here", "XDG_CACHE_HOME": "/x"}, "/c/uv-here"),
        ({"XDG_CACHE_HOME": "/x"}, "/x/uv"),
        ({}, "/h/.cache/uv"),
    ],
)
def test_uv_cache_is_the_real_one(gate_setup, monkeypatch, set_vars, want):
    ctx, _, job_dir, _ = gate_setup()
    for k in ("UV_CACHE_DIR", "XDG_CACHE_HOME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", "/h")
    for k, v in set_vars.items():
        monkeypatch.setenv(k, v)
    env = GE.check_env(ctx, GE.gate_home(job_dir, 1), GE.standins(ctx.data_dir))
    assert env["UV_CACHE_DIR"] == want and "XDG_CACHE_HOME" not in env


@pytest.mark.parametrize("name", ["hermes", "claude"])
def test_standin_hermes_refuses(tmp_path, name):
    d = GE.standins(tmp_path / "data")
    assert d == tmp_path / "data" / "standins"
    p = d / name
    assert p.stat().st_mode & 0o777 == 0o755
    assert p.read_text() == (
        f'#!/bin/sh\necho "{name} is not available inside the self-improvement gate" >&2\nexit 1\n'
    )
    r = subprocess.run(
        [str(p), "chat"], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}
    )
    assert (r.returncode, r.stdout, r.stderr) == (
        1,
        "",
        f"{name} is not available inside the self-improvement gate\n",
    )


PLANTED = (
    "NOVA_PLUGIN_X_TOKEN",
    "HA_TOKEN",  # a manifest secret (home_assistant)
    "SPEAKRAIL_HOME",
    "XDG_CONFIG_HOME",
    "NOVA_SOMETHING",
    # every name of core's Hermes drop list (the moved _venv_env test's)
    "HERMES_SESSION_ID",
    "HERMES_UI_X",
    "HERMES_RPC_X",
    "HERMES_CRON_X",
    "HERMES_KERNEL",
    "HERMES_DELEGATED",
    "_HERMES_Q",
    "AI_AGENT",
    "HERMES_AGENT",
)


def test_check_env_is_scrubbed(gate_setup, monkeypatch):
    ctx, _, job_dir, _ = gate_setup()
    for k in (*PLANTED, *core_secret_names()):
        monkeypatch.setenv(k, "fake-marker")
    env = GE.check_env(ctx, GE.gate_home(job_dir, 1), GE.standins(ctx.data_dir))
    # names only, so a failure never prints an environment
    assert [k for k in env if k in PLANTED or k in core_secret_names()] == []
    ours = sorted(k for k in env if k.startswith(("NOVA_", "SPEAKRAIL_", "XDG_", "HERMES_")))
    assert ours == ["NOVA_HOME", "SPEAKRAIL_TOKENIZER_DIR"]  # the two the gate sets itself


def test_check_failure_reason_is_fixed(gate_setup):
    ctx, wt, job_dir, _ = gate_setup(rc=3)
    checks = {}
    assert _run(ctx, wt, job_dir, checks) == ("failed", "the full check failed")
    assert checks == {"check": "failed (exit 3)"}


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_check_timeout_kills_and_says_so(gate_setup):
    ctx, wt, job_dir, (check, _) = gate_setup(sleep=60, child=True, limit=1.0)
    checks = {}
    t0 = time.monotonic()
    assert _run(ctx, wt, job_dir, checks) == ("failed", "the full check ran past its time limit")
    assert time.monotonic() - t0 < 30 and checks == {"check": "timed out"}
    assert _gone(_read(check)["child"])  # the whole process group, not only the check


def test_a_cancelled_check_is_killed_with_its_group(gate_setup):
    """the server stopping mid-gate cancels the run: nothing of the check may outlive it"""
    ctx, wt, job_dir, (check, _) = gate_setup(sleep=60, child=True)

    async def cancel_once_started():
        t = asyncio.ensure_future(G.run_check(ctx, str(wt), job_dir, attempt=1))
        while not check.exists():
            await asyncio.sleep(0.05)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t

    asyncio.run(asyncio.wait_for(cancel_once_started(), 30))
    rec = _read(check)
    assert _gone(rec["pid"]) and _gone(rec["child"])


def test_ruff_cache_miss_is_named(gate_setup):
    ctx, wt, job_dir, (check, _) = gate_setup(uvx_rc=1)
    checks = {}
    assert _run(ctx, wt, job_dir, checks) == ("failed", "ruff is not in uv's cache")
    assert _read(check) is None and checks == {"check": "not run: ruff is not in uv's cache"}


def test_no_ruff_version_line_means_no_ruff_probe(gate_setup):
    ctx, wt, job_dir, (check, uvx) = gate_setup(uvx_rc=1, ruff_line=False)
    assert _run(ctx, wt, job_dir) == ("passed", "")
    assert _read(uvx) is None and _read(check) is not None


# ---------------------------------------------------------------- the gate around it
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


@pytest.fixture
def fix(tmp_path, app, monkeypatch):
    """a checkout on live, a job's worktree on fix/x, the fake check as the service's command"""
    r = app.core.repo_root  # the app fixture's checkout: already a repo on `live`
    (r / "a.py").write_text("x = 1\n")
    _sh("git", "add", "-A", cwd=r)
    _sh("git", "commit", "-qm", "base", cwd=r)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=r, capture_output=True, text=True
    ).stdout.strip()
    wt = tmp_path / "wt" / "nova-fix-x-1"
    wt.parent.mkdir()
    _sh("git", "worktree", "add", "-q", "-b", "fix/x", str(wt), base, cwd=r)

    def use(rc=0):
        check = _script(tmp_path / "fake_check", tmp_path / "check.json", rc=rc)
        server = FakeContext.for_plugin(
            FOLDER, config={"check_command": [str(check)]}, data_dir=app.data_dir, core=app.core
        )
        monkeypatch.setattr(SV.current(), "ctx", server)  # the server context the gate runs from
        return wt, base, tmp_path / "check.json"

    return use


def _gate(wt, base, attempt=1):
    job = {"id": "x", "base": base, "branch": "fix/x", "attempt": attempt}
    return asyncio.run(G.gate(job, str(wt)))


@pytest.mark.parametrize(
    "rc,status,reason,check",
    [(0, "ready", None, "passed"), (2, "failed", "the full check failed", "failed (exit 2)")],
)
def test_a_code_fix_is_ready_only_when_the_check_passes(fix, rc, status, reason, check):
    wt, base, _ = fix(rc)
    (wt / "a.py").write_text("x = 2\n")
    _sh("git", "commit", "-qam", "fix", cwd=wt)
    res = _gate(wt, base)
    assert (res["status"], res.get("reason"), res["checks"]["check"]) == (status, reason, check)


def test_the_gate_checks_in_the_attempts_own_home(fix):
    wt, base, record = fix()
    (wt / "a.py").write_text("x = 2\n")
    _sh("git", "commit", "-qam", "fix", cwd=wt)
    _gate(wt, base, attempt=2)
    assert _read(record)["home"] == str(Path(G.jdir("x")) / "gate_home-2")


def test_persona_only_job_skips_the_check(fix, tmp_path, monkeypatch):
    wt, base, record = fix()
    live = tmp_path / "live-persona"
    live.mkdir()
    (live / "nova.md").write_text("You are dryly sarcastic.\n")
    monkeypatch.setattr(SV.current(), "persona_dir", str(live))
    (wt / ".persona").mkdir()
    (wt / ".persona" / "nova.md").write_text("You are warm.\n")
    res = _gate(wt, base)
    assert res["status"] == "ready" and res["checks"]["check"] == "skipped (persona-only job)"
    assert not record.exists()

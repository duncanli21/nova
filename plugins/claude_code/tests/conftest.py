"""Shared by the claude_code tests: a fake `claude` (a script in a temp folder) that records how it
was started and answers as `claude -p --output-format json` does, so nothing here ever runs the
real one; and the plugin loaded with it, its provider and the jobs core would give it."""

import contextlib
import json
import os
import signal
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
# A held run waits this long at most, so a failed test never leaves it running for long.
HOLD_S = 30

# Each run notes what it was given (argv, stdin, its environment's names and the values of the
# ones the test names, pid, process group, working folder, standard input), then does what the
# test queued for that run: print and exit, or hold with a `sleep` in its group until killed.
SCRIPT = """#!{python} -I
import json, os, signal, subprocess, sys, time
here = {here!r}
# what a run may leave behind in its group when it answers and exits (run(leave=...))
D = subprocess.DEVNULL
LEFT_BEHIND = {{"holds-stdout": {{"stderr": D}}, "holds-stderr": {{"stdout": D}},
               "ignores-sigterm": {{"stdout": D, "stderr": D, "ignores": True}},
               "escapes": {{"start_new_session": True}}}}
# it says it is ready only once SIGTERM is ignored, so the signal cannot come before that
IGNORES_SIGTERM = ("import pathlib, signal, sys, time; "
                   "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                   "pathlib.Path(sys.argv[1]).touch(); time.sleep(60)")
def on_term(*_):
    open(os.path.join(here, "term-%d" % os.getpid()), "w").close()
    signal.signal(signal.SIGTERM, signal.SIG_DFL); os.kill(os.getpid(), signal.SIGTERM)
signal.signal(signal.SIGTERM, on_term)
spec = json.load(open(os.path.join(here, "spec.json")))
with open(os.path.join(here, "runs.jsonl"), "a+") as f:
    f.seek(0); n = len(f.read().splitlines())
run = spec["runs"][min(n, len(spec["runs"]) - 1)]
kid = subprocess.Popen(["sleep", str(spec["hold_s"])]) if run["hold"] else None
left = LEFT_BEHIND.get(run.get("leave"))
if left:
    ready = os.path.join(here, "ready-%d" % os.getpid())
    argv = [sys.executable, "-c", IGNORES_SIGTERM, ready] if left.get("ignores") else [
        "sleep", str(spec["hold_s"])]
    kid = subprocess.Popen(argv, **{{k: v for k, v in left.items() if k != "ignores"}})
    while left.get("ignores") and not os.path.exists(ready):
        time.sleep(0.01)
fd0 = os.readlink("/proc/self/fd/0")
rec = {{"argv": sys.argv, "stdin": sys.stdin.read(), "env": sorted(os.environ),
       "values": {{k: os.environ.get(k) for k in spec["show"]}}, "pid": os.getpid(),
       "pgid": os.getpgid(0), "cwd": os.getcwd(), "kid": kid.pid if kid else None, "fd0": fd0}}
with open(os.path.join(here, "runs.jsonl"), "a") as f:
    f.write(json.dumps(rec) + "\\n")
if run["hold"]:
    time.sleep(spec["hold_s"])
sys.stdout.write(run["stdout"]); sys.stderr.write(run["stderr"])
sys.exit(run["exit"])
"""


def answer(text, session_id="s-test", is_error=False):
    """the stdout of `claude -p --output-format json`: every message as a list, the result last"""
    return json.dumps(
        [
            {"type": "system", "subtype": "init"},
            {
                "type": "result",
                "is_error": is_error,
                "result": text,
                "session_id": session_id,
                "num_turns": 2,
            },
        ]
    )


def run(stdout="", stderr="", exit=0, hold=False, leave=None):
    """what one run of the fake does; `leave` names what it leaves running in its group, or
    (`escapes`) outside it holding both pipes (the script's LEFT_BEHIND)"""
    return {"stdout": stdout, "stderr": stderr, "exit": exit, "hold": hold, "leave": leave}


def alive(pid):
    """the process exists and is not a zombie"""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state != "Z"


async def gone(*pids, within_s=3.0):
    """every pid has ended within `within_s` (the loop runs meanwhile, so asyncio reaps its own)"""
    import asyncio

    deadline = time.monotonic() + within_s
    while any(alive(p) for p in pids if p) and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    return not any(alive(p) for p in pids if p)


class Fake:
    """the fake `claude` in its own folder; runs[i] is what run i does (the last one repeats)"""

    def __init__(self, folder, runs, show):
        folder.mkdir()
        self.folder, self.bin = folder, folder / "claude"
        spec = {"runs": list(runs) or [run(stdout=answer("Done."))], "show": list(show)}
        (folder / "spec.json").write_text(json.dumps({**spec, "hold_s": HOLD_S}))
        self.bin.write_text(SCRIPT.format(python=sys.executable, here=str(folder)))
        self.bin.chmod(0o755)

    def runs(self):
        f = self.folder / "runs.jsonl"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def ran(self, n):
        """the runs, after checking that this fake (never anything else) ran exactly n times"""
        runs = self.runs()
        assert [r["argv"][0] for r in runs] == [str(self.bin)] * n
        return runs

    def terminated(self, pid):
        """the run got SIGTERM (a SIGKILL leaves no note)"""
        return (self.folder / f"term-{pid}").exists()

    def kill_leftovers(self):
        for r in self.runs():
            for pid in (r["pid"], r["kid"]):
                if pid and alive(pid):
                    with contextlib.suppress(OSError):
                        os.kill(pid, signal.SIGKILL)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """a home folder of the test's own: the agent's default working folder"""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    return folder


@pytest.fixture
def cli():
    """the helpers above, for the test modules (plugin tests are not a package)"""
    return SimpleNamespace(answer=answer, run=run, gone=gone, alive=alive, FOLDER=FOLDER, Fake=Fake)


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    """fake_claude(*runs, show=()) -> the fake, first on PATH"""
    made = []

    def make(*runs, show=()):
        made.append(Fake(tmp_path / f"bin{len(made)}", runs, show))
        monkeypatch.setenv("PATH", f"{made[-1].folder}{os.pathsep}{os.environ.get('PATH', '')}")
        return made[-1]

    yield make
    for fake in made:
        fake.kill_leftovers()


@pytest.fixture
def agent(tmp_path):
    """agent(**config) -> the loaded plugin's agent provider, its context (data folder under
    tmp_path, asked in session-7) and `jobs(*tasks)`: the jobs core would give it"""

    def make(**config):
        data = tmp_path / "data"
        plugin = load_plugin(FOLDER, config=config, data_dir=data)
        ctx = FakeContext.for_plugin(FOLDER, config=config, data_dir=data, session_id="session-7")
        provider = plugin.providers["agent"](ctx)
        return SimpleNamespace(provider=provider, ctx=ctx, data=data, jobs=ctx.agent_jobs)

    return make

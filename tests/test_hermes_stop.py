"""A tracked Hermes hand-off on core's task registry, stopped by `cancel_task` or by the server's
stop: Hermes' gateway is asked to stop the turn (plugins/hermes/stop.py) without changing what
the model hears and within the stop's own margin. The `hermes` and the Python that would run
stop_helper.py are fake scripts named by the plugin's settings; neither Hermes nor its gateway is
ever reached. The plugin's own tests (plugins/hermes/tests/test_stop_on_cancel.py) pin when the
stop is asked for."""

import asyncio
import contextlib
import json
import os
import signal
import sys
import time
from pathlib import Path

import pytest
from speakrail.harness import handoff_jobs
from speakrail.plugin_api.testing import FakeContext, load_plugin
from speakrail.plugins import TaskRegistry
from speakrail.plugins.tasks import TASK_MARGIN_S

HERMES = Path(__file__).resolve().parents[1] / "plugins" / "hermes"
SID = "20261126_101500_abcd"
ROOT = "/opt/hermes-agent"  # Hermes' install folder, as `hermes_root` names it; never read
# How long the fake Python takes to answer: long enough that `cancel_task` has answered first.
HELPER_TAKES_S = 2.0
# A bound for what must happen soon; never a margin between two things.
SOON_S = 10.0

# The fake `hermes`: shows on stdout that it started, names SID on stderr, holds until killed.
FAKE_HERMES = """#!{python}
import json, os, sys, time
sys.stdin.read()
with open({pids!r}, "a") as f:
    f.write("%d %d\\n" % (os.getpid(), os.getpgid(0)))
print(json.dumps({{"type": "system", "subtype": "init"}}), flush=True)
sys.stderr.write("Session: {sid}\\n")
sys.stderr.flush()
time.sleep(60)
"""
# The fake Python: notes its argv, waits HELPER_TAKES_S, then says the turn was interrupted.
FAKE_PYTHON = """#!{python}
import json, os, sys, time
with open({pids!r}, "a") as f:
    f.write("%d %d\\n" % (os.getpid(), os.getpgid(0)))
with open({runs!r}, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
time.sleep({takes})
print(json.dumps({{"stopped": True, "reason": "interrupted"}}), flush=True)
"""


def running_in(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return None if fields[0] == "Z" else int(fields[2])


@pytest.fixture
def handoff(tmp_path):
    """a tracked hand-off started on a registry; `.runs()` the helper's argvs, `.record()` the
    run's log record, `.results` what the registry delivered"""
    pids, runs = tmp_path / "pids", tmp_path / "runs.jsonl"
    scripts = {
        "hermes": FAKE_HERMES.format(python=sys.executable, pids=str(pids), sid=SID),
        "python3": FAKE_PYTHON.format(
            python=sys.executable, pids=str(pids), runs=str(runs), takes=HELPER_TAKES_S
        ),
    }
    for name, text in scripts.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    entry = {
        "command": str(tmp_path / "hermes"),
        "agent": True,
        "helper_python": str(tmp_path / "python3"),
        "hermes_root": ROOT,
        "agent_cwd": str(tmp_path),  # the test run's `~` may not exist
    }
    data = tmp_path / "data"
    plugin = load_plugin(HERMES, config=entry, data_dir=data)
    runner = plugin.providers["agent"](FakeContext.for_plugin(HERMES, config=entry, data_dir=data))
    registry = TaskRegistry()
    h = type("Handoff", (), {})()
    h.registry, h.results = registry, {}
    registry.attach("test", lambda tool, tid, result, elapsed_s: h.results.__setitem__(tid, result))

    def start():
        return handoff_jobs.start_job(
            registry,
            runner,
            task="check the disk",
            context="",
            conversation="",
            tool="claude_code",
            session_id="session",
            session_key="test",
            conversation_key="test#0",
            asker_private=False,
        )

    h.start = start
    h.runs = lambda: [json.loads(x) for x in runs.read_text().splitlines()] if runs.exists() else []
    log = data / "claude_tasks.jsonl"
    h.record = lambda: json.loads(log.read_text().splitlines()[-1]) if log.exists() else None
    yield h
    for line in pids.read_text().splitlines() if pids.exists() else []:
        pid, group = map(int, line.split())
        if running_in(pid) == group:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


async def eventually(cond, timeout=SOON_S):
    t0 = time.monotonic()
    while not cond():
        if time.monotonic() - t0 > timeout:
            return False
        await asyncio.sleep(0.02)
    return True


def named(h, tid):
    return any(r["task_id"] == tid and r["session"] == SID for r in h.registry.running())


def test_cancel_task_answers_as_before_and_the_model_hears_nothing_of_the_stop(handoff):
    h = handoff

    async def go():
        tid = h.start()
        assert await eventually(lambda: named(h, tid))
        assert h.registry.cancel("test", tid) == {"ok": True}
        assert h.runs() == []  # answered before the helper even started
        assert await eventually(lambda: h.record() is not None, SOON_S + HELPER_TAKES_S)
        await asyncio.sleep(0.2)  # anything the registry would deliver late
        status = h.registry.status("test", tid)["tasks"][0]
        return tid, status

    tid, status = asyncio.run(go())
    assert h.runs() == [["-I", str(HERMES / "stop_helper.py"), "--root", ROOT, SID]]
    assert (h.record()["cancelled"], h.record()["stop"]) == (True, "interrupted")
    assert h.results == {}
    assert (status["task_id"], status["status"]) == (tid, "cancelled")


def test_the_servers_stop_waits_for_the_stop_within_its_margin(handoff):
    h = handoff

    async def go():
        tid = h.start()
        assert await eventually(lambda: named(h, tid))
        t0 = time.monotonic()
        await h.registry.stop()
        return time.monotonic() - t0

    took = asyncio.run(go())
    assert h.runs() == [["-I", str(HERMES / "stop_helper.py"), "--root", ROOT, SID]]
    assert h.record()["stop"] == "interrupted"  # logged before the stop returned
    assert HELPER_TAKES_S <= took < TASK_MARGIN_S

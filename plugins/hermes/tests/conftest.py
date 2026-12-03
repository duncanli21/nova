"""Shared by the hermes tests: a fake `hermes` executable (a script in a temp folder) that records
how it was started, so nothing here ever runs the real one."""

import contextlib
import json
import os
import signal
import stat
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api.testing import FakeContext, core_secret_names, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
# How long the escaping descendant lives: far longer than any bound the tests allow `ask`.
ESCAPER_LIFE_S = 20
PROMPT = "Summarise: the tea was cold and the user said so."

# Every fake first writes what it was given next to itself, then does what the test asked.
SCRIPT = """#!{python}
import json, os, sys
from pathlib import Path

here = Path(__file__).resolve().parent
stdin = sys.stdin.read()
record = {{"argv": sys.argv[1:], "stdin": stdin, "env": dict(os.environ), "pid": os.getpid(),
          "pgid": os.getpgid(0)}}
(here / "record.json").write_text(json.dumps(record))
{body}
"""
# The same, for the fake that must act before its prompt is fed: one a cancel during the spawn has
# to end although nothing has written to its input yet.
SCRIPT_EAGER = SCRIPT.replace("stdin = sys.stdin.read()", 'stdin = ""')

# What a fake does after recording.
BODIES = SimpleNamespace(
    answers=lambda text: (
        f"print(json.dumps({{'type': 'result', 'exit_code': 0, 'text': {text!r}}}))"
    ),
    exit_one="sys.exit(1)",
    empty="print(json.dumps({'type': 'result', 'exit_code': 0, 'text': ''}))",
    nothing="pass",
    # A child of the child in the same group that holds stdout: a plain kill of the child leaves
    # it running, and only killing the whole process group removes both.
    hangs=(
        "import subprocess, time\n"
        "record['grandchild'] = subprocess.Popen(['sleep', '60']).pid\n"
        "(here / 'record.json').write_text(json.dumps(record))\n"
        "time.sleep(60)\n"
    ),
    # A descendant that left the group and holds stdout for ESCAPER_LIFE_S: no group kill hits it.
    escapes=(
        "import subprocess, time\n"
        "record['escaper'] = subprocess.Popen(\n"
        f"    ['sleep', '{ESCAPER_LIFE_S}'], start_new_session=True).pid\n"
        "(here / 'record.json').write_text(json.dumps(record))\n"
        "time.sleep(60)\n"
    ),
    # The same descendant, but the child itself ends at once: only the descendant holds stdout.
    escapes_and_ends=(
        "import subprocess\n"
        "record['escaper'] = subprocess.Popen(\n"
        f"    ['sleep', '{ESCAPER_LIFE_S}'], start_new_session=True).pid\n"
        "(here / 'record.json').write_text(json.dumps(record))\n"
    ),
)
# A program the child leaves behind in its group when it answers and exits: what it keeps open.
LEFT_BEHIND = {
    "holds-stdout": "['sleep', '60'], stderr=subprocess.DEVNULL",
    "holds-stderr": "['sleep', '60'], stdout=subprocess.DEVNULL",
    # it says it is ready only once SIGTERM is ignored, so the signal cannot come before that
    "ignores-sigterm": (
        "[sys.executable, '-c', 'import pathlib, signal, sys, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); pathlib.Path(sys.argv[1]).touch(); "
        "time.sleep(60)', str(here / 'ready')], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL"
    ),
}


def leaves(kid: str, stdout: str) -> str:
    """a body that starts `kid` of LEFT_BEHIND in its group ("nothing": none), writes `stdout`
    and exits at once"""
    body = "import subprocess, time\n"
    if kid != "nothing":
        body += (
            f"record['kid'] = subprocess.Popen({LEFT_BEHIND[kid]}).pid\n"
            "(here / 'record.json').write_text(json.dumps(record))\n"
        )
    if kid == "ignores-sigterm":
        body += "while not (here / 'ready').exists():\n    time.sleep(0.01)\n"
    return body + f"sys.stdout.write({stdout!r}); sys.stdout.flush()\n"


BODIES.leaves = leaves


def end_leftovers(record: dict) -> None:
    """teardown: what a failed test left running (a run's own pid, and those it noted), each only
    while it is still in the group it was started in, so a reused pid is never hit"""
    for key in ("pid", "kid", "grandchild", "escaper"):
        pid = record.get(key)
        group = pid if key == "escaper" else record.get("pgid")
        if isinstance(pid, int) and _running_in(pid) == group:
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)


def _running_in(pid: int) -> int | None:
    """the process group of a running (not zombie) pid, else None"""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return None if fields[0] == "Z" else int(fields[2])


@pytest.fixture
def consts():
    return SimpleNamespace(FOLDER=FOLDER, PROMPT=PROMPT)


@pytest.fixture
def body():
    return BODIES


@pytest.fixture
def fake_hermes(tmp_path):
    """make(body, name="hermes", eager=False) -> the script's path; `make.record()` reads what it
    recorded. `eager` starts what the body says before its prompt is fed."""
    folder = tmp_path / "bin"
    folder.mkdir()

    def make(script_body, name="hermes", eager=False):
        path = folder / name
        script = SCRIPT_EAGER if eager else SCRIPT
        path.write_text(script.format(python=sys.executable, body=script_body), encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        return path

    make.folder = folder
    make.record = lambda: json.loads((folder / "record.json").read_text())
    yield make
    with contextlib.suppress(OSError, ValueError):
        end_leftovers(make.record())


@pytest.fixture
def helper(fake_hermes):
    """make(body, **config) -> the loaded plugin, its helper (running the fake) and `record()`"""

    def make(script_body, **config):
        script = fake_hermes(script_body)
        config = {"command": str(script), **config}
        plugin = load_plugin(FOLDER, config=config)
        ctx = FakeContext.for_plugin(FOLDER, config=config)
        provided = plugin.providers["helper"](ctx)
        return SimpleNamespace(
            plugin=plugin, ctx=ctx, provided=provided, ask=provided.ask, record=fake_hermes.record
        )

    return make


def hermes_stream(text, session_id="h-1", exit_code=0, texts=None, **extra):
    """The stdout of `hermes chat --format stream-json`: an init event, the streamed text events,
    then the result envelope (the shape of hermes_cli/stream_json.py; texts=None streams the
    final text as one event)."""
    init = {"type": "system", "subtype": "init", "model": "", "session_id": session_id}
    streamed = [text] if texts is None and text else texts or []
    events = [init, *({"type": "text", "text": x} for x in streamed)]
    tokens = {"input": 120, "output": 30, "total": 150, "cache_read": 0, "cache_write": 0}
    result = {"type": "result", "session_id": session_id, "exit_code": exit_code, "text": text}
    events.append({**result, "tokens": tokens, "duration_ms": 1234, **extra})
    return "".join(json.dumps(e) + "\n" for e in events)


def hermes_child_drops() -> dict[str, str]:
    """One variable of each kind a Hermes child's environment loses, by kind: Hermes' own on top
    of what every child loses (NOVA_PLUGIN_*, each manifest's secrets, the moved variables, core's
    secrets). Set each to a marker and compare names only, never a value."""
    drops = {
        "HERMES_SESSION_ prefix": "HERMES_SESSION_ID",
        "HERMES_UI_ prefix": "HERMES_UI_PORT",
        "HERMES_RPC_ prefix": "HERMES_RPC_SOCKET",
        "HERMES_CRON_ prefix": "HERMES_CRON_JOB",
        "HERMES_KERNEL prefix": "HERMES_KERNEL_ID",
        "HERMES_DELEGATED prefix": "HERMES_DELEGATED",
        "_HERMES_ prefix": "_HERMES_INTERNAL",
        "AI_AGENT key": "AI_AGENT",
        "HERMES_AGENT key": "HERMES_AGENT",
        "NOVA_PLUGIN_ prefix": "NOVA_PLUGIN_DEMO_TOKEN",
        "moved variable": "HA_URL",
        "manifest secret": "DEMO_HANDOFF_SECRET",
    }
    return drops | {f"core secret {name}": name for name in core_secret_names()}

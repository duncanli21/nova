"""Nova: stopping the Hermes turn of a cancelled tracked hand-off, best effort. Killing the
`hermes chat` client does not stop a turn Hermes' gateway has accepted, so stop_helper.py, run
with Hermes' own Python on Hermes' install folder (`runner` finds both), asks the gateway to
(`stop_turn`)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from speakrail.plugin_api.runs import kill_group, start_child

log = logging.getLogger(__name__)

HELPER = Path(__file__).resolve().with_name("stop_helper.py")
ROOT_FLAG = "--root"
# The program that is Hermes' Python, on a shebang or a wrapper's exec line: an absolute path to
# a python executable.
PYTHON_NAME = re.compile(r"python(\d+(\.\d+)?)?")
# The shebang of a shell wrapper, as Hermes' own `hermes` command is: its exec line names the
# Python instead.
SHELL_NAME = "sh"
EXEC = b"exec "
# The install folder: what the file's first sys.path.insert(0, '...') puts first on the path.
# Its quotes are written two ways: plain in a python script, and as '"'"' in a /bin/sh wrapper,
# whose bootstrap is itself inside an sh '...' string. A folder with a quote in it matches
# neither (nothing is unescaped), so that insert gives no folder rather than a later one's.
INSERT = re.compile(rb"sys\.path\.insert\(0,")
ROOT = re.compile(rb"""\s*(?:'"'"'([^'\n]+)'"'"'|'([^'\n]+)')\)""")
# How much of the `command` file is read: far past a wrapper's few lines of bootstrap.
HEAD_MAX_BYTES = 16384
OFF = "a cancelled hand-off's Hermes turn is not stopped; set {} to stop it"
NOT_ABSOLUTE = "is not an absolute path"
NOT_ABSOLUTE_ALL = "are not absolute paths"
# Each setting that overrides what the `command` file names, and what a log line calls it.
NAMED = {"helper_python": "Python", "hermes_root": "Hermes install folder"}
# Dropped as Hermes' own wrapper does, for anything the helper's Python starts (`-I` already
# keeps that Python itself from reading them).
PYTHON_VARIABLES = ("PYTHONHOME", "PYTHONPATH")
# The helper's whole run, start to exit; with the group's kill (runs.REAP_S) well inside the 30 s
# the registry's stop waits for a run (tasks.TASK_MARGIN_S), so a server stop still ends in time.
STOP_LIMIT_S = 15
# The helper says one short line; past this it is not its answer.
OUTPUT_MAX_BYTES = 4096
# What the helper may say (its own REASONS, or error:<exception type>), and which of those mean
# no turn is left running.
REASONS = ("interrupted", "no_turn", "not_running", "stale", "refused")
STOPPED = ("interrupted", "no_turn", "not_running", "stale")
ERROR = re.compile(r"error:[A-Za-z_][A-Za-z0-9_]{0,99}")
# Nova's own: the helper did not end within STOP_LIMIT_S, said anything else, or did not start.
TIMED_OUT = "timed_out"
UNREADABLE = "unreadable"
NOT_STARTED = "not_started"
# Why a stop was asked, the one word its log line gives: the run was cancelled, or run_job killed
# it at its budget or for its output's size.
CANCEL, BUDGET, OUTPUT = "cancel", "budget", "output"


class Runner(NamedTuple):
    """what stop_helper.py runs with: Hermes' own Python, and Hermes' install folder, which the
    helper puts first on that Python's path"""

    python: str
    root: str


def _program(line: bytes) -> str:
    """the first word of a line, as a path"""
    words = line.split()
    return os.fsdecode(words[0]) if words else ""


def _is_python(program: str) -> bool:
    return os.path.isabs(program) and PYTHON_NAME.fullmatch(os.path.basename(program)) is not None


def _python(head: bytes) -> str:
    """the Python the file runs: its shebang's, or for a /bin/sh wrapper the program of its first
    line that starts with `exec `; "" for none"""
    lines = head.splitlines()
    program = _program(lines[0][2:]) if lines and lines[0].startswith(b"#!") else ""
    if _is_python(program):
        return program
    if not (os.path.isabs(program) and os.path.basename(program) == SHELL_NAME):
        return ""
    line = next((x for x in lines[1:] if x.startswith(EXEC)), b"")
    program = _program(line[len(EXEC) :])
    return program if _is_python(program) else ""


def _root(head: bytes) -> str:
    """the absolute folder of the file's first sys.path.insert(0, '...'), in either quoting; ""
    for none"""
    call = INSERT.search(head)
    found = ROOT.match(head, call.end()) if call else None
    root = os.fsdecode(found[1] or found[2]) if found else ""
    return root if os.path.isabs(root) else ""


def runner(config: Mapping, command: str, plugin_log: logging.Logger) -> Runner | None:
    """What stop_helper.py runs with: `helper_python` and `hermes_root`, each else read from the
    first HEAD_MAX_BYTES of the `command` file (read, never run): the Python its shebang names
    (or a /bin/sh wrapper's exec line) and the folder it puts first on the path. None, the stop
    off, with `stop_on_cancel` false, a setting that is not an absolute path after `~` is
    expanded, or either missing (logged without the file's name, its lines or a setting's
    value)."""
    if not config["stop_on_cancel"]:
        return None
    found = {key: os.path.expanduser(str(config[key])) for key in NAMED}
    # held to the rule of what the `command` file may name: a bare `python3` would be whatever
    # the PATH gives, a relative folder fail at every cancel
    relative = [key for key, value in found.items() if value and not os.path.isabs(value)]
    if relative:
        named = " and ".join(f"`{key}`" for key in relative)
        what = NOT_ABSOLUTE if len(relative) == 1 else NOT_ABSOLUTE_ALL
        plugin_log.warning("%s %s: %s", named, what, _off(relative))
        return None
    if not all(found.values()):
        try:
            with open(command, "rb") as f:
                head = f.read(HEAD_MAX_BYTES)
        except OSError as e:
            unset = [key for key, value in found.items() if not value]
            plugin_log.warning(
                "the `command` file could not be read (%s): %s", type(e).__name__, _off(unset)
            )
            return None
        found["helper_python"] = found["helper_python"] or _python(head)
        found["hermes_root"] = found["hermes_root"] or _root(head)
    missing = [key for key, value in found.items() if not value]
    if missing:
        what = " and no ".join(NAMED[key] for key in missing)
        plugin_log.warning("the `command` file names no %s: %s", what, _off(missing))
        return None
    return Runner(found["helper_python"], found["hermes_root"])


def _off(keys: list[str]) -> str:
    return OFF.format(" and ".join(f"`{key}`" for key in keys))


def said(out: bytes | None) -> str:
    """The reason in the helper's output when that is exactly its one line, in its one shape and
    with a reason of the fixed set; UNREADABLE for anything else."""
    lines = out.decode("utf-8", "replace").splitlines() if out is not None else []
    if len(lines) != 1:
        return UNREADABLE
    try:
        answer = json.loads(lines[0])
    except ValueError:
        return UNREADABLE
    if not isinstance(answer, dict) or list(answer) != ["stopped", "reason"]:
        return UNREADABLE
    reason = answer["reason"]
    known = isinstance(reason, str) and (reason in REASONS or ERROR.fullmatch(reason))
    if not known or answer["stopped"] is not (reason in STOPPED):
        return UNREADABLE
    return reason


async def _read(pipe) -> bytes | None:
    """the pipe to its end; None past OUTPUT_MAX_BYTES"""
    out = bytearray()
    while chunk := await pipe.read(OUTPUT_MAX_BYTES):
        out += chunk
        if len(out) > OUTPUT_MAX_BYTES:
            return None
    return bytes(out)


async def stop_turn(runner: Runner, session_id: str, *, env: dict, cause: str) -> str:
    """Ask Hermes' gateway, through stop_helper.py run as `runner` says in a process group of its
    own with `env` less PYTHON_VARIABLES, to stop the turn of the session `session_id`: the
    helper's reason, or TIMED_OUT, UNREADABLE or NOT_STARTED, logged by that word and the
    `cause` (CANCEL, BUDGET or OUTPUT) alone. Raises nothing but a cancel; however it ends, the
    helper's whole group is killed."""
    argv = [runner.python, "-I", str(HELPER), ROOT_FLAG, runner.root, session_id]
    env = {k: v for k, v in env.items() if k not in PYTHON_VARIABLES}
    proc = None
    try:
        async with asyncio.timeout(STOP_LIMIT_S):
            proc = await start_child(
                argv,
                env=env,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            out = await _read(proc.stdout)
            await proc.wait()
        reason = said(out)
    except TimeoutError:
        reason = TIMED_OUT
    except OSError:
        reason = NOT_STARTED
    except Exception as e:  # the cancel goes on whatever the stop does
        reason = f"error:{type(e).__name__}"
    finally:
        if proc is not None:
            try:
                await kill_group(proc)
            finally:
                proc.close()
    if reason in STOPPED:
        log.info("a Hermes turn (cause: %s): %s", cause, reason)  # a hand-off's or a code job's
    else:
        log.warning("stop_failed (cause: %s): the turn may go on (%s)", cause, reason)
    return reason

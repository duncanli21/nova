"""`tasks.json`: what the task registry keeps of its tasks across a restart (see tasks.py).

Per task, in this order: `task_id`, `tool`, `label` (what the registry names it by: at most
LABEL_MAX_CHARS of the task's text, white space collapsed), `asked_in` (the asking session's
id), `status` (STATUSES), `started` and `ended` (whole seconds since the epoch; `ended` is null
while it runs), then `agent_session` (the agent's own session for it, where the owner can open
it) once the agent has named one; an agent that keeps no such session never adds it. Never an
answer, an error, a context or a conversation: a held answer lives in
memory only. A task whose asker may not adopt (an API client's, a keyless page's) is never
written: no later session may hear of it, and its label is a guest's words.

The file is rewritten whole whenever an entry changes, through a temp file in its folder and
`os.replace`, so it is always one whole version, and always 0600 (a looser file is made 0600
at the start, and replaced by a new one at the first write); the start also removes the temp
files of a write a crash cut short. No fsync: a power cut may lose the last write. It keeps at
most TASKS_KEEP entries: past that the oldest entry that owes nothing goes first (done, failed,
cancelled, delivered, reported, expired); only when none is left, the oldest running one, and
only when none of those is left, the oldest of the rest (interrupted, undelivered), whose report
is then lost. A file that cannot be read is
set aside as `tasks.json.bad` and the registry starts empty: it holds no money or secret, so
failing open costs only the reports. One that cannot be written is logged once; the registry
goes on in memory.

At the next start, what was `running` is `interrupted`; what was `undelivered` stays so. The
first owner that adopts the tool is given, through its `deliver`, `{task_id, error: STOPPED}`
or `{task_id, error: LOST}`, once: the entry is then `reported`. Nothing is run again. Ids go on
past the file's highest per prefix; after a `.bad` they may repeat, so nothing here or in the
registry takes an id alone as a task's identity over time (held tasks are matched by owner).

Two limits, known and kept. After a crash (no clean stop marked it), a task's `ended` is the
next start's time, so its age (`elapsed_s` of the report, `age_s` of the drawer row) counts the
time the server was down. The drawer's `interrupted` row is kept only in memory, by the session
that was told (`interrupted(owner)`): it is gone when the server restarts, and kept while the
server runs even after that session closes.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from collections.abc import Callable, Collection, Hashable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .task_entry import _Task

log = logging.getLogger(__name__)

# A household's recent hand-offs; enough to report every one a restart stopped.
TASKS_KEEP = 50
STOPPED = "stopped by a restart"
LOST = "finished, but its answer was lost in a restart"
FIELDS = ("task_id", "tool", "label", "asked_in", "status", "started", "ended")
AGENT_SESSION = "agent_session"  # after FIELDS, only once known
STATUSES = frozenset(
    {"running", "done", "failed", "cancelled", "delivered", "interrupted", "undelivered"}
    | {"reported", "expired"}
)
# Told once after a restart, with what it is told.
_TO_REPORT = {"interrupted": STOPPED, "undelivered": LOST}
_SPARED = frozenset({"running", *_TO_REPORT})  # trimmed last: each still owes a report


def _readable(entry) -> bool:
    if not (isinstance(entry, dict) and all(k in entry for k in FIELDS)):
        return False
    if not all(isinstance(entry[k], str) for k in ("task_id", "tool", "label", "asked_in")):
        return False
    # Only a running task has no end yet: every report and drawer row counts from `ended`.
    ended_types = (int, type(None)) if entry["status"] == "running" else (int,)
    times_ok = type(entry["started"]) is int and type(entry["ended"]) in ended_types
    return times_ok and entry["status"] in STATUSES and _split(entry["task_id"]) is not None


def _agent_session(entry: dict) -> dict:
    session = entry.get(AGENT_SESSION)
    return {AGENT_SESSION: session} if isinstance(session, str) else {}


def _split(task_id: str) -> tuple[str, int] | None:
    prefix = task_id.rstrip("0123456789")
    number = task_id[len(prefix) :]
    if not (prefix.isalpha() and number.isdigit()):
        return None
    return prefix, int(number)


class TasksFile:
    """The file at `path`: read once at the start, then rewritten whole."""

    def __init__(self, path):
        self.path = Path(path)
        self._failed = False  # an unwritable file is logged once

    def read(self) -> list[dict]:
        try:
            entries = json.loads(self.path.read_bytes().decode("utf-8"))
        except (FileNotFoundError, NotADirectoryError):  # nothing left: a first start
            return []
        # ValueError: not UTF-8 or not JSON; RecursionError: nested past what the parser follows
        except (OSError, ValueError, RecursionError):
            return self._set_aside()
        if not (isinstance(entries, list) and all(_readable(e) for e in entries)):
            return self._set_aside()
        return [{k: e[k] for k in FIELDS} | _agent_session(e) for e in entries]

    def tidy(self) -> None:
        """At the start: the file 0600 before any write makes it so, and no temp file left of a
        write a crash cut short (they hold labels, and nothing else ever removes them)."""
        for leftover in self.path.parent.glob(f".{self.path.name}.*"):
            try:
                leftover.unlink()
            except OSError as error:
                log.warning("%s could not be removed (%s)", leftover, type(error).__name__)
        try:
            self.path.chmod(0o600)
        except (FileNotFoundError, NotADirectoryError):  # no file: as read() takes it
            pass
        except OSError as error:
            log.warning("%s could not be made 0600 (%s)", self.path, type(error).__name__)

    def _set_aside(self) -> list[dict]:
        bad = self.path.with_name(self.path.name + ".bad")
        try:
            os.replace(self.path, bad)
        except OSError as error:
            log.warning(
                "%s cannot be read nor set aside (%s); no task is carried over",
                self.path,
                type(error).__name__,
            )
        else:
            log.warning(
                "%s cannot be read: set aside as %s; no task is carried over", self.path, bad.name
            )
        return []

    def write(self, entries: list[dict]) -> None:
        temp = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # mkstemp makes the file 0600 for its owner alone, whatever the umask.
            fd, temp = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.")
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(entries, out, indent=1)
            os.replace(temp, self.path)
        except OSError as error:
            if temp is not None:
                Path(temp).unlink(missing_ok=True)
            if not self._failed:
                log.error(
                    "%s could not be written (%s); tasks are kept in memory only",
                    self.path,
                    type(error).__name__,
                )
            self._failed = True


class Keeping:
    """The registry's part that keeps `tasks.json`; `TaskRegistry` sets the state it uses."""

    _tasks: dict[str, _Task]
    _counts: dict[str, int]
    _deliver: dict[Hashable, Callable]
    _adopters: set[Hashable]
    _store: TasksFile | None = None  # none: the registry keeps nothing (as in most tests)

    def keep_in(self, store: TasksFile) -> None:
        """Read what the last life left, then keep this one's tasks in the same file."""
        self._store, self._kept, self._told = store, {}, {}
        store.tidy()
        self._entries = store.read()
        self._past = list(self._entries)  # only these are ever reported
        self._written = json.dumps(self._entries)
        for entry in self._past:
            prefix, number = _split(entry["task_id"])
            self._counts[prefix] = max(self._counts.get(prefix, 0), number)
            if entry["status"] == "running":  # a crash: it ran at the restart, then stopped
                entry["status"], entry["ended"] = "interrupted", int(time.time())
        self._save()

    def _note(self, task: _Task, asked_in: str) -> None:
        if self._store is None or not task.asker_adopts:
            return
        entry: dict = {"task_id": task.task_id, "tool": task.tool, "label": task.label}
        entry |= {"asked_in": asked_in, "status": "running", "started": int(time.time())}
        entry["ended"] = None
        self._entries.append(entry)
        self._kept[task] = entry
        self._save()

    def _save(self) -> None:
        if self._store is None:
            return
        for task, entry in self._kept.items():
            status = self._file_status(task, entry["status"])
            if status != "running" and entry["ended"] is None:
                entry["ended"] = int(time.time())
            entry["status"] = status
            if task.hooks.session is not None:
                entry[AGENT_SESSION] = task.hooks.session
        while len(self._entries) > TASKS_KEEP:
            self._trim()
        text = json.dumps(self._entries)
        if text != self._written:
            self._store.write(self._entries)
            self._written = text

    def _forget(self, task: _Task) -> None:
        """The task leaves the file: nothing of it is reported or listed again."""
        entry = self._kept.pop(task, None) if self._store is not None else None
        if entry is not None:
            self._entries.remove(entry)
            self._save()

    def _file_status(self, task: _Task, was: str) -> str:
        if was == "interrupted":  # marked at the stop, before the cancel that follows
            return was
        if task.status not in ("done", "failed"):
            return task.status  # running, cancelled or expired (also when dropped past the cap)
        if task.held is not None:  # in memory only: a restart loses it
            return "undelivered"
        return "delivered" if task.asker_gone else task.status

    def _trim(self) -> None:
        owing_nothing = [e for e in self._entries if e["status"] not in _SPARED]
        # then a running one: its report is only possible, an interrupted one's is owed
        running = [e for e in self._entries if e["status"] == "running"]
        entry = (owing_nothing or running or self._entries)[0]
        self._entries.remove(entry)
        self._kept = {t: e for t, e in self._kept.items() if e is not entry}

    def _interrupt(self) -> None:
        """At the stop: what still runs is written as interrupted before it is cancelled."""
        if self._store is not None:
            for task, entry in self._kept.items():
                if task.status == "running":
                    entry["status"] = "interrupted"
            self._save()

    def _report(self, owner, tools: Collection[str]) -> None:
        """Tell an owner that adopts these tools of what the last life could not finish."""
        deliver = self._deliver.get(owner)
        if self._store is None or deliver is None or owner not in self._adopters:
            return
        for entry in self._past:
            text = _TO_REPORT.get(entry["status"])
            if text is not None and entry["tool"] in tools:
                self._tell(owner, deliver, entry, text)
        self._save()

    def _tell(self, owner, deliver: Callable, entry: dict, text: str) -> None:
        if entry["status"] == "interrupted":
            self._told.setdefault(owner, []).append(entry)
        entry["status"] = "reported"  # told once, whatever becomes of the telling
        task_id, elapsed_s = entry["task_id"], float(entry["ended"] - entry["started"])
        try:
            deliver(entry["tool"], task_id, {"task_id": task_id, "error": text}, elapsed_s)
        except KeyboardInterrupt:
            raise
        except BaseException as error:  # one owner's fault must not end the caller's work
            log.error("reporting task %s failed with %s", task_id, type(error).__name__)

    def interrupted(self, owner) -> list[dict]:
        """The drawer's rows of what a restart stopped, for the owner that was told of it."""
        told = self._told.get(owner, []) if self._store is not None else []
        return [
            {"task_id": e["task_id"], "kind": e["tool"], "age_s": e["ended"] - e["started"]}
            | {"session": e.get(AGENT_SESSION)}
            for e in told
        ]

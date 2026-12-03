"""How a job's Hermes session is kept: tracked or hidden, its title, and where it can be opened
(the id Hermes names), as `profile` decides it for each kind of job. launch.py starts the run."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping
from typing import NamedTuple

from speakrail.plugin_api.slots import SESSION_REF

log = logging.getLogger(__name__)

# Where Hermes files a session (`--source`): `cli` sessions are listed with the owner's own and
# can be opened; `tool` sessions are hidden from the lists and the pickers.
TRACKED_SOURCE = "cli"
HIDDEN_SOURCE = "tool"
# A session's title: room for the prefix, the start of the task, its id and the minute.
TITLE_MAX_CHARS = 100
# The kinds of job that each have a `session_<kind>` setting, and the words it takes.
SESSION_KINDS = ("handoff", "frontier", "improve", "helper")
SESSION_MODES = ("tracked", "hidden")
# The line Hermes says, before any turn, when the title of a new session is taken.
TITLE_TAKEN = re.compile(r"Title '.*' is already in use by session ")
# Where the owner opens a tracked job's session, shown in the drawer (core fills `{session}`):
# the word `hermes`, never the `command` setting, which may be a path private to this machine.
OPEN_COMMAND = "hermes chat --resume {session}"
# The line Hermes names the session on, on stderr, before the turn.
EARLY_SESSION = re.compile(r"Session: (.*)")
# Hermes' lines naming the session: no part of a failure's detail.
SESSION_LINES = ("Session:", "session_id:")


class Profile(NamedTuple):
    """How one job's Hermes session is kept: where it is filed, its title (None: Hermes names a
    hidden one) and whether the job reads the session's id to show where to open it."""

    source: str
    title: str | None
    capture_id: bool


HIDDEN = Profile(HIDDEN_SOURCE, None, False)


def profile(
    kind: str, *, label, task_id, now, config: Mapping, assistant_name, private=False
) -> Profile:
    """The one place that decides a job's session, from the `session_<kind>` setting: `hidden`
    keeps today's run; `tracked` files it with the owner's sessions under a title made of
    `session_title_prefix` (`{name}` is the assistant's name), the label, the task's id and the
    local minute `now` (seconds since the epoch) falls in. A `private` asker's job (a guest's,
    an API client's) is hidden whatever the setting."""
    if kind not in SESSION_KINDS:
        raise ValueError(f"no session setting for a job of kind {kind!r}")
    if private or config["session_" + kind] != "tracked":
        return HIDDEN
    prefix = str(config["session_title_prefix"]).replace("{name}", assistant_name)
    tail = f" ({task_id}, {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))})"
    room = max(0, TITLE_MAX_CHARS - len(tail))
    head = (prefix + " ".join(label.split()))[:room]  # the label gives way first, then the prefix
    # never a leading `-`: with no prefix, `-c --help me…` would be read as a flag
    return Profile(TRACKED_SOURCE, " ".join(head.split()).lstrip("- ") + tail, True)


def title_taken(stderr: str, chosen: Profile, *, turned: bool) -> bool:
    """A tracked run that Hermes refused because its title was taken, before any turn: its own
    line on stderr, and no result event or text on stdout (`turned`), so a run that did turns
    and failed is never run again."""
    said = any(TITLE_TAKEN.match(line) for line in stderr.splitlines())
    return chosen.title is not None and said and not turned


def hidden_instead(kind: str) -> Profile:
    """The one retry of a job whose title was taken: no turn ran, so it is not a re-run."""
    log.warning("a tracked %s session's title was taken; the job runs once more, hidden", kind)
    return HIDDEN


class SessionWatch:
    """Where a tracked job's session can be opened, told to `found` as soon as Hermes names it:
    the first stderr `Session: <id>` line (fact 6), once stdout shows the run started (Hermes
    names the session of a run it then refuses, a taken title, which prints nothing on stdout),
    then, at the end, the stdout `result` event's id, which wins when the two differ: it is
    Hermes' own end state. A value that is not a SESSION_REF is dropped, and logged once without
    it."""

    def __init__(self, found: Callable[[str], None]):
        self.found = found
        self.early: str | None = None
        self.seen_early = False
        self.started = False
        self.told: str | None = None
        self.dropped = False

    def _tell(self, session_id: str) -> None:
        self.told = session_id
        self.found(session_id)

    def _take(self, value) -> str | None:
        if isinstance(value, str) and SESSION_REF.fullmatch(value):
            return value
        if not self.dropped:
            self.dropped = True
            log.warning("Hermes named a session that is not a session id; it is not shown")
        return None

    def on_line(self, stream: str, line: str) -> None:
        if stream == "stdout":
            self.started = True
        said = EARLY_SESSION.fullmatch(line.rstrip("\r")) if stream == "stderr" else None
        if said is not None and not self.seen_early:
            self.seen_early = True
            self.early = self._take(said.group(1))
        if self.started and self.early is not None and self.told is None:
            self._tell(self.early)

    def end(self, result_id) -> None:
        if result_id in (None, ""):
            return
        final = self._take(result_id)
        if final is None or final == self.told:
            return
        if self.early is not None and final != self.early:
            log.info("the session Hermes named at the start and at the end differed; the end's")
        self._tell(final)


def without_session_lines(stderr: str) -> str:
    """stderr as a failure's detail: without the lines that only name the session."""
    lines = stderr.splitlines(keepends=True)
    return "".join(line for line in lines if not line.startswith(SESSION_LINES))


def session_watch(chosen: Profile, found: Callable[[str], None]) -> SessionWatch | None:
    """A watch for a session `profile` chose to capture the id of; None for any other."""
    return SessionWatch(found) if chosen.capture_id else None


def watched_at_end(watch: SessionWatch | None, stderr: str, result_id, *, started: bool) -> None:
    """A run read only at its end (the frontier's): whether stdout showed it started, its stderr
    lines, then its result id."""
    if watch is not None:
        watch.started = started
        for line in stderr.splitlines():
            watch.on_line("stderr", line)
        watch.end(result_id)

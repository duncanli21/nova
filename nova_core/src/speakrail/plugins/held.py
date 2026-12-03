"""The results the task registry holds for an asker who has gone (see tasks.py).

Whoever opens the page next may be someone else (several people and guests share it), so a held
result is never handed over in full. An owner that adopts the task is told once, through its
own `notify`, that it ended (`HELD_FINISHED` or `HELD_FAILED`), never what it said. The answer
or error comes only when that owner asks `status` for the task by its id, or by a part of its
label that names it alone among the held; the task is then delivered and, like any finished
task, keeps nothing more. A result is held in memory only, at most ORPHAN_KEEP_S and at most
ORPHANS_MAX; past the time the task is listed as expired and is never announced. After a
restart the answer is gone: `tasks.json` knows only that it was undelivered (tasks_store.py).

The notice counts as given when it is handed to `notify` (which only queues it): whatever then
becomes of that session (it closes before speaking it, it is reloaded, reset_chat), no second
notice follows, and the answer is still there to ask for.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import Callable, Hashable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .task_entry import _Task

log = logging.getLogger(__name__)

# Results kept for an asker who has gone: a household's day of hand-offs, never a backlog.
ORPHANS_MAX = 20
# A day: long enough for the household to come back to the page, short enough that an answer
# nobody asked for does not linger in memory.
ORPHAN_KEEP_S = 24 * 3600
# The expiry timer fires this much past ORPHAN_KEEP_S: a loop's timer may fire a clock tick
# early, and a check that found the answer a hair too young would leave it for a day more.
EXPIRY_SLACK_S = 1.0

HELD_FINISHED = (
    'The task "{label}" finished after the chat that asked for it closed. Its answer is kept;'
    " ask for its status to hear it."
)
HELD_FAILED = 'The task "{label}" failed after the chat that asked for it closed.'


class Holding:
    """The registry's part that holds results; `TaskRegistry` sets the state it uses."""

    orphans_max: int
    _clock: Callable[[], float]
    _tasks: dict[str, _Task]
    _finished: deque[_Task]
    _held: deque[_Task]
    _notify: dict[Hashable, Callable]
    _keep: Callable[[_Task], None]  # TaskRegistry's: puts a task among the finished
    _save: Callable[[], None]  # tasks_store.Keeping's: writes what changed to tasks.json

    def _hold(self, task: _Task, result: dict) -> None:
        self._finished.remove(task)  # counted among the held, not the finished
        task.held, task.held_at = result, self._clock()
        self._held.append(task)
        # On time even if nobody asks again: a status or an adopt only expires what they see.
        asyncio.get_running_loop().call_later(ORPHAN_KEEP_S + EXPIRY_SLACK_S, self._expire)
        while len(self._held) > self.orphans_max:
            old = self._held.popleft()
            del self._tasks[old.task_id]
            # tasks.json's part may still hold the task: it keeps the status, not the answer
            old.held, old.status = None, "expired"
            log.warning(
                "task %s: its held result is dropped (more than %d are kept)",
                old.task_id,
                self.orphans_max,
            )
        self._save()
        self._announce(task)  # an adopter that is there hears of it now

    def _announce(self, task: _Task) -> None:
        notify = self._notify.get(task.owner)
        if task.notified or task.held is None or notify is None:
            return
        task.notified = True  # given once handed over, whatever becomes of it
        text = (HELD_FAILED if "error" in task.held else HELD_FINISHED).format(label=task.label)
        try:
            notify(task.tool, task.task_id, {"task_id": task.task_id, "answer": text})
        except KeyboardInterrupt:
            raise
        except BaseException as error:  # one owner's fault must not end the caller's work
            log.error("notifying task %s failed with %s", task.task_id, type(error).__name__)

    def _expire(self) -> None:
        now = self._clock()
        while self._held and now - self._held[0].held_at >= ORPHAN_KEEP_S:
            task = self._held.popleft()
            task.held, task.status = None, "expired"
            self._keep(task)
            log.info("task %s: its held result expired", task.task_id)
            self._save()

    def _asked(self, tasks: list[_Task], text: str) -> list[_Task]:
        """What `status` lists for `text`: the task with that id, else the held tasks whose
        label holds it (case aside)."""
        by_id = [t for t in tasks if t.task_id == text]
        words = text.casefold()
        return by_id or [t for t in tasks if t.held is not None and words in t.label.casefold()]

    def _give(self, task: _Task) -> dict:
        """The held answer or error, asked for: the task is delivered and keeps no more."""
        result, task.held = task.held, None
        self._held.remove(task)
        self._keep(task)
        self._save()
        return {key: value for key, value in result.items() if key in ("answer", "error")}

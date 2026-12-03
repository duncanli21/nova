"""The registry of long background tasks, for the server's lifetime.

Each task belongs to an owner, a live session's key (a key, not an object the registry would
keep alive): `status` and `cancel` see only its tasks. Ids are `<prefix><n>`, counted from 1 per
prefix for the server's life, so a task an owner adopts never shares an id with its own.

`run(hooks)` does the work: `hooks.task_id` is the id, `hooks.show(text)` the drawer's text for
it (one line, never spoken). It returns, or resolves to, the shape `result.usable_answer`
accepts. The owner's `deliver(tool, task_id, result, elapsed_s)` is called in the step that
marks the task done, as the old runners called back; it must only queue the result, since
nothing can bound a sync call, and one that raises is logged by type. `result` is `task_id`,
then the provider's keys in its order, cut; or "failed" for a run that raises (logged by type
only: exception text can hold paths or keys), "timed out" past `limit_s + TASK_MARGIN_S`,
"returned no usable answer" for any other shape. With no owner attached the result is dropped;
a cancelled task delivers nothing.

`status` lists each prefix's tasks together, in prefix order, as the session listed one runner
after the other. `elapsed_s` counts whole seconds while a task runs and holds its time to a
tenth once done or failed; a cancelled task's keeps counting, as before.

`detach(owner)` cancels nothing: it forgets the owner's finished tasks (an expired one leaves
`tasks.json` too) and makes its running ones orphans, which go on. The asker is gone, so an
orphan's result is held, never handed over in full (held.py: the notice, the answer on request,
the limits). `adopt(owner, tools)` gives an owner every orphan of those tools; a running one
becomes its own, and its result is held too.
Only an orphan whose owner was attached with `adopts` (a page with the access key) is adopted;
another's (an API client's, a keyless page's) is never told to anyone: its result is dropped.
At most FINISHED_MAX other finished tasks are kept in all; a finished task keeps neither its run
nor what the run returned, other than a held result. `keep_in` keeps the tasks in `tasks.json`,
so the next life reports what a restart stopped and never runs it again (tasks_store.py).

Call every method on the server's event loop (`start` needs it running); no lock is needed.
`cancel` and `detach` return at once. A run that ignores its cancellation is named at least once,
by its watcher at its deadline or by `stop` (which waits at most the margin), then left untracked.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from collections.abc import Callable, Collection, Hashable

from ..plugin_api.wordings import UNREADABLE
from .bounded import DONE, invoke
from .held import ORPHANS_MAX, Holding
from .result import cut, usable_answer
from .runtime import TIMED_OUT, TOOL_FAILED
from .task_entry import _order, _Task
from .task_hooks import TaskHooks
from .tasks_store import Keeping

log = logging.getLogger(__name__)

# A provider stops at its own limit; this is the time its clean-up may take past that.
TASK_MARGIN_S = 30
# How much of the task's text names it in the log.
LABEL_MAX_CHARS = 60
# Far more than one conversation hands off; bounds a server whose owners never detach.
FINISHED_MAX = 200

NO_ANSWER = {"error": UNREADABLE}
NOT_FOUND = {"error": "not found"}
ALREADY_DONE = {"error": "already done"}


def task_label(text: str) -> str:
    """What names a task: its text as one line of single spaces (where it is read back), then cut
    to LABEL_MAX_CHARS."""
    return cut(" ".join(text.split()), LABEL_MAX_CHARS)


class RegistryStopped(RuntimeError):
    """A start refused because the server's clean-up has stopped the registry."""


class TaskRegistry(Holding, Keeping):
    def __init__(
        self,
        *,
        margin_s: float = TASK_MARGIN_S,
        finished_max: int = FINISHED_MAX,
        orphans_max: int = ORPHANS_MAX,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.margin_s = margin_s
        self.finished_max = finished_max
        self.orphans_max = orphans_max
        self._clock = clock
        self._tasks: dict[str, _Task] = {}
        self._counts: dict[str, int] = {}
        self._deliver: dict[Hashable, Callable] = {}
        self._notify: dict[Hashable, Callable] = {}
        self._adopters: set[Hashable] = set()
        self._finished: deque[_Task] = deque()
        self._held: deque[_Task] = deque()  # the tasks holding a result, oldest first
        # Held strongly until they end, orphans too, so `stop` can wait for them.
        self._watching: dict[asyncio.Task, _Task] = {}
        self._stopped = False

    def start(self, run, *, tool, prefix, label, owner, limit_s, asked_in="") -> str:
        loop = asyncio.get_running_loop()  # before anything is counted
        if self._stopped:
            raise RegistryStopped("the task registry has stopped")
        if not (isinstance(tool, str) and isinstance(label, str) and isinstance(prefix, str)):
            raise TypeError("tool, prefix and label must be text")
        if not prefix.isalpha():  # a digit in it would make two ids alike
            raise ValueError("prefix must be letters only")
        if isinstance(limit_s, bool) or not isinstance(limit_s, int | float):
            raise TypeError("limit_s must be a number")
        if not (math.isfinite(limit_s) and limit_s >= 0):
            raise ValueError("limit_s must be finite and not negative")
        number = self._counts[prefix] = self._counts.get(prefix, 0) + 1
        hooks = TaskHooks(f"{prefix}{number}", self._save)
        work = loop.create_task(invoke(lambda: run(hooks)))
        label = task_label(label)
        task = _Task(owner, prefix, number, tool, label, self._clock(), hooks, work)
        task.asker_adopts = owner in self._adopters
        self._tasks[task.task_id] = task
        watch = loop.create_task(self._watch(task, work, limit_s))
        self._watching[watch] = task
        watch.add_done_callback(self._watching.pop)
        self._note(task, asked_in)
        return task.task_id

    async def _watch(self, task: _Task, work: asyncio.Task, limit_s: float) -> None:
        try:
            done, _ = await asyncio.wait({work}, timeout=limit_s + self.margin_s)
            if task.status != "running":  # cancelled meanwhile: nothing is delivered
                if not done:
                    self._report_stuck(task)
                return
            if done:
                answer = self._checked(task, work)
            else:
                work.cancel()
                log.warning("task %s (%s) passed its limit and margin", task.task_id, task.tool)
                answer = TIMED_OUT
            self._end(task, "failed" if "error" in answer else "done")
            self._hand_over(task, {"task_id": task.task_id, **answer})
            if not done:
                _, late = await asyncio.wait({work}, timeout=self.margin_s)
                if late:
                    self._report_stuck(task)
        except (asyncio.CancelledError, KeyboardInterrupt, SystemExit):
            raise
        except BaseException:  # a run's odd result or exception: logged without its text
            log.error("task %s (%s): watching it failed", task.task_id, task.tool)
        finally:
            if task.status == "running":  # the watch itself failed before it marked the task
                work.cancel()  # nothing would bound it any more
                self._end(task, "failed")
                self._hand_over(task, {"task_id": task.task_id, **TOOL_FAILED})
            task.run = None  # neither what the run returned nor its traceback is kept

    def _checked(self, task: _Task, work: asyncio.Task) -> dict:
        # Cancelled by someone other than the registry (which marks the task first), or ended
        # by a BaseException that `invoke` lets through: a failure, like an exception.
        error = asyncio.CancelledError() if work.cancelled() else work.exception()
        outcome, value = (None, error) if error is not None else work.result()
        if outcome is not DONE:
            log.error("task %s (%s) failed with %s", task.task_id, task.tool, type(value).__name__)
            return TOOL_FAILED
        answer = usable_answer(value)
        if answer is None:
            log.error("task %s (%s) returned no usable answer", task.task_id, task.tool)
            return NO_ANSWER
        return answer

    def _hand_over(self, task: _Task, result: dict) -> None:
        if task.asker_gone and not task.asker_adopts:
            # No one else may hear of it, and its label is the asker's own words.
            self._finished.remove(task)
            del self._tasks[task.task_id]
            log.info("task %s ended after its asker closed; its result is dropped", task.task_id)
            return
        if task.asker_gone:
            self._hold(task, result)
            return
        deliver = self._deliver.get(task.owner)
        if deliver is None:
            log.info("task %s ended with no owner attached; its result is dropped", task.task_id)
            return
        self._call(deliver, task, result)

    def _call(self, deliver: Callable, task: _Task, result: dict) -> None:
        try:
            deliver(task.tool, task.task_id, result, task.elapsed_s)
        except KeyboardInterrupt:
            raise
        except BaseException as error:  # one owner's fault must not end the watch
            log.error("delivering task %s failed with %s", task.task_id, type(error).__name__)

    def _end(self, task: _Task, status: str) -> None:
        task.status = status
        if status != "cancelled":  # as before: a cancelled task's time is never frozen
            task.elapsed_s = round(self._clock() - task.t0, 1)
        self._keep(task)
        self._save()

    def _keep(self, task: _Task) -> None:
        self._finished.append(task)
        while len(self._finished) > self.finished_max:
            old = self._finished.popleft()
            del self._tasks[old.task_id]  # detach drops an owner's from both

    def _cancel(self, task: _Task) -> None:
        self._end(task, "cancelled")
        task.run.cancel()

    def _report_stuck(self, task: _Task) -> None:
        log.error(
            "task %s (%s, %r) did not stop when cancelled; it is left running and the process "
            "will not exit until it ends",
            task.task_id,
            task.tool,
            task.label,
        )

    def _owned(self, owner) -> list[_Task]:
        if owner is None:  # orphans belong to no one
            return []
        return sorted((t for t in self._tasks.values() if t.owner == owner), key=_order)

    def status(self, owner, task_id=None) -> dict:
        """The owner's tasks; asked for one by its id (or by its label, if held), that one, with
        its held answer or error; several held labels match: the whole list."""
        self._expire()
        tasks = asked = self._owned(owner)
        if task_id:
            asked = self._asked(tasks, str(task_id))
            if not asked:
                return dict(NOT_FOUND)
        listed = [self._entry(t) for t in (asked if len(asked) == 1 else tasks)]
        if task_id and len(asked) == 1 and asked[0].held is not None:
            listed[0].update(self._give(asked[0]))
        return {"tasks": listed}

    def _entry(self, t: _Task) -> dict:
        elapsed_s = round(self._clock() - t.t0) if t.elapsed_s is None else t.elapsed_s
        # `session`: where to read what the agent found, always present so the shape is one; ""
        # until an agent with sessions the owner opens names one (never for a private asker's)
        session = "" if t.hooks.session is None else t.hooks.session
        return {
            "task_id": t.task_id,
            "kind": t.tool,
            "status": t.status,
            "elapsed_s": elapsed_s,
            "session": session,
        }

    def cancel(self, owner, task_id) -> dict:
        task = self._tasks.get(str(task_id))
        if task is None or task not in self._owned(owner):
            return dict(NOT_FOUND)
        # A run that has returned is done, as before, even before its watcher has marked it.
        if task.status != "running" or (task.run.done() and not task.run.cancelled()):
            return dict(ALREADY_DONE)
        self._cancel(task)
        return {"ok": True}

    def running(self) -> list[dict]:
        """Every owner's running tasks, orphans too (owner None), for the drawer and the live
        status; age_s unrounded."""
        now = self._clock()
        return [
            {
                "owner": t.owner,
                "task_id": t.task_id,
                "kind": t.tool,
                "detail": t.hooks.detail,
                "age_s": now - t.t0,
                "session": t.hooks.session,
            }
            for t in sorted(self._tasks.values(), key=_order)
            if t.status == "running"
        ]

    def attach(self, owner, deliver: Callable, notify: Callable | None = None, *, adopts=False):
        """`deliver(tool, task_id, result, elapsed_s)` gets its own tasks' results;
        `notify(tool, task_id, notice)` the notice of a held one it adopted (only queue both).
        Only the orphans of an owner that `adopts` may be adopted; the others' are dropped."""
        self._deliver[owner] = deliver
        if notify is not None:
            self._notify[owner] = notify
        if adopts:
            self._adopters.add(owner)
        else:
            self._adopters.discard(owner)

    def detach(self, owner) -> None:
        self._deliver.pop(owner, None)
        self._notify.pop(owner, None)
        self._adopters.discard(owner)
        for task in self._owned(owner):
            if task.status == "running" or task.held is not None:
                task.owner, task.asker_gone = None, True
            else:
                del self._tasks[task.task_id]
            if task.status == "expired":  # its answer is gone: it follows no later session
                self._forget(task)
        self._finished = deque(t for t in self._finished if t.task_id in self._tasks)

    def adopt(self, owner, tools: Collection[str]) -> None:
        """`owner` takes over every orphan of these tools whose asker could adopt, running, held
        or expired, and is told of each held one it has not been told of."""
        self._expire()
        for task in sorted(self._tasks.values(), key=_order):
            if task.owner is None and task.asker_adopts and task.tool in tools:
                task.owner = owner
                self._announce(task)
        self._report(owner, tools)  # and of what the last life could not finish

    async def stop(self) -> None:
        """Cancel every running task, orphans too, and wait for them at most the margin."""
        self._stopped = True
        self._interrupt()
        for task in list(self._tasks.values()):
            if task.status == "running":  # listed first: ending one may forget an old one
                self._cancel(task)
        watching = dict(self._watching)
        if not watching:
            return
        # A watcher that has just ended is still listed until its done callback runs.
        runs = {task.run: task for task in watching.values() if task.run is not None}
        _, late = await asyncio.wait({*watching, *runs}, timeout=self.margin_s)
        for watch in watching:
            watch.cancel()
        for run, task in runs.items():
            if run in late:
                self._report_stuck(task)

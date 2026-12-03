"""One long task as the task registry keeps it (tasks.py), shared with the parts that hold its
result (held.py) and keep it across a restart (tasks_store.py)."""

from __future__ import annotations

import asyncio
from collections.abc import Hashable
from dataclasses import dataclass

from .task_hooks import TaskHooks


@dataclass(eq=False)
class _Task:
    owner: Hashable | None  # None: an orphan, its owner detached
    prefix: str
    number: int
    tool: str
    label: str
    t0: float
    hooks: TaskHooks
    run: asyncio.Task | None  # the provider's work, until its watcher ends
    status: str = "running"
    elapsed_s: float | None = None
    asker_gone: bool = False  # its result is held, not handed over
    # Its asker was attached as one that may adopt; fixed at start, whoever attaches later.
    asker_adopts: bool = False
    held: dict | None = None  # the result, while it is held
    held_at: float = 0.0
    notified: bool = False  # an adopter has been told it ended

    @property
    def task_id(self) -> str:
        return self.hooks.task_id


def _order(task: _Task) -> tuple[str, int]:
    return task.prefix, task.number

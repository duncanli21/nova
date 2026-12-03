"""What a long task's `run` is given by the task registry (see tasks.py)."""

from __future__ import annotations

from collections.abc import Callable

from ..plugin_api.slots import SESSION_REF
from .result import cut

# A drawer row is one short line.
DETAIL_MAX_CHARS = 80


class TaskHooks:
    """What a task's `run` is given. `changed` is called when the session changes (the registry
    keeps it in `tasks.json`)."""

    def __init__(self, task_id: str, changed: Callable[[], None] = lambda: None):
        self.task_id = task_id
        self.detail = ""  # what `show` was last given, as one line
        self.session: str | None = None  # the agent's own session for the task, once known
        self._changed = changed

    def found_session(self, session_id: str) -> None:
        """The agent's session that the task runs in; a later one replaces it. Anything but a
        SESSION_REF is ignored: the model reads it in every status, and `tasks.json` keeps it."""
        if not isinstance(session_id, str) or SESSION_REF.fullmatch(session_id) is None:
            return
        if session_id != self.session:
            self.session = session_id
            self._changed()

    def show(self, text: str) -> None:
        """The drawer row's text for this task; anything but text is ignored."""
        if isinstance(text, str):
            # Read only as far as one line could need, however long the text.
            line = (c if c.isprintable() else " " for c in cut(text, 4 * DETAIL_MAX_CHARS))
            self.detail = cut(" ".join("".join(line).split()), DETAIL_MAX_CHARS)

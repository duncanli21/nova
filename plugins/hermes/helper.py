"""The helper slot's provider (one headless Hermes turn per small background text job), and what
every Hermes job finds when it starts: the program `command` names and its session profile."""

from __future__ import annotations

import itertools
import os
import shutil
import tempfile
import time

from speakrail.plugin_api import SlotUnavailable, child_env

from . import launch, sessions

# One reply, and the tiny `todo` toolset because Hermes rejects an empty one; --ignore-rules keeps
# the user's own Hermes rules out of a job that is only text in, text out.
HELPER_MAX_TURNS = 1
HELPER_TOOLSETS = "todo"
HELPER_EXTRA = ("--ignore-rules",)
HELPER_KIND = "helper"  # its `session_<kind>` setting
# A tracked helper job's title: no task text (a job's text is a conversation), a counted id.
HELPER_LABEL = "background text job"
HELPER_ID_PREFIX = "h"
NOT_FOUND = "the executable named by the `command` setting was not found"


def found(ctx) -> str | None:
    """The program `command` names, as an absolute path: the helper and the agent start in other
    folders, where a relative path names another file. None when it is not found."""
    command = shutil.which(ctx.config["command"])
    return os.path.abspath(command) if command is not None else None


def profiles(ctx, kind: str):
    """`(label, task_id, private=False) -> sessions.Profile` for this kind of job, as
    `sessions.profile` decides it when the job starts."""

    def chosen(label: str, task_id: str, private: bool = False) -> sessions.Profile:
        return sessions.profile(
            kind,
            label=label,
            task_id=task_id,
            now=time.time(),
            config=ctx.config,
            assistant_name=ctx.assistant_name,
            private=private,
        )

    return chosen


class Helper:
    def __init__(self, ctx):
        self.ctx = ctx
        self.command = found(ctx)
        self.profile = profiles(ctx, HELPER_KIND)
        self.jobs = itertools.count(1)  # the ids in a tracked helper session's title

    async def ask(self, prompt: str, limit_s: float) -> str | None:
        config = self.ctx.config
        if self.command is None:
            raise SlotUnavailable(NOT_FOUND)

        def args(session):
            return launch.argv(
                self.command,
                session=session,
                toolsets=HELPER_TOOLSETS,
                max_turns=HELPER_MAX_TURNS,
                model=config["helper_model"],
                provider=config["provider"],
                extra=HELPER_EXTRA,
            )

        session = self.profile(HELPER_LABEL, f"{HELPER_ID_PREFIX}{next(self.jobs)}")
        env = child_env(drop_prefixes=launch.ENV_DROP, drop_keys=launch.ENV_DROP_KEYS)
        cwd = tempfile.gettempdir()
        try:
            # no registry task shows a helper job, so its session is shown nowhere
            places = {"env": env, "cwd": cwd, "found": lambda _: None}
            run = launch.run_session(HELPER_KIND, session, args, prompt, limit_s, **places)
            return (await run).text or None  # an empty answer is no answer to a helper job
        except OSError:
            # The error text names paths: it stays out of the log and the result.
            raise SlotUnavailable("the Hermes process could not be started") from None

"""`ctx.tasks.start_code_job`: a plugin's code job on the agent, from a server-lifetime context.

Core calls the `agent` provider directly, not through the task registry (design 7a A1): the
plugin owns its jobs, so the model's `task_status` and `cancel_task` never see one, and the
provider's whole answer comes back to the plugin, never to the model. The gates are the
plugin's manifest (`agent_purposes = ["code"]`, which the owner enabled) and the context: a
session's `ctx.tasks` refuses (`SessionTasks`). What comes back has one of the fixed shapes of
`plugin_api.AppTasks`.
"""

from __future__ import annotations

import logging
import math
import os

from ..plugin_api import AGENT_TIERS, AgentJob, TaskRefused, slots, wordings
from ..plugin_api.jobs import SERVER_ONLY
from .bounded import DONE, EXPIRED, bounded
from .registry import Loaded, current
from .result import usable_answer

NOT_DECLARED = 'the manifest does not list agent_purposes = ["code"]'
NOT_CODE = "not a code job"
BAD_TIER = "bad job: tier"
BAD_LIMIT = "bad job: limit_s"
BAD_WORKDIR = "bad job: workdir"
NO_AGENT = "no agent"
UNSUPPORTED = {"error": "unsupported"}


class SessionTasks:
    """The code jobs of a session's `ctx.tasks`: none, since a job outlives its session."""

    async def start_code_job(self, job: AgentJob) -> dict:
        raise TaskRefused(SERVER_ONLY)


def _job_problem(job: object) -> str:
    """The refusal of a job that is not a code job core can start, or "". Exact types: a
    subclass's comparisons are the plugin's code (as `slots._limit_problem`)."""
    if not isinstance(job, AgentJob) or type(job.purpose) is not str or job.purpose != "code":
        return NOT_CODE
    if type(job.tier) is not str or job.tier not in AGENT_TIERS:
        return BAD_TIER
    limit_s = job.limit_s
    if type(limit_s) not in (int, float) or not math.isfinite(limit_s):
        return BAD_LIMIT
    if not 0 <= limit_s <= slots.TASK_LIMIT_MAX_S:  # 0: the provider's own limit_s
        return BAD_LIMIT
    workdir = job.workdir
    if type(workdir) is not str or not os.path.isabs(workdir) or not os.path.isdir(workdir):
        return BAD_WORKDIR
    return ""


class CodeJobs:
    """`ctx.tasks` of one plugin's server-lifetime contexts."""

    def __init__(self, loaded: Loaded, log: logging.Logger):
        self._name = loaded.manifest.name
        self._declared = "code" in loaded.manifest.agent_purposes
        self._log = log

    async def start_code_job(self, job: AgentJob) -> dict:
        if not self._declared:
            raise TaskRefused(NOT_DECLARED)
        if refusal := _job_problem(job):
            raise TaskRefused(refusal)
        agent = current().built_slots.get("agent")
        if not isinstance(agent, slots.ReadAgent):
            raise TaskRefused(NO_AGENT)
        if "code" not in agent.purposes:
            return dict(UNSUPPORTED)
        # Imported here: tasks.py imports the runtime, which imports this module.
        from .tasks import TASK_MARGIN_S

        # No key: one plugin may run several code jobs at once. A cancelled caller cancels it.
        outcome, value = await bounded(
            lambda: agent.run(job),
            (job.limit_s or agent.limit_s) + TASK_MARGIN_S,
            self._log,
            "code job",
            self._name,
            None,
        )
        # The plugin's logger names the plugin; the job's own fields are the plugin's values.
        if outcome is EXPIRED:
            self._log.warning("a code job passed its limit and margin")
            return {"error": wordings.TIMEOUT}
        if outcome is not DONE:  # exception text can hold paths or keys: the type only
            self._log.error("a code job failed with %s", type(value).__name__)
            return {"error": wordings.FAILED}
        answer = usable_answer(value, whole=True)
        if answer is None:
            self._log.error("a code job returned no usable answer")
            return {"error": wordings.UNREADABLE}
        return answer

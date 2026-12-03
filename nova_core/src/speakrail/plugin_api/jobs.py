"""The two jobs core hands to the plugin that runs them, and the code jobs a plugin hands to the
agent through core (`AppTasks`)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

# What an agent job is for: an answer to the model's hand-off, or a change to code in `workdir`.
AGENT_PURPOSES = ("answer", "code")
# Which of the provider's models runs a job: its usual one, or its strongest.
AGENT_TIERS = ("default", "strong")
# What a session's `ctx.tasks.start_code_job` refuses with: a code job outlives its session.
SERVER_ONLY = "code jobs start only from the server's context"


@dataclass(frozen=True)
class AgentJob:
    """One hand-off, as core gives it to the agent that runs it.

    The agent sends `prompt` and `instructions` as they are: core built both. It returns
    `{"answer": text}` or `{"error": text}`; core puts `task_id` in front for the model.
    """

    task: str
    context: str
    conversation: str  # the last 30 lines of the conversation, joined by newlines
    prompt: str
    instructions: str
    session_id: str  # the asking session's log folder name ("session" without one)
    session_key: str  # unique per live session
    conversation_key: str  # session_key + "#" + how many times the chat was reset
    label: str  # the start of the task, naming it in logs
    task_id: str  # for the agent's own log
    show: Callable[[str], None]  # the drawer row's text for this job; never spoken
    # The agent's own session for the job, once known: where the owner can open it. Called
    # again with another id, the later one replaces it; one that is not a `slots.SESSION_REF` is
    # ignored. An agent without one never calls it. A job built without a registry to tell (a
    # provider's own tests): the id goes nowhere.
    found_session: Callable[[str], None] = lambda _: None
    # As FrontierJob's: asked by a session that takes over no tasks. Keep nothing of the task
    # where the owner's own work is listed; core gives such a job no found_session. A job built
    # without saying counts as one.
    asker_private: bool = True
    purpose: str = "answer"  # one of AGENT_PURPOSES; core's hand-offs are all "answer"
    tier: str = "default"  # one of AGENT_TIERS
    workdir: str = ""  # the folder a code job works in; "" for the provider's own
    limit_s: float = 0.0  # how long the run may take; 0 for the provider's own limit_s


class AppTasks(Protocol):
    """`ctx.tasks` of a server-lifetime context (a server handler's, a provider's, a panel's or
    an action's): the agent, for the code jobs of a plugin whose manifest lists
    `agent_purposes = ["code"]`. A session's `ctx.tasks` refuses them."""

    async def start_code_job(self, job: AgentJob) -> dict:
        """Run `job` on the `agent` provider and return what it gave, not cut: `{"answer": text}`
        or `{"error": text}` (an answer may carry a text `confidence`), with the provider's
        session named through `job.found_session` as for a hand-off.

        `job` is a code job: `purpose` "code", `tier` one of AGENT_TIERS, `limit_s` a number from 0
        (the provider's own limit) to `slots.TASK_LIMIT_MAX_S`, `workdir` an absolute path of a
        folder that exists. Raises `TaskRefused`, checked in this order: from a session's context
        ("code jobs start only from the server's context"), without the manifest key ('the manifest
        does not list agent_purposes = ["code"]'), "not a code job", "bad job: tier", "bad job:
        limit_s", "bad job: workdir", "no agent". Otherwise the provider runs it, outside the task
        registry: the model's `task_status` and `cancel_task` never see it, and cancelling the
        awaiting task cancels the run. Fixed errors: `{"error": "unsupported"}` when the provider
        does not serve "code" (nothing runs), "failed" when the run raised (logged by its type),
        "timed out" past `limit_s` (the provider's, when 0) and core's margin, "returned no usable
        answer" for any other result. Core does not bound the length of an answer: the provider's
        own cap does.

        Awaited in an action or a handler, the job is cut at that call's time limit: start a long
        one with `ctx.spawn` from a `server_start` handler.
        """
        ...


@dataclass(frozen=True)
class FrontierJob:
    """One ask_frontier question, as core gives it to the model that answers it.

    The model is sent `prompt` as it is: core built it. It returns `{"answer": text}`, with
    `"confidence"` after it when the answer named one, or `{"error": text}`; core puts `task_id`
    in front for the model.
    """

    question: str
    context: str
    depth: str  # "quick", "standard" or "deep": core makes anything else "standard"
    conversation: str  # the last 30 lines of the conversation, joined by newlines
    prompt: str
    session_id: str  # the asking session's log folder name ("session" without one)
    label: str  # the start of the question, naming it in logs
    task_id: str  # for the provider's own log
    show: Callable[[str], None]  # the drawer row's text for this question; never spoken
    found_session: Callable[[str], None] = lambda _: None  # as AgentJob's
    # Asked by a guest: a page without the access key or an API client. Keep nothing of the
    # question where the owner's own work is listed, and name no session of it: core gives such
    # a job no found_session. A job built without saying counts as one.
    asker_private: bool = True

"""The jobs core builds for a hand-off and an ask_frontier question, and the texts
they carry: the prompt, the agent's instructions, the live ask_frontier declaration. Each builder
starts its job on the task registry it is given."""

from __future__ import annotations

import math
import sys

from ..plugin_api import AgentJob, FrontierJob
from ..plugins.tasks import task_label
from .core_tools import FRONTIER_TOOL
from .tools import CAT

# the catalog's ask_frontier description + one sentence: without it the model sent questions
# about the user's own files and projects to the bigger model, which can't see them. It names no
# other tool, so it stays true whatever else is declared.
FRONTIER_SPEC_LIVE = {
    **CAT[FRONTIER_TOOL],
    "description": CAT[FRONTIER_TOOL]["description"].replace(
        " Async:",
        " It can't see the user's computer or files, so it can't check their own projects, "
        "runs or results. Async:",
        1,
    ),
}
assert FRONTIER_SPEC_LIVE["description"] != CAT[FRONTIER_TOOL]["description"]

# What a hand-off agent is told with its task: the user hears only a short spoken summary of
# its final message.
HANDOFF_INSTRUCTIONS = (
    "You were called by a voice assistant on behalf of its user, who is talking to it out loud; "
    "the user will hear a short summary of your final message. Do the task. Make your FINAL "
    "message 1-4 short plain sentences with the outcome: what you did, what you found, anything "
    "the user must decide. No markdown, no code blocks, no lists, no long paths or ids unless "
    "they are the answer. Don't ask questions back unless you cannot go on; if you need a "
    "decision, say so in the final message. Never delete or overwrite the user's data, push "
    "code, spend money, rent machines or stop running services unless the task explicitly asks "
    "for it. You may use the terminal to inspect this computer; read and diagnose freely, but "
    "change things only when the task asks for it. Commands flagged as dangerous are blocked "
    "here: if one is needed, say what you would run and why."
)
CONVERSATION_HEAD = "\n\nThe conversation so far (speech recognition, may contain errors):\n"
# The depths ask_frontier's catalog declaration offers; any other depth is asked as "standard".
FRONTIER_DEPTHS = tuple(CAT[FRONTIER_TOOL]["args"]["depth?"].removeprefix("enum:").split("|"))


def _limit(limit_s: float) -> float:
    # The registry refuses a limit that is not finite and 0 or more; a budget setting like that
    # goes in as the nearest one, so the registry bounds nothing the run did not bound itself.
    if math.isnan(limit_s) or limit_s > sys.float_info.max:
        return sys.float_info.max
    return max(limit_s, 0.0)


def agent_job(
    task,
    context,
    conversation,
    *,
    session_id,
    session_key,
    conversation_key,
    task_id,
    show,
    found_session,
    asker_private,
) -> AgentJob:
    """The job for one hand-off, as its runner gets it. A private asker's job is never given
    `found_session`, so no session of it is kept, listed or shown, whatever its agent does."""
    prompt = task.strip()
    if context:
        prompt += "\n\nContext: " + context.strip()
    if conversation:
        prompt += CONVERSATION_HEAD + conversation
    return AgentJob(
        task=task,
        context=context,
        conversation=conversation,
        prompt=prompt,
        instructions=HANDOFF_INSTRUCTIONS,
        session_id=session_id,
        session_key=session_key,
        conversation_key=conversation_key,
        label=task_label(task),
        task_id=task_id,
        show=show,
        asker_private=asker_private,
        **({} if asker_private else {"found_session": found_session}),
    )


def start_job(
    registry,
    runner,
    task,
    context,
    conversation,
    *,
    tool,
    session_id,
    session_key,
    conversation_key,
    asker_private,
) -> str:
    """One hand-off under `tool`: its id now, its result later through the owner's deliver."""
    ids = {
        "session_id": session_id,
        "session_key": session_key,
        "conversation_key": conversation_key,
    }
    label, limit_s = task_label(task), _limit(runner.limit_s)

    def run(hooks):
        found = {"show": hooks.show, "found_session": hooks.found_session}
        job = agent_job(
            task,
            context,
            conversation,
            **ids,
            task_id=hooks.task_id,
            **found,
            asker_private=asker_private,
        )
        return runner.run(job)

    return registry.start(
        run,
        tool=tool,
        prefix="c",
        label=label,
        owner=session_key,
        limit_s=limit_s,
        asked_in=session_id,
    )


def start_question(
    registry, runner, question, context, depth, conversation, *, session_id, owner, asker_private
) -> str:
    """One ask_frontier question: its id now, its answer later through the owner's deliver. A
    private asker's job is never given the registry's found_session, so no session of it is
    kept, listed or shown, whatever its provider does."""
    depth = depth if depth in FRONTIER_DEPTHS else "standard"
    prompt = "Question: " + question.strip()
    if context:
        prompt += "\n\nContext: " + context.strip()
    if conversation:
        prompt = "The conversation so far:\n" + conversation + "\n\n" + prompt
    label, limit_s = task_label(question), _limit(runner.limit_s)

    def run(hooks):
        found = {} if asker_private else {"found_session": hooks.found_session}
        job = FrontierJob(
            question=question,
            context=context,
            depth=depth,
            conversation=conversation,
            prompt=prompt,
            session_id=session_id,
            label=label,
            task_id=hooks.task_id,
            show=hooks.show,
            asker_private=asker_private,
            **found,
        )
        return runner.run(job)

    return registry.start(
        run,
        tool=FRONTIER_TOOL,
        prefix="f",
        label=label,
        owner=owner,
        limit_s=limit_s,
        asked_in=session_id,
    )

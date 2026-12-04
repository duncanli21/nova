"""Hermes Agent as the helper (one headless Hermes turn per small background text job), when
`agent` is on as the hand-off agent (agent.py) and the runner of code jobs (code.py), and when
`frontier` is on as the model that answers ask_frontier (frontier.py). Settings: helper,
helper_model, agent, agent_model, agent_toolsets, agent_budget_s, agent_cwd, improve_toolsets,
improve_max_turns, improve_model, improve_model_strong, stop_on_cancel, helper_python and
hermes_root (stop.runner), frontier, frontier_toolsets, frontier_model, provider, command,
session_handoff, session_frontier, session_improve, session_helper and session_title_prefix
(sessions.profile). No secrets: Hermes holds its own credentials. Nothing it logs or raises
contains a setting's value or the prompt."""

from __future__ import annotations

import logging

from speakrail.plugin_api import Plugin

from . import sessions, stop
from .agent import SESSION_KIND as AGENT_KIND
from .agent import HermesTasks
from .code import CODE_KIND, HermesCode, turns_problem
from .frontier import SESSION_KIND as FRONTIER_KIND
from .frontier import HermesFrontier
from .helper import NOT_FOUND, Helper, found, profiles

plugin = Plugin()

# what stop.runner logs to when the code jobs' stop is built with `stop_on_cancel` off
_QUIET = logging.getLogger(__name__ + ".code_stop")
_QUIET.disabled = True
# agent_budget_s: a hand-off may run twice (one escalation), and the agent slot takes a limit_s of
# 1 to 3600 seconds.
AGENT_BUDGET_MIN_S = 0.5
AGENT_BUDGET_MAX_S = 1800


@plugin.check
def hermes_found(ctx) -> str | None:
    return NOT_FOUND if found(ctx) is None else None


@plugin.check
def session_settings(ctx) -> str | None:
    """Each `session_<kind>` is one of the two words; the reason names the key, never the value."""
    for kind in sessions.SESSION_KINDS:
        if ctx.config["session_" + kind] not in sessions.SESSION_MODES:
            return f'`session_{kind}` must be "tracked" or "hidden"'
    return None


@plugin.check
def improve_max_turns(ctx) -> str | None:
    return turns_problem(ctx.config)


@plugin.provides("helper")
def helper(ctx):
    return Helper(ctx) if ctx.config["helper"] else None


@plugin.provides("agent")
def agent(ctx):
    config = ctx.config
    if not config["agent"]:
        return None
    budget = config["agent_budget_s"]
    if not AGENT_BUDGET_MIN_S <= budget <= AGENT_BUDGET_MAX_S:  # NaN fails too
        # A declined slot keeps the plugin and its helper on; the value stays out of the log.
        ctx.log.warning(
            "agent_budget_s must be a number from %s to %s; the hand-off is left off",
            AGENT_BUDGET_MIN_S,
            AGENT_BUDGET_MAX_S,
        )
        return None
    command = found(ctx)
    stop_helper = stop.runner(config, command, ctx.log)
    # a code job's turn is always stopped: it would go on editing files (code.py). With the
    # setting off, what is missing goes unlogged: the line's advice is the hand-off's
    code_stop = (
        stop_helper
        if config["stop_on_cancel"]
        else stop.runner({**config, "stop_on_cancel": True}, command, _QUIET)
    )
    # fail closed: a code job that could not be stopped is not served (purposes says so)
    code = None
    if code_stop is not None:
        code = HermesCode(
            command,
            log_dir=str(ctx.data_dir),
            config=config,
            provider=config["provider"],
            profile=profiles(ctx, CODE_KIND),
            stop_helper=code_stop,
        )
    cwd = config["agent_cwd"]
    if not cwd:
        # a folder of its own under the plugin's data folder, made when first needed: an unset
        # `agent_cwd` must not put an unattended agent in the user's whole home folder
        work = ctx.data_dir / "work"
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        cwd = str(work)
    return HermesTasks(
        command,
        log_dir=str(ctx.data_dir),
        cwd=cwd,
        timeout_s=budget,
        model=config["agent_model"],
        toolsets=config["agent_toolsets"],
        provider=config["provider"],
        profile=profiles(ctx, AGENT_KIND),
        stop_helper=stop_helper,
        code=code,
    )


@plugin.provides("frontier")
def frontier(ctx):
    config = ctx.config
    if not config["frontier"]:
        return None
    return HermesFrontier(
        found(ctx),
        log_dir=str(ctx.data_dir),
        toolsets=config["frontier_toolsets"],
        model=config["frontier_model"],
        provider=config["provider"],
        profile=profiles(ctx, FRONTIER_KIND),
    )

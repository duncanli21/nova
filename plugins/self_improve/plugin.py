"""Self-improvement: the assistant files a request to fix or change itself (improve_yourself); a
coding agent (a code job on the agent slot) fixes it on a git branch in a worktree of its own,
one job at a time; an automatic gate checks the branch; the assistant asks the user before
installing. Registrations only: the work is in the plugin's other files."""

from __future__ import annotations

import asyncio

from speakrail.plugin_api import Plugin

from . import announce, commands, jobs, panel, service, worker
from .specs import SORT_SPEC, SORT_TIMEOUT_S, SPECS, STATEFUL, TOOL_TIMEOUT_S

plugin = Plugin()


@plugin.on("server_start")
def resume(ctx):
    # Kept: the queue runner is spawned from the server's context, and starts the code jobs
    # through its `tasks`, which a session's context would refuse.
    service.get(ctx).ctx = ctx
    worker.start()


@plugin.on("session_start")
async def announcements(ctx):
    await announce.session_started(ctx)


@plugin.on("session_end")
def session_end(ctx, transcript):
    announce.session_ended(ctx)


# Only the owner (a session with the access key) files, follows, stops or installs a fix.
def _tool(name: str):
    return plugin.tool(
        name,
        SPECS[name],
        stateful=name in STATEFUL,
        timeout_s=TOOL_TIMEOUT_S[name],
        trusted=True,
    )


@_tool("improve_yourself")
async def improve_yourself(ctx, issue="", diagnosis=""):
    service.get(ctx)
    return jobs.submit(issue, diagnosis)


@_tool("improve_status")
async def improve_status(ctx, job_id=""):
    service.get(ctx)
    return jobs.status(job_id)


@_tool("improve_cancel")
async def improve_cancel(ctx, job_id=""):
    service.get(ctx)
    return jobs.cancel(job_id)


@_tool("improve_install")
async def improve_install(ctx, job_id="", approve=False):
    service.get(ctx)
    return jobs.install(job_id, approve)


@plugin.tool(
    "improve_sort",
    SORT_SPEC,
    stateful=True,
    timeout_s=SORT_TIMEOUT_S,
    trusted=True,
    setting="confirm_sorting",
)
async def improve_sort(ctx, job_id="", scope=""):
    service.get(ctx)
    return jobs.sort_job(job_id, scope)


@plugin.panel("Self-improve")
async def jobs_panel(ctx):
    sv = service.get(ctx)
    # The files are read off the event loop; the service is made on it, as the tools make it.
    return await asyncio.to_thread(panel.rows, sv)


# A job row's buttons do what the tools do, with the row's job id, and answer the tool's dict.
@plugin.action("install", label="Install", confirm="Install this fix? {name} restarts when idle.")
async def install_action(ctx, row_id):
    return await improve_install(ctx, job_id=row_id, approve=True)


@plugin.action("decline", label="Decline")
async def decline_action(ctx, row_id):
    return await improve_install(ctx, job_id=row_id, approve=False)


@plugin.action("cancel", label="Cancel")
async def cancel_action(ctx, row_id):
    return await improve_cancel(ctx, job_id=row_id)


# The live row's button: no tool and no row id (there is one live branch); it answers the sync's
# start or its refusal.
@plugin.action(
    "sync",
    label="Sync with main",
    confirm="Bring the latest main into {name}? {name} restarts when idle.",
)
async def sync_action(ctx, row_id):
    sv = service.get(ctx)
    # The copy of live's code and the git calls run off the event loop; the sync itself is
    # detached and never waited for.
    return await asyncio.to_thread(commands.start_sync, sv)


plugin.command("idle", help="exit 0 when the assistant is idle enough to restart")(commands.idle)
plugin.command("mark", help="<id> <status> [text]: set a job's status")(commands.mark)
plugin.command("announce", help="<id> <kind> <text>: queue an outcome and push it")(
    commands.announce
)
plugin.command("worker_idle", help="exit 0 when no worker runs")(commands.worker_idle)
plugin.command("needs_restart", help="<id>: exit 0 when the install needs a restart")(
    commands.needs_restart_
)
plugin.command("persona_install", help="<id>: copy a job's approved persona texts")(
    commands.persona_install
)
plugin.command("scan", help="secret scan of a diff on stdin; exit 1 on a hit")(commands.scan)
plugin.command("summary", help="<id>: print a job's summary")(commands.summary)
plugin.command("setup", help="make the live checkout the server runs from")(commands.setup)
plugin.command("rebase_fix", help="<worktree> <onto> <base> <branch>: move a fix onto live")(
    commands.rebase_fix
)
plugin.command("settle", help="<job> kept|reverted: settle a stopped install by hand")(
    commands.settle
)
plugin.command("sync", help="rebase live onto the base branch and restart")(commands.sync)
plugin.command("sync_note", help="<status> <base_branch> [files or reason]: record a sync")(
    commands.sync_note
)
plugin.command("proposals", help="list the installed fixes sorted repo, newest first")(
    commands.proposals
)

"""The one service of this load of the plugin (the module is imported afresh at each load): the
settings, the folders and core's paths, kept from the first context that asks, and the queue
runner's state. The other modules read it where the core module read CFG and its own globals."""

from __future__ import annotations

import asyncio

from speakrail.plugin_api import ToolContext

# What a child (git, the gate's, the install) never gets of a Hermes session that runs the
# server (the hermes plugin's ENV_DROP and ENV_DROP_KEYS, copied: a plugin cannot import
# another).
ENV_DROP = (
    "HERMES_SESSION_",
    "HERMES_UI_",
    "HERMES_RPC_",
    "HERMES_CRON_",
    "HERMES_KERNEL",
    "HERMES_DELEGATED",
    "_HERMES_",
)
ENV_DROP_KEYS = ("AI_AGENT", "HERMES_AGENT")

_shared: dict[str, Service] = {}


class Service:
    def __init__(self, ctx):
        c, core = ctx.config, ctx.core
        # Kept whole for live.readiness, which reads them as it reads any context's.
        self.config, self.core = c, core
        self.data_dir = ctx.data_dir
        self.dir = str(ctx.data_dir / "jobs")
        # the live checkout
        self.fork = str(core.repo_root)
        self.worktrees = c["worktrees_dir"] or str(ctx.data_dir / "worktrees")
        # "" when the server saves no sessions: listing it fails, as a missing folder did
        self.sessions_dir = str(core.sessions_dir) if core.sessions_dir else ""
        self.persona_dir = str(core.persona_dir)
        self.parse_persona = core.parse_persona
        self.py = core.python
        self.tokenizer = str(core.tokenizer_dir)
        self.base_branch = c["live_branch"]
        self.worker_limit_s = c["worker_limit_s"]
        self.queue_max = c["queue_max"]
        self.idle_quiet_s = c["idle_quiet_s"]
        self.assistant_name = ctx.assistant_name
        self.log = ctx.log
        # A method, not the provider: the one on at the time of the call.
        self.slot = ctx.slot
        # The AppContext of server_start: the queue runner is spawned from it and starts the code
        # jobs through its `tasks`. None until the server starts.
        self.ctx = None
        self.runner: asyncio.Task | None = None
        self.cur: dict = {"id": None, "task": None}
        self.cancelled: set[str] = set()
        # The open sessions that presented the access key, by session key: the only ones that hear
        # a job's outcome. A session's events each get a context of their own; the key is shared.
        self.sessions: dict[str, ToolContext] = {}
        # Waiting announcements (as JSON) a keyed session's start refused once: a second refusal
        # drops them (announce.session_started).
        self.refused: set[str] = set()

    def kick(self):
        """make sure the single queue runner is alive in the running event loop (server-wide,
        outlives any session)"""
        # Imported here: the worker imports the modules that import this one.
        from .worker import _loop

        if self.ctx is None:  # the server has not started: its start runs the queue
            return
        if self.runner is None or self.runner.done():
            self.runner = self.ctx.spawn(_loop())


def get(ctx) -> Service:
    """The service, made from `ctx` on first use."""
    if "service" not in _shared:
        _shared["service"] = Service(ctx)
    return _shared["service"]


def current() -> Service:
    """The service the plugin's entry points made; they all make it before calling in here."""
    return _shared["service"]

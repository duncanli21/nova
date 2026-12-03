"""What the parts of the plugin system share: the manifest, status and registry types, the
active registry, the logger and the constants both the loader and the runtime read.

Imports nothing else of the package, so the loader and the runtime never need each other.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection, Coroutine, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from ..plugin_api import Action, Listener, Plugin, Tool

# One logger for the whole package: `quiet_skips` must silence the runtime's warnings too.
log = logging.getLogger(__package__)

NAMESPACE = "nova_plugins"
# Plugin code may end its import or check with sys.exit(); that must cost the plugin, not Nova.
# KeyboardInterrupt is left out on purpose: it is the user stopping Nova.
PLUGIN_ERRORS = (Exception, SystemExit)


def _plugin_log(loaded: Loaded) -> logging.Logger:
    return logging.getLogger(f"{NAMESPACE}.{loaded.manifest.name}")


class Work:
    """The background tasks one owner (the server for a plugin, or a session) has spawned.

    Tasks are held strongly until done, so none is collected mid-run. Once `stop` has been
    called the owner has ended and a later `spawn` is refused.
    """

    def __init__(self) -> None:
        self._tasks: dict[asyncio.Task, str] = {}  # task -> the plugin that spawned it
        self.ended = False

    def spawn(self, coro: Coroutine, plugin: str, log: logging.Logger) -> asyncio.Task | None:
        """Start `coro`; None, with the coroutine closed, when the owner ended or no loop runs."""
        loop = None
        if self.ended:
            refusal = "its owner has ended"
        else:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                refusal = "no event loop is running"
        if loop is None:
            coro.close()  # never started: closing it avoids the 'never awaited' warning
            log.warning("plugin %s: spawn refused, %s", plugin, refusal)
            return None
        task = loop.create_task(self._guarded(coro, plugin, log))
        self._tasks[task] = plugin
        task.add_done_callback(self._tasks.pop)
        # A task cancelled before its first step never awaits `coro`; closing it silences that.
        task.add_done_callback(lambda _: coro.close())
        return task

    @staticmethod
    async def _guarded(coro: Coroutine, plugin: str, log: logging.Logger):
        # Caught inside the task: nobody awaits it, and a SystemExit would stop the event loop.
        try:
            return await coro
        except PLUGIN_ERRORS as error:
            log.error("plugin %s: spawned task failed with %s", plugin, type(error).__name__)

    def stop(self) -> set[asyncio.Task]:
        """End the owner: refuse new work and cancel what runs; returns the tasks to wait for."""
        self.ended = True
        running = {task for task in self._tasks if not task.done()}
        for task in running:
            task.cancel()
        return running

    def report_stuck(self, tasks: set[asyncio.Task]) -> None:
        """Say which of `tasks` outlived their cancellation; they are left running."""
        for task in tasks:
            if task in self._tasks:
                log.error(
                    "plugin %s: a spawned task did not stop when cancelled; it is left running "
                    "and the process will not exit until it ends",
                    self._tasks[task],
                )


@dataclass(frozen=True)
class Manifest:
    name: str
    description: str
    version: str
    contacts: tuple[str, ...]
    hosted_model: bool
    secrets: tuple[str, ...]
    python_requires: tuple[str, ...]
    defaults: Mapping[str, object]
    folder: Path
    # ("code",) when the plugin may start code jobs on the agent (`ctx.tasks.start_code_job`).
    agent_purposes: tuple[str, ...] = ()
    # One line, in plain words, of what the plugin lets the assistant do (`ability` in plugin.toml).
    ability: str = ""


@dataclass(frozen=True)
class Status:
    name: str
    state: str  # "on" | "off" | "skipped"
    reason: str  # why a plugin is skipped
    manifest: Manifest | None
    # Said about a plugin that is on: it loaded, but not everything it offers is used.
    note: str = ""


@dataclass
class Loaded:
    manifest: Manifest
    plugin: Plugin
    config: Mapping[str, object]
    # What the plugin spawned from a server handler or a provider; ends at server stop.
    work: Work = field(default_factory=Work, init=False)


class Registry:
    """What the enabled plugins registered, in the order the config lists them."""

    def __init__(self) -> None:
        self.statuses: list[Status] = []
        self._loaded: list[Loaded] = []
        self._tools: dict[str, tuple[Loaded, Tool]] = {}
        self._providers: dict[str, tuple[Loaded, Callable]] = {}
        # The sockets a plugin's listener names, each with the provider that trusts visitors on
        # it: name -> (plugin, where it goes, who is trusted there).
        self._ingress: dict[str, tuple[Loaded, Listener, Callable]] = {}
        # What each provider built at load, once; only providers that passed the checks are here.
        self.built_slots: dict[str, object | None] = {}
        # Plugins whose prompt fact returned a non-text value: said once, not on every prompt.
        self.fact_complaints: set[str] = set()
        # Plugins that had a prompt fact left out for its size: the same.
        self.oversize_facts: set[str] = set()
        # Plugins whose spec callable raised or gave a spec that is not valid: said once.
        self.spec_complaints: set[str] = set()
        # Plugins whose tool called `ctx.found` without leading: said once.
        self.found_complaints: set[str] = set()
        # Plugins whose trust provider raised: said once, with the provider's error type only.
        self.trust_complaints: set[str] = set()

    def add(
        self,
        loaded: Loaded,
        declined: Collection[str] = (),
        ingress: Mapping[str, Listener] = MappingProxyType({}),
    ) -> None:
        """`declined` are the slots whose provider returned None: they stay free for others.
        `ingress` are the sockets this plugin declared, each trusted by its own provider."""
        self._loaded.append(loaded)
        for tool in loaded.plugin.tools.values():
            self._tools[tool.name] = (loaded, tool)
        for slot, fn in loaded.plugin.providers.items():
            if slot not in declined:
                self._providers.setdefault(slot, (loaded, fn))
        for name, listener in ingress.items():
            self._ingress[name] = (loaded, listener, loaded.plugin.trusts[name])

    def loaded(self) -> list[Loaded]:
        return list(self._loaded)

    def wants_voices(self) -> bool:
        return any(loaded.plugin.wants_voices is True for loaded in self._loaded)

    def owner_of_tool(self, name: str) -> str | None:
        found = self._tools.get(name)
        return found[0].manifest.name if found else None

    def owner_of_slot(self, slot: str) -> str | None:
        found = self._providers.get(slot)
        return found[0].manifest.name if found else None

    def tool_names(self) -> list[str]:
        return list(self._tools)

    def tool(self, name: str) -> tuple[Loaded, Tool] | None:
        return self._tools.get(name)

    def lead_tool(self) -> tuple[Loaded, Tool] | None:
        """The tool that leads the block: the first lead tool in config order (lead.py)."""
        return next(((p, t) for p, t in self._tools.values() if t.lead), None)

    def handlers(self, event: str) -> list[tuple[Loaded, Callable]]:
        return [(p, fn) for p in self._loaded for fn in p.plugin.events.get(event, [])]

    def panels(self) -> list[tuple[Loaded, str, Callable]]:
        return [(p, title, fn) for p in self._loaded for title, fn in p.plugin.panels.items()]

    def action(self, plugin: str, name: str) -> tuple[Loaded, Action] | None:
        for loaded in self._loaded:
            if loaded.manifest.name == plugin:
                found = loaded.plugin.actions.get(name)
                return (loaded, found) if found else None
        return None

    def prompt_facts(self) -> list[tuple[Loaded, Callable]]:
        return [(p, fn) for p in self._loaded for fn in p.plugin.prompt_facts]

    def lead_facts(self) -> list[tuple[Loaded, Callable]]:
        """The lead facts: only the plugin whose lead tool leads may have any (lead.load_problem
        skips any other plugin that has one)."""
        return [(p, fn) for p in self._loaded for fn in p.plugin.lead_facts]

    def reply_filters(self) -> list[tuple[Loaded, Callable]]:
        return [(p, fn) for p in self._loaded for fn in p.plugin.reply_filters]

    def fill_ins(self) -> list[tuple[Loaded, Callable]]:
        return [(p, fn) for p in self._loaded for fn in p.plugin.fill_ins]

    def provider(self, slot: str) -> tuple[Loaded, Callable] | None:
        return self._providers.get(slot)

    def owner_of_listener(self, name: str) -> str | None:
        found = self._ingress.get(name)
        return found[0].manifest.name if found else None

    def ingress_listeners(self) -> list[tuple[str, Listener]]:
        """The sockets to serve now, in the order their plugins loaded."""
        return [(name, found[1]) for name, found in self._ingress.items()]

    def ingress_provider(self, name: str) -> tuple[Loaded, Callable] | None:
        found = self._ingress.get(name)
        return (found[0], found[2]) if found else None


_active = Registry()


def current() -> Registry:
    return _active


def activate(registry: Registry) -> None:
    global _active
    _active = registry

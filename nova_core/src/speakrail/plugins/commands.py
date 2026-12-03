"""Loads one plugin for `python -m speakrail plugin run` and builds its command's context.

Only that plugin is imported, and its checks do not run: a command such as `setup` must work
while a check still refuses the plugin. A refusal is one fixed line that names the plugin and a
loader reason, which never holds a setting's value.
"""

from __future__ import annotations

import sys
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .. import config
from ..config import PLUGIN_ENV_PREFIX
from ..plugin_api import CommandContext, CoreView, slots
from .loader import (
    ENABLED,
    _apply_variables,
    _conflict,
    _import_problem,
    _normal,
    _Run,
    _unmet,
    discover,
    load,
    merged_config,
)
from .registry import NAMESPACE, Loaded, Manifest, Registry, Status
from .runtime import app_context


@dataclass
class _One(_Run):
    """A load run for one plugin that stops once it is imported: no checks, no providers."""

    loaded: Loaded | None = None

    def _load(self, manifest: Manifest, table: Mapping) -> Status:
        name = manifest.name
        try:
            merged = merged_config(manifest, table, self.source)
        except ValueError as error:
            return Status(name, "skipped", str(error), manifest)
        if unmet := _unmet(manifest.python_requires):
            reason = f"python packages not installed or not importable: {', '.join(unmet)}"
            return Status(name, "skipped", reason, manifest)
        plugin, problem = _import_problem(manifest)
        if plugin is None:
            return Status(name, "skipped", problem, manifest)
        if problem := _conflict(plugin, self.registry, self.reserved):
            return Status(name, "skipped", problem, manifest)
        self.loaded = Loaded(manifest, plugin, MappingProxyType(merged))
        return Status(name, "on", "", manifest)


def _switch(name: str) -> str:
    """The variable that turns plugin `name` on or off."""
    return f"{PLUGIN_ENV_PREFIX}{_normal(name)}_{_normal(ENABLED)}"


def _switched_off(name: str, entry: object, variables: Mapping[str, str]) -> bool:
    """Whether the user's settings leave the plugin off; a switch that does not read as true or
    false is not off, so the load names its problem."""
    text = variables.get(_switch(name))
    if text is not None:
        return text.strip() == "false"
    return isinstance(entry, Mapping) and entry.get(ENABLED, False) is False


def load_one(name: str, reserved_tools: Collection[str]) -> Loaded | str:
    """The plugin `name` as the user's config sets it up, or the line that refuses it."""
    path, tables, variables = config.plugin_settings()
    manifests, problems = discover(config.plugin_dirs())
    found = {s.name: s for s in problems}
    if name not in manifests and name not in found:
        return f"no such plugin: {name}"
    if _switched_off(name, tables.get(name, {}), variables):
        # Before any problem with it: a plugin the user turned off is reported as off.
        return f"plugin {name} is not enabled"
    values, variable_problems = _apply_variables(variables, manifests)
    run = _One(
        manifests,
        found,
        values,
        variable_problems,
        Registry(),
        reserved_tools,
        app_context,
        str(path) if path else "nova.toml",
    )
    status = run.status(name, tables.get(name, {}))
    if status.state == "off":
        return f"plugin {name} is not enabled"
    if run.loaded is None:
        return f"plugin {name} could not load: {status.reason}"
    return run.loaded


def runnable(name: str, reserved_tools: Collection[str]) -> list[str]:
    """The commands `plugin run` could run of a plugin the full load skipped (a check that
    refuses until `setup` has run, say); [] when `load_one` refuses it too."""
    loaded = load_one(name, reserved_tools)
    return [] if isinstance(loaded, str) else list(loaded.plugin.commands)


class _CommandContext:
    """The `CommandContext` of one loaded plugin: the app context's fields outside a server."""

    def __init__(self, loaded: Loaded):
        self._app = app_context(loaded)
        self.name = self._app.name
        self.config = self._app.config
        self.home = self._app.home
        self.log = self._app.log
        # The app context's own method: it gives only the secrets the manifest lists.
        self.secret = self._app.secret
        self._slots: Mapping[str, object] | None = None

    @property
    def assistant_name(self) -> str:
        return self._app.assistant_name

    @property
    def core(self) -> CoreView:
        return self._app.core

    @property
    def data_dir(self) -> Path:
        return self._app.data_dir

    def slot(self, name: str) -> object | None:
        if name in slots.GATED_SLOTS:
            return None
        if self._slots is None:
            # Imported here: harness modules import this package.
            from ..harness.core_tools import CORE_TOOL_NAMES

            self._slots = _built_by_the_others(self.name, CORE_TOOL_NAMES)
        return self._slots.get(name)


def _built_by_the_others(name: str, reserved_tools: Collection[str]) -> Mapping[str, object]:
    """The slots the other enabled plugins fill, loaded as at server start (no events run).

    Plugin `name` is already loaded and running its command, so it is switched off for this
    load (its module code runs once per `plugin run`), and its modules, which every load drops
    from `sys.modules`, are put back so that the command can still import its own files.
    """
    path, tables, variables = config.plugin_settings()
    switch = _switch(name)
    own = f"{NAMESPACE}.{name}"
    kept = {k: m for k, m in sys.modules.items() if k == own or k.startswith(own + ".")}
    try:
        registry = load(
            config.plugin_dirs(),
            tables,
            overrides={**variables, switch: "false"},
            reserved_tools=reserved_tools,
            context=app_context,
            **({"source": str(path)} if path else {}),
        )
    finally:
        sys.modules.update(kept)
    return registry.built_slots


def command_context(loaded: Loaded) -> CommandContext:
    return _CommandContext(loaded)

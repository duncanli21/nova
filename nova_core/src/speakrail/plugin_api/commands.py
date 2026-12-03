"""Commands a plugin offers on the command line.

A command runs in its own process, outside any server and session, so its context has none of
what lives there: no `say_later`, no `spawn`, no `tasks`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from ._checks import _require_arity, _require_sync
from .core_view import CoreView
from .errors import PluginError
from .slots import AGENT_TOOL_NAME

if TYPE_CHECKING:
    from . import Home


@dataclass(frozen=True)
class Command:
    name: str
    help: str
    fn: Callable


class CommandContext(Protocol):
    name: str
    config: Mapping[str, object]
    data_dir: Path
    home: Home
    log: logging.Logger

    @property
    def assistant_name(self) -> str:
        """What the assistant is called, from the user's settings: say this, never a literal."""
        ...

    @property
    def core(self) -> CoreView:
        """Core's paths, read-only, as the settings are now."""
        ...

    def secret(self, name: str) -> str:
        """The secret's value, or "" unless the manifest lists the name."""
        ...

    def slot(self, name: str) -> object | None:
        """The provider that fills slot `name`, or None; never the `agent` or `frontier` one."""
        ...


def register(commands: dict[str, Command], name: str, help: str) -> Callable:
    """The decorator `Plugin.command` returns."""
    # A command name is typed in a shell and read by the same rule as a tool name.
    if not isinstance(name, str) or not AGENT_TOOL_NAME.fullmatch(name):
        raise PluginError(f"command name {name!r} must match {AGENT_TOOL_NAME.pattern}")
    if not isinstance(help, str):
        raise PluginError(f"command {name!r} help must be text")

    def decorate(fn):
        if name in commands:
            raise PluginError(f"command {name!r} is registered twice")
        _require_sync(f"command {name!r}", fn)
        _require_arity(f"command {name!r}", fn, 2)
        commands[name] = Command(name, help, fn)
        return fn

    return decorate

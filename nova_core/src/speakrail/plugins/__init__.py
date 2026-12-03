"""Finds plugin folders, validates them against the user's config and holds what they registered.

A plugin that cannot load is skipped with a reason and never raises: Nova must start without it.
Nothing here names a plugin; core asks the registry for tools, handlers, facts and slot providers.

The parts are `loader` (reads and imports plugins), `runtime` (runs their tools and events),
`panels` (runs their drawer panels and actions), `result` (checks tool results), `report`
(describes the plugins) and `tasks` (the registry of long background tasks); `registry` is what
they share. This module re-exports what the rest of Nova uses and is the one place that joins
the loader to the runtime, so neither imports the other.

Names here are re-exports: to patch one for a caller, patch the submodule that defines the
caller (`speakrail.plugins.runtime.<name>`), not this package.
"""

from __future__ import annotations

from collections.abc import Collection

from .. import config
from ..plugin_api import NO_SESSION_ID
from .delivery import ReplyFilters, moods_loaded, moods_on, reply_filters
from .facts import ability_fact, prompt_facts
from .fillin import cached_phrases, fillin_delay, fillin_loaded, fillin_on, fillin_spec
from .ingress import ingress_listeners, trusted
from .lead import found_items, session_spec
from .loader import (
    ENABLED,
    ENTRY,
    MANIFEST,
    declared_secrets,
    discover,
    load,
    merged_config,
    quiet_skips,
    read_manifest,
)
from .panels import PANEL_ID_MAX, ActionFailure, panels, run_action
from .phrases import Ears, Phrases
from .registry import (
    NAMESPACE,
    Loaded,
    Manifest,
    Registry,
    Status,
    Work,
    activate,
    current,
)
from .report import code_job_lines, describe, summary
from .result import vet_result
from .runtime import (
    BAD_ARGUMENTS,
    BAD_RESULT,
    STILL_BUSY,
    TIMED_OUT,
    TOOL_FAILED,
    UNAVAILABLE,
    UNREACHABLE,
    Conversation,
    app_context,
    call_slot,
    emit,
    emit_session,
    run_failed,
    run_tool,
    tool_context,
)
from .tasks import TaskRegistry

__all__ = [
    "BAD_ARGUMENTS",
    "BAD_RESULT",
    "ENABLED",
    "ENTRY",
    "MANIFEST",
    "NAMESPACE",
    "STILL_BUSY",
    "TIMED_OUT",
    "TOOL_FAILED",
    "UNAVAILABLE",
    "UNREACHABLE",
    "ActionFailure",
    "PANEL_ID_MAX",
    "NO_SESSION_ID",
    "Conversation",
    "Ears",
    "Loaded",
    "Manifest",
    "Phrases",
    "Registry",
    "ReplyFilters",
    "Status",
    "TaskRegistry",
    "Work",
    "activate",
    "ability_fact",
    "app_context",
    "cached_phrases",
    "call_slot",
    "code_job_lines",
    "current",
    "declared_secrets",
    "describe",
    "discover",
    "emit",
    "emit_session",
    "fillin_loaded",
    "fillin_delay",
    "fillin_on",
    "fillin_spec",
    "found_items",
    "ingress_listeners",
    "load",
    "load_configured",
    "merged_config",
    "moods_loaded",
    "moods_on",
    "panels",
    "prompt_facts",
    "quiet_skips",
    "read_manifest",
    "reply_filters",
    "run_action",
    "run_failed",
    "run_tool",
    "session_spec",
    "start",
    "summary",
    "tool_context",
    "trusted",
    "vet_result",
]


def load_configured(reserved_tools: Collection[str]) -> Registry:
    """The registry the user's config and the NOVA_PLUGIN_* variables ask for; nothing activates."""
    path, entries, variables = config.plugin_settings()
    return load(
        config.plugin_dirs(),
        entries,
        overrides=variables,
        reserved_tools=reserved_tools,
        context=app_context,
        **({"source": str(path)} if path else {}),
    )


def start(reserved_tools: Collection[str]) -> Registry:
    """Build the registry from the user's config and make it the active one."""
    registry = load_configured(reserved_tools)
    activate(registry)
    return registry

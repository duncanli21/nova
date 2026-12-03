"""What `plugin list` and the start-up console line say about the plugins."""

from __future__ import annotations

import json

from ..plugin_api import slots
from .lead import session_spec
from .registry import Registry


def summary(registry: Registry) -> str:
    """One line for the console: the plugins that are on or were skipped; "" when none is."""
    parts = []
    for s in registry.statuses:
        if s.state == "skipped":
            parts.append(f"{s.name} skipped ({s.reason})")
        elif s.state == "on":
            parts.append(f"{s.name} on ({s.note})" if s.note else f"{s.name} on")
    return f"plugins: {'; '.join(parts)}" if parts else ""


def code_job_lines(registry: Registry) -> list[str]:
    """A `plugin list` line for each plugin that is on and whose manifest lists
    `agent_purposes = ["code"]`: whether the agent serves its code jobs. Only a provider whose
    `purposes` include "code" does (Hermes only when it can stop a run), so the line also says
    why the plugin's code jobs cannot run."""
    agent = registry.built_slots.get("agent")
    served = isinstance(agent, slots.ReadAgent) and "code" in agent.purposes
    return [
        f"{s.name} may start code jobs through the agent"
        if served
        else f"{s.name}: code jobs unavailable (no provider serves code)"
        for s in registry.statuses
        if s.state == "on" and s.manifest is not None and "code" in s.manifest.agent_purposes
    ]


def describe(registry: Registry) -> list[dict]:
    """One row per discovered plugin for `plugin list`.

    `declaration_chars` is the size of the JSON declarations of the plugin's tools: an estimate
    of the prompt space they take, because the model is told about every declared tool.
    """
    # Imported here: harness modules import this one.
    from ..harness.protocol import tool_declaration

    rows = []
    loaded = {item.manifest.name: item for item in registry.loaded()}
    for status in registry.statuses:
        manifest = status.manifest
        names = (
            [n for n in registry.tool_names() if registry.owner_of_tool(n) == status.name]
            if status.state == "on"
            else []
        )
        # Only a plugin that is on was imported here, so only its commands are known.
        commands = list(loaded[status.name].plugin.commands) if status.name in loaded else []
        rows.append(
            {
                "name": status.name,
                "state": status.state,
                "reason": status.reason or status.note,
                # None: no manifest was read, so nothing is known (a table naming no plugin).
                "contacts": list(manifest.contacts) if manifest else None,
                "secrets": list(manifest.secrets) if manifest else [],
                "hosted_model": manifest.hosted_model if manifest else False,
                "tools": names,
                "commands": commands,
                # a spec callable as a session with no hand-off declares it; a `trusted` tool as
                # the owner's session does
                "declaration_chars": sum(
                    len(json.dumps(tool_declaration(n, spec), ensure_ascii=False))
                    for n in names
                    if (spec := session_spec(registry, n, None, trusted=True)) is not None
                ),
            }
        )
    return rows

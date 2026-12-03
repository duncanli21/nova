"""The lead tool (`Plugin.tool(..., lead=True)`): its checks at load, and the spec each session
declares for a plugin tool, a lead tool's spec callable called with the session's SpecContext.
A tool gated by `trusted` or `setting` is declared only in sessions those let it into.

Also the lead tool's search record (`ctx.found`): the results core keeps, cut as core cuts its
own web search's (cascade.py), and the complaint when another tool calls it.

The first lead tool in config order leads (`Registry.lead_tool`); a later claim is declared with
the other plugin tools, with a note. A reason names an exception by its type only, as everywhere
in the loader (loader.py).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping

from .. import config
from ..plugin_api import LEAD_ARGS, AppContext, Plugin, SpecContext, _label
from .registry import NAMESPACE, PLUGIN_ERRORS, Loaded, Registry, log
from .slot_check import fill_name


def spec_problem(name: str, spec: object) -> str:
    """Why `spec` cannot be a lead tool's, or ""."""
    if (
        not isinstance(spec, Mapping)
        or "parameters" in spec
        or not isinstance(spec.get("args"), Mapping)
        or dict(spec["args"]) != dict(LEAD_ARGS)
    ):
        return f"lead tool {name!r} must declare exactly args {dict(LEAD_ARGS)!r}"
    description = spec.get("description")
    if not isinstance(description, str) or not description:
        return f"lead tool {name!r} needs a non-empty string description in its spec"
    return ""


def load_problem(
    loaded: Loaded, context: Callable[[Loaded], AppContext], registry: Registry
) -> str:
    """Why the plugin's lead tools cannot lead or its lead facts cannot be shown, or "": a spec
    callable is called once here with no hand-off, as a session without one would; a lead fact
    needs the plugin's lead tool to lead."""
    if loaded.plugin.lead_facts:
        label = _label(loaded.plugin.lead_facts[0])
        holder = registry.lead_tool()
        if holder is not None:
            owner = holder[0].manifest.name
            return f"prompt fact {label} is a lead fact, but plugin {owner!r} holds the lead tool"
        if not any(tool.lead for tool in loaded.plugin.tools.values()):
            return f"prompt fact {label} is a lead fact, but the plugin has no lead tool"
    for name, tool in loaded.plugin.tools.items():
        if not tool.lead:
            continue
        spec = tool.spec
        if callable(spec):
            try:
                spec = spec(
                    SpecContext(handoff=None, assistant_name=context(loaded).assistant_name)
                )
            except PLUGIN_ERRORS as error:
                return f"the spec of lead tool {name!r} failed at load ({type(error).__name__})"
        if problem := spec_problem(name, spec):
            return problem
    return ""


def claim_note(plugin: Plugin, registry: Registry) -> str:
    """A note for each lead tool of the plugin that will not lead: an earlier one holds it."""
    holder = registry.lead_tool()
    held = f"plugin {holder[0].manifest.name!r} holds" if holder else None
    notes = []
    for name, tool in plugin.tools.items():
        if not tool.lead:
            continue
        if held is None:  # this one leads; any later one of the plugin's own does not
            held = f"its tool {name!r} holds"
            continue
        where = "it is declared with the other plugin tools"
        notes.append(f"tool {name!r} claims the lead, which {held}: {where}")
    return "; ".join(notes)


def gate_problem(loaded: Loaded) -> str:
    """Why a tool's `setting` cannot gate it, or "": it must name a boolean `[config]` key."""
    for name, tool in loaded.plugin.tools.items():
        if tool.setting and not isinstance(loaded.config.get(tool.setting), bool):
            return f"tool {name!r}: setting {tool.setting!r} must be a boolean in [config]"
    return ""


def session_spec(
    registry: Registry, name: str, handoff: str | None, *, trusted: bool
) -> Mapping | None:
    """The spec a session declares the plugin tool `name` with, or None to leave it out: a
    `trusted` tool needs a session that presented the access key (`trusted`), a `setting` tool
    its setting true; a spec callable is called with the session's SpecContext and `{name}` filled
    in what it returns; if it raises or returns a spec that is not valid, that is said once per
    plugin."""
    loaded, tool = registry.tool(name)
    if tool.trusted and trusted is not True:
        return None
    if tool.setting and loaded.config.get(tool.setting) is not True:
        return None
    if not callable(tool.spec):
        return tool.spec
    assistant = config.CFG.assistant_name
    try:
        spec = tool.spec(SpecContext(handoff=handoff, assistant_name=assistant))
    except PLUGIN_ERRORS as error:
        problem = f"the spec of tool {name!r} failed ({type(error).__name__})"
    else:
        if not (problem := spec_problem(name, spec)):
            return fill_name(spec, assistant)
        problem = f"the spec of tool {name!r} is not valid ({problem})"
    plugin = loaded.manifest.name
    if plugin not in registry.spec_complaints:
        registry.spec_complaints.add(plugin)
        log.warning("plugin %s: %s: left out of the session", plugin, problem)
    return None


# What core keeps of each result `ctx.found` is given: its title and snippet cut as core cut its
# own web search's (upstream cascade.py `_web_search`), and the url whole.
FOUND_CUTS = {"title": 120, "snippet": 200, "url": None}


def found_items(results: object) -> list[dict]:
    """The results of a `ctx.found` call as core keeps them: each dict's text title, snippet and
    url (a value that is not text counts as empty), cut as above; anything else is dropped."""
    items = results if isinstance(results, list) else []
    return [
        {
            key: (text if isinstance(text := item.get(key), str) else "")[:cut]
            for key, cut in FOUND_CUTS.items()
        }
        for item in items
        if isinstance(item, Mapping)
    ]


def not_the_lead(registry: Registry, loaded: Loaded, tool: str) -> Callable[..., None]:
    """`ctx.found` for a call of a tool that is not leading: it does nothing, said once per
    plugin (in the plugin's log, as its other complaints)."""

    def ignored(results: object, *, failed: bool = False, cached: bool = False) -> None:
        plugin = loaded.manifest.name
        if plugin not in registry.found_complaints:
            registry.found_complaints.add(plugin)
            logging.getLogger(f"{NAMESPACE}.{plugin}").warning(
                "found() called by tool %r, which is not the lead tool: ignored", tool
            )

    return ignored

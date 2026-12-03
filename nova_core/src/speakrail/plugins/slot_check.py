"""What the loader checks of a plugin's slot providers and tool specs before the plugin is on: the
providers' objects against their slots, and the assistant's name filled into every spec.

A reason names an exception by its type only, as everywhere in the loader (loader.py).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from types import MappingProxyType

from .. import config
from ..plugin_api import AppContext, slots
from .registry import PLUGIN_ERRORS, Loaded, Registry


def _has_method(provider: object, name: str) -> bool:
    """A method whose lookup raises (a property, `__getattr__`) counts as missing."""
    try:
        return callable(getattr(provider, name, None))
    except PLUGIN_ERRORS:
        return False


def slot_problem(
    loaded: Loaded, registry: Registry, context, reserved: Collection[str]
) -> tuple[str, dict[str, object]]:
    """Why the plugin's providers cannot serve their slots, and what they built.

    A slot core does not know, or an object missing a method of it, would only fail when core
    first called it; here it costs the plugin. Providers of a slot another plugin keeps are not
    built: nothing will ever ask them. A provider that returns None declines its slot: the plugin
    stays on and does not provide it. What core keeps of a provider is what `slots.read` read of
    it, with the assistant's name filled in.
    """
    unknown = [slot for slot in loaded.plugin.providers if slot not in slots.SLOTS]
    if unknown:
        valid = ", ".join(slots.SLOTS)
        return f"provides unknown slot {', '.join(map(repr, unknown))}; valid slots: {valid}", {}
    built: dict[str, object] = {}
    for slot, provider in loaded.plugin.providers.items():
        if registry.owner_of_slot(slot):
            continue
        try:
            made = provider(context(loaded))
        except PLUGIN_ERRORS as error:
            return f"provider of slot {slot!r} failed: {type(error).__name__}", {}
        if made is None:  # the plugin declines this slot this time: no error, the slot stays free
            continue
        absent = [m for m in slots.methods(slot) if not _has_method(made, m)]
        if absent:
            return f"provider of slot {slot!r} lacks method(s): {', '.join(absent)}", {}
        kept, reason = slots.read(slot, made)
        if not reason:
            kept, reason = _named(kept, context(loaded).assistant_name)
        fact_max = config.CFG.plugin_fact_max_chars
        reason = reason or slots.problem(slot, kept, reserved=reserved, fact_max=fact_max)
        if reason:
            return f"provider of slot {slot!r}: {reason}", {}
        built[slot] = kept
    return "", built


def _named(kept: object, name: str) -> tuple[object, str]:
    """An agent's spec as a copy of plain JSON data and its fact, `{name}` filled in both, and
    why it cannot be copied (or ""): the checks after measure what core declares, and what the
    plugin's objects do later changes nothing of it."""
    if not isinstance(kept, slots.ReadAgent):
        return kept, ""
    try:
        spec = json.loads(json.dumps(kept.spec))
    except (Exception, SystemExit):  # its text may hold a value: the same answer for all
        return None, "its spec is not JSON data"
    if isinstance(spec, dict):
        spec = fill_name(spec, name)
    fact = kept.fact.replace("{name}", name) if type(kept.fact) is str else kept.fact
    return replace(kept, spec=spec, fact=fact), ""


def fill_name(spec: Mapping, name: str) -> Mapping:
    """`spec` with `{name}` replaced by `name` in its description, argument descriptions and
    returns text: a plugin has no context when its module is imported, so it cannot say the
    name itself. A plain replace, as in persona files: any other brace is left as it is."""

    def fill(text: object) -> object:
        return text.replace("{name}", name) if isinstance(text, str) else text

    filled = dict(spec)
    for key in ("description", "returns"):
        if key in filled:
            filled[key] = fill(filled[key])
    if isinstance(filled.get("arg_descriptions"), Mapping):
        filled["arg_descriptions"] = {k: fill(v) for k, v in filled["arg_descriptions"].items()}
    return MappingProxyType(filled)


def fill_names(loaded: Loaded, context: Callable[[Loaded], AppContext]) -> str:
    """Fill the assistant's name, as the plugin's context says it, into every tool spec of the
    plugin; the reason it could not, or ""."""
    try:
        name = context(loaded).assistant_name
    except PLUGIN_ERRORS as error:
        return f"no context could be built: {type(error).__name__}"
    tools = loaded.plugin.tools
    for tool_name, tool in tools.items():
        if not callable(tool.spec):  # a spec callable's result is filled per session (lead.py)
            tools[tool_name] = replace(tool, spec=fill_name(tool.spec, name))
    return ""

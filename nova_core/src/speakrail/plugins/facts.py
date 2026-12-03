"""What the enabled plugins add to the system prompt."""

from __future__ import annotations

from collections.abc import Sequence

from .. import config
from ..plugin_api._checks import _label
from .delivery import moods_on
from .registry import PLUGIN_ERRORS, _plugin_log, current
from .runtime import _PromptContext

# The abilities fact stays one short paragraph; an ability that would pass this is left out whole,
# with every later one, so the model never reads half a phrase.
ABILITY_FACT_MAX_CHARS = 400
ABILITY_FACT_INTRO = "You can: "


def ability_fact(*, lead: bool) -> str | None:
    """The enabled plugins' abilities, in config order, as one prompt fact, or None.

    A plugin without a one-line `ability`, or one whose lead tool this session does not declare
    (`lead`), is left out: a lead plugin's tool is declared only in a session that searches.
    `abilities_fact` off gives None. Whole abilities are kept while they fit
    ABILITY_FACT_MAX_CHARS; one that would pass it and every later one are left out.
    """
    if not config.CFG.abilities_fact:
        return None
    parts = [
        loaded.manifest.ability
        for loaded in current().loaded()
        if loaded.manifest.ability and (lead or not _has_lead_tool(loaded))
    ]
    if not parts:
        return None
    fact = ABILITY_FACT_INTRO + "; ".join(parts) + "."
    if len(fact) <= ABILITY_FACT_MAX_CHARS:
        return fact
    kept: list[str] = []
    for part in parts:
        trial = ABILITY_FACT_INTRO + "; ".join([*kept, part]) + "."
        if len(trial) > ABILITY_FACT_MAX_CHARS:
            break
        kept.append(part)
    return ABILITY_FACT_INTRO + "; ".join(kept) + "." if kept else None


def _has_lead_tool(loaded) -> bool:
    return any(tool.lead for tool in loaded.plugin.tools.values())


def prompt_facts(
    *,
    resets: int,
    summarised: bool,
    personas: Sequence[str] = (),
    voices: Sequence[str] = (),
    voice_moods: bool | None = None,
) -> tuple[list[str], list[str]]:
    """What the enabled plugins add to the system prompt: (the lead facts, the rest in registry
    order). The session shows the lead facts first, and only when it declares the lead tool.

    `resets`, `summarised`, `personas` (the listed persona names) and `voices` (the TTS voices
    last listed) describe the conversation and settings the prompt is for. `voice_moods` is the
    switch as the caller can use it (a session whose engine cannot speak a delivery passes its
    own answer); None is the plain setting. A fact is stripped at its ends and otherwise kept as
    written; one longer than `plugin_fact_max_chars` is left out, and said so once per plugin.
    """
    registry = current()
    on = moods_on() if voice_moods is None else voice_moods
    lead = _facts(registry, registry.lead_facts(), resets, summarised, personas, voices, on)
    return lead, _facts(registry, registry.prompt_facts(), resets, summarised, personas, voices, on)


def _facts(
    registry,
    pairs,
    resets: int,
    summarised: bool,
    personas: Sequence[str],
    voices: Sequence[str],
    voice_moods: bool,
) -> list[str]:
    """The texts of these (plugin, fact) pairs, as prompt_facts says."""
    facts = []
    for loaded, fn in pairs:
        plugin_log = _plugin_log(loaded)
        try:
            fact = fn(_PromptContext(loaded, resets, summarised, personas, voices, voice_moods))
        except PLUGIN_ERRORS as error:
            plugin_log.warning("prompt fact failed: %r", error)
            continue
        if isinstance(fact, str) and fact.strip():
            text = fact.strip()
            limit = config.CFG.plugin_fact_max_chars
            if len(text) > limit:
                if loaded.manifest.name not in registry.oversize_facts:
                    registry.oversize_facts.add(loaded.manifest.name)
                    plugin_log.warning(
                        "prompt fact %s is longer than %d characters (plugin_fact_max_chars); "
                        "left out",
                        _label(fn),
                        limit,
                    )
                continue
            facts.append(text)
        elif (
            fact is not None
            and not isinstance(fact, str)
            and loaded.manifest.name not in registry.fact_complaints
        ):
            registry.fact_complaints.add(loaded.manifest.name)
            plugin_log.warning(
                "prompt fact %s returned a %s; it must return text or None",
                _label(fn),
                type(fact).__name__,
            )
    return facts

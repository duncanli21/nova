"""`speakrail config show`: what a config would start, as JSON, for scripts such as the repository's
scripts/amd/novactl.sh, so they read each engine's files, ports and card from the manifests instead
of keeping their own lists.

Read-only: it detects no hardware and starts nothing. Card vendors and slots come from sysfs.
"""

from __future__ import annotations

import json
from pathlib import Path

from .gpus import PCI, PLATFORM_VENDORS, find_card
from .manifest import Engine, ports_of, render, values_for
from .nova_config import GPU_GUARD_DEFAULT_GB
from .resolver import ConfigError, SetupConfig

MAIN_CARD = "main"  # the detected card; its peak is the config's memory_peak_gib
# Breeze speaks only its saved voices, so a voice name meant for another TTS answers with silence
SAVED_VOICES_ONLY = {"breeze"}


def role_of(
    engine: Engine, config: SetupConfig, role: str, home: Path, models: Path, given: dict
) -> dict:
    overrides = {**config.params.get(engine.id, {}), **given}
    values = values_for(engine, home, models, home / "run" / engine.slug, overrides)
    python = engine.env_dir(home) / "bin" / "python" if engine.python else None
    return {
        "engine": engine.id,
        "params": overrides,
        "needs": [render(need, values, engine.id) for need in engine.needs],
        "ports": ports_of(engine, values),
        "python": str(python) if python else None,
        "gpu_only": engine.gpu_only,
        "card": config.gpu.get(role, MAIN_CARD),
    }


def cards_of(config: SetupConfig, pci: Path) -> list[dict]:
    vendor = PLATFORM_VENDORS.get(config.platform, "")
    slot = find_card(vendor, pci)[1] if vendor else ""
    main = {"name": MAIN_CARD, "vendor": vendor, "pci_slot": slot}
    cards = [{**main, "peak_gib": config.memory_peak_gib}]
    for name in dict.fromkeys(config.gpu.values()):
        vendor, slot, _ = find_card(name, pci)
        peak = config.gpu_peak_gib.get(name)
        cards.append({"name": name, "vendor": vendor, "pci_slot": slot, "peak_gib": peak})
    return cards


def show(
    config: SetupConfig,
    engines: dict[str, Engine],
    home: Path,
    models: Path,
    params: dict | None = None,
    pci: Path = PCI,
    guard: dict | None = None,
) -> dict:
    """each role's engine, files, ports and card; each card's peak; the voice; the GPU guard"""
    params = params or {}
    if unused := set(params) - set(config.engines.values()):
        raise ConfigError(f"--param names {sorted(unused)[0]}, which this config doesn't use")
    missing = sorted(e for e in config.engines.values() if e not in engines)
    if missing:
        raise ConfigError(f"{config.name} names {missing[0]}, which no manifest here defines")
    roles = {
        role: role_of(engines[eid], config, role, home, models, params.get(eid, {}))
        for role, eid in config.engines.items()
    }
    tts = engines[config.engines["tts"]]
    if guard is None:
        guard = {"max_used_gb": GPU_GUARD_DEFAULT_GB, "max_used_gb_by_gpu": {}}
    return {
        "name": config.name,
        "platform": config.platform,
        "roles": roles,
        "cards": cards_of(config, pci),
        "voice": config.harness.get("voice"),
        "voice_pinned": tts.harness.get("worker") in SAVED_VOICES_ONLY,
        "gpu_only": any(r["gpu_only"] for r in roles.values()),
        "gpu_guard": guard,
    }


def parse_params(items: list[str] | None) -> dict[str, dict[str, str]]:
    """--param engine:key=value, as `speakrail run` takes them"""
    params: dict[str, dict[str, str]] = {}
    for item in items or []:
        target, _, rest = item.partition(":")
        key, eq, value = rest.partition("=")
        if not eq or not target:
            raise ConfigError(
                f"--param wants engine:key=value, like asr/audiocpp:threads=2; got {item!r}"
            )
        params.setdefault(target, {})[key] = value
    return params


def main(args) -> int:
    from .config import CFG, gpu_guard
    from .layout import discover as discover_layouts
    from .manifest import ManifestError, discover
    from .ui import error, say

    if not args.config:
        error("config show needs --config NAME")
        return 2
    # as run.paths, which this does not import: speakrail.run loads the benchmark's scipy
    home = Path(CFG.home)
    models = Path(CFG.models_dir or home / "models")
    try:
        configs, _ = discover_layouts(home)
        if args.config not in configs:
            known = ", ".join(sorted(configs))
            raise ConfigError(f"no config named {args.config!r}; known: {known}")
        params = parse_params(args.param)
        guard = gpu_guard(CFG.home)
        out = show(configs[args.config], discover(), home, models, params, guard=guard)
    except (ConfigError, ManifestError) as e:
        error(e)
        return 2
    say(json.dumps(out) if args.json else json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    # novactl's way in: the same command without the whole CLI's imports, a tenth of the start-up
    import argparse
    import sys

    parser = argparse.ArgumentParser(prog="speakrail config show")
    parser.add_argument("--config")
    parser.add_argument("--param", action="append")
    parser.add_argument("--json", action="store_true")
    sys.exit(main(parser.parse_args()))

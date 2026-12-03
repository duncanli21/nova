"""The layout nova.toml names, with the settings it overrides.

`layout = "<preset>"` picks a layout file of nova_core/configs (or <home>/configs); `layout_file`
names a private full one. `[layout_override]` holds the layout file's own tables, merged over it
before the one check every layout file goes through, so the owner keeps only what differs and
gets every later fix of the preset.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import tomllib
from pathlib import Path

from . import config, manifest, nova_config
from .manifest import Engine
from .resolver import ConfigError, SetupConfig, discover_configs, parse_config

# Tables of a layout file whose keys are the layout's to name; each is checked by parse_config
# except where TABLE_KEYS lists the keys.
TABLES = ("engines", "harness", "params", "gpu", "gpu_peak_gib", "run", "fidelity")
SCALARS = {"description": str, "platform": str, "priority": int}
NUMBERS = ("memory_peak_gib", "disk_gib")
OVERRIDABLE = (*SCALARS, *NUMBERS, *TABLES)
# What says what a layout was tested as, or which one it is: a layout that changes them is
# another layout, which `layout_file` names.
FIXED = ("name", "status", "evidence", "download", "patch")
# Given, these replace the layout's table instead of joining it: each key is a card that [gpu]
# names, so the peak of the card an override moved an engine off would be refused.
REPLACED = ("gpu_peak_gib",)
TABLE_KEYS = {"engines": ("asr", "tts", "llm"), "run": ("phrase_cache",)}


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _check_override(where: str, override: dict) -> None:
    """a key that is not an overridable one of the layout file, naming it; never a value"""
    for key, value in override.items():
        if key in FIXED:
            raise ConfigError(
                f"{where}: {nova_config.LAYOUT_OVERRIDE}.{key} cannot be overridden: it says "
                f"which layout this is and what it was tested on (layout_file names another)"
            )
        if key not in OVERRIDABLE:
            raise ConfigError(
                f"{where}: unknown key {nova_config.LAYOUT_OVERRIDE}.{key}; "
                f"known: {', '.join(OVERRIDABLE)}"
            )
        if key in TABLES and not isinstance(value, dict):
            raise ConfigError(f"{where}: {nova_config.LAYOUT_OVERRIDE}.{key} must be a table")
        for sub in value if key in TABLE_KEYS else ():
            if sub not in TABLE_KEYS[key]:
                raise ConfigError(
                    f"{where}: unknown key {nova_config.LAYOUT_OVERRIDE}.{key}.{sub}; "
                    f"known: {', '.join(TABLE_KEYS[key])}"
                )
        kind = SCALARS.get(key)
        ok = _is_number(value) if key in NUMBERS else kind is None or type(value) is kind
        if not ok:
            raise ConfigError(f"{where}: {nova_config.LAYOUT_OVERRIDE}.{key} has the wrong type")


def _check_params(
    where: str, params: dict, layout_engines: dict, engines: dict[str, Engine]
) -> None:
    """an engine that is not one of the layout's, or a param that engine does not have, naming
    it; never a value. Without the engine's manifest only its name can be checked."""
    named = f"{nova_config.LAYOUT_OVERRIDE}.params"
    for engine, values in params.items():
        if engine not in layout_engines.values():
            raise ConfigError(
                f'{where}: unknown engine {named}."{engine}"; '
                f"the layout's engines: {', '.join(sorted(set(layout_engines.values())))}"
            )
        if not isinstance(values, dict):
            raise ConfigError(f'{where}: {named}."{engine}" must be a table')
        if engine not in engines:
            continue
        known = (*engines[engine].params, *(f"port_{port}" for port in engines[engine].ports))
        for key in values:
            if key not in known:
                raise ConfigError(
                    f'{where}: unknown key {named}."{engine}".{key}; known: {", ".join(known)}'
                )


def merge(base: dict, override: dict) -> dict:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict) and key not in REPLACED:
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _leaves(table: dict, prefix: str = "") -> list[str]:
    return [
        leaf
        for key, value in table.items()
        for leaf in (
            _leaves(value, f"{prefix}{key}.") if isinstance(value, dict) else [f"{prefix}{key}"]
        )
    ]


def read_table(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"{path}: {getattr(error, 'strerror', None) or error}") from error


def select(
    configs: dict[str, SetupConfig],
    toml: Path | None,
    choice: nova_config.LayoutChoice,
    engines: dict[str, Engine] | None = None,
) -> tuple[dict[str, SetupConfig], str]:
    """(configs with the chosen layout merged in, its name); the name is "" when nova.toml
    names none. `configs` is not changed. `engines` (manifest.discover's) tells which params an
    engine has; it is read when not given."""
    engines = manifest.discover() if engines is None else engines
    where = str(toml)
    if not (choice.preset or choice.file):
        if choice.override:
            raise ConfigError(
                f"{where}: {nova_config.LAYOUT_OVERRIDE} needs {nova_config.LAYOUT} "
                f"or {nova_config.LAYOUT_FILE}"
            )
        return configs, ""
    if choice.preset and choice.file:
        raise ConfigError(
            f"{where}: {nova_config.LAYOUT} and {nova_config.LAYOUT_FILE} name two layouts; "
            f"keep one"
        )
    if choice.file:
        file = Path(choice.file).expanduser()
        base = read_table(file)
        parse_config(base, str(file), file)
    else:
        if choice.preset not in configs:
            raise ConfigError(
                f"{where}: {nova_config.LAYOUT} names no preset {choice.preset!r}; "
                f"known: {', '.join(sorted(configs))}"
            )
        file = configs[choice.preset].path
        base = read_table(file)
    _check_override(where, choice.override)
    raw = merge(base, choice.override)
    _check_params(where, choice.override.get("params", {}), raw.get("engines", {}), engines)
    merged = parse_config(raw, where, file)
    if choice.file and merged.name in configs and configs[merged.name].path != file:
        # it would take the place of that layout for `--config` and for everything that lists them
        raise ConfigError(
            f"{where}: {nova_config.LAYOUT_FILE}: the file's name is also a layout's in "
            f"nova_core/configs or <home>/configs; give the file another name"
        )
    merged = dataclasses.replace(merged, overridden=tuple(sorted(_leaves(choice.override))))
    return {**configs, merged.name: merged}, merged.name


def discover(home: Path) -> tuple[dict[str, SetupConfig], str]:
    """discover_configs with the layout nova.toml names merged in -> (configs, that layout's
    name or "")"""
    toml, choice = config.layout_choice()
    return select(discover_configs(home=home), toml, choice)


def effective(c: SetupConfig) -> dict[str, object]:
    """every setting of the layout as "table.key" (params: "params.<engine>.<key>") -> its value"""
    values: dict[str, object] = {
        "description": c.description,
        "platform": c.platform,
        "priority": c.priority,
        "memory_peak_gib": c.memory_peak_gib,
        "disk_gib": c.disk_gib,
    }
    tables = {
        "engines": c.engines,
        "harness": c.harness,
        "gpu": c.gpu,
        "gpu_peak_gib": c.gpu_peak_gib,
        "run": {"phrase_cache": c.phrase_cache},
        "fidelity": c.fidelity,
    }
    for engine, params in c.params.items():
        values.update({f"params.{engine}.{key}": value for key, value in params.items()})
    for table, entries in tables.items():
        values.update({f"{table}.{key}": value for key, value in entries.items()})
    return dict(sorted(values.items(), key=lambda item: _order(item[0])))


def _order(key: str) -> tuple[int, str]:
    return OVERRIDABLE.index(key.partition(".")[0]), key


def describe(c: SetupConfig) -> list[str]:
    """the layout's settings, each with what gave it: nova.toml or the layout file"""
    count = len(c.overridden)
    if count:
        head = f"{count} setting{'s' * (count != 1)} from nova.toml, the rest from the preset"
    else:
        head = "no settings from nova.toml"
    lines = [f"Layout    {c.name}: {head}"]
    for key, value in effective(c).items():
        source = "nova.toml" if key in c.overridden else c.name
        lines.append(f"  {key} = {json.dumps(value)}  [{source}]")
    return lines


def main(args) -> int:
    """`speakrail config layout`: the effective layout and where each value came from"""
    from .config import CFG
    from .ui import error, say

    try:
        configs, chosen = discover(Path(CFG.home))
        name = args.config or chosen
        if not name:
            raise ConfigError(
                'nova.toml names no layout (layout = "<preset>"); '
                "--config NAME shows one as shipped"
            )
        if name not in configs:
            raise ConfigError(f"no config named {name!r}; known: {', '.join(sorted(configs))}")
    except ConfigError as e:
        error(e)
        return 2
    say("\n".join(describe(configs[name])))
    return 0


if __name__ == "__main__":
    # novactl's way in: the name of the layout nova.toml names, or nothing
    import sys

    from .config import CFG

    try:
        print(discover(Path(CFG.home))[1])
    except ConfigError as e:
        print(e)
        sys.exit(1)

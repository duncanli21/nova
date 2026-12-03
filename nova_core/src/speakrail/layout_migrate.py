"""`speakrail config migrate FILE`: the nova.toml lines that give a private layout file over the
nearest preset. It prints them; the owner decides what goes into nova.toml."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import nova_config
from .layout import NUMBERS, OVERRIDABLE, REPLACED, SCALARS, effective, merge, read_table
from .resolver import ConfigError, SetupConfig, parse_config

BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
SCALAR_KEYS = (*SCALARS, *NUMBERS)
NOT_REMOVABLE = "the preset's stay; an override cannot remove a setting"
NOT_SETTABLE = "an override cannot set it; layout_file can"


def _same(a: object, b: object) -> bool:
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def _diff(base: dict, other: dict) -> dict:
    """what to set over `base` to have the values of `other`; the tables REPLACED name whole"""
    out: dict = {}
    for key, value in other.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            if key in REPLACED and value != base[key]:
                out[key] = value
            elif sub := _diff(base[key], value):
                out[key] = sub
        elif not (key in base and _same(base[key], value)):
            out[key] = value
    return out


def _count(table: dict) -> int:
    return sum(_count(v) if isinstance(v, dict) else 1 for v in table.values())


def _plan(raw: dict, private: SetupConfig, preset: SetupConfig) -> tuple[dict, list[str]]:
    """(the overrides that give `raw` over the preset, the notes on what they cannot)"""
    base = read_table(preset.path)
    override = _diff(base, {key: raw[key] for key in OVERRIDABLE if key in raw})
    merged = parse_config(merge(base, override), str(private.path), private.path)
    notes = []
    absent = sorted(set(effective(merged)) - set(effective(private)))
    if absent:
        notes.append(f"not carried: {', '.join(absent)} ({NOT_REMOVABLE})")
    for key, mine, theirs in (
        ("status", private.status, merged.status),
        ("download", private.downloads, merged.downloads),
        ("patch", private.patches, merged.patches),
    ):
        if mine != theirs:
            notes.append(f"not carried: {key} ({NOT_SETTABLE if mine else NOT_REMOVABLE})")
    return override, notes


def _key(name: str) -> str:
    return name if BARE_KEY.fullmatch(name) else json.dumps(name)


def _value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "[" + ", ".join(_value(v) for v in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def _tables(path: str, table: dict) -> list[str]:
    own = [f"{_key(k)} = {_value(v)}" for k, v in table.items() if not isinstance(v, dict)]
    lines = ["", f"[{path}]", *own] if own else []
    for key, value in table.items():
        if isinstance(value, dict):
            lines += _tables(f"{path}.{_key(key)}", value)
    return lines


def render(file: Path, preset: str, override: dict, notes: list[str]) -> str:
    lines = [
        f"# {file.name} over {preset}: keep `{nova_config.LAYOUT}` above the first [table] "
        "of nova.toml",
        f"{nova_config.LAYOUT} = {_value(preset)}",
    ]
    section = nova_config.LAYOUT_OVERRIDE
    scalars = {k: v for k, v in override.items() if k in SCALAR_KEYS}
    lines += _tables(section, scalars) if scalars else []
    for key in OVERRIDABLE:
        if isinstance(override.get(key), dict):
            lines += _tables(f"{section}.{key}", override[key])
    if notes:
        lines += ["", *(f"# {note}" for note in notes)]
    return "\n".join(lines) + "\n"


def migrate(file: Path, presets: dict[str, SetupConfig], preset: str = "") -> str:
    """the nova.toml lines for the private layout `file`, over `preset` or else the preset of its
    platform that differs from it in the fewest settings"""
    raw = read_table(file)
    private = parse_config(raw, str(file), file)
    if preset:
        if preset not in presets:
            raise ConfigError(f"no preset {preset!r}; known: {', '.join(sorted(presets))}")
        override, notes = _plan(raw, private, presets[preset])
        return render(file, preset, override, notes)
    plans = {
        name: _plan(raw, private, c)
        for name, c in presets.items()
        if c.platform == private.platform
    }
    if not plans:
        raise ConfigError(f"no preset for platform {private.platform}")
    name = min(plans, key=lambda n: (_count(plans[n][0]) + len(plans[n][1]), n))
    return render(file, name, *plans[name])


def main(args) -> int:
    """`speakrail config migrate FILE [--preset NAME]`: prints, writes nothing"""
    from .config import REPO_ROOT
    from .resolver import discover_configs
    from .ui import error

    if not args.target:
        error("config migrate needs the layout file: speakrail config migrate FILE")
        return 2
    try:
        presets = discover_configs([REPO_ROOT / "configs"])
        text = migrate(Path(args.target).expanduser(), presets, args.preset or "")
    except ConfigError as e:
        error(e)
        return 2
    print(text, end="")
    return 0

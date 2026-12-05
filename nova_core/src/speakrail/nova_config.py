"""Reading nova.toml, Nova's user-facing config file.

This module never imports config.py (config.py imports it) and never reads the environment:
config.py resolves the paths and passes in the types of the Config fields.
"""

from __future__ import annotations

import logging
import tomllib
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

PLUGINS = "plugins"
# A table of earlier versions ([personas.<name>] voice): read past, with a warning.
PERSONAS = "personas"
GROUP_OR_OTHERS = 0o077
EXPORT_PREFIX = "export "


LAYOUT = "layout"
LAYOUT_FILE = "layout_file"
LAYOUT_OVERRIDE = "layout_override"
# What `read` leaves to `read_layout`: the layout is not a setting of Config.
LAYOUT_KEYS = (LAYOUT, LAYOUT_FILE, LAYOUT_OVERRIDE)

GPU_GUARD = "gpu_guard"
# The guard's per-card table has a key for any card a layout names, so `read` leaves the section
# to `read_gpu_guard`, which knows both keys.
GPU_GUARD_LIMIT = "max_used_gb"
GPU_GUARD_BY_GPU = "max_used_gb_by_gpu"
# A desktop alone (compositor, shell, browser) holds about 2 GB and a running game takes many, so
# this lets a bare desktop start and still catches a game.
GPU_GUARD_DEFAULT_GB = 3.0


@dataclass(frozen=True)
class LayoutChoice:
    """the layout nova.toml names: a preset or a private file, and what it overrides"""

    preset: str = ""
    file: str = ""
    override: dict = field(default_factory=dict)


class SettingsError(ValueError):
    """the settings did not load (config.CFG, at import): defined here so a caller can catch it
    around that import"""


# One warning per file and problem, however often a secret is looked up.
_warned: set[tuple[Path, object]] = set()

# section -> {TOML key: Config field}. Left out on purpose: TUNED and SETTINGS_ONLY fields, and the
# settings of abilities that become plugins, which stay environment variables until they move.
SECTIONS: dict[str, dict[str, str]] = {
    "assistant": {
        "name": "assistant_name",
        "persona": "persona",
        "voice": "voice",
        "home_city": "home_city",
        "timezone": "home_timezone",
        "extra_facts": "extra_facts",
        "abilities_fact": "abilities_fact",
    },
    "wake": {
        "word": "wake",
        "variants": "wake_variants",
        "timeout_s": "wake_timeout_s",
        "gap_ms": "wake_gap_ms",
        "in_phrase": "wake_in_phrase",
    },
    "dictation": {
        "enabled": "dictation",
        "settle_ms": "dictation_settle_ms",
        "max_seconds": "dictation_max_seconds",
        "typer": "dictation_typer",
        "cleanup": "dictation_cleanup",
        "selection_tools": "dictation_selection_tools",
        "selection_max_chars": "dictation_selection_max_chars",
    },
    "turns": {
        "silence_ms": "silence_ms",
        "turn_tau": "turn_tau",
        "spec_tau": "spec_tau",
        "early_tau": "early_tau",
        "early_retest": "early_retest",
        "commit_extra_frames": "commit_extra_frames",
        "hold_first_audio": "hold_first_audio",
        "hold_first_audio_max_ms": "hold_first_audio_max_ms",
        "hold_first_audio_tau": "hold_first_audio_tau",
    },
    "tts": {
        "default_voices": "default_voices",
    },
    "voice_design": {
        "text": "voice_design_text",
        "seconds": "voice_design_seconds",
        "cfg": "voice_design_cfg",
    },
    "audio": {
        "duck_gain": "duck_gain",
        "duck_frames": "duck_frames",
        "duck_tau": "duck_tau",
        "duck_word_s": "duck_word_s",
        "echo_window_s": "echo_window_s",
    },
    "context": {
        "max_ctx": "max_ctx",
    },
    "stack": {
        "models_dir": "models_dir",
        "ui_host": "ui_host",
        "ui_port": "ui_port",
        "platform": "platform",
    },
    "access": {
        "require_key": "require_key",
        "allowed_hosts": "allowed_hosts",
    },
    "logging": {
        "sessions_dir": "sessions_dir",
        "session_audio": "session_audio",
    },
}


def check_type(path: Path, name: str, kind: str, value: object) -> object:
    """The value as the Config field type `kind` (str, bool, int or float), else ValueError.

    The error never shows the value: a plugin setting can hold the owner's address or position.
    """
    is_number = isinstance(value, int | float) and not isinstance(value, bool)
    ok = {
        "str": isinstance(value, str),
        "bool": isinstance(value, bool),
        "int": isinstance(value, int) and not isinstance(value, bool),
        "float": is_number,
    }[kind]
    if not ok:
        raise ValueError(f"{path}: {name} must be {kind}")
    return float(value) if kind == "float" else value


def _parse(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ValueError(f"{path}: {error}") from error


def _plugin_tables(path: Path, parsed: dict) -> dict[str, object]:
    # An entry that is not a table is left for the plugin loader to report, so one bad entry
    # costs that plugin and not the whole config.
    tables = parsed.get(PLUGINS, {})
    if not isinstance(tables, dict):
        raise ValueError(f"{path}: {PLUGINS} must be a table")
    return tables


def present(path: Path, keys: Collection[str]) -> list[str]:
    """those of `keys` ("section.key") that the file sets, in the order given"""
    parsed = _parse(path)
    return [
        key
        for key in keys
        if isinstance(parsed.get(key.partition(".")[0]), dict)
        and key.partition(".")[2] in parsed[key.partition(".")[0]]
    ]


def read(path: Path, kinds: Mapping[str, str], moved: Collection[str] = ()) -> dict[str, object]:
    """{Config field: value} for the settings in the file; `kinds` maps each field to its type.
    A key of `moved` ("section.key") is a setting that went elsewhere: skipped, not refused."""
    values: dict[str, object] = {}
    parsed = _parse(path)
    _plugin_tables(path, parsed)
    for section, table in parsed.items():
        if section == PLUGINS or section in (*LAYOUT_KEYS, GPU_GUARD):
            continue
        if section == PERSONAS:
            _warn_once(
                path,
                PERSONAS,
                "%s: [%s.<name>] is no longer used: a persona never picks a voice, the voice is "
                "the one picked in the drawer or by saying so (or `voice` in [assistant])",
                path,
                PERSONAS,
            )
            continue
        keys = SECTIONS.get(section)
        if keys is None:
            raise ValueError(f"{path}: unknown section [{section}]")
        if not isinstance(table, dict):
            raise ValueError(f"{path}: [{section}] must be a table")
        for key, value in table.items():
            if f"{section}.{key}" in moved:
                continue
            if key not in keys:
                raise ValueError(f"{path}: unknown setting {section}.{key}")
            field = keys[key]
            values[field] = check_type(path, f"{section}.{key}", kinds[field], value)
    return values


def read_layout(path: Path) -> LayoutChoice:
    """The layout the file names; the override tables are checked by `speakrail.layout`, which
    knows the layout's keys."""
    parsed = _parse(path)
    names: dict[str, str] = {}
    for key in (LAYOUT, LAYOUT_FILE):
        if key in parsed:
            if not isinstance(parsed[key], str) or not parsed[key].strip():
                raise ValueError(f"{path}: {key} must be a non-empty text")
            names[key] = parsed[key]
    override = parsed.get(LAYOUT_OVERRIDE, {})
    if not isinstance(override, dict):
        raise ValueError(f"{path}: {LAYOUT_OVERRIDE} must be a table")
    return LayoutChoice(names.get(LAYOUT, ""), names.get(LAYOUT_FILE, ""), override)


def read_gpu_guard(path: Path | None) -> dict[str, object]:
    """The [gpu_guard] table as `config.gpu_guard` returns it: `max_used_gb`, the default when the
    file leaves it out, and `max_used_gb_by_gpu`. A bad setting names the file and the key, never
    the value: a limit is the owner's to set and the message travels into a start's output.
    """
    table = _parse(path).get(GPU_GUARD, {}) if path else {}
    if not isinstance(table, dict):
        raise ValueError(f"{path}: [{GPU_GUARD}] must be a table")
    guard: dict[str, object] = {GPU_GUARD_LIMIT: GPU_GUARD_DEFAULT_GB, GPU_GUARD_BY_GPU: {}}
    for key, value in table.items():
        if key == GPU_GUARD_LIMIT:
            guard[key] = _guard_limit(str(path), f"{GPU_GUARD}.{key}", value)
        elif key == GPU_GUARD_BY_GPU:
            if not isinstance(value, dict):
                raise ValueError(f"{path}: {GPU_GUARD}.{key} must be a table")
            guard[key] = {
                card: _guard_limit(str(path), f"{GPU_GUARD}.{key}.{card}", limit)
                for card, limit in value.items()
            }
        else:
            raise ValueError(f"{path}: unknown setting {GPU_GUARD}.{key}")
    return guard


def _guard_limit(where: str, name: str, value: object) -> float:
    # zero or less would call every card free, which is the one failure the guard exists to stop
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        raise ValueError(f"{where}: {name} must be a number greater than 0")
    return float(value)


def read_plugins(path: Path) -> dict[str, object]:
    """The raw [plugins] entries, for the plugin loader to validate."""
    return _plugin_tables(path, _parse(path))


def _warn_once(path: Path, problem: object, message: str, *args: object) -> None:
    if (path, problem) not in _warned:
        _warned.add((path, problem))
        log.warning(message, *args)


def _parse_secret(line: str) -> tuple[str, str] | None:
    """(NAME, value) of a KEY=value line, else None. A value may contain '#'."""
    name, equals, value = line.removeprefix(EXPORT_PREFIX).partition("=")
    name, value = name.strip(), value.strip()
    if not equals or not name or " " in name:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return name, value


def read_secrets(path: Path) -> dict[str, str]:
    """{NAME: value} from a KEY=value file; a missing file gives {}."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except UnicodeDecodeError as error:
        raise ValueError(f"{path}: not valid UTF-8 ({error.reason})") from error
    except OSError as error:
        _warn_once(
            path,
            "unreadable",
            "%s cannot be read (%s); its secrets are ignored",
            path,
            error.strerror,
        )
        return {}
    if path.stat().st_mode & GROUP_OR_OTHERS:
        _warn_once(
            path,
            "mode",
            "%s can be read by other users; restrict it with: chmod 600 %s",
            path,
            path,
        )
    secrets: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parsed = _parse_secret(stripped)
        if parsed is None:
            _warn_once(path, number, "%s, line %d is not KEY=value and is ignored", path, number)
        else:
            secrets[parsed[0]] = parsed[1]
    return secrets

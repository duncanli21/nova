"""Finds plugin folders, validates them against the user's config and imports them.

A plugin that cannot load is skipped with a reason and never raises: Nova must start without it.
A reason names an exception by its type only: its text may hold a setting's value or a secret,
and reasons are logged, printed and listed. Nothing here names a plugin; core asks the registry
for tools, handlers, facts and slot providers.
"""

from __future__ import annotations

import contextlib
import copy
import importlib
import importlib.util
import logging
import re
import sys
import tomllib
import types
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .. import nova_config
from ..config import PLUGIN_ENV_PREFIX, SECRET_NAME, SYSTEM_VARIABLE_PREFIXES, SYSTEM_VARIABLES
from ..plugin_api import AppContext, Listener, Plugin, PluginError
from .ingress import listener_problem
from .lead import claim_note, gate_problem, load_problem
from .registry import NAMESPACE, PLUGIN_ERRORS, Loaded, Manifest, Registry, Status, log
from .slot_check import fill_names, slot_problem

MANIFEST = "plugin.toml"
ENTRY = "plugin.py"
NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
# Folders named like this hold templates, caches or editor files, never a plugin.
IGNORED_PREFIXES = ("_", ".")
ENABLED = "enabled"
SCALAR_KINDS = {bool: "bool", int: "int", float: "float", str: "str"}
# Manifest keys whose value is a list of strings.
STRING_LISTS = ("contacts", "secrets", "python_requires")
# Manifest keys a plugin may leave out.
OPTIONAL_KEYS = ("config", "agent_purposes", "ability")
MANIFEST_KEYS = ("name", "description", "version", "hosted_model", *OPTIONAL_KEYS, *STRING_LISTS)
# The one value the optional `agent_purposes` may have: answering is core's hand-off alone.
CODE_PURPOSES = ("code",)


@contextlib.contextmanager
def quiet_skips():
    """Keep the loader's skip warnings off the console while the caller shows the reasons itself.

    `setLevel`, not the attribute: the logger caches what it may emit; only `setLevel` clears it.
    """
    previous = log.level
    log.setLevel(logging.ERROR)
    try:
        yield
    finally:
        log.setLevel(previous)


def _string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _flat_value(value: object) -> bool:
    if isinstance(value, list):
        return len({type(i) for i in value}) <= 1 and all(type(i) in SCALAR_KINDS for i in value)
    return type(value) in SCALAR_KINDS


def _config_problem(config: object) -> str:
    """[config] is flat so every override can be checked against the type of its default."""
    if not isinstance(config, dict):
        return "[config] must be a table"
    if ENABLED in config:
        return f"[config] cannot define {ENABLED!r}: it is the switch"
    for key, value in config.items():
        if not _flat_value(value):
            return f"[config] {key} must be a string, boolean, number or a list of one of those"
    return ""


def _reserved_secret(name: str) -> bool:
    return (
        not SECRET_NAME.fullmatch(name)
        or name in SYSTEM_VARIABLES
        or name.startswith(SYSTEM_VARIABLE_PREFIXES)
    )


def _string_lists_problem(raw: dict) -> str:
    for key in STRING_LISTS:
        if not _string_list(raw.get(key)):
            return f"{key} must be a list of strings"
    return ""


def _secret_problem(raw: dict) -> str:
    if any(_reserved_secret(secret) for secret in raw["secrets"]):
        return (
            "secrets must be upper-case variable names and none a system variable "
            "(it would be removed from every child process)"
        )
    return ""


def _ability_problem(raw: dict) -> str:
    """The optional ability is one line of plain words for the prompt."""
    if "ability" not in raw:
        return ""
    if not isinstance(raw["ability"], str):
        return "ability must be a string"
    if "\n" in raw["ability"] or "\r" in raw["ability"]:
        return "ability must be one line"
    return ""


def _manifest_problem(raw: dict, folder: Path) -> str:
    if unknown := sorted(raw.keys() - set(MANIFEST_KEYS)):
        return f"unknown keys {', '.join(map(repr, unknown))}"
    for key in ("name", "description", "version"):
        if not isinstance(raw.get(key), str):
            return f"{key} must be a string"
    if not isinstance(raw.get("hosted_model"), bool):
        return "hosted_model must be true or false"
    if problem := _string_lists_problem(raw):
        return problem
    if problem := _secret_problem(raw):
        return problem
    if raw.get("agent_purposes", list(CODE_PURPOSES)) != list(CODE_PURPOSES):
        return 'agent_purposes may list only "code"'
    if problem := _ability_problem(raw):
        return problem
    if problem := _config_problem(raw.get("config", {})):
        return problem
    if not NAME_PATTERN.fullmatch(folder.name):
        return f"the folder name must match {NAME_PATTERN.pattern}"
    if raw["name"] != folder.name:
        return f"name {raw['name']!r} must equal the folder name {folder.name!r}"
    return ""


def read_manifest(folder: Path) -> Manifest:
    """The manifest of a plugin folder; ValueError carries the reason it is not usable."""
    path = folder / MANIFEST
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"{path}: {error}") from error
    if problem := _manifest_problem(raw, folder):
        raise ValueError(f"{path}: {problem}")
    return Manifest(
        name=raw["name"],
        description=raw["description"],
        version=raw["version"],
        contacts=tuple(raw["contacts"]),
        hosted_model=raw["hosted_model"],
        secrets=tuple(raw["secrets"]),
        python_requires=tuple(raw["python_requires"]),
        defaults=MappingProxyType(copy.deepcopy(raw.get("config", {}))),
        folder=folder,
        agent_purposes=CODE_PURPOSES if "agent_purposes" in raw else (),
        ability=raw.get("ability", "").strip(),
    )


def _unique(dirs: Sequence[Path]) -> list[Path]:
    """The directories once each, by real path: the same folder twice is not a name clash."""
    seen: set[Path] = set()
    unique = []
    for directory in dirs:
        try:
            real = directory.resolve()
        except (OSError, RuntimeError):
            real = directory
        if real not in seen:
            seen.add(real)
            unique.append(directory)
    return unique


def _only_leftovers(folder: Path) -> bool:
    """A folder with no manifest that holds nothing but bytecode caches or dot entries, however
    deep: what is left when a branch switch removes a plugin's files and not the ignored cache.
    An empty folder is not this."""

    def leftover(path: Path) -> bool:
        return any(part == "__pycache__" or part.startswith(".") for part in path.parts)

    try:
        if (folder / MANIFEST).exists() or not any(True for _ in folder.iterdir()):
            return False
        return not any(
            f.is_file() and not leftover(f.relative_to(folder)) for f in folder.rglob("*")
        )
    except OSError:
        # One unreadable folder is reported on its own by the scan, not by hiding every plugin.
        return False


def _scan(dirs: Sequence[Path]) -> tuple[dict[str, list[Path]], list[Status]]:
    """Plugin folders by name in directory order, and a skipped status per unreadable directory."""
    found: dict[str, list[Path]] = {}
    unreadable: list[Status] = []
    for directory in _unique(dirs):
        try:
            entries = sorted(directory.iterdir()) if directory.is_dir() else []
            folders = [
                f
                for f in entries
                if f.is_dir() and not f.name.startswith(IGNORED_PREFIXES) and not _only_leftovers(f)
            ]
        except OSError as error:
            reason = f"cannot be read: {type(error).__name__}: {error.strerror or error}"
            unreadable.append(Status(str(directory), "skipped", reason, None))
            continue
        for folder in folders:
            found.setdefault(folder.name, []).append(folder)
    return found, unreadable


def discover(dirs: Sequence[Path]) -> tuple[dict[str, Manifest], list[Status]]:
    """The usable manifests by plugin name, and a `skipped` status for each folder that is not."""
    manifests: dict[str, Manifest] = {}
    found, statuses = _scan(dirs)
    for name, folders in found.items():
        if len(folders) > 1:
            where = " and ".join(str(f) for f in folders)
            statuses.append(Status(name, "skipped", f"found in more than one place: {where}", None))
            continue
        try:
            manifests[name] = read_manifest(folders[0])
        except ValueError as error:
            statuses.append(Status(name, "skipped", str(error), None))
    return manifests, statuses


def declared_secrets(dirs: Sequence[Path]) -> set[str]:
    """Every secret name any plugin.toml in `dirs` lists, whether or not that plugin can load.

    Only the folders the loader looks at count: one starting with `_` or `.` is never a plugin,
    so a plugin set aside by renaming it that way no longer has its secret kept out.

    Read leniently, the `secrets` list alone: a plugin skipped for a duplicate folder, a bad field
    or a failed check still has its secret kept out of child processes. A name the manifest rule
    refuses (a system variable) is not returned, and an unreadable manifest adds nothing.
    """
    names: set[str] = set()
    found, _ = _scan(dirs)
    for folders in found.values():
        for folder in folders:
            try:
                listed = tomllib.loads((folder / MANIFEST).read_text(encoding="utf-8")).get(
                    "secrets"
                )
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
                continue
            if isinstance(listed, list):
                names.update(s for s in listed if isinstance(s, str) and not _reserved_secret(s))
    return names


def _check_value(source: str, name: str, key: str, default: object, value: object) -> object:
    """`value` as the type of `default`; ValueError starts with `source`, the file or variable."""
    where = f"plugins.{name}.{key}"
    if isinstance(default, list):
        # An empty default list has no element type: its items are strings.
        kind = SCALAR_KINDS[type(default[0]) if default else str]
        if not isinstance(value, list):
            raise ValueError(f"{source}: {where} must be list")
        return [
            nova_config.check_type(Path(source), f"{where} item {i}", kind, item)
            for i, item in enumerate(value)
        ]
    return nova_config.check_type(Path(source), where, SCALAR_KINDS[type(default)], value)


def merged_config(manifest: Manifest, table: Mapping, source: str) -> dict[str, object]:
    """The manifest defaults overridden by the user's table; ValueError names the bad key."""
    merged = copy.deepcopy(dict(manifest.defaults))
    unknown = sorted(k for k in table if k != ENABLED and k not in manifest.defaults)
    if unknown:
        keys = ", ".join(f"plugins.{manifest.name}.{k}" for k in unknown)
        raise ValueError(f"{source}: unknown setting{'s' if len(unknown) > 1 else ''} {keys}")
    for key, value in table.items():
        if key != ENABLED:
            merged[key] = _check_value(source, manifest.name, key, manifest.defaults[key], value)
    return merged


def _normal(text: str) -> str:
    return text.upper().replace("-", "_")


def _setting_named(manifest: Manifest, text: str) -> str | None:
    """The `enabled` switch or the [config] key a variable's tail spells."""
    return next((k for k in (ENABLED, *manifest.defaults) if _normal(k) == text), None)


def _variable_value(variable: str, name: str, key: str, default: object, text: str) -> object:
    if isinstance(default, str):
        return text  # a string setting keeps its text: a city of 1234 is not a number
    try:
        value = tomllib.loads(f"v = {text}")["v"]
    except Exception as error:
        # Neither the text nor the parser's message, which can quote it: the setting may be private.
        raise ValueError(f"{variable}: plugins.{name}.{key} is not a TOML value") from error
    return _check_value(variable, name, key, default, value)


def _read_variable(
    variable: str, text: str, manifests: Mapping[str, Manifest]
) -> tuple[str, str, object] | tuple[str, str]:
    """(plugin, key, value) of a NOVA_PLUGIN_* variable, or (plugin, problem); ('', '') if none."""
    tail = variable[len(PLUGIN_ENV_PREFIX) :]
    owners = [
        n for n in sorted(manifests, key=len, reverse=True) if tail.startswith(_normal(n) + "_")
    ]
    for name in owners:
        key = _setting_named(manifests[name], tail[len(name) + 1 :])
        if key:
            default = False if key == ENABLED else manifests[name].defaults[key]
            try:
                return name, key, _variable_value(variable, name, key, default, text)
            except ValueError as error:
                return name, str(error)
    return (
        (owners[0], f"{variable} names no setting of plugin {owners[0]!r}") if owners else ("", "")
    )


def _apply_variables(
    overrides: Mapping[str, str], manifests: Mapping[str, Manifest]
) -> tuple[dict[str, dict[str, object]], dict[str, str]]:
    """The settings the variables give each discovered plugin, and the first problem per plugin."""
    values: dict[str, dict[str, object]] = {}
    problems: dict[str, str] = {}
    for variable in sorted(overrides):
        if not variable.startswith(PLUGIN_ENV_PREFIX):
            continue
        found = _read_variable(variable, overrides[variable], manifests)
        if not found[0]:
            continue
        values.setdefault(found[0], {})
        if len(found) == 3:
            values[found[0]][found[1]] = found[2]
        else:
            problems.setdefault(found[0], found[1])
    return values, problems


def _unmet(names: Collection[str]) -> list[str]:
    """The requirements that are not importable, each with why when the check itself failed."""
    unmet = []
    for name in names:
        try:
            found = importlib.util.find_spec(name)
        except PLUGIN_ERRORS as error:
            # find_spec imports the parent of a dotted name, and that import can fail any way.
            unmet.append(f"{name} ({type(error).__name__})")
        else:
            if found is None:
                unmet.append(name)
    return unmet


def _forget_all() -> None:
    for name in [n for n in sys.modules if n == NAMESPACE or n.startswith(NAMESPACE + ".")]:
        del sys.modules[name]


def _forget(name: str) -> None:
    """Drop a plugin's modules so the next import runs its code again."""
    prefix = f"{NAMESPACE}.{name}"
    for loaded_name in [n for n in sys.modules if n == prefix or n.startswith(prefix + ".")]:
        del sys.modules[loaded_name]


def _import(manifest: Manifest) -> types.ModuleType:
    """Run plugin.py as nova_plugins.<name>, a package over the plugin's folder.

    The namespace keeps a plugin called `calendar` from shadowing the standard library, and the
    package search path lets the plugin import its own files relatively.
    """
    name = f"{NAMESPACE}.{manifest.name}"
    sys.modules.setdefault(NAMESPACE, types.ModuleType(NAMESPACE)).__path__ = []
    _forget(manifest.name)
    importlib.invalidate_caches()
    spec = importlib.util.spec_from_file_location(
        name, manifest.folder / ENTRY, submodule_search_locations=[str(manifest.folder)]
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot import {manifest.folder / ENTRY}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        # Also KeyboardInterrupt: the half-run module must not stay importable.
        _forget(manifest.name)
        raise
    return module


def _import_problem(manifest: Manifest) -> tuple[Plugin | None, str]:
    try:
        module = _import(manifest)
    except PluginError as error:
        return None, str(error)
    except PLUGIN_ERRORS as error:
        return None, f"import failed: {type(error).__name__}"
    plugin = getattr(module, "plugin", None)
    if not isinstance(plugin, Plugin):
        _forget(manifest.name)
        return None, f"{ENTRY} must define `plugin = Plugin()`"
    return plugin, ""


def _conflict(plugin: Plugin, registry: Registry, reserved: Collection[str]) -> str:
    for name in plugin.tools:
        if name in reserved:
            return f"tool {name!r} is a built-in tool"
        if owner := registry.owner_of_tool(name):
            return f"tool {name!r} is already registered by plugin {owner!r}"
    return ""


def _shadowed_slots(plugin: Plugin, registry: Registry) -> str:
    """A note for the slots an earlier plugin already provides: the first provider keeps them."""
    return "; ".join(
        f"slot {slot!r} is already provided by plugin {owner!r}"
        for slot in plugin.providers
        if (owner := registry.owner_of_slot(slot))
    )


def _check_problem(loaded: Loaded, context: Callable[[Loaded], AppContext]) -> str:
    if not loaded.plugin.checks:
        return ""
    try:
        ctx = context(loaded)
    except PLUGIN_ERRORS as error:
        return f"no context could be built: {type(error).__name__}"
    for check in loaded.plugin.checks:
        label = getattr(check, "__name__", "check")
        try:
            reason = check(ctx)
        except PLUGIN_ERRORS as error:
            return f"check {label} failed: {type(error).__name__}"
        if reason is None:
            continue
        if isinstance(reason, str) and reason:
            return reason
        return f"check {label} returned {reason!r}; it must return None or a reason string"
    return ""


@dataclass
class _Run:
    """What one `load` call works with."""

    manifests: Mapping[str, Manifest]
    problems: Mapping[str, Status]
    variables: Mapping[str, Mapping[str, object]]
    variable_problems: Mapping[str, str]
    registry: Registry
    reserved: Collection[str]
    context: Callable[[Loaded], AppContext]
    source: str

    def status(self, name: str, entry: object) -> Status:
        if name in self.problems:
            return self.problems[name]
        manifest = self.manifests.get(name)
        if manifest is None:
            return Status(name, "skipped", "no such plugin", None)
        if name in self.variable_problems:
            return Status(name, "skipped", self.variable_problems[name], manifest)
        if not isinstance(entry, Mapping):
            reason = f"{self.source}: plugins.{name} must be a table"
            return Status(name, "skipped", reason, manifest)
        table = {**entry, **self.variables.get(name, {})}
        enabled = table.get(ENABLED, False)
        if not isinstance(enabled, bool):
            reason = f"{self.source}: plugins.{name}.{ENABLED} must be true or false"
            return Status(name, "skipped", reason, manifest)
        return self._load(manifest, table) if enabled else Status(name, "off", "", manifest)

    def _load(self, manifest: Manifest, table: Mapping) -> Status:
        """Validate and import one enabled plugin; it enters the registry only when all passed."""
        name = manifest.name
        try:
            config = merged_config(manifest, table, self.source)
        except ValueError as error:
            return Status(name, "skipped", str(error), manifest)
        if unmet := _unmet(manifest.python_requires):
            reason = f"python packages not installed or not importable: {', '.join(unmet)}"
            return Status(name, "skipped", reason, manifest)
        plugin, problem = _import_problem(manifest)
        if plugin is None:
            return Status(name, "skipped", problem, manifest)
        loaded = Loaded(manifest, plugin, MappingProxyType(config))
        problem = (
            _conflict(plugin, self.registry, self.reserved)
            or gate_problem(loaded)
            or _check_problem(loaded, self.context)
            or fill_names(loaded, self.context)
            or load_problem(loaded, self.context, self.registry)
        )
        ingress: dict[str, Listener] = {}
        if not problem:
            problem, ingress = listener_problem(loaded, self.context, self.registry)
        built: dict[str, object] = {}
        if not problem:
            problem, built = slot_problem(loaded, self.registry, self.context, self.reserved)
        if problem:
            # A provider or check may have spawned; a skipped plugin never reaches the registry,
            # so nothing else would cancel it.
            loaded.work.stop()
            _forget(name)
            return Status(name, "skipped", problem, manifest)
        notes = (_shadowed_slots(plugin, self.registry), claim_note(plugin, self.registry))
        note = "; ".join(n for n in notes if n)
        self.registry.add(loaded, declined=set(plugin.providers) - set(built), ingress=ingress)
        self.registry.built_slots.update(built)
        return Status(name, "on", "", manifest, note)


def load(
    dirs: Sequence[Path],
    tables: Mapping[str, object],
    *,
    overrides: Mapping[str, str] = MappingProxyType({}),
    reserved_tools: Collection[str],
    context: Callable[[Loaded], AppContext],
    source: str = "nova.toml",
) -> Registry:
    """The registry of the plugins enabled in `tables` and `overrides`.

    `tables` are the [plugins] entries of the file; `overrides` are the NOVA_PLUGIN_* variables
    as {name: text}. Plugins load in file order, then those only the variables mention in name
    order. Every failure becomes a `skipped` status; a plugin that is skipped registers nothing.
    """
    _forget_all()
    manifests, found_problems = discover(dirs)
    variables, variable_problems = _apply_variables(overrides, manifests)
    registry = Registry()
    run = _Run(
        manifests,
        {s.name: s for s in found_problems},
        variables,
        variable_problems,
        registry,
        reserved_tools,
        context,
        source,
    )
    order = [*tables, *sorted(variables.keys() - tables.keys())]
    for name in order:
        status = run.status(name, tables.get(name, {}))
        registry.statuses.append(status)
        if status.state == "skipped":
            log.warning("plugin %s skipped: %s", name, status.reason)
    listed = set(order)
    registry.statuses.extend(
        Status(name, "off", "", manifest)
        for name, manifest in manifests.items()
        if name not in listed
    )
    registry.statuses.extend(s for s in found_problems if s.name not in listed)
    return registry

"""The settings that moved into plugins: where each went, and the start-up notice that says so.

Deleted after the cut-over. It imports nothing from config.py, which imports it; config.py passes
the environment and the home folder in.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from pathlib import Path

from . import nova_config

# Where a setting went when an ability moved into a plugin.
HA_URL_NOW = "[plugins.home_assistant] url"
HA_REMINDERS_NOW = "reminders.json in the home_assistant plugin's data folder"
MEMORY_FOLDER_NOW = "the memory plugin's data folder"
MEMORY_HELPER_NOW = "[plugins.hermes] helper_model"
# The hand-off is whichever plugin fills the agent slot.
HANDOFF_NOW = "[plugins.claude_code] enabled = true, or [plugins.hermes] agent = true"
DELEGATE_NOW = "the plugin that answers the hand-off: " + HANDOFF_NOW
# server flag -> where the setting is now; still accepted, they no longer do anything
MOVED_FLAGS = {
    "--claude-model": "[plugins.claude_code] model",
    "--claude-mode": "[plugins.claude_code] permission_mode",
    # the folder of either runner the flag served
    "--claude-cwd": "[plugins.claude_code] cwd, or [plugins.hermes] agent_cwd",
}
# ask_frontier is the fireworks plugin's (the hosted model: its key alone no longer turns it on) or
# the hermes plugin's.
HERMES_FRONTIER_NOW = "[plugins.hermes] frontier = true"
FRONTIER_NOW = "[plugins.fireworks] enabled = true, or " + HERMES_FRONTIER_NOW
FRONTIER_KEY = "FIREWORKS_API_KEY"  # frontier_key_notice names it, never its value
# Web search is the web_search plugin's: its settings, and the backend --search used to name.
WEB_SEARCH = "[plugins.web_search]"
# --search took a backend name: still accepted (it means on), the notice names it.
OLD_SEARCH_BACKENDS = ("searxng", "serper", "brave", "keyless")
SEARCH_BACKEND_FLAG = "--search with a backend name"
MOVED_FLAG_VALUES = {SEARCH_BACKEND_FLAG: f"{WEB_SEARCH} backend"}
# SearXNG alone was a backend once (SEARCH, the config file's search, --search or the plugin's own
# backend); it is only the last fallback now, so the notice says where searches go first.
OLD_SEARXNG = "searxng"
SEARXNG_NOW = (
    "web search: SearXNG is now only the last fallback, so searches go to Parallel, Exa and "
    "Keenable first"
)
# Self-improvement is the self_improve plugin's: its settings, and the folder its jobs are kept in.
SELF_IMPROVE = "[plugins.self_improve]"
SELF_IMPROVE_FOLDER_NOW = "the self_improve plugin's data folder"
SELF_IMPROVE_NOW = "[plugins.self_improve] enabled = true"
# Core kept the jobs here before the plugin: the plugin keeps its own, in a new layout, and never
# reads this folder.
OLD_IMPROVE_FOLDER = "improve"
OLD_IMPROVE_NOTE = (
    f"{OLD_IMPROVE_FOLDER}/ in the home folder (never read: self-improvement keeps its jobs in "
    f"{SELF_IMPROVE_FOLDER_NOW}, plugin_data/self_improve/ in the home by default, with "
    f"{SELF_IMPROVE_NOW})"
)
# The same for server switches, which take no value.
MOVED_SWITCHES = {"--claude": HANDOFF_NOW, "--frontier": FRONTIER_NOW}
# switch -> the slot whose provider does what it did: not named while that slot is filled
MOVED_SWITCH_SLOTS = {"--claude": "agent", "--frontier": "frontier"}
# variable -> where the setting is now; they no longer do anything
MOVED_VARIABLES = {
    "SPEAKRAIL_CLAUDE": HANDOFF_NOW,
    "SPEAKRAIL_DELEGATE": DELEGATE_NOW,
    "SPEAKRAIL_HERMES_TOOLSETS": "[plugins.hermes] agent_toolsets",
    "SPEAKRAIL_HERMES_BUDGET_S": "[plugins.hermes] agent_budget_s",
    # ask_frontier's model (`hermes_model`); before the hand-off's move it also pinned that model
    "SPEAKRAIL_HERMES_MODEL": (
        "[plugins.hermes] frontier_model for ask_frontier, "
        "and [plugins.hermes] agent_model for the hand-off"
    ),
    "SPEAKRAIL_HERMES_PROVIDER": "[plugins.hermes] provider",
    # any value: one that chose fireworks must not be pointed at another provider
    "SPEAKRAIL_FRONTIER": FRONTIER_NOW,
    "SPEAKRAIL_FRONTIER_TOOLSETS": "[plugins.hermes] frontier_toolsets",
    "ICLOUD_USER": "[plugins.calendar] user",
    "ICLOUD_CALENDARS": "[plugins.calendar] calendars",
    "HA_URL": HA_URL_NOW,
    "HA_ALLOW": "[plugins.home_assistant] allow",
    "HA_AREA_FLOORS": "[plugins.home_assistant] area_floors",
    "HA_NOTIFY": "[plugins.home_assistant] notify",
    "SPEAKRAIL_REMINDERS": HA_REMINDERS_NOW,
    "SPEAKRAIL_MEMORY_FILE": MEMORY_FOLDER_NOW,
    "SPEAKRAIL_MEMORY_LOG": MEMORY_FOLDER_NOW,
    "SPEAKRAIL_MEMORY_DB": MEMORY_FOLDER_NOW,
    "SPEAKRAIL_CONTINUITY_FILE": MEMORY_FOLDER_NOW,
    "SPEAKRAIL_MEMORY_AUTO": "[plugins.memory] auto",
    "SPEAKRAIL_MEMORY_MAX_CHARS": "[plugins.memory] max_chars",
    "SPEAKRAIL_MEMORY_MODEL": MEMORY_HELPER_NOW,
    "SPEAKRAIL_DIGEST_DAYS": "[plugins.memory] digest_days",
    "SPEAKRAIL_DIGEST_CHARS": "[plugins.memory] digest_chars",
    "SPEAKRAIL_DIGEST_MIN_TURNS": "[plugins.memory] digest_min_turns",
    "SPEAKRAIL_CONTINUITY_MIN": "[plugins.memory] continuity_min",
    "HOME_ADDRESS": "[plugins.places] home_address",
    "HOME_LAT": "[plugins.places] home_lat",
    "HOME_LON": "[plugins.places] home_lon",
    "TRANSITOUS_URL": "[plugins.places] transitous_url",
    "TRANSIT_WALK_MAX_KM": "[plugins.places] transit_walk_max_km",
    # any value but off turned search on, and named the backend
    "SEARCH": f"{WEB_SEARCH} enabled and backend",  # on or off: enabled, a backend: backend too
    "SEARXNG_URL": f"{WEB_SEARCH} searxng_url",
    "SPEAKRAIL_SEARCH_ENGINES": f"{WEB_SEARCH} searxng_engines",
    "SPEAKRAIL_FIRECRAWL_URL": f"{WEB_SEARCH} firecrawl_url",
    "SPEAKRAIL_FIRECRAWL_DEADLINE_S": f"{WEB_SEARCH} firecrawl_deadline_s",
    "SPEAKRAIL_SEARCH_BUDGET_S": f"{WEB_SEARCH} budget_s",
    "SPEAKRAIL_SEARCH_DEMOTE_MIN": f"{WEB_SEARCH} demote_min",
    "SPEAKRAIL_KEYLESS_VENDORS": f"{WEB_SEARCH} keyless_vendors",
    "SPEAKRAIL_KEYLESS_TIMEOUT_S": f"{WEB_SEARCH} keyless_timeout_s",
    "SPEAKRAIL_SEARCH_DIG": f"{WEB_SEARCH} dig",
    "SPEAKRAIL_IMPROVE_DIR": SELF_IMPROVE_FOLDER_NOW,
    "SPEAKRAIL_FORK": f"{SELF_IMPROVE} live_dir",
    "SPEAKRAIL_PORT_REPO": "none (the prompt and the supervisor ship with the self_improve plugin)",
    "SPEAKRAIL_WORKTREES": f"{SELF_IMPROVE} worktrees_dir",
    "SPEAKRAIL_SESSIONS": "SESSIONS_DIR (sessions_dir), which self_improve reads",
}
# The same settings as keys of the JSON file in SPEAKRAIL_CONFIG: valid before, so ignored now
# rather than refused as unknown.
MOVED_SETTINGS = {
    "claude": HANDOFF_NOW,
    "delegate": DELEGATE_NOW,
    "hermes_toolsets": MOVED_VARIABLES["SPEAKRAIL_HERMES_TOOLSETS"],
    "hermes_budget_s": MOVED_VARIABLES["SPEAKRAIL_HERMES_BUDGET_S"],
    "hermes_model": MOVED_VARIABLES["SPEAKRAIL_HERMES_MODEL"],
    "hermes_provider": MOVED_VARIABLES["SPEAKRAIL_HERMES_PROVIDER"],
    "frontier": FRONTIER_NOW,
    "frontier_toolsets": MOVED_VARIABLES["SPEAKRAIL_FRONTIER_TOOLSETS"],
    "icloud_user": MOVED_VARIABLES["ICLOUD_USER"],
    "icloud_calendars": MOVED_VARIABLES["ICLOUD_CALENDARS"],
    "ha_url": HA_URL_NOW,
    "ha_allow": MOVED_VARIABLES["HA_ALLOW"],
    "ha_area_floors": MOVED_VARIABLES["HA_AREA_FLOORS"],
    "ha_notify": MOVED_VARIABLES["HA_NOTIFY"],
    "reminders_file": HA_REMINDERS_NOW,
    "memory_file": MEMORY_FOLDER_NOW,
    "memory_log": MEMORY_FOLDER_NOW,
    "memory_db": MEMORY_FOLDER_NOW,
    "continuity_file": MEMORY_FOLDER_NOW,
    "memory_auto": MOVED_VARIABLES["SPEAKRAIL_MEMORY_AUTO"],
    "memory_max_chars": MOVED_VARIABLES["SPEAKRAIL_MEMORY_MAX_CHARS"],
    "memory_model": MEMORY_HELPER_NOW,
    "digest_days": MOVED_VARIABLES["SPEAKRAIL_DIGEST_DAYS"],
    "digest_chars": MOVED_VARIABLES["SPEAKRAIL_DIGEST_CHARS"],
    "digest_min_turns": MOVED_VARIABLES["SPEAKRAIL_DIGEST_MIN_TURNS"],
    "continuity_min": MOVED_VARIABLES["SPEAKRAIL_CONTINUITY_MIN"],
    "home_address": MOVED_VARIABLES["HOME_ADDRESS"],
    "home_lat": MOVED_VARIABLES["HOME_LAT"],
    "home_lon": MOVED_VARIABLES["HOME_LON"],
    "transitous_url": MOVED_VARIABLES["TRANSITOUS_URL"],
    "transit_walk_max_km": MOVED_VARIABLES["TRANSIT_WALK_MAX_KM"],
    "search": MOVED_VARIABLES["SEARCH"],
    "searxng_url": MOVED_VARIABLES["SEARXNG_URL"],
    "search_engines": MOVED_VARIABLES["SPEAKRAIL_SEARCH_ENGINES"],
    "firecrawl_url": MOVED_VARIABLES["SPEAKRAIL_FIRECRAWL_URL"],
    "firecrawl_deadline_s": MOVED_VARIABLES["SPEAKRAIL_FIRECRAWL_DEADLINE_S"],
    "search_budget_s": MOVED_VARIABLES["SPEAKRAIL_SEARCH_BUDGET_S"],
    "search_demote_min": MOVED_VARIABLES["SPEAKRAIL_SEARCH_DEMOTE_MIN"],
    "keyless_vendors": MOVED_VARIABLES["SPEAKRAIL_KEYLESS_VENDORS"],
    "keyless_timeout_s": MOVED_VARIABLES["SPEAKRAIL_KEYLESS_TIMEOUT_S"],
    "search_dig": MOVED_VARIABLES["SPEAKRAIL_SEARCH_DIG"],
    "improve_dir": SELF_IMPROVE_FOLDER_NOW,
    "fork_dir": MOVED_VARIABLES["SPEAKRAIL_FORK"],
    "port_repo": MOVED_VARIABLES["SPEAKRAIL_PORT_REPO"],
    "worktrees_dir": MOVED_VARIABLES["SPEAKRAIL_WORKTREES"],
    "improve_sessions_dir": MOVED_VARIABLES["SPEAKRAIL_SESSIONS"],
}
# The same, as keys of nova.toml ("section.key"): valid before, so skipped now rather than refusing
# the file.
MOVED_TOML_KEYS = {"context.continuity_min": MOVED_VARIABLES["SPEAKRAIL_CONTINUITY_MIN"]}
# The memory files the old code kept in the home, with their names in the plugin's data folder.
OLD_MEMORY_FILES = {
    "memory/nova.db": "nova.db",
    "nova-memory.md": "nova-memory.md",
    "logs/memory.jsonl": "memory.jsonl",
    "last_session.json": "last_session.json",
}
OLD_MEMORY_DB = "memory/nova.db"
# SQLite keeps part of a database in these two files beside it.
DB_COMPANIONS_NOTE = ", together with nova.db-wal and nova.db-shm"
# Reminders were kept here before the plugin: it keeps its own file and never reads this one.
OLD_REMINDERS_FILE = "reminders.json"
# The places files the old code kept in the home, with what moving one keeps; the plugin keeps its
# own in its data folder and never reads these.
PLACES_FOLDER_NOW = "the places plugin's data folder (plugin_data/places/ in the home by default)"
OLD_PLACES_FILES = {
    "google-quota.json": (
        "it holds this month's count of Google requests: a counter not moved restarts at zero"
    ),
    "geo-cache.json": "it holds the home address's geocoded point",
}


def _old_reminders_kept(home: str) -> bool:
    """whether the old reminders file in the home holds at least one reminder"""
    try:
        data = json.loads((Path(os.path.expanduser(home)) / OLD_REMINDERS_FILE).read_text())
    except (OSError, ValueError):
        return False
    return isinstance(data, list) and bool(data)


def _old_memory_files_kept(home: str) -> list[str]:
    """the old memory files that are still in the home (their names only; nothing is read)"""
    base = Path(os.path.expanduser(home))
    return [old for old in OLD_MEMORY_FILES if (base / old).is_file()]


def _old_places_files_kept(home: str) -> list[str]:
    """the old places files that are still in the home (their names only; nothing is read)"""
    base = Path(os.path.expanduser(home))
    return [old for old in OLD_PLACES_FILES if (base / old).is_file()]


def _old_improve_folder_kept(home: str) -> bool:
    """whether core's old self-improvement folder is still in the home (nothing in it is read)"""
    return (Path(os.path.expanduser(home)) / OLD_IMPROVE_FOLDER).is_dir()


def _moved_in_file(env: Mapping[str, str]) -> dict:
    """{key: value} of the moved settings still in the JSON config file"""
    path = env.get("SPEAKRAIL_CONFIG")
    try:
        raw = json.loads(Path(path).read_text()) if path else {}
    except (OSError, ValueError):
        return {}
    return {k: raw[k] for k in MOVED_SETTINGS if isinstance(raw, dict) and k in raw}


def _toml_path(env: Mapping[str, str], home: str) -> Path:
    """nova.toml: NOVA_CONFIG, else nova.toml in `home`"""
    named = env.get("NOVA_CONFIG")
    if named:
        return Path(os.path.expanduser(named))
    return Path(os.path.expanduser(home)) / "nova.toml"


def _moved_toml_keys(env: Mapping[str, str], home: str) -> list[str]:
    """the moved nova.toml keys the file still sets: NOVA_CONFIG, else nova.toml in `home`"""
    path = _toml_path(env, home)
    try:
        return nova_config.present(path, MOVED_TOML_KEYS) if path.is_file() else []
    except ValueError:
        return []  # a file that does not parse is reported by load(), not here


def moved_values(env: Mapping[str, str]) -> dict:
    """{name: value} of every moved setting still set, as a variable or in the JSON config file"""
    found = {name.lower(): env[name] for name in MOVED_VARIABLES if env.get(name)}
    return {**found, **_moved_in_file(env)}


def _old_searxng_chosen(env: Mapping[str, str], home: str) -> bool:
    """whether SEARCH, the config file's search or nova.toml's web_search backend still names
    SearXNG alone"""
    if env.get("SEARCH") == OLD_SEARXNG or _moved_in_file(env).get("search") == OLD_SEARXNG:
        return True
    path = _toml_path(env, home)
    try:
        table = nova_config.read_plugins(path).get("web_search", {}) if path.is_file() else {}
    except (OSError, ValueError):
        return False  # a file that does not parse is reported by load(), not here
    return isinstance(table, dict) and table.get("backend") == OLD_SEARXNG


def moved_variables_notice(
    env: Mapping[str, str], home: str, flags: Iterable[str] = (), old_searxng_flag: bool = False
) -> str:
    """one start-up line naming the old variables, config-file keys and server `flags` still given
    and where each setting is now, and an old reminders file that still holds reminders, and once
    that SearXNG is only the last fallback when it was chosen alone (`old_searxng_flag`: by
    --search); "" when there is nothing to say. Never a value."""
    moved = [f"{name} (now {where})" for name, where in MOVED_VARIABLES.items() if env.get(name)]
    moved += [
        f"{flag} (now {(MOVED_SWITCHES | MOVED_FLAGS | MOVED_FLAG_VALUES)[flag]})" for flag in flags
    ]
    moved += [
        f"{key} in the config file (now {MOVED_SETTINGS[key]})" for key in _moved_in_file(env)
    ]
    if _old_reminders_kept(home):
        moved.append(
            f"{OLD_REMINDERS_FILE} in the home folder "
            "(move it to the plugin's data folder to keep its reminders)"
        )
    moved += [
        f"{old} in the home folder (stop the assistant, then move it to {MEMORY_FOLDER_NOW} as "
        f"{OLD_MEMORY_FILES[old]}{DB_COMPANIONS_NOTE if old == OLD_MEMORY_DB else ''})"
        for old in _old_memory_files_kept(home)
    ]
    moved += [
        f"{old} in the home folder (move it into {PLACES_FOLDER_NOW} before enabling places: "
        f"{OLD_PLACES_FILES[old]})"
        for old in _old_places_files_kept(home)
    ]
    if _old_improve_folder_kept(home):
        moved.append(OLD_IMPROVE_NOTE)
    moved += [
        f"{key} in nova.toml (now {MOVED_TOML_KEYS[key]})" for key in _moved_toml_keys(env, home)
    ]
    searxng = old_searxng_flag or _old_searxng_chosen(env, home)
    if not moved:
        return f"[config] {SEARXNG_NOW}" if searxng else ""
    return (
        f"[config] these old settings are no longer read: {'; '.join(moved)}; "
        f"the plugins that took them over need enabled = true"
        + (f"; {SEARXNG_NOW}" if searxng else "")
    )


def frontier_key_notice(key_set: bool, answered: bool) -> str:
    """one start-up line when the hosted model's key is set and nothing answers ask_frontier; ""
    otherwise. It names the key, never its value."""
    if not key_set or answered:
        return ""
    return (
        f"[config] {FRONTIER_KEY} is set, but ask_frontier is off until the fireworks plugin is "
        "enabled: add [plugins.fireworks] with enabled = true to nova.toml"
    )

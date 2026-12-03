"""Every setting and server flag the hand-off moves took out of core is named in the moved tables
(so the start-up notice can say where it went) and is gone from `Config` and its variable table.
What was removed is worked out against a snapshot of `Config` and the server's flags at 4149c1e
(the base of plan 3c-a), so a setting or flag removed later is checked without editing a list."""

import ast
import dataclasses
import json
from pathlib import Path

import pytest
from speakrail import config
from speakrail.config_moves import (
    MOVED_FLAGS,
    MOVED_SETTINGS,
    MOVED_SWITCHES,
    MOVED_TOML_KEYS,
    MOVED_VARIABLES,
)

# Config's fields at 4149c1e as field:VARIABLE (`-`: set by no variable)
CONFIG_TEXT = """
ant4:ANT4 ant4_age_s:ANT4_AGE_S ant4_confirm_skip:ANT4_CONFIRM_SKIP asr_url:ASR_URL
assistant_name:NOVA_ASSISTANT_NAME breeze_int8:BREEZE_INT8 breeze_voices_dir:BREEZE_VOICES_DIR
claude:SPEAKRAIL_CLAUDE decision_bias:- delegate:SPEAKRAIL_DELEGATE
duck_gain:SPEAKRAIL_DUCK_GAIN echo_window_s:SPEAKRAIL_ECHO_WINDOW_S
engines_path:SPEAKRAIL_ENGINES_PATH extra_facts:SPEAKRAIL_EXTRA_FACTS
firecrawl_deadline_s:SPEAKRAIL_FIRECRAWL_DEADLINE_S firecrawl_url:SPEAKRAIL_FIRECRAWL_URL
fork_dir:SPEAKRAIL_FORK frontier:SPEAKRAIL_FRONTIER
frontier_toolsets:SPEAKRAIL_FRONTIER_TOOLSETS hermes_budget_s:SPEAKRAIL_HERMES_BUDGET_S
hermes_model:SPEAKRAIL_HERMES_MODEL hermes_provider:SPEAKRAIL_HERMES_PROVIDER
hermes_toolsets:SPEAKRAIL_HERMES_TOOLSETS home:SPEAKRAIL_HOME home_city:HOME_CITY
home_timezone:HOME_TIMEZONE host_url:SPEAKRAIL_HOST_URL idle_offload_min:IDLE_OFFLOAD_MIN
improve_dir:SPEAKRAIL_IMPROVE_DIR improve_sessions_dir:SPEAKRAIL_SESSIONS interject:INTERJECT
keyless_timeout_s:SPEAKRAIL_KEYLESS_TIMEOUT_S keyless_vendors:SPEAKRAIL_KEYLESS_VENDORS
llm_base_model:LLM_BASE_MODEL llm_lora:LLM_LORA llm_url:LLM_URL max_ctx:SPEAKRAIL_MAX_CTX
models_dir:MODELS_DIR no_color:NO_COLOR notes:NOTES peek:PEEK peek_frames:- persona:PERSONA
persona_dir:PERSONA_DIR phrase_cache_dir:PHRASE_CACHE_DIR
plugin_data_dir:SPEAKRAIL_PLUGIN_DATA_DIR plugin_dirs:SPEAKRAIL_PLUGIN_DIRS
plugin_event_timeout_s:SPEAKRAIL_PLUGIN_EVENT_TIMEOUT_S
plugin_fact_max_chars:SPEAKRAIL_PLUGIN_FACT_MAX_CHARS
plugin_panel_timeout_s:SPEAKRAIL_PLUGIN_PANEL_TIMEOUT_S
plugin_slot_timeout_s:SPEAKRAIL_PLUGIN_SLOT_TIMEOUT_S
plugin_tool_timeout_s:SPEAKRAIL_PLUGIN_TOOL_TIMEOUT_S port_repo:SPEAKRAIL_PORT_REPO reply_temp:-
reply_top_k:- reply_top_p:- restart_cmd:SPEAKRAIL_RESTART_CMD search:SEARCH
search_budget_s:SPEAKRAIL_SEARCH_BUDGET_S search_demote_min:SPEAKRAIL_SEARCH_DEMOTE_MIN
search_dig:SPEAKRAIL_SEARCH_DIG search_engines:SPEAKRAIL_SEARCH_ENGINES searxng_url:SEARXNG_URL
session_audio:SPEAKRAIL_SESSION_AUDIO sessions_dir:SESSIONS_DIR settings_file:SPEAKRAIL_SETTINGS
silence_ms:SILENCE_MS spec:SPEC srctl:SPEAKRAIL_SRCTL summarise:SPEAKRAIL_SUMMARISE
summarise_at:SPEAKRAIL_SUMMARISE_AT summarise_chars:SPEAKRAIL_SUMMARISE_CHARS
summarise_keep:SPEAKRAIL_SUMMARISE_KEEP summarise_timeout_s:SPEAKRAIL_SUMMARISE_TIMEOUT_S
tokenizer_dir:SPEAKRAIL_TOKENIZER_DIR tool_hold_ms:- tts_engine:TTS_ENGINE tts_model:TTS_MODEL
tts_url:TTS_URL turn_k:- turn_tau:TURN_TAU ui_chime_volume:- ui_host:UI_HOST ui_port:UI_PORT
ui_volume:- update_check:SPEAKRAIL_UPDATE_CHECK voice:VOICE wake:SPEAKRAIL_WAKE
wake_gap_ms:SPEAKRAIL_WAKE_GAP_MS wake_on:- wake_timeout_s:SPEAKRAIL_WAKE_TIMEOUT_S
wake_variants:SPEAKRAIL_WAKE_VARIANTS worktrees_dir:SPEAKRAIL_WORKTREES
"""
CONFIG_AT_BASE = dict(token.split(":", 1) for token in CONFIG_TEXT.split())
# the server's flags at 4149c1e
FLAGS_TEXT = """
--barge --claude --claude-cwd --claude-mode --claude-model --frontier --host --mt-url
--no-interject --no-notes --no-phrase-cache --notes --persona --port --safety-yield-s --search
--sessions-dir --silence-ms --stub --tts-engine --undo-words --voice
"""
FLAGS_AT_BASE = set(FLAGS_TEXT.split())
SERVER_SOURCE = Path(config.__file__).parent / "harness" / "server.py"
FIELDS = {f.name for f in dataclasses.fields(config.Config)}
VARIABLES = {name for name, _ in config.ENV.values()}


def server_flags() -> set[str]:
    """every --flag the server's argument parser is given today, read from its source (importing
    the server would load the engines' modules)"""
    tree = ast.parse(SERVER_SOURCE.read_text(encoding="utf-8"))
    return {
        call.args[0].value
        for call in ast.walk(tree)
        if isinstance(call, ast.Call)
        and getattr(call.func, "attr", "") == "add_argument"
        and call.args
        and isinstance(call.args[0], ast.Constant)
        and str(call.args[0].value).startswith("--")
    }


# Every row of the moved tables, the older ones too (3c-a fw5): a row changed or dropped by
# mistake fails here, as a missing one fails above.
PINNED_VARIABLES = {
    "SPEAKRAIL_CLAUDE": "[plugins.claude_code] enabled = true, or [plugins.hermes] agent = true",
    "SPEAKRAIL_DELEGATE": "the plugin that answers the hand-off: [plugins.claude_code] enabled = "
    "true, or [plugins.hermes] agent = true",
    "SPEAKRAIL_HERMES_TOOLSETS": "[plugins.hermes] agent_toolsets",
    "SPEAKRAIL_HERMES_BUDGET_S": "[plugins.hermes] agent_budget_s",
    "SPEAKRAIL_HERMES_MODEL": "[plugins.hermes] frontier_model for ask_frontier, and "
    "[plugins.hermes] agent_model for the hand-off",
    "SPEAKRAIL_HERMES_PROVIDER": "[plugins.hermes] provider",
    "SPEAKRAIL_FRONTIER": "[plugins.fireworks] enabled = true, or [plugins.hermes] frontier = true",
    "SPEAKRAIL_FRONTIER_TOOLSETS": "[plugins.hermes] frontier_toolsets",
    "ICLOUD_USER": "[plugins.calendar] user",
    "ICLOUD_CALENDARS": "[plugins.calendar] calendars",
    "HA_URL": "[plugins.home_assistant] url",
    "HA_ALLOW": "[plugins.home_assistant] allow",
    "HA_AREA_FLOORS": "[plugins.home_assistant] area_floors",
    "HA_NOTIFY": "[plugins.home_assistant] notify",
    "SPEAKRAIL_REMINDERS": "reminders.json in the home_assistant plugin's data folder",
    "SPEAKRAIL_MEMORY_FILE": "the memory plugin's data folder",
    "SPEAKRAIL_MEMORY_LOG": "the memory plugin's data folder",
    "SPEAKRAIL_MEMORY_DB": "the memory plugin's data folder",
    "SPEAKRAIL_CONTINUITY_FILE": "the memory plugin's data folder",
    "SPEAKRAIL_MEMORY_AUTO": "[plugins.memory] auto",
    "SPEAKRAIL_MEMORY_MAX_CHARS": "[plugins.memory] max_chars",
    "SPEAKRAIL_MEMORY_MODEL": "[plugins.hermes] helper_model",
    "SPEAKRAIL_DIGEST_DAYS": "[plugins.memory] digest_days",
    "SPEAKRAIL_DIGEST_CHARS": "[plugins.memory] digest_chars",
    "SPEAKRAIL_DIGEST_MIN_TURNS": "[plugins.memory] digest_min_turns",
    "SPEAKRAIL_CONTINUITY_MIN": "[plugins.memory] continuity_min",
    "HOME_ADDRESS": "[plugins.places] home_address",
    "HOME_LAT": "[plugins.places] home_lat",
    "HOME_LON": "[plugins.places] home_lon",
    "TRANSITOUS_URL": "[plugins.places] transitous_url",
    "TRANSIT_WALK_MAX_KM": "[plugins.places] transit_walk_max_km",
    "SEARCH": "[plugins.web_search] enabled and backend",
    "SEARXNG_URL": "[plugins.web_search] searxng_url",
    "SPEAKRAIL_SEARCH_ENGINES": "[plugins.web_search] searxng_engines",
    "SPEAKRAIL_FIRECRAWL_URL": "[plugins.web_search] firecrawl_url",
    "SPEAKRAIL_FIRECRAWL_DEADLINE_S": "[plugins.web_search] firecrawl_deadline_s",
    "SPEAKRAIL_SEARCH_BUDGET_S": "[plugins.web_search] budget_s",
    "SPEAKRAIL_SEARCH_DEMOTE_MIN": "[plugins.web_search] demote_min",
    "SPEAKRAIL_KEYLESS_VENDORS": "[plugins.web_search] keyless_vendors",
    "SPEAKRAIL_KEYLESS_TIMEOUT_S": "[plugins.web_search] keyless_timeout_s",
    "SPEAKRAIL_SEARCH_DIG": "[plugins.web_search] dig",
    "SPEAKRAIL_IMPROVE_DIR": "the self_improve plugin's data folder",
    "SPEAKRAIL_FORK": "[plugins.self_improve] live_dir",
    "SPEAKRAIL_PORT_REPO": "none (the prompt and the supervisor ship with the self_improve plugin)",
    "SPEAKRAIL_WORKTREES": "[plugins.self_improve] worktrees_dir",
    "SPEAKRAIL_SESSIONS": "SESSIONS_DIR (sessions_dir), which self_improve reads",
}
PINNED_SETTINGS = {
    "claude": "[plugins.claude_code] enabled = true, or [plugins.hermes] agent = true",
    "delegate": "the plugin that answers the hand-off: [plugins.claude_code] enabled = true, or "
    "[plugins.hermes] agent = true",
    "hermes_toolsets": "[plugins.hermes] agent_toolsets",
    "hermes_budget_s": "[plugins.hermes] agent_budget_s",
    "hermes_model": "[plugins.hermes] frontier_model for ask_frontier, and [plugins.hermes] "
    "agent_model for the hand-off",
    "hermes_provider": "[plugins.hermes] provider",
    "frontier": "[plugins.fireworks] enabled = true, or [plugins.hermes] frontier = true",
    "frontier_toolsets": "[plugins.hermes] frontier_toolsets",
    "icloud_user": "[plugins.calendar] user",
    "icloud_calendars": "[plugins.calendar] calendars",
    "ha_url": "[plugins.home_assistant] url",
    "ha_allow": "[plugins.home_assistant] allow",
    "ha_area_floors": "[plugins.home_assistant] area_floors",
    "ha_notify": "[plugins.home_assistant] notify",
    "reminders_file": "reminders.json in the home_assistant plugin's data folder",
    "memory_file": "the memory plugin's data folder",
    "memory_log": "the memory plugin's data folder",
    "memory_db": "the memory plugin's data folder",
    "continuity_file": "the memory plugin's data folder",
    "memory_auto": "[plugins.memory] auto",
    "memory_max_chars": "[plugins.memory] max_chars",
    "memory_model": "[plugins.hermes] helper_model",
    "digest_days": "[plugins.memory] digest_days",
    "digest_chars": "[plugins.memory] digest_chars",
    "digest_min_turns": "[plugins.memory] digest_min_turns",
    "continuity_min": "[plugins.memory] continuity_min",
    "home_address": "[plugins.places] home_address",
    "home_lat": "[plugins.places] home_lat",
    "home_lon": "[plugins.places] home_lon",
    "transitous_url": "[plugins.places] transitous_url",
    "transit_walk_max_km": "[plugins.places] transit_walk_max_km",
    "search": "[plugins.web_search] enabled and backend",
    "searxng_url": "[plugins.web_search] searxng_url",
    "search_engines": "[plugins.web_search] searxng_engines",
    "firecrawl_url": "[plugins.web_search] firecrawl_url",
    "firecrawl_deadline_s": "[plugins.web_search] firecrawl_deadline_s",
    "search_budget_s": "[plugins.web_search] budget_s",
    "search_demote_min": "[plugins.web_search] demote_min",
    "keyless_vendors": "[plugins.web_search] keyless_vendors",
    "keyless_timeout_s": "[plugins.web_search] keyless_timeout_s",
    "search_dig": "[plugins.web_search] dig",
    "improve_dir": "the self_improve plugin's data folder",
    "fork_dir": "[plugins.self_improve] live_dir",
    "port_repo": "none (the prompt and the supervisor ship with the self_improve plugin)",
    "worktrees_dir": "[plugins.self_improve] worktrees_dir",
    "improve_sessions_dir": "SESSIONS_DIR (sessions_dir), which self_improve reads",
}
PINNED_FLAGS = {
    "--claude-model": "[plugins.claude_code] model",
    "--claude-mode": "[plugins.claude_code] permission_mode",
    "--claude-cwd": "[plugins.claude_code] cwd, or [plugins.hermes] agent_cwd",
    "--claude": "[plugins.claude_code] enabled = true, or [plugins.hermes] agent = true",
    "--frontier": "[plugins.fireworks] enabled = true, or [plugins.hermes] frontier = true",
}
PINNED_TOML_KEYS = {"context.continuity_min": "[plugins.memory] continuity_min"}


# Config field -> the variable that set it (None: no variable), for each field gone since the base
REMOVED_SETTINGS = {
    field: None if variable == "-" else variable
    for field, variable in CONFIG_AT_BASE.items()
    if field not in FIELDS
}
REMOVED_FLAGS = sorted(FLAGS_AT_BASE - server_flags())


def test_the_snapshot_agrees_with_what_is_still_there():
    """a field kept since the base is set by the same variable, and the server still has most of
    its flags: the snapshot is the base's, and reading the flags works"""
    kept = {f: v for f, v in CONFIG_AT_BASE.items() if f in FIELDS and v != "-"}
    now = {field: config.ENV[field][0] for field in kept}
    assert kept == now
    assert REMOVED_SETTINGS and REMOVED_FLAGS and len(FLAGS_AT_BASE & server_flags()) > 10


@pytest.mark.parametrize("field,variable", REMOVED_SETTINGS.items())
def test_a_removed_setting_is_in_the_moved_tables_and_not_in_config(field, variable):
    assert variable is None or MOVED_VARIABLES.get(variable), f"{variable} not in MOVED_VARIABLES"
    assert MOVED_SETTINGS.get(field), f"{field} is not in MOVED_SETTINGS"
    assert field not in FIELDS
    assert variable not in VARIABLES


def test_every_moved_setting_and_variable_is_out_of_config():
    assert (set(MOVED_SETTINGS) & FIELDS, set(MOVED_VARIABLES) & VARIABLES) == (set(), set())


def test_every_removed_flag_is_in_a_moved_flag_table():
    moved = sorted({**MOVED_FLAGS, **MOVED_SWITCHES})
    assert moved == REMOVED_FLAGS


def test_the_notice_names_every_removed_flag_and_variable(tmp_path):
    variables = [v for v in REMOVED_SETTINGS.values() if v is not None]
    line = config.moved_variables_notice(
        {name: "x" for name in variables}, str(tmp_path), REMOVED_FLAGS
    )
    missing = [name for name in [*variables, *REMOVED_FLAGS] if f"{name} (now " not in line]
    assert missing == []


def test_the_old_frontier_setting_names_both_plugins_wherever_it_was_set(tmp_path):
    """its value may have chosen fireworks: pointing only at hermes invites a change of provider"""
    (tmp_path / "old.json").write_text('{"frontier": "fireworks"}', encoding="utf-8")
    env = {"SPEAKRAIL_FRONTIER": "fireworks", "SPEAKRAIL_CONFIG": str(tmp_path / "old.json")}
    line = config.moved_variables_notice(env, str(tmp_path), [])
    both = "[plugins.fireworks] enabled = true, or [plugins.hermes] frontier = true"
    assert f"SPEAKRAIL_FRONTIER (now {both})" in line
    assert f"frontier in the config file (now {both})" in line


# The self-improvement settings that left core (plan 3c-c M14): variable -> config-file key
OLD_SELF_IMPROVE = {
    "SPEAKRAIL_IMPROVE_DIR": "improve_dir",
    "SPEAKRAIL_FORK": "fork_dir",
    "SPEAKRAIL_PORT_REPO": "port_repo",
    "SPEAKRAIL_WORKTREES": "worktrees_dir",
    "SPEAKRAIL_SESSIONS": "improve_sessions_dir",
}


def test_old_self_improve_settings_named_never_valued(tmp_path):
    """an old setup that still sets them, as variables and in the JSON config file, loads; the
    start-up line names each with where it went, and holds none of their values"""
    values = {key: f"/fake/value-{n}" for n, key in enumerate(OLD_SELF_IMPROVE.values())}
    old = tmp_path / "old.json"
    old.write_text(json.dumps(values), encoding="utf-8")
    env = {
        "NOVA_HOME": str(tmp_path / "home"),
        "SPEAKRAIL_CONFIG": str(old),
        **{name: f"/fake/variable-{name}" for name in OLD_SELF_IMPROVE},
    }
    loaded = config.load(env=env)
    assert [k for k in OLD_SELF_IMPROVE.values() if hasattr(loaded, k)] == []
    line = config.moved_variables_notice(env, str(tmp_path / "home"))
    named = [
        *(f"{name} (now {PINNED_VARIABLES[name]})" for name in OLD_SELF_IMPROVE),
        *(f"{key} in the config file (now {PINNED_SETTINGS[key]})" for key in values),
    ]
    assert [text for text in named if text not in line] == []
    assert [v for v in [*values.values(), *env.values()] if "/fake/" in v and v in line] == []


def test_every_row_of_the_moved_tables_is_pinned():
    assert dict(MOVED_VARIABLES) == PINNED_VARIABLES
    assert dict(MOVED_SETTINGS) == PINNED_SETTINGS
    assert {**MOVED_FLAGS, **MOVED_SWITCHES} == PINNED_FLAGS
    assert dict(MOVED_TOML_KEYS) == PINNED_TOML_KEYS

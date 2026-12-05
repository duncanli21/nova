# Modified by the Nova project; see nova_core/CHANGES.md.
"""The one place where Speakrail's settings are read.

Precedence: defaults < config file (SPEAKRAIL_CONFIG, JSON) < nova.toml < environment variables < settings.json < command-line flags (harness/server.py).
Every other module reads CFG (child_env builds the environments of child processes). API keys are the exception: secret() reads them when they are needed, from the environment first, then <home>/secrets.env.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import tomllib
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Iterable, Mapping
from urllib.parse import urlsplit

from . import config_moves as _moves
from . import nova_config

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Config:
    # engines
    asr_url: str = "ws://127.0.0.1:8765/v1/transcribe"
    llm_url: str = "http://127.0.0.1:8001/v1/completions"
    llm_lora: str = "speakrail"
    llm_base_model: str = "speakrail-base"
    tts_engine: str = "breeze"
    tts_url: str = ""                # "" = the engine's own default port
    tts_model: str = "pocket-tts"
    default_voices: bool = True      # Nova: register the shipped reference voices on the Breeze server at start ([tts] default_voices)
    breeze_int8: str = "backbone,text_encoder,depth"
    # paths
    home: str = str(Path.home() / ".nova")            # engine environments, logs and runtime files
    models_dir: str = ""             # "" = <home>/models
    engines_path: str = ""           # more folders to find engines in, separated by the OS path separator
    tokenizer_dir: str = str(REPO_ROOT / "models" / "speakrail-gemma" / "tokenizer")
    phrase_cache_dir: str = str(REPO_ROOT / "run" / "phrase_cache")
    sessions_dir: str = ""           # "" = sessions are not saved
    # web UI
    ui_host: str = "127.0.0.1"
    ui_port: int = 8080
    allowed_hosts: str = ""          # Nova: more host names the page may be opened under, comma-separated ([access] allowed_hosts)
    require_key: bool = True         # Nova: False makes every page trusted; refused unless the server listens on loopback only (harness/access.py)
    # engines unload after this long with no session; -1 = the platform's default, 0 = never
    idle_offload_min: float = -1.0
    platform: str = ""               # Nova: "" = the detected platform with the most memory; a name (amd, cuda, apple) pins it
    host_url: str = ""               # the host's control port; set by `speakrail run` for the harness it starts
    no_color: bool = False           # the terminal stays plain; on for any NO_COLOR, as https://no-color.org asks
    # Nova: dictation and selection actions (harness/typer.py)
    dictation: bool = False          # hold-to-dictate: speech typed at the cursor instead of answered (off: a request to dictate is refused)
    dictation_settle_ms: int = 700   # after the key is released, wait for the recogniser's last words until this much quiet
    dictation_max_seconds: float = 60.0   # a dictation key held longer than this ends by itself
    dictation_typer: str = "auto"    # how text gets into the focused window: auto | wtype | clipboard | copy
    dictation_selection_tools: bool = False   # declare read_selection / replace_selection / paste_text (local clients only)
    dictation_selection_max_chars: int = 8000   # the most of the highlighted text read_selection returns
    dictation_cleanup: bool = True   # a dictation goes through one short language-model cleanup before it is typed
    # assistant
    assistant_name: str = "Nova"      # what the household calls the assistant; the wake word is its own setting
    persona: str = "nova"
    voice: str = ""
    # Nova: "describe a voice" in the drawer: one Breeze design render, and the reference it keeps
    voice_design_text: str = "The harbour lights came on one by one as the tide began to turn."
    voice_design_seconds: int = 20   # cap on a kept reference clip, in seconds ([voice_design] seconds)
    voice_design_cfg: float = 1.5    # how hard a design follows its description ([voice_design] cfg)
    home_city: str = "London"
    home_timezone: str = "Europe/London"
    # turn taking
    silence_ms: int = 1000
    turn_tau: float = 0.9
    turn_k: int = 3
    spec: bool = True
    spec_tau: float = 0.5            # the speculation starts on the first silent frame with P(fire) at or above this
    early_tau: float = 0.99          # a held reply goes out early when the fork's speak probability is at least this
    early_retest: bool = True        # ... and the head still has no speech (P(fire) >= spec_tau) when the fork decides;
                                     # false releases it on the fork's decision alone (the head is not re-tested)
    hold_first_audio: bool = True    # a reply's first audio waits while the head hears the user speaking again (bounded)
    hold_first_audio_max_ms: int = 1200   # ... at most this long, then it plays
    hold_first_audio_tau: float = 0.8     # ... "hears the user" = P(speaking) at or above this
    commit_extra_frames: int = 2     # without a peek, frames waited past the recogniser's delay so the last word's text arrives
    peek: bool = True                # needs an ASR that can peek
    peek_frames: int = 0             # 0 = delay/80 + 2, which is 8
    ant4: str = ""                   # "<p index>:<tau>[,...]", "" = off
    ant4_age_s: float = 0.5
    ant4_confirm_skip: bool = True
    # the model: belong to a checkpoint, so a config sets them
    decision_bias: str = ""          # "<token id>:<logit bias>[,...]", "" = none. Decisions stay greedy, with this added
    reply_temp: float = 0.0          # 0 = greedy. Replies and interjections only
    reply_top_p: float = 1.0         # 1 = off; used only when reply_temp > 0
    reply_top_k: int = 0             # 0 = off; used only when reply_temp > 0
    # features
    notes: bool = True
    interject: bool = True
    tool_hold_ms: int = 300
    update_check: bool = True        # `speakrail status` says when a newer version is out, asking at most once a day
    # amd-port: assistant tools (names are the ones the port has always used)
    extra_facts: str = ""            # site facts for the system prompt, one sentence each, separated by "|"
    abilities_fact: bool = True      # the prompt lists the enabled plugins' abilities; false leaves the line out
    max_ctx: int = 0                 # 0 = the engine's limit
    duck_gain: float = 0.5           # barge_in "head" / "duck": output gain while the head hears the user over us
    duck_frames: int = 2             # ... consecutive head frames at duck_tau or above that duck: the head alone
                                     # rates room noise near 0.5, so one frame must not
    duck_tau: float = 0.99           # ... the speaking probability those frames need
    duck_word_s: float = 1.5         # ... or a word the ASR heard this recently ducks, with no frame count
    echo_window_s: float = 8.0
    session_audio: bool = True       # record the session audio tape when sessions are saved
    breeze_voices_dir: str = ""      # Nova: "" = <models_dir or <home>/models>/breeze-cpp/voices, where the Breeze engine keeps saved voices
    persona_dir: str = ""            # Nova: "" = <home>/personas; one <persona>.md per persona: identity + manner text
    # amd-port: wake word
    wake: str = ""                   # wake names, comma separated; "" = always listening
    wake_variants: str = ""
    wake_timeout_s: float = 10.0
    wake_gap_ms: float = 350.0
    wake_in_phrase: bool = True      # the name later in a phrase also wakes when punctuation marks it as addressed ("Dude, <name>, ...")
    # amd-port: summarise-instead-of-reset (the memory itself is a plugin now)
    summarise: bool = False          # a full context is summarised (by a hosted model through Hermes) instead of wiped (falls back to the wipe when it fails)
    summarise_at: float = 0.80       # ... starting at this fraction of max_ctx
    summarise_keep: int = 6          # ... the last this-many history lines (user / assistant) stay verbatim
    summarise_chars: int = 700       # ... the summary block's size in the prompt
    summarise_timeout_s: float = 45.0
    # the restart script (the drawer's Restart)
    srctl: str = ""                  # Nova: "" = the drawer uses the shipped novactl.sh (see harness/drawer.py restart_line); else a srctl-style script taking down and up
    # Nova: the systemd unit live runs as (scripts/amd/nova.service.in sets it); "" = not one. A child that must outlive a stop of it needs a cgroup of its own.
    service_unit: str = ""
    # Nova plugins (see nova_core/CHANGES.md)
    plugin_dirs: str = ""             # plugin folders, separated by the OS path separator; setting it replaces the default folders (<clone>/plugins, <home>/plugins)
    plugin_data_dir: str = ""         # "" = <home>/plugin_data
    plugin_tool_timeout_s: float = 8.0   # a plugin tool that takes longer is answered with an error
    plugin_event_timeout_s: float = 5.0  # a plugin event handler that takes longer is given up on
    plugin_slot_timeout_s: float = 8.0   # a call core makes to a plugin's slot that takes longer is given up on
    plugin_panel_timeout_s: float = 3.0  # a drawer panel that takes longer is left out of that poll (the drawer polls every 3 s)
    plugin_fact_max_chars: int = 4000    # a plugin prompt fact longer than this is left out (it is in every prompt: it eats the context)
    tasks_file: str = ""              # "" = <home>/tasks.json: the hand-offs and questions, so a restart can report what it stopped
    # amd-port: settings drawer (web/live): the saved settings, the page-side audio levels, the restart command
    settings_file: str = ""          # "" = <home>/settings.json; its keys (LIVE_SETTINGS) are layered OVER the environment
    restart_cmd: str = ""            # "" = detached `srctl.sh down` then `up`; else a shell command line, run detached
    wake_on: str = ""                # "" = SPEAKRAIL_WAKE decides | "on" (names from wake, else the assistant's name) | "off" (always listening)
    voice_moods: str = ""            # "" = the voice_moods plugin's own `on` decides | "on" | "off" (replies may carry a mood tag; nothing else reads this but that plugin's switch)
    thinking_sounds: str = ""        # "" = the thinking_sounds plugin's own `on` decides | "on" | "off" (a filler while a reply is slow to start; nothing else reads this but that plugin's switch)
    thinking_delay_s: float = 0.0    # 0 = the thinking_sounds plugin's own delay_s; else the filler's wait in seconds, 0.2..3.0 (a live drawer setting)
    ui_volume: float = 1.0           # Nova volume on the page, 0..1
    ui_chime_volume: float = 1.0     # wake chime and timer ring, 0..1 (times their own level)

    @property
    def ant4_triggers(self) -> list[tuple[int, float]]:
        return [(int(a), float(b)) for a, b in (x.split(":") for x in self.ant4.split(","))] if self.ant4 else []

    @property
    def decision_biases(self) -> dict[int, float]:
        return {int(a): float(b) for a, b in (x.split(":") for x in self.decision_bias.split(","))} if self.decision_bias else {}


def _on_if_1(v: str) -> bool:
    return v == "1"


def _off_if_0(v: str) -> bool:
    return v != "0"


def _strip(v: str) -> str:
    return v.strip()


def _on_if_named_on(v: str) -> bool:
    """Nova: only a word that says on turns a risky ability on: any other text, a typo too, leaves it off"""
    return v.strip().lower() in ("1", "true", "yes", "on")


def _off_if_named_off(v: str) -> bool:
    """Nova: only a word that says off drops the key requirement: any other text, a typo too, keeps it"""
    return v.strip().lower() not in ("0", "false", "no", "off")


def _off_if_falsy(v: str) -> bool:
    return v.strip().lower() not in ("0", "false", "no", "off", "")


# Tuned together with the turn head or the checkpoint, so they belong to a config, and no environment variable or flag reaches them.
TUNED = {"turn_k", "peek_frames", "tool_hold_ms", "decision_bias", "reply_temp", "reply_top_p", "reply_top_k"}

# amd-port: settings drawer: kept only in settings.json (the page's levels, the wake override, the moods switch); no environment variable
SETTINGS_ONLY = {"wake_on", "ui_volume", "ui_chime_volume", "voice_moods", "thinking_sounds", "thinking_delay_s"}

# The most a design line can hold: the same span a voice description takes on the speech server
# (`Breeze-TTS-2.cpp/docs/voices.md`, "Descriptions and metadata").
VOICE_DESIGN_TEXT_MAX = 600

# field -> (environment variable, parser). Names and meanings are the ones the project has always used.
ENV = {
    "asr_url": ("ASR_URL", str), "llm_url": ("LLM_URL", str), "llm_lora": ("LLM_LORA", str), "llm_base_model": ("LLM_BASE_MODEL", str),
    "tts_engine": ("TTS_ENGINE", str), "tts_url": ("TTS_URL", str), "tts_model": ("TTS_MODEL", str), "breeze_int8": ("BREEZE_INT8", str), "default_voices": ("TTS_DEFAULT_VOICES", _off_if_falsy),
    "home": ("SPEAKRAIL_HOME", str), "models_dir": ("MODELS_DIR", str), "engines_path": ("SPEAKRAIL_ENGINES_PATH", str),
    "tokenizer_dir": ("SPEAKRAIL_TOKENIZER_DIR", str), "phrase_cache_dir": ("PHRASE_CACHE_DIR", str), "sessions_dir": ("SESSIONS_DIR", str),
    "ui_host": ("UI_HOST", str), "ui_port": ("UI_PORT", int), "require_key": ("NOVA_REQUIRE_KEY", _off_if_named_off), "allowed_hosts": ("NOVA_ALLOWED_HOSTS", _strip), "idle_offload_min": ("IDLE_OFFLOAD_MIN", float), "platform": ("NOVA_PLATFORM", _strip), "host_url": ("SPEAKRAIL_HOST_URL", str), "no_color": ("NO_COLOR", bool),
    "assistant_name": ("NOVA_ASSISTANT_NAME", _strip), "persona": ("PERSONA", str), "voice": ("VOICE", str), "home_city": ("HOME_CITY", str), "home_timezone": ("HOME_TIMEZONE", str),
    "voice_design_text": ("VOICE_DESIGN_TEXT", _strip), "voice_design_seconds": ("VOICE_DESIGN_SECONDS", int), "voice_design_cfg": ("VOICE_DESIGN_CFG", float),
    "silence_ms": ("SILENCE_MS", int), "turn_tau": ("TURN_TAU", float), "spec": ("SPEC", _on_if_1),
    "spec_tau": ("SPEC_TAU", float), "early_tau": ("EARLY_TAU", float), "early_retest": ("EARLY_RETEST", _off_if_falsy),
    "commit_extra_frames": ("COMMIT_EXTRA_FRAMES", int),
    "hold_first_audio": ("HOLD_FIRST_AUDIO", _off_if_falsy), "hold_first_audio_max_ms": ("HOLD_FIRST_AUDIO_MAX_MS", int),
    "hold_first_audio_tau": ("HOLD_FIRST_AUDIO_TAU", float),
    "peek": ("PEEK", _off_if_0), "ant4": ("ANT4", str), "ant4_age_s": ("ANT4_AGE_S", float), "ant4_confirm_skip": ("ANT4_CONFIRM_SKIP", _on_if_1),
    "notes": ("NOTES", _on_if_1), "interject": ("INTERJECT", _off_if_0),
    "update_check": ("SPEAKRAIL_UPDATE_CHECK", _off_if_0),
    # amd-port
    "extra_facts": ("SPEAKRAIL_EXTRA_FACTS", str), "abilities_fact": ("SPEAKRAIL_ABILITIES_FACT", _off_if_0), "max_ctx": ("SPEAKRAIL_MAX_CTX", int),
    "duck_gain": ("SPEAKRAIL_DUCK_GAIN", float), "echo_window_s": ("SPEAKRAIL_ECHO_WINDOW_S", float),
    "duck_frames": ("SPEAKRAIL_DUCK_FRAMES", int), "duck_tau": ("SPEAKRAIL_DUCK_TAU", float),
    "duck_word_s": ("SPEAKRAIL_DUCK_WORD_S", float),
    "session_audio": ("SPEAKRAIL_SESSION_AUDIO", _off_if_0),
    "breeze_voices_dir": ("BREEZE_VOICES_DIR", str), "persona_dir": ("PERSONA_DIR", str),
    "dictation": ("NOVA_DICTATION", _on_if_named_on), "dictation_settle_ms": ("NOVA_DICTATION_SETTLE_MS", int),
    "dictation_max_seconds": ("NOVA_DICTATION_MAX_SECONDS", float),
    "dictation_typer": ("NOVA_DICTATION_TYPER", _strip), "dictation_cleanup": ("NOVA_DICTATION_CLEANUP", _off_if_named_off),
    "dictation_selection_tools": ("NOVA_DICTATION_SELECTION_TOOLS", _on_if_named_on),
    "dictation_selection_max_chars": ("NOVA_DICTATION_SELECTION_MAX_CHARS", int),
    "wake": ("SPEAKRAIL_WAKE", str), "wake_variants": ("SPEAKRAIL_WAKE_VARIANTS", str), "wake_timeout_s": ("SPEAKRAIL_WAKE_TIMEOUT_S", float),
    "wake_gap_ms": ("SPEAKRAIL_WAKE_GAP_MS", float), "wake_in_phrase": ("SPEAKRAIL_WAKE_IN_PHRASE", _off_if_falsy),
    "summarise": ("SPEAKRAIL_SUMMARISE", _off_if_falsy),
    "summarise_at": ("SPEAKRAIL_SUMMARISE_AT", float), "summarise_keep": ("SPEAKRAIL_SUMMARISE_KEEP", int),
    "summarise_chars": ("SPEAKRAIL_SUMMARISE_CHARS", int), "summarise_timeout_s": ("SPEAKRAIL_SUMMARISE_TIMEOUT_S", float),
    "srctl": ("SPEAKRAIL_SRCTL", str), "service_unit": ("NOVA_SERVICE_UNIT", _strip),   # Nova
    "plugin_dirs": ("SPEAKRAIL_PLUGIN_DIRS", str), "plugin_data_dir": ("SPEAKRAIL_PLUGIN_DATA_DIR", str),
    "plugin_tool_timeout_s": ("SPEAKRAIL_PLUGIN_TOOL_TIMEOUT_S", float),
    "plugin_event_timeout_s": ("SPEAKRAIL_PLUGIN_EVENT_TIMEOUT_S", float),
    "plugin_slot_timeout_s": ("SPEAKRAIL_PLUGIN_SLOT_TIMEOUT_S", float),
    "plugin_panel_timeout_s": ("SPEAKRAIL_PLUGIN_PANEL_TIMEOUT_S", float),
    "plugin_fact_max_chars": ("SPEAKRAIL_PLUGIN_FACT_MAX_CHARS", int),
    "tasks_file": ("SPEAKRAIL_TASKS_FILE", str),
    "settings_file": ("SPEAKRAIL_SETTINGS", str), "restart_cmd": ("SPEAKRAIL_RESTART_CMD", str),   # amd-port: settings drawer
}
# amd-port: these were read as `os.environ.get(NAME) or default`, so an empty variable means the default (the others keep an empty value)
EMPTY_IS_DEFAULT = {"max_ctx", "breeze_voices_dir", "default_voices",
                    "persona_dir", "wake_timeout_s", "wake_gap_ms", "wake_in_phrase", "srctl", "echo_window_s", "duck_gain", "require_key", "dictation_cleanup", "dictation",
                    "dictation_selection_tools"}


def _from_file(path: Path) -> dict:
    raw = json.loads(path.read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a JSON object")
    known = {f.name: f for f in fields(Config)}
    out = {}
    for key, value in raw.items():
        if key in _moves.MOVED_SETTINGS:  # named by moved_variables_notice, not an error
            continue
        if key not in known:
            raise ValueError(f"{path}: unknown setting {key!r}")
        out[key] = nova_config.check_type(path, key, known[key].type, value)
    return out


# amd-port: settings drawer. field -> (kind, low, high | choices). The only fields the drawer may change, live, saved in settings.json
LIVE_SETTINGS = {"duck_gain": ("float", 0.0, 1.0), "echo_window_s": ("float", 0.0, 30.0), "ui_volume": ("float", 0.0, 1.0),
                 "ui_chime_volume": ("float", 0.0, 1.0), "wake_on": ("choice", ("", "on", "off")),
                 "persona": ("name",), "voice": ("name",), "voice_moods": ("choice", ("", "on", "off")),
                 "thinking_sounds": ("choice", ("", "on", "off")), "thinking_delay_s": ("float", 0.2, 3.0)}


def check_setting(key: str, value):
    """a drawer setting's value, cleaned -> ValueError when the key is unknown or the value is out of range"""
    spec = LIVE_SETTINGS.get(key)
    if spec is None: raise ValueError(f"unknown setting {key!r}")
    kind = spec[0]
    if kind == "bool":
        if not isinstance(value, bool): raise ValueError(f"{key} must be true or false")
        return value
    if kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)): raise ValueError(f"{key} must be a number")
        if not (spec[1] <= float(value) <= spec[2]): raise ValueError(f"{key} must be between {spec[1]} and {spec[2]}")
        return float(value)
    if kind == "choice":
        if value not in spec[1]: raise ValueError(f"{key} must be one of {list(spec[1])}")
        return value
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value): raise ValueError(f"{key} must be a plain name")
    return value


def settings_path(cfg: Config) -> Path:
    return Path(os.path.expanduser(cfg.settings_file)) if cfg.settings_file else Path(os.path.expanduser(cfg.home)) / "settings.json"


def read_settings(path: Path) -> dict:
    """the saved drawer settings; a missing, unreadable or partly bad file gives what is usable (never an error: Nova must start)"""
    try: raw = json.loads(path.read_text())
    except (OSError, ValueError): return {}
    out = {}
    for k, v in (raw.items() if isinstance(raw, dict) else ()):
        try: out[k] = check_setting(k, v)
        except ValueError: pass
    return out


def write_settings(path: Path, values: dict):
    """atomically (temp file in the same folder + rename), keeping the keys already saved"""
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = {**read_settings(path), **values}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(merged, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def forget_settings(path: Path, keys):
    """Nova: take saved settings out of the file (back to the environment's and nova.toml's), atomically"""
    kept = {k: v for k, v in read_settings(path).items() if k not in keys}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(kept, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


def apply_settings(cfg: Config, values: dict):
    """change settings of the running CFG in place (it is frozen, and every module holds the same object)"""
    for k, v in values.items():
        object.__setattr__(cfg, k, check_setting(k, v))


# amd-port: settings that are files or folders under the home unless set: field -> path below the home (load() fills them in)
HOME_STORES = {"plugin_data_dir": "plugin_data", "tasks_file": "tasks.json"}


def nova_home(env: Mapping[str, str], json_home: str = "") -> str:
    """the one home: NOVA_HOME, SPEAKRAIL_HOME, `home` of the JSON config file, the default (an empty value is unset)"""
    return env.get("NOVA_HOME") or env.get("SPEAKRAIL_HOME") or json_home or Config.home


def _nova_toml(env: Mapping[str, str], home: str) -> Path | None:
    """NOVA_CONFIG (which must exist), else <home>/nova.toml when there is one"""
    if env.get("NOVA_CONFIG"):
        path = Path(os.path.expanduser(env["NOVA_CONFIG"]))
        if not path.is_file(): raise ValueError(f"{path}: NOVA_CONFIG names a file that does not exist")
        return path
    path = Path(os.path.expanduser(home)) / "nova.toml"
    return path if path.is_file() else None


def _home_and_toml(env: Mapping[str, str]) -> tuple[dict, str, Path | None]:
    """the values of the JSON config file, the one home, and the nova.toml path (shared by load() and plugin_settings())"""
    values = _from_file(Path(env["SPEAKRAIL_CONFIG"])) if env.get("SPEAKRAIL_CONFIG") else {}
    home = nova_home(env, values.get("home", ""))
    return values, home, _nova_toml(env, home)


def gpu_guard(home: str, env: Mapping[str, str] | None = None) -> dict:
    """The GPU guard's limits from nova.toml, for `speakrail config show` (scripts/amd/novactl.sh reads them): one limit for every card and a limit per card, named as a layout's [gpu] names it. Not a Config field: only novactl's start-up guard reads it, through that JSON."""
    env = os.environ if env is None else env
    return nova_config.read_gpu_guard(_nova_toml(env, home))


# The name goes into the system prompt, a phone push title and the page: a long one would cost prompt and a control character could break them.
ASSISTANT_NAME_MAX = 40


def _checked_name(name: str) -> str:
    """the assistant's name without surrounding whitespace -> ValueError (never echoing the name) when it is empty, too long or has a control character"""
    name = name.strip()
    where = "assistant.name (NOVA_ASSISTANT_NAME)"
    if not name: raise ValueError(f"{where} must not be empty")
    if len(name) > ASSISTANT_NAME_MAX: raise ValueError(f"{where} must be at most {ASSISTANT_NAME_MAX} characters, got {len(name)}")
    if not name.isprintable(): raise ValueError(f"{where} must not contain control characters (a newline, tab or NUL)")
    return name


def platform_info(folder: Path) -> dict:
    """the folder's platform.toml -> ValueError naming the file and what is wrong, never its values (the parser's message gives a position only)"""
    path = folder / "platform.toml"
    try:
        info = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{path} is not valid TOML: {e}") from None
    if "name" not in info: raise ValueError(f"{path} has no `name`")
    if not isinstance(info["name"], str): raise ValueError(f"{path} `name` must be text")
    return info


def platform_names(home: str) -> list[str]:
    """the names of the platforms Nova can be pinned to: the shipped ones and the home's own, from each platforms/<folder>/platform.toml"""
    roots = (REPO_ROOT / "platforms", Path(os.path.expanduser(home)) / "platforms")
    return sorted({platform_info(d)["name"]
                   for root in roots if root.is_dir() for d in root.iterdir() if (d / "platform.toml").is_file()})


def _checked_platform(name: str, home: str) -> str:
    """the platform pin -> ValueError naming the key and the platforms, never the value, when no platform has that name"""
    if name and name not in (names := platform_names(home)):
        raise ValueError(f"stack.platform (NOVA_PLATFORM) must be empty or one of {', '.join(names)}")
    return name


def _checked_duck_gate(values: dict) -> None:
    """the duck gate's ranges -> ValueError naming the key, never the value; the types are checked already"""
    if "duck_frames" in values and values["duck_frames"] < 1:
        raise ValueError("audio.duck_frames must be an integer of at least 1")
    if "duck_tau" in values and not 0 < values["duck_tau"] <= 1:
        raise ValueError("audio.duck_tau must be greater than 0 and at most 1")
    if "duck_word_s" in values and values["duck_word_s"] <= 0:
        raise ValueError("audio.duck_word_s must be greater than 0")


def _checked_turns(values: dict) -> None:
    """the end-of-turn knobs' ranges -> ValueError naming the key, never the value; the types are checked already"""
    if "silence_ms" in values and values["silence_ms"] < 0:
        raise ValueError("turns.silence_ms must be 0 or more (0 turns the fallback off)")
    if "turn_tau" in values and not 0 < values["turn_tau"] <= 1:
        raise ValueError("turns.turn_tau must be greater than 0 and at most 1")
    if "spec_tau" in values and not 0 <= values["spec_tau"] <= 1:
        raise ValueError("turns.spec_tau must be between 0 and 1")
    if "early_tau" in values and not 0 <= values["early_tau"] <= 1:
        raise ValueError("turns.early_tau must be between 0 and 1")
    if "commit_extra_frames" in values and values["commit_extra_frames"] < 0:
        raise ValueError("turns.commit_extra_frames must be 0 or more")
    if "hold_first_audio_max_ms" in values and not 1 <= values["hold_first_audio_max_ms"] <= 5000:
        raise ValueError("turns.hold_first_audio_max_ms must be between 1 and 5000")
    if "hold_first_audio_tau" in values and not 0 < values["hold_first_audio_tau"] <= 1:
        raise ValueError("turns.hold_first_audio_tau must be greater than 0 and at most 1")


def _checked_voice_design(values: dict) -> None:
    """the drawer's voice design ranges -> ValueError naming the key, never the value"""
    if "voice_design_seconds" in values and not 5 <= values["voice_design_seconds"] <= 30:
        raise ValueError("voice_design.seconds must be between 5 and 30")
    if "voice_design_cfg" in values and not 1 <= values["voice_design_cfg"] <= 2:
        raise ValueError("voice_design.cfg must be between 1 and 2")
    if "voice_design_text" in values and not 0 < len(values["voice_design_text"].strip()) <= VOICE_DESIGN_TEXT_MAX:
        raise ValueError("voice_design.text must be 1 to 600 characters")


DICTATION_TYPERS = ("auto", "wtype", "clipboard", "copy")


def on_hyprland() -> bool:
    """Nova: whether this is a Hyprland session (the compositor sets this variable for what it starts)"""
    return bool(os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"))


def _checked_dictation(values: dict) -> None:
    """the dictation settings -> ValueError naming the key, never the value"""
    if "dictation_settle_ms" in values and not 100 <= values["dictation_settle_ms"] <= 3000:
        raise ValueError("dictation.settle_ms must be between 100 and 3000")
    if "dictation_max_seconds" in values and not 5 <= values["dictation_max_seconds"] <= 600:
        raise ValueError("dictation.max_seconds must be between 5 and 600")
    if "dictation_selection_max_chars" in values and not (
        200 <= values["dictation_selection_max_chars"] <= 50000
    ):
        raise ValueError("dictation.selection_max_chars must be between 200 and 50000")
    if "dictation_typer" in values and values["dictation_typer"].strip().lower() not in DICTATION_TYPERS:
        raise ValueError(f"dictation.typer must be one of {', '.join(DICTATION_TYPERS)}")


def load(env: Mapping[str, str] | None = None, saved: bool = True) -> Config:
    env = os.environ if env is None else env
    values, home, toml_path = _home_and_toml(env)
    if toml_path: values.update(nova_config.read(toml_path, {f.name: f.type for f in fields(Config)}, moved=_moves.MOVED_TOML_KEYS))
    for name, (var, parse) in ENV.items():
        if var in env and not (name in EMPTY_IS_DEFAULT and not env[var].strip()):
            values[name] = parse(env[var])
    values["home"] = home
    if "assistant_name" in values: values["assistant_name"] = _checked_name(values["assistant_name"])
    if "platform" in values: values["platform"] = _checked_platform(values["platform"], home)
    _checked_duck_gate(values)
    _checked_turns(values)
    _checked_voice_design(values)
    _checked_dictation(values)
    for name, below_home in HOME_STORES.items():
        if not values.get(name): values[name] = str(Path(os.path.expanduser(home)) / below_home)
    cfg = replace(Config(), **values)
    if not saved: return cfg                                     # Nova: what the settings are without the drawer's saved picks
    return replace(cfg, **read_settings(settings_path(cfg)))     # amd-port: settings drawer: saved settings win over the environment


def _secrets() -> dict[str, str]:
    """the secrets of <home>/secrets.env, overridden by the non-empty environment variables"""
    found = nova_config.read_secrets(Path(os.path.expanduser(CFG.home)) / "secrets.env")
    found.update({k: v for k, v in os.environ.items() if v})
    return found


def persona_folder() -> Path:
    """Nova: where the persona files are: `persona_dir`, else <home>/personas"""
    return Path(os.path.expanduser(CFG.persona_dir or Path(os.path.expanduser(CFG.home)) / "personas"))


def breeze_voices_folder() -> Path:
    """Nova: where the Breeze engine keeps saved voices: `breeze_voices_dir`, else <models>/breeze-cpp/voices"""
    models = Path(os.path.expanduser(CFG.models_dir or Path(os.path.expanduser(CFG.home)) / "models"))
    return Path(os.path.expanduser(CFG.breeze_voices_dir)) if CFG.breeze_voices_dir else models / "breeze-cpp" / "voices"


def secret(name: str) -> str:
    """an API key, read when it is needed: from the environment, else <home>/secrets.env"""
    return _secrets().get(name, "")


LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
# A schemeless value is a host only by its form (an IP address, or name:port) or because its key says
# so: `notes.md` and `gpt-4.1` look like hosts and are not.
_HOST_KEY_WORDS = ("url", "host", "server", "address", "endpoint")
_HOST_WITH_PORT = re.compile(r"(?P<name>[A-Za-z0-9][A-Za-z0-9.-]*):\d{1,5}")
_BRACKETED_IP = re.compile(r"\[(?P<ip>[0-9A-Fa-f:.]+)\](:\d{1,5})?")
_HOST_NAME = re.compile(r"[A-Za-z0-9\u0080-\U0010ffff][\w.-]*(:\d{1,5})?")


def _texts_in(value, key: str = "") -> list[tuple[str, str]]:
    """(key, text) of every text inside a setting, however deeply nested in lists and tables; the
    key is that of the nearest table entry"""
    if isinstance(value, str):
        return [(key, value)]
    if isinstance(value, Mapping):
        return [pair for k, item in value.items() for pair in _texts_in(item, str(k))]
    if isinstance(value, (list, tuple)):
        return [pair for item in value for pair in _texts_in(item, key)]
    return []


def _plugin_texts() -> dict[str, tuple[str, str]]:
    """{label: (key, text)} of every text set for a plugin: in any [plugins.*] table of nova.toml
    (nested ones too) and through NOVA_PLUGIN_* variables, where a list or table is written as JSON
    (a variable's own name stands for the key outside a table). The settings that moved into a
    plugin count too while they are still set (a variable, or a key of the JSON config): until
    the owner switches over, their addresses are as private as the plugin's own."""
    _, tables, variables = plugin_settings()
    found = {}
    for name, value in moved_values().items():
        for n, pair in enumerate(_texts_in(value, name)):
            found[f"moved.{name}.{n}"] = pair
    for name, table in tables.items():
        for n, pair in enumerate(_texts_in(table)):
            found[f"plugins.{name}.{n}"] = pair
    for variable, text in variables.items():
        shown = text
        if text.lstrip()[:1] in ("[", "{"):
            try:
                shown = json.loads(text)
            except ValueError:
                pass
        for n, pair in enumerate(_texts_in(shown, variable)):
            found[f"{variable}.{n}"] = pair
    return found


def _host_of(key: str, text: str) -> str:
    """the host a setting names: that of an http(s) URL; else, without a scheme, an IP address,
    [ip]:port, name:port when the name has a dot, or the whole value when the key says it is a host;
    "" otherwise. One trailing
    dot is dropped."""
    text = text.strip()
    try:
        if text.lower().startswith(("http://", "https://")):
            host = urlsplit(text).hostname or ""
        else:
            ipaddress.ip_address(text)
            host = text
    except ValueError:
        by_key = any(word in key.lower() for word in _HOST_KEY_WORDS)
        # Keys are matched by substring: `hostname`, `baseurl` and `webserver` are real keys.
        # name:digits is a host only when the name has a dot (or is an IP): `gpt-4:32` is not one.
        with_port = _HOST_WITH_PORT.fullmatch(text)
        if bracketed := _BRACKETED_IP.fullmatch(text):
            try:
                ipaddress.ip_address(bracketed["ip"])
                host = bracketed["ip"]
            except ValueError:
                return ""
        elif with_port and ("." in with_port["name"] or by_key):
            host = with_port["name"]
        elif by_key and _HOST_NAME.fullmatch(text):
            host = text.partition(":")[0]
        else:
            return ""
    return host.lower().removesuffix(".")


def private_hosts() -> dict[str, str]:
    """{label: host} of the hosts the plugin settings name (a loopback host is not private); a
    host that is not ASCII is given in its written form and its punycode form. Matching them as
    whole words, and from which length, is the caller's business."""
    found = {}
    for label, (key, text) in _plugin_texts().items():
        host = _host_of(key, text)
        if not host or host in LOOPBACK_HOSTS:
            continue
        found[label] = host
        if not host.isascii():
            try:
                found[f"{label}.idna"] = host.encode("idna").decode("ascii")
            except UnicodeError:
                pass
    return found


def private_values() -> dict[str, str]:
    """{label: value} of what must never appear in text sent elsewhere, as a substring: every http(s)
    URL set for a plugin, a password embedded in one, and every value in <home>/secrets.env.
    Labels say where a value came from, never what it is."""
    found = {}
    for label, (_, text) in _plugin_texts().items():
        if text.lower().startswith(("http://", "https://")):
            found[label] = text
            try:
                password = urlsplit(text).password
            except ValueError:
                password = None
            if password:
                found[f"{label}.password"] = password
    found.update(nova_config.read_secrets(Path(os.path.expanduser(CFG.home)) / "secrets.env"))
    return found


def private_setting_values(key_pattern) -> list[str]:
    """the texts of every plugin setting whose key matches `key_pattern` (a compiled regex), from the
    same places as private_values(), longest first so that one inside another is replaced whole;
    for hiding them where tool events are shown. Which lengths are worth hiding is the caller's business."""
    found = {text for key, text in _plugin_texts().values() if key_pattern.search(key) and text.strip()}
    return sorted(found, key=len, reverse=True)


def secret_values(name_pattern) -> dict[str, str]:
    """{name: value} of the secrets (environment and secrets.env) whose name matches (a compiled regex): for scanning diffs for leaked secrets"""
    return {k: v for k, v in _secrets().items() if name_pattern.search(k)}


def moved_values(env: Mapping[str, str] | None = None) -> dict:
    return _moves.moved_values(os.environ if env is None else env)


def moved_variables_notice(
    env: Mapping[str, str] | None = None, home: str | None = None, flags: Iterable[str] = (),
    old_searxng_flag: bool = False,
) -> str:
    return _moves.moved_variables_notice(
        os.environ if env is None else env, CFG.home if home is None else home, flags, old_searxng_flag
    )


def frontier_key_notice(answered: bool) -> str:
    """Nova: the start-up line for the hosted model's key set while nothing answers ask_frontier"""
    return _moves.frontier_key_notice(bool(secret(_moves.FRONTIER_KEY)), answered)


PLUGIN_ENV_PREFIX = "NOVA_PLUGIN_"


def plugin_settings(env: Mapping[str, str] | None = None) -> tuple[Path | None, dict[str, object], dict[str, str]]:
    """(the nova.toml path or None, its [plugins] entries, the NOVA_PLUGIN_* variables as {name: text}).

    The variables are not parsed here: only the plugin loader knows each plugin's keys and their types.
    """
    env = os.environ if env is None else env
    _, _, path = _home_and_toml(env)
    entries = nova_config.read_plugins(path) if path else {}
    return path, entries, {k: v for k, v in env.items() if k.startswith(PLUGIN_ENV_PREFIX)}


def layout_choice(env: Mapping[str, str] | None = None) -> tuple[Path | None, nova_config.LayoutChoice]:
    """Nova: (the nova.toml path or None, the layout it names), for speakrail.layout"""
    env = os.environ if env is None else env
    _, _, path = _home_and_toml(env)
    return path, nova_config.read_layout(path) if path else nova_config.LayoutChoice()


def plugin_dirs() -> list[Path]:
    """the folders plugins are found in: `plugin_dirs`, else <clone>/plugins when this is a Nova clone, then <home>/plugins"""
    if CFG.plugin_dirs:
        return [Path(os.path.expanduser(p)) for p in CFG.plugin_dirs.split(os.pathsep) if p]
    return [*shipped_plugin_dirs(), Path(os.path.expanduser(CFG.home)) / "plugins"]


def shipped_plugin_dirs() -> list[Path]:
    """<clone>/plugins when this is a Nova clone: the plugins that ship with Nova"""
    clone = Path(__file__).resolve().parents[3] / "plugins"
    return [clone] if clone.is_dir() else []


def vulkan_driver_dirs(env: Mapping[str, str] | None = None) -> list[Path]:
    """the folders the Vulkan loader searches for driver manifests (*.json), in its order"""
    env = os.environ if env is None else env
    home = Path(env.get("HOME") or Path.home())
    def listed(var: str, fallback: str) -> list[Path]:
        return [Path(p) for p in (env.get(var) or fallback).split(os.pathsep) if p]
    # Vulkan-Loader docs/LoaderDriverInterface.md, "Driver Discovery on Linux": SYSCONFDIR is /usr/local/etc in the loader's own build, EXTRASYSCONFDIR /etc
    roots = [*listed("XDG_CONFIG_HOME", str(home / ".config")), *listed("XDG_CONFIG_DIRS", "/etc/xdg"), Path("/usr/local/etc"), Path("/etc"),
             *listed("XDG_DATA_HOME", str(home / ".local/share")), *listed("XDG_DATA_DIRS", "/usr/local/share:/usr/share")]
    return [root / "vulkan" / "icd.d" for root in roots]


# Variables every child needs or that Nova itself reads: a manifest may not list one as a secret,
# because child_env drops every manifest secret and that would strip it from every child.
SYSTEM_VARIABLES = ("PATH", "HOME", "USER", "SHELL", "LANG", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV")
SYSTEM_VARIABLE_PREFIXES = ("LC_", "XDG_", "NOVA_", "SPEAKRAIL_")
SECRET_NAME = re.compile(r"[A-Z][A-Z0-9_]*")
# The secrets core reads itself through secret(): no child needs one (the page's access key, the API
# token, the search keys). A plugin's secrets come from its manifest instead (Nova: the hosted-model
# key FIREWORKS_API_KEY is the fireworks plugin's).
CORE_SECRETS = ("SPEAKRAIL_ACCESS_KEY", "SPEAKRAIL_API_TOKEN")


def child_env(*, drop_prefixes=(), drop_keys=(), **set_vars) -> dict[str, str]:
    """the environment for a child process: ours without any NOVA_PLUGIN_* variable, any of core's own
    secrets (CORE_SECRETS), any secret a plugin manifest names (enabled or not) or any moved variable (the
    house location among them), then without the caller's own drops, plus `set_vars` (which win: how a
    plugin hands its child its own secret)"""
    from . import plugins   # the plugin loader imports this module

    # every manifest found, loadable or not; an unreadable one is skipped, never raised. The shipped
    # ones count even when `plugin_dirs` leaves them out: their secrets were core's before.
    dropped = {
        *CORE_SECRETS,
        *_moves.MOVED_VARIABLES,
        *drop_keys,
        *plugins.declared_secrets(list(dict.fromkeys([*plugin_dirs(), *shipped_plugin_dirs()]))),
    }
    prefixes = (PLUGIN_ENV_PREFIX, *drop_prefixes)
    env = {k: v for k, v in os.environ.items() if not k.startswith(prefixes) and k not in dropped}
    env.update(set_vars)
    return env


try:
    CFG = load()
except ValueError as e:     # Nova: marked as the settings', so __main__ catches only these
    raise nova_config.SettingsError(str(e)) from e

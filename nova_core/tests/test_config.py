#!/usr/bin/env python3
# Modified by the Nova project; see nova_core/CHANGES.md.
"""The one config: defaults, environment variables, the config file, and that nothing else reads the environment.

    python tests/test_config.py
"""
import json, os, re, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src")]
from speakrail.config import Config, ENV, load, REPO_ROOT, SETTINGS_ONLY, TUNED


HOME = Path.home()
# amd-port settings (the port's tools and Hermes Agent delegation); their defaults are what the code used before they moved here
AMD_DEFAULTS = dict(
    platform="",
    extra_facts="", max_ctx=0, duck_gain=0.5, duck_frames=2, duck_tau=0.99, duck_word_s=1.5, echo_window_s=8.0,
    session_audio=True, breeze_voices_dir="",
    persona_dir="", wake="", wake_variants="", wake_timeout_s=10.0, wake_gap_ms=350.0, wake_in_phrase=True,
    summarise=False, summarise_at=0.80, summarise_keep=6, summarise_chars=700, summarise_timeout_s=45.0,
    srctl="", service_unit="",
    plugin_dirs="", plugin_data_dir=str(HOME / ".nova/plugin_data"), plugin_tool_timeout_s=8.0, plugin_event_timeout_s=5.0, plugin_slot_timeout_s=8.0, plugin_panel_timeout_s=3.0, plugin_fact_max_chars=4000,
    abilities_fact=True,
    tasks_file=str(HOME / ".nova/tasks.json"),
    settings_file="", restart_cmd="", wake_on="", voice_moods="", thinking_sounds="", thinking_delay_s=0.0, ui_volume=1.0, ui_chime_volume=1.0,   # settings drawer
    voice_design_text="The harbour lights came on one by one as the tide began to turn.", voice_design_seconds=20, voice_design_cfg=1.5)   # describe a voice


def test_defaults_match_the_old_code():
    c = load({})
    expected = dict(asr_url="ws://127.0.0.1:8765/v1/transcribe", llm_url="http://127.0.0.1:8001/v1/completions", llm_lora="speakrail",
                    llm_base_model="speakrail-base", tts_engine="breeze", tts_url="", tts_model="pocket-tts", default_voices=True, breeze_int8="backbone,text_encoder,depth",
                    home=str(Path.home() / ".nova"), models_dir="", engines_path="", tokenizer_dir=str(ROOT / "models/speakrail-gemma/tokenizer"), phrase_cache_dir=str(ROOT / "run/phrase_cache"), sessions_dir="",
                    ui_host="127.0.0.1", ui_port=8080, allowed_hosts="", require_key=True, idle_offload_min=-1.0, host_url="", no_color=False, assistant_name="Nova", persona="nova", voice="", home_city="London", home_timezone="Europe/London",
                    silence_ms=1000, turn_tau=0.9, turn_k=3, spec=True, spec_tau=0.5, early_tau=0.99, early_retest=True,
                    commit_extra_frames=2, hold_first_audio=True, hold_first_audio_max_ms=1200, hold_first_audio_tau=0.8, dictation=False, dictation_settle_ms=700, dictation_max_seconds=60.0, dictation_typer="auto", dictation_cleanup=True, dictation_selection_tools=False, dictation_selection_max_chars=8000, peek=True, peek_frames=0, ant4="", ant4_age_s=0.5, ant4_confirm_skip=True,
                    decision_bias="", reply_temp=0.0, reply_top_p=1.0, reply_top_k=0,
                    notes=True, interject=True, tool_hold_ms=300, update_check=True)
    expected.update(AMD_DEFAULTS)
    for k, v in expected.items():
        assert getattr(c, k) == v, (k, getattr(c, k), v)
    assert set(expected) == {f for f in c.__dataclass_fields__}, "a setting has no expected default here"
    assert c.ant4_triggers == [] and c.decision_biases == {}


def test_model_settings():
    assert load({"DECISION_BIAS": "106:1.0", "REPLY_TEMP": "0.7", "REPLY_TOP_P": "0.95", "REPLY_TOP_K": "64"}) == load({})     # they come from the checkpoint's config
    path = _file({"decision_bias": "106:1.0,16:-0.5", "reply_temp": 0.7, "reply_top_p": 0.95, "reply_top_k": 64})
    try:
        c = load({"SPEAKRAIL_CONFIG": path})
        assert c.decision_biases == {106: 1.0, 16: -0.5} and (c.reply_temp, c.reply_top_p, c.reply_top_k) == (0.7, 0.95, 64)
    finally:
        os.unlink(path)


def test_every_setting_has_an_env_var():
    assert set(ENV) | TUNED | SETTINGS_ONLY == set(Config.__dataclass_fields__) and not set(ENV) & (TUNED | SETTINGS_ONLY)


def test_amd_settings_keep_their_old_meanings():
    c = load({"SPEAKRAIL_SESSION_AUDIO": "0", "SPEAKRAIL_WAKE_TIMEOUT_S": "", "SPEAKRAIL_MAX_CTX": ""})
    assert not c.session_audio and c.wake_timeout_s == 10.0             # empty / bad values = the default, as before
    assert c.max_ctx == 0


def test_environment_variables():
    c = load({"TURN_TAU": "0.8", "ANT4": "6:0.7,5:0.9", "UI_PORT": "9000", "SPEAKRAIL_TOKENIZER_DIR": "/x"})
    assert (c.turn_tau, c.ant4_triggers, c.ui_port, c.tokenizer_dir) == (0.8, [(6, 0.7), (5, 0.9)], 9000, "/x")


def test_the_tuned_settings_only_come_from_a_config_file():
    assert load({"TURN_K": "5", "PEEK_FRAMES": "5", "TOOL_HOLD_MS": "5"}) == load({})
    path = _file({"turn_k": 1, "peek_frames": 8, "tool_hold_ms": 100})
    try:
        c = load({"SPEAKRAIL_CONFIG": path, "TURN_K": "5", "PEEK_FRAMES": "5", "TOOL_HOLD_MS": "5"})
        assert (c.turn_k, c.peek_frames, c.tool_hold_ms) == (1, 8, 100)
    finally:
        os.unlink(path)


def test_boolean_meanings_are_unchanged():
    # NOTES, SPEC, ANT4_CONFIRM_SKIP are on only for "1"; INTERJECT is off only for "0"
    for var, field in (("NOTES", "notes"), ("SPEC", "spec"), ("ANT4_CONFIRM_SKIP", "ant4_confirm_skip")):
        assert getattr(load({var: "1"}), field) is True and getattr(load({var: "0"}), field) is False and getattr(load({var: "true"}), field) is False
    assert load({"INTERJECT": "0"}).interject is False and load({"INTERJECT": "1"}).interject is True and load({"INTERJECT": "x"}).interject is True


def test_empty_env_var_overrides_a_file_or_default():
    assert load({"ANT4": ""}).ant4_triggers == [] and load({"VOICE": ""}).voice == ""


def _file(obj):
    f = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    json.dump(obj, f); f.close()
    return f.name


def test_file_then_env_precedence():
    path = _file({"turn_k": 1, "notes": False, "ant4": "6:0.7", "turn_tau": 1})
    try:
        c = load({"SPEAKRAIL_CONFIG": path})
        assert (c.turn_k, c.notes, c.ant4_triggers, c.turn_tau) == (1, False, [(6, 0.7)], 1.0)
        assert load({"SPEAKRAIL_CONFIG": path, "TURN_TAU": "0.5"}).turn_tau == 0.5
    finally:
        os.unlink(path)


def test_file_mistakes_are_errors():
    for bad in ({"no_such_setting": 1}, {"turn_k": "1"}, {"notes": 1}, {"ui_port": True}, {"voice": 3}):
        path = _file(bad)
        try:
            load({"SPEAKRAIL_CONFIG": path})
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted {bad}")
        finally:
            os.unlink(path)


def test_only_config_reads_the_environment():
    allowed = {"config.py", "supervisor.py", "run.py", "service.py", "installer.py", "lifecycle.py", "verify.py"}   # the others hand their environment to child processes, or (installer) read which shell this is and which branch install.sh fetched
    found = []
    for p in (ROOT / "src").rglob("*.py"):
        if p.name not in allowed and re.search(r"os\.environ|os\.getenv|getenv\(", p.read_text()):
            found.append(str(p))
    assert not found, found
    claude = (ROOT.parent / "plugins/claude_code/runner.py").read_text()
    assert not re.findall(r"os\.environ", re.sub(r'""".*?"""', "", claude, flags=re.S)), "the claude_code plugin builds its child's environment through plugin_api.child_env (which is config.child_env)"


def test_repo_root():
    assert REPO_ROOT == ROOT


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("PASS", t.__name__)
    print(f"{len(tests)} passed")

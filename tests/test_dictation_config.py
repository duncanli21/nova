"""The [dictation] settings: read from nova.toml, beaten by the environment, checked at load."""

import pytest
from speakrail import config


def load(tmp_path, toml="", env=None):
    path = tmp_path / "nova.toml"
    path.write_text(toml)
    return config.load({"NOVA_CONFIG": str(path), **(env or {})}, saved=False)


def test_the_defaults_leave_everything_off_or_automatic(tmp_path):
    cfg = load(tmp_path)
    assert cfg.dictation_typer == "auto"


def test_nova_toml_sets_the_typer(tmp_path):
    assert load(tmp_path, '[dictation]\ntyper = "wtype"\n').dictation_typer == "wtype"


def test_the_environment_beats_nova_toml_and_is_trimmed(tmp_path):
    cfg = load(tmp_path, '[dictation]\ntyper = "wtype"\n', {"NOVA_DICTATION_TYPER": " copy "})
    assert cfg.dictation_typer == "copy"


@pytest.mark.parametrize("bad", ["xdotool", "WTYPE2"])
def test_an_unknown_typer_stops_the_load_naming_the_key_not_the_value(tmp_path, bad):
    toml = f'[dictation]\ntyper = "{bad}"\n'
    with pytest.raises(ValueError, match=r"dictation\.typer must be one of") as err:
        load(tmp_path, toml)
    assert bad not in str(err.value)


def test_every_dictation_default_is_safe(tmp_path):
    cfg = load(tmp_path)
    assert (cfg.dictation, cfg.dictation_selection_tools) == (False, False)
    assert (cfg.dictation_settle_ms, cfg.dictation_max_seconds) == (700, 60.0)
    assert (cfg.dictation_cleanup, cfg.dictation_selection_max_chars) == (True, 8000)


def test_nova_toml_turns_the_two_switches_on_and_the_environment_overrules(tmp_path):
    toml = "[dictation]\nenabled = true\nselection_tools = true\nselection_max_chars = 500\n"
    cfg = load(tmp_path, toml)
    assert (cfg.dictation, cfg.dictation_selection_tools) == (True, True)
    assert cfg.dictation_selection_max_chars == 500
    env = {"NOVA_DICTATION": "no", "NOVA_DICTATION_SELECTION_TOOLS": "0"}
    off = load(tmp_path, toml, env)
    assert (off.dictation, off.dictation_selection_tools) == (False, False)


@pytest.mark.parametrize("word", ["true", "yes", "on", "1", " ON "])
def test_the_switches_read_the_usual_ways_to_say_on(tmp_path, word):
    assert load(tmp_path, env={"NOVA_DICTATION_SELECTION_TOOLS": word}).dictation_selection_tools


@pytest.mark.parametrize("word", ["tru", "enable", "2", ""])
def test_a_typo_leaves_a_switch_off(tmp_path, word):
    cfg = load(tmp_path, env={"NOVA_DICTATION_SELECTION_TOOLS": word, "NOVA_DICTATION": word})
    assert (cfg.dictation, cfg.dictation_selection_tools) == (False, False)


@pytest.mark.parametrize(
    "key, value",
    [
        ("selection_max_chars", 199),
        ("selection_max_chars", 50001),
        ("settle_ms", 99),
        ("settle_ms", 3001),
        ("max_seconds", 4),
        ("max_seconds", 601),
    ],
)
def test_a_number_out_of_range_stops_the_load_naming_the_key(tmp_path, key, value):
    with pytest.raises(ValueError, match=f"dictation.{key} must be between"):
        load(tmp_path, f"[dictation]\n{key} = {value}\n")


@pytest.mark.parametrize(
    "key, value", [("selection_max_chars", 200), ("selection_max_chars", 50000), ("settle_ms", 100)]
)
def test_the_ends_of_a_range_are_allowed(tmp_path, key, value):
    load(tmp_path, f"[dictation]\n{key} = {value}\n")

"""The layout nova.toml names (`layout`, `layout_file`) and the `[layout_override]` tables merged
over it. No GPU, no models, no real home."""

import json
import re
from pathlib import Path

import pytest
from speakrail import config, layout, nova_config
from speakrail.hardware import Hardware
from speakrail.manifest import discover
from speakrail.resolver import ConfigError, discover_configs, resolve

ROOT = Path(__file__).resolve().parent.parent
PRESET = "amd-12b-48k"
CONFIGS = discover_configs([ROOT / "configs"])
ENGINES = discover([ROOT / "engines"])
TOML = Path("nova.toml")

PRIVATE_LAYOUT = """
name = "my-layout"
status = "experimental"
platform = "amd"
memory_peak_gib = 9.0
[engines]
asr = "asr/audiocpp-amd"
tts = "tts/pocket-linux"
llm = "llm/llamacpp-amd"
[harness]
voice = "jane"
"""


def choice(preset="", file="", **override):
    return nova_config.LayoutChoice(preset, file, override)


def amd(mem=16.0):
    return Hardware("amd", "AMD Radeon Example", mem, mem, "dedicated", 1.5, 200)


def test_a_preset_named_by_layout_is_chosen_and_kept_as_shipped():
    configs, name = layout.select(CONFIGS, TOML, choice(PRESET))
    assert name == PRESET
    assert configs[PRESET] == CONFIGS[PRESET]
    assert configs[PRESET].overridden == ()


def test_no_layout_chooses_nothing_and_changes_nothing():
    configs, name = layout.select(CONFIGS, TOML, choice())
    assert (name, configs) == ("", CONFIGS)


def test_overrides_are_merged_over_the_preset_and_the_rest_is_kept():
    configs, name = layout.select(
        CONFIGS,
        TOML,
        choice(
            PRESET,
            memory_peak_gib=7.25,
            engines={"tts": "tts/breeze-cpp"},
            harness={"voice": "my-voice"},
            gpu={"asr": "nvidia"},
            gpu_peak_gib={"nvidia": 4.0},
            params={
                "asr/audiocpp-amd": {"backend": "cuda"},
                "llm/llamacpp-amd": {"kv_type": "f16"},
            },
        ),
    )
    merged, shipped = configs[name], CONFIGS[PRESET]
    assert merged.memory_peak_gib == 7.25
    assert merged.engines == {**shipped.engines, "tts": "tts/breeze-cpp"}
    assert merged.harness == {**shipped.harness, "voice": "my-voice"}
    assert merged.gpu == {"asr": "nvidia"} and merged.gpu_peak_gib == {"nvidia": 4.0}
    assert merged.params["asr/audiocpp-amd"] == {"backend": "cuda"}
    assert merged.params["llm/llamacpp-amd"] == {
        **shipped.params["llm/llamacpp-amd"],
        "kv_type": "f16",
    }
    assert (merged.name, merged.status, merged.platform) == (shipped.name, shipped.status, "amd")
    assert merged.overridden == (
        "engines.tts",
        "gpu.asr",
        "gpu_peak_gib.nvidia",
        "harness.voice",
        "memory_peak_gib",
        "params.asr/audiocpp-amd.backend",
        "params.llm/llamacpp-amd.kv_type",
    )
    # the shipped table is not touched, so a layout run with --config another is as shipped
    assert CONFIGS[PRESET].harness["voice"] != "my-voice"


@pytest.mark.parametrize(
    ("override", "named"),
    [
        ({"colour": 1}, "colour"),
        ({"name": "other"}, "name"),
        ({"status": "tested"}, "status"),
        ({"evidence": {"machine": "x"}}, "evidence"),
        ({"harness": {"voicee": "x"}}, "voicee"),
        ({"harness": {"voice": 3}}, "voice"),
        ({"harness": {"tts_url": "x"}}, "tts_url"),
        ({"engines": {"vision": "x/y"}}, "vision"),
        ({"gpu": {"asr": "somewhere"}}, "asr"),
        ({"gpu_peak_gib": {"nvidia": 4.0}}, "nvidia"),
        ({"run": {"phrase_cash": False}}, "phrase_cash"),
        ({"fidelity": {"agreee": 1.0}}, "agreee"),
        ({"harness": 3}, "harness"),
        ({"memory_peak_gib": "lots"}, "memory_peak_gib"),
        ({"priority": 1.5}, "priority"),
    ],
)
def test_an_override_that_is_not_a_setting_names_the_file_and_the_key(override, named):
    with pytest.raises(ConfigError) as error:
        layout.select(CONFIGS, TOML, choice(PRESET, **override))
    assert str(TOML) in str(error.value) and named in str(error.value)


PARAMS = "params"
ASR = "asr/audiocpp-amd"


@pytest.mark.parametrize(
    ("override", "named"),
    [
        ({PARAMS: {ASR: {"backendd": "cuda"}}}, f'layout_override.params."{ASR}".backendd'),
        ({PARAMS: {"asr/typo-amd": {"backend": "cuda"}}}, 'layout_override.params."asr/typo-amd"'),
        # an engine that exists, but that this layout does not run
        ({PARAMS: {"tts/pocket-linux": {"voice": "x"}}}, 'params."tts/pocket-linux"'),
        ({PARAMS: {ASR: "cuda"}}, f'layout_override.params."{ASR}" must be a table'),
    ],
)
def test_a_typo_in_the_params_of_an_engine_is_an_error_naming_the_file_and_the_key(override, named):
    with pytest.raises(ConfigError) as error:
        layout.select(CONFIGS, TOML, choice(PRESET, **override), ENGINES)
    assert str(error.value).startswith(f"{TOML}: ") and named in str(error.value)


def test_params_an_engine_has_are_accepted_with_its_ports():
    configs, name = layout.select(
        CONFIGS,
        TOML,
        choice(PRESET, params={ASR: {"backend": "cuda", "port_backend": 8191}}),
        ENGINES,
    )
    assert configs[name].params[ASR]["port_backend"] == 8191


def test_a_params_value_that_is_no_table_is_an_error_line_not_a_traceback(tmp_path):
    with pytest.raises(ConfigError, match=r"nova\.toml: layout_override\.params.* must be a table"):
        layout.select(CONFIGS, TOML, choice(PRESET, params={ASR: "x"}), ENGINES)
    file = tmp_path / "mine.toml"
    file.write_text(PRIVATE_LAYOUT + '[params]\n"asr/audiocpp-amd" = "x"\n')
    with pytest.raises(ConfigError, match=r"mine\.toml: \[params\] is a table of tables"):
        layout.select(CONFIGS, TOML, choice(file=str(file)), ENGINES)


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({"harness": {"turn_k": "SECRET-VALUE"}}, "turn_k must be int"),
        ({"harness": {"voice": 31337}}, "voice must be str"),
        ({"gpu": {"asr": "SECRET-VALUE"}}, "[gpu] asr names a vendor"),
        ({"memory_peak_gib": "SECRET-VALUE"}, "memory_peak_gib has the wrong type"),
    ],
)
def test_an_error_names_the_key_and_the_expected_type_never_the_value(override, expected):
    with pytest.raises(ConfigError) as error:
        layout.select(CONFIGS, TOML, choice(PRESET, **override), ENGINES)
    text = str(error.value)
    assert expected in text and "SECRET-VALUE" not in text and "31337" not in text


def test_a_layout_file_named_like_a_layout_is_refused_unless_it_is_that_layout(tmp_path):
    clash = tmp_path / "clash.toml"
    clash.write_text(PRIVATE_LAYOUT.replace("my-layout", PRESET))
    with pytest.raises(ConfigError, match=r"nova\.toml: layout_file: .*another name"):
        layout.select(CONFIGS, TOML, choice(file=str(clash)), ENGINES)
    # a home config that nova.toml names by layout_file is the layout itself, not a second one
    home = tmp_path / "home"
    home.mkdir()
    (home / "mine.toml").write_text(PRIVATE_LAYOUT)
    configs, name = layout.select(
        discover_configs([ROOT / "configs", home]),
        TOML,
        choice(file=str(home / "mine.toml")),
        ENGINES,
    )
    assert name == "my-layout" and configs[name].memory_peak_gib == 9.0


def test_a_preset_that_does_not_exist_is_refused_with_the_known_ones():
    with pytest.raises(
        ConfigError, match=r"nova\.toml: layout names no preset 'nope'; known: .*amd-12b"
    ):
        layout.select(CONFIGS, TOML, choice("nope"))


def test_overrides_need_a_layout_and_layout_and_layout_file_exclude_each_other(tmp_path):
    with pytest.raises(
        ConfigError, match=r"nova\.toml: layout_override needs layout or layout_file"
    ):
        layout.select(CONFIGS, TOML, choice(harness={"voice": "x"}))
    file = tmp_path / "mine.toml"
    file.write_text(PRIVATE_LAYOUT)
    with pytest.raises(ConfigError, match=r"nova\.toml: layout and layout_file"):
        layout.select(CONFIGS, TOML, choice(PRESET, str(file)))


def test_layout_file_is_the_old_way_a_full_private_layout(tmp_path):
    file = tmp_path / "mine.toml"
    file.write_text(PRIVATE_LAYOUT)
    configs, name = layout.select(CONFIGS, TOML, choice(file=str(file)))
    assert name == "my-layout" and configs[name].memory_peak_gib == 9.0
    assert configs[name].path == file and set(CONFIGS) <= set(configs)
    over, _ = layout.select(CONFIGS, TOML, choice(file=str(file), harness={"voice": "other"}))
    assert over[name].harness["voice"] == "other" and over[name].overridden == ("harness.voice",)


def test_a_broken_layout_file_names_the_file(tmp_path):
    with pytest.raises(ConfigError, match=r"gone\.toml"):
        layout.select(CONFIGS, TOML, choice(file=str(tmp_path / "gone.toml")))
    file = tmp_path / "bad.toml"
    file.write_text(PRIVATE_LAYOUT.replace('status = "experimental"', 'status = "maybe"'))
    with pytest.raises(ConfigError, match=r"bad\.toml: status must be"):
        layout.select(CONFIGS, TOML, choice(file=str(file)))


def write_toml(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


def test_nova_toml_keys_are_read_and_checked(tmp_path):
    path = write_toml(
        tmp_path / "nova.toml",
        'layout = "x"\n[layout_override]\nmemory_peak_gib = 1\n'
        '[layout_override.harness]\nvoice = "v"\n',
    )
    assert nova_config.read_layout(path) == nova_config.LayoutChoice(
        "x", "", {"memory_peak_gib": 1, "harness": {"voice": "v"}}
    )
    # the settings reader leaves them to this
    assert nova_config.read(path, {}) == {}
    for text, named in (
        ("layout = 3\n", "layout"),
        ('layout_file = ""\n', "layout_file"),
        ("layout_override = 3\n", "layout_override"),
    ):
        with pytest.raises(ValueError, match=named):
            nova_config.read_layout(write_toml(tmp_path / "bad.toml", text))
    assert (
        nova_config.read_layout(write_toml(tmp_path / "empty.toml", ""))
        == nova_config.LayoutChoice()
    )


def test_layout_choice_reads_the_homes_nova_toml(tmp_path):
    write_toml(tmp_path / "nova.toml", f'layout = "{PRESET}"\n')
    path, found = config.layout_choice({"NOVA_HOME": str(tmp_path)})
    assert path == tmp_path / "nova.toml" and found.preset == PRESET
    assert config.layout_choice({"NOVA_HOME": str(tmp_path / "none")}) == (
        None,
        nova_config.LayoutChoice(),
    )


def harness_voice(tmp_path, nova_toml: str, env=None, saved=None) -> str:
    """the voice the harness ends up with: `speakrail run` resolves the layout nova.toml names into
    resolved.json, and the harness loads its settings over that"""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    write_toml(home / "nova.toml", nova_toml)
    path, found = config.layout_choice({"NOVA_HOME": str(home)})
    configs, name = layout.select(CONFIGS, path, found)
    chosen = resolve(
        configs, ENGINES, amd(), pinned=name, force=True, models=tmp_path / "m", home=home
    )
    resolved = write_toml(tmp_path / "resolved.json", json.dumps(chosen.harness))
    if saved:
        write_toml(home / "settings.json", json.dumps(saved))
    loaded = config.load(
        env={"NOVA_HOME": str(home), "SPEAKRAIL_CONFIG": str(resolved), **(env or {})}
    )
    return loaded.voice


def test_precedence_preset_then_layout_override_then_nova_toml_then_environment_then_drawer(
    tmp_path,
):
    layout_toml = f'layout = "{PRESET}"\n[layout_override.harness]\nvoice = "from-override"\n'
    assert harness_voice(tmp_path, f'layout = "{PRESET}"\n') == CONFIGS[PRESET].harness["voice"]
    assert harness_voice(tmp_path, layout_toml) == "from-override"
    assistant = layout_toml + '[assistant]\nvoice = "from-nova-toml"\n'
    assert harness_voice(tmp_path, assistant) == "from-nova-toml"
    assert harness_voice(tmp_path, assistant, env={"VOICE": "from-env"}) == "from-env"
    saved = {"voice": "from-drawer"}
    assert harness_voice(tmp_path, assistant, {"VOICE": "from-env"}, saved) == "from-drawer"


def test_no_error_shows_a_setting_value(tmp_path):
    secret = "value-that-must-not-leak"
    with pytest.raises(ConfigError) as error:
        layout.select(CONFIGS, TOML, choice(PRESET, harness={"voicee": secret}))
    assert not re.search(secret, str(error.value))


# ------------------------------------------------------------------ where the layout is used


def named_layout_home(tmp_path, monkeypatch, nova_toml: str) -> Path:
    """a home whose nova.toml says `nova_toml`; NOVA_HOME points there, as it does for a run"""
    home = tmp_path / "home"
    home.mkdir()
    write_toml(home / "nova.toml", nova_toml)
    monkeypatch.setenv("NOVA_HOME", str(home))
    return home


LAYOUT_TOML = (
    f'layout = "{PRESET}"\n[layout_override.harness]\nvoice = "my-voice"\n'
    '[layout_override.engines]\ntts = "tts/breeze-cpp"\n'
)


def test_discover_merges_the_layout_nova_toml_names_into_the_homes_configs(tmp_path, monkeypatch):
    home = named_layout_home(tmp_path, monkeypatch, LAYOUT_TOML)
    configs, name = layout.discover(home)
    assert name == PRESET and configs[PRESET].harness["voice"] == "my-voice"
    assert configs["amd-e4b-48k"] == CONFIGS["amd-e4b-48k"]


@pytest.fixture
def machine(monkeypatch):
    from speakrail import run

    monkeypatch.setattr(run, "detect", amd)
    return run


def setup_args(**kwargs):
    import argparse

    return argparse.Namespace(**{"config": None, "set": None, "param": None, **kwargs})


def test_run_starts_the_layout_nova_toml_names_without_a_flag(tmp_path, monkeypatch, machine):
    home = named_layout_home(tmp_path, monkeypatch, LAYOUT_TOML)
    monkeypatch.setattr(machine, "paths", lambda: (home, home / "models"))
    chosen, _, _ = machine.setup(setup_args())
    assert chosen.config.name == PRESET
    assert chosen.engines["tts"].id == "tts/breeze-cpp"
    assert chosen.harness["voice"] == "my-voice"
    assert chosen.why_config == "named by layout in nova.toml (experimental)"
    assert "Layout    2 settings of it come from nova.toml" in layout_explained(chosen)


def layout_explained(chosen) -> str:
    from speakrail.resolver import explain

    return explain(chosen)


def test_a_flag_for_another_layout_runs_it_as_shipped(tmp_path, monkeypatch, machine):
    home = named_layout_home(tmp_path, monkeypatch, LAYOUT_TOML)
    monkeypatch.setattr(machine, "paths", lambda: (home, home / "models"))
    other, _, _ = machine.setup(setup_args(config="amd-e4b-48k"))
    assert other.config == CONFIGS["amd-e4b-48k"]
    assert "Layout    " not in layout_explained(other)
    named, _, _ = machine.setup(setup_args(config=PRESET))
    assert named.harness["voice"] == "my-voice"


def test_config_layout_says_where_each_value_came_from(tmp_path, monkeypatch, capsys):
    from speakrail import cli

    named_layout_home(tmp_path, monkeypatch, LAYOUT_TOML)
    assert cli.main(["config", "layout"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert f"Layout    {PRESET}: 2 settings from nova.toml, the rest from the preset" in out
    assert '  harness.voice = "my-voice"  [nova.toml]' in out
    assert '  engines.tts = "tts/breeze-cpp"  [nova.toml]' in out
    assert f'  engines.asr = "asr/audiocpp-amd"  [{PRESET}]' in out
    assert f"  harness.spec = true  [{PRESET}]" in out


def test_config_layout_without_a_layout_or_with_an_unknown_name_says_so(
    tmp_path, monkeypatch, capsys
):
    from speakrail import cli

    named_layout_home(tmp_path, monkeypatch, "")
    assert cli.main(["config", "layout"]) == 2
    assert "nova.toml names no layout" in capsys.readouterr().out
    assert cli.main(["config", "layout", "--config", "nope"]) == 2
    assert "no config named 'nope'" in capsys.readouterr().out
    assert cli.main(["config", "layout", "--config", "amd-e4b-48k"]) == 0
    assert "Layout    amd-e4b-48k: no settings from nova.toml" in capsys.readouterr().out


def test_config_show_shows_the_merged_layout(tmp_path, monkeypatch, capsys):
    from speakrail import cli

    named_layout_home(tmp_path, monkeypatch, LAYOUT_TOML)
    assert cli.main(["config", "show", "--config", PRESET, "--json"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["voice"] == "my-voice" and shown["roles"]["tts"]["engine"] == "tts/breeze-cpp"


def test_a_bad_override_is_one_error_line_not_a_traceback(tmp_path, monkeypatch, capsys):
    from speakrail import cli

    named_layout_home(
        tmp_path, monkeypatch, f'layout = "{PRESET}"\n[layout_override]\ncolour = 1\n'
    )
    assert cli.main(["config", "show", "--config", PRESET]) == 2
    assert "unknown key layout_override.colour" in capsys.readouterr().out


# ------------------------------------------------------------------ the two-GPU preset

SPLIT = "amd-nvidia-split"


def test_the_two_gpu_preset_puts_the_recognizer_on_the_nvidia_card_and_the_rest_on_the_amd_one():
    split = CONFIGS[SPLIT]
    assert (split.platform, split.status) == ("amd", "experimental")
    assert split.gpu == {"asr": "nvidia"} and list(split.gpu_peak_gib) == ["nvidia"]
    assert split.params["asr/audiocpp-amd"]["backend"] == "cuda"
    assert split.params["asr/audiocpp-amd"]["audiocpp_dir"].endswith("/bin/audiocpp-cuda")
    assert split.engines == {
        "asr": "asr/audiocpp-amd",
        "tts": "tts/breeze-cpp",
        "llm": "llm/llamacpp-amd",
    }
    assert all(engine in ENGINES for engine in split.engines.values())


def test_naming_the_card_by_its_slot_replaces_the_peaks_of_the_vendor_name():
    slot = "0000:02:00.0"
    configs, name = layout.select(
        CONFIGS,
        TOML,
        choice(SPLIT, gpu={"asr": slot}, gpu_peak_gib={slot: 3.8}),
    )
    assert configs[name].gpu == {"asr": slot} and configs[name].gpu_peak_gib == {slot: 3.8}
    assert configs[name].overridden == ("gpu.asr", f"gpu_peak_gib.{slot}")
    # the peak of a card nothing is on any more would be refused, not carried along
    with pytest.raises(ConfigError, match=r"gpu_peak_gib\] nvidia"):
        layout.select(CONFIGS, TOML, choice(SPLIT, gpu={"asr": slot}))


def test_the_two_gpu_preset_resolves_on_an_amd_card_with_the_other_card_checked(monkeypatch):
    from speakrail.gpus import CardMemory
    from speakrail.resolver import ResolveError, choose

    def card(free):
        return lambda name: CardMemory(name, "nvidia", "0000:02:00.0", free)

    assert choose(CONFIGS, amd(), ENGINES, pinned=SPLIT, read_card=card(8.0))[0].name == SPLIT
    with pytest.raises(ResolveError, match="on the GPU nvidia, which has 1.0 GB free"):
        choose(CONFIGS, amd(), ENGINES, pinned=SPLIT, read_card=card(1.0))
    resolved = resolve(CONFIGS, ENGINES, amd(), pinned=SPLIT, force=True, models="/m", home="/h")
    assert resolved.harness["voice"] == CONFIGS[SPLIT].harness["voice"]
    assert resolved.engines["asr"].id == "asr/audiocpp-amd"


def test_the_two_gpu_preset_is_in_the_layouts_list_and_the_docs():
    for text in (
        (ROOT / "configs" / "README.md").read_text(),
        (ROOT.parent / "README.md").read_text(),
    ):
        assert f"`{SPLIT}`" in text
    assert f"`{SPLIT}`" in (ROOT.parent / "docs" / "configuration.md").read_text()

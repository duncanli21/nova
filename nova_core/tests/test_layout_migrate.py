"""`speakrail config migrate`: the nova.toml lines that give a private layout file over the
nearest preset. It prints and writes nothing."""

import tomllib
from pathlib import Path

import pytest
from speakrail import cli, layout, layout_migrate, nova_config
from speakrail.resolver import ConfigError, discover_configs, load_config

ROOT = Path(__file__).resolve().parent.parent
PRESETS = discover_configs([ROOT / "configs"])
SPLIT = "amd-nvidia-split"

# a private copy of a two-card layout, as one would write it by hand, with generic values
PRIVATE = """
# a comment that is not carried over
name = "my-two-cards"
status = "experimental"
description = "my own"
platform = "amd"
priority = 12
memory_peak_gib = 7.25
disk_gib = 9.5

[engines]
asr = "asr/audiocpp-amd"
tts = "tts/breeze-cpp"
llm = "llm/llamacpp-amd"

[gpu]
asr = "nvidia"

[gpu_peak_gib]
nvidia = 3.5

[harness]
tokenizer_dir = "${models}/speakrail-12b/tokenizer"
voice = "my-voice"
llm_lora = "speakrail"
llm_base_model = "speakrail-base"
turn_k = 1
spec = true
ant4 = ""
peek_frames = 10
notes = false
tool_hold_ms = 300

[params."llm/llamacpp-amd"]
lora_slots = "2"
base_slots = "0"
ctx_per_slot = "49152"
kv_type = "q8_0"
ctx_checkpoints = "16"

[params."asr/audiocpp-amd"]
audiocpp_dir = "${home}/bin/audiocpp-cuda"
backend = "cuda"

[run]
phrase_cache = true

[fidelity]
reference = "nvidia-12b-24gb"
agree = 0.95
"""

EXPECTED = f"""\
# my-two-cards.toml over {SPLIT}: keep `layout` above the first [table] of nova.toml
layout = "{SPLIT}"

[layout_override]
description = "my own"
memory_peak_gib = 7.25
disk_gib = 9.5

[layout_override.harness]
voice = "my-voice"

[layout_override.gpu_peak_gib]
nvidia = 3.5
"""


@pytest.fixture
def private(tmp_path) -> Path:
    file = tmp_path / "my-two-cards.toml"
    file.write_text(PRIVATE)
    return file


def migrated(file: Path, preset: str = "") -> str:
    return layout_migrate.migrate(file, PRESETS, preset)


def test_the_nearest_preset_is_the_one_with_the_fewest_differences(private):
    assert migrated(private).splitlines()[1] == f'layout = "{SPLIT}"'
    assert migrated(private, "amd-12b-48k").splitlines()[1] == 'layout = "amd-12b-48k"'


def test_it_prints_only_what_differs_from_the_preset(private):
    assert migrated(private) == EXPECTED


def test_the_lines_reproduce_the_private_layout_over_the_preset(private):
    for preset in (SPLIT, "amd-12b-48k"):
        written = tomllib.loads(migrated(private, preset))
        assert nova_config.LAYOUT in written
        text = migrated(private, preset)
        file = private.parent / "nova.toml"
        file.write_text(text)
        configs, name = layout.select(PRESETS, file, nova_config.read_layout(file))
        again = layout.effective(configs[name])
        original = layout.effective(load_config(private))
        assert again == original, preset


def test_a_setting_the_preset_has_and_the_file_lacks_is_said_not_dropped(tmp_path):
    file = tmp_path / "mine.toml"
    file.write_text(PRIVATE.split("[fidelity]")[0])
    out = migrated(file)
    assert "# not carried: fidelity.agree, fidelity.reference (the preset's stay; " in out
    tomllib.loads(out)


def test_downloads_the_preset_does_not_make_are_said_not_dropped(tmp_path):
    file = tmp_path / "mine.toml"
    download = '\n[[download]]\nrepo = "r"\nrevision = "1"\ninclude = "*"\nto = "t"\n'
    file.write_text(PRIVATE + download)
    assert "# not carried: download (an override cannot set it; layout_file can)" in migrated(file)


def test_a_file_that_is_not_a_layout_names_the_file(tmp_path):
    file = tmp_path / "broken.toml"
    file.write_text("name = \n")
    with pytest.raises(ConfigError, match=r"broken\.toml"):
        migrated(file)
    with pytest.raises(ConfigError, match=r"gone\.toml"):
        migrated(tmp_path / "gone.toml")


def test_an_unknown_preset_or_a_platform_without_one_is_refused(private, tmp_path):
    with pytest.raises(ConfigError, match="no preset 'nope'; known: .*amd-12b-48k"):
        migrated(private, "nope")
    mac = tmp_path / "mac.toml"
    mac.write_text(PRIVATE.replace('platform = "amd"', 'platform = "apple"'))
    with pytest.raises(ConfigError, match="no preset for platform apple"):
        layout_migrate.migrate(mac, {n: c for n, c in PRESETS.items() if c.platform == "amd"})


def test_the_command_prints_the_lines_and_writes_nothing(private, capsys):
    before = {p: p.read_bytes() for p in private.parent.iterdir()}
    assert cli.main(["config", "migrate", str(private), "--preset", SPLIT]) == 0
    assert capsys.readouterr().out == EXPECTED
    assert {p: p.read_bytes() for p in private.parent.iterdir()} == before


def test_the_command_says_why_it_cannot(private, capsys, tmp_path):
    assert cli.main(["config", "migrate"]) == 2
    assert "config migrate needs the layout file" in capsys.readouterr().out
    assert cli.main(["config", "migrate", str(tmp_path / "gone.toml")]) == 2
    assert "gone.toml" in capsys.readouterr().out
    assert cli.main(["config", "list", str(private)]) == 2
    assert "only `config migrate` takes a file" in capsys.readouterr().out

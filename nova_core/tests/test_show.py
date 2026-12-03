"""speakrail config show: what a config would start, as JSON for scripts (scripts/amd/novactl.sh).

Read-only: no hardware detection, no engine, no GPU. Card vendors and slots come from a fake bus.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from speakrail import cli, show
from speakrail.manifest import ManifestError, discover, load_manifest
from speakrail.resolver import ConfigError, discover_configs, load_config

ENGINES = discover()
CONFIGS = discover_configs()
AMD, NVIDIA = "0x1002", "0x10de"


def pci_bus(root: Path, *cards: tuple[str, str]) -> Path:
    for slot, vendor in cards:
        d = root / slot
        d.mkdir(parents=True)
        (d / "class").write_text("0x030000\n")
        (d / "vendor").write_text(vendor + "\n")
    return root


TWO_CARDS = (("0000:01:00.0", AMD), ("0000:02:00.0", NVIDIA))

# the owner's layout C, generically: the recognizer on a CUDA build on the NVIDIA card, the rest
# on the Radeon
TWO_CARD_CONFIG = """
name = "amd-12b-two-cards"
status = "experimental"
platform = "amd"
memory_peak_gib = 11.0
[engines]
asr = "asr/audiocpp-amd"
tts = "tts/breeze-cpp"
llm = "llm/llamacpp-amd"
[harness]
voice = "nova"
[params."asr/audiocpp-amd"]
audiocpp_dir = "${home}/bin/audiocpp-cuda"
backend = "cuda"
[gpu]
asr = "nvidia"
[gpu_peak_gib]
nvidia = 1.9
"""


def shown(tmp_path, name, params=None, cards=TWO_CARDS, config=None):
    home = tmp_path / "home"
    pci = pci_bus(tmp_path / "pci", *cards)
    c = config or CONFIGS[name]
    return show.show(c, ENGINES, home, home / "models", params, pci)


def test_it_shows_each_roles_engine_needs_and_ports_rendered_with_the_configs_params(tmp_path):
    out = shown(tmp_path, "amd-12b-48k")
    home, models = tmp_path / "home", tmp_path / "home" / "models"
    assert {role: r["engine"] for role, r in out["roles"].items()} == {
        "asr": "asr/audiocpp-amd",
        "tts": "tts/pocket-linux",
        "llm": "llm/llamacpp-amd",
    }
    asr = out["roles"]["asr"]
    assert asr["needs"] == [
        f"{home}/bin/audiocpp-vulkan/audiocpp_server",
        f"{models}/voxtral/voxtral-mini-4b-realtime-2602-q4_k.gguf",
        f"{models}/turn_head/turn_head.vxth",
        f"{models}/turn_head/turn_head.vxth.json",
    ]
    assert asr["ports"] == {"main": 8765, "backend": 8090}
    assert asr["python"] == f"{home}/envs/asr-audiocpp-amd/bin/python"
    assert out["roles"]["tts"]["python"] is None
    assert (out["name"], out["platform"]) == ("amd-12b-48k", "amd")


def test_params_given_override_the_configs_and_reach_the_needs(tmp_path):
    cpu = {"asr/audiocpp-amd": {"audiocpp_dir": "${home}/bin/audiocpp-cpu", "backend": "cpu"}}
    out = shown(tmp_path, "amd-12b-48k", cpu)
    assert out["roles"]["asr"]["needs"][0] == f"{tmp_path}/home/bin/audiocpp-cpu/audiocpp_server"


@pytest.mark.parametrize(
    "params, problem",
    [
        ({"llm/llamacpp-amd-e4b": {"ngl": "0"}}, ConfigError),
        ({"asr/audiocpp-amd": {"no_such_param": "1"}}, ManifestError),
    ],
    ids=["an engine the config does not use", "a param the engine does not have"],
)
def test_a_param_it_cannot_use_is_an_error(tmp_path, params, problem):
    with pytest.raises(problem):
        shown(tmp_path, "amd-12b-48k", params)


def test_a_one_card_config_has_the_main_card_alone(tmp_path):
    out = shown(tmp_path, "amd-12b-48k")
    assert out["cards"] == [
        {"name": "main", "vendor": "amd", "pci_slot": "0000:01:00.0", "peak_gib": 12.8},
    ]
    assert {r["card"] for r in out["roles"].values()} == {"main"}


def two_cards(tmp_path):
    path = tmp_path / "configs" / "amd-12b-two-cards.toml"
    path.parent.mkdir()
    path.write_text(TWO_CARD_CONFIG)
    return load_config(path)


def test_a_two_card_config_shows_each_cards_peak_vendor_and_slot(tmp_path):
    out = shown(tmp_path, "", config=two_cards(tmp_path))
    assert out["cards"] == [
        {"name": "main", "vendor": "amd", "pci_slot": "0000:01:00.0", "peak_gib": 11.0},
        {"name": "nvidia", "vendor": "nvidia", "pci_slot": "0000:02:00.0", "peak_gib": 1.9},
    ]
    assert [out["roles"][r]["card"] for r in ("asr", "tts", "llm")] == ["nvidia", "main", "main"]
    assert out["roles"]["asr"]["needs"][0] == f"{tmp_path}/home/bin/audiocpp-cuda/audiocpp_server"


def test_it_shows_each_engines_params_from_the_config_then_the_params_given(tmp_path):
    config = two_cards(tmp_path)
    out = shown(tmp_path, "", config=config)
    cuda = {"audiocpp_dir": "${home}/bin/audiocpp-cuda", "backend": "cuda"}
    assert [out["roles"][r]["params"] for r in ("asr", "tts", "llm")] == [cuda, {}, {}]
    given = {"asr/audiocpp-amd": {"backend": "cpu", "threads": "6"}}
    (tmp_path / "again").mkdir()
    out = shown(tmp_path / "again", "", given, config=config)
    assert out["roles"]["asr"]["params"] == {**cuda, "backend": "cpu", "threads": "6"}


def test_a_card_gpu_names_without_a_peak_is_shown_with_none(tmp_path):
    config = two_cards(tmp_path)
    path = config.path
    path.write_text(TWO_CARD_CONFIG.replace("[gpu_peak_gib]\nnvidia = 1.9\n", ""))
    out = shown(tmp_path, "", config=load_config(path))
    assert out["cards"][1] == {
        "name": "nvidia",
        "vendor": "nvidia",
        "pci_slot": "0000:02:00.0",
        "peak_gib": None,
    }


def test_a_card_that_is_not_there_has_no_vendor_or_slot(tmp_path):
    out = shown(tmp_path, "", cards=TWO_CARDS[:1], config=two_cards(tmp_path))
    gone = {"name": "nvidia", "vendor": "nvidia", "pci_slot": "", "peak_gib": 1.9}
    assert out["cards"][1] == gone


@pytest.mark.parametrize(
    "name, voice, pinned, gpu_only",
    [
        ("amd-12b-48k", "jane", False, False),
        ("amd-e4b-48k-breeze", "nova", True, True),
    ],
)
def test_it_shows_the_voice_and_whether_an_engine_needs_the_gpu(
    tmp_path, name, voice, pinned, gpu_only
):
    out = shown(tmp_path, name)
    assert (out["voice"], out["voice_pinned"], out["gpu_only"]) == (voice, pinned, gpu_only)
    assert out["roles"]["tts"]["gpu_only"] == gpu_only


def test_it_shows_the_gpu_guard_limits_novactl_reads(tmp_path):
    out = shown(tmp_path, "amd-12b-48k")
    assert out["gpu_guard"] == {"max_used_gb": 3.0, "max_used_gb_by_gpu": {}}


def test_it_shows_the_gpu_guard_limits_it_is_given(tmp_path):
    home = tmp_path / "home"
    out = show.show(
        CONFIGS["amd-12b-48k"],
        ENGINES,
        home,
        home / "models",
        guard={"max_used_gb": 5.0, "max_used_gb_by_gpu": {"nvidia": 1.0}},
    )
    assert out["gpu_guard"] == {"max_used_gb": 5.0, "max_used_gb_by_gpu": {"nvidia": 1.0}}


def test_breeze_is_the_one_shipped_engine_without_a_cpu_build():
    assert sorted(e.id for e in ENGINES.values() if e.gpu_only) == ["tts/breeze-cpp"]


def test_a_manifests_gpu_only_must_be_true_or_false(tmp_path):
    engine = tmp_path / "engine.toml"
    shutil.copy(ENGINES["tts/breeze-cpp"].dir / "engine.toml", engine)
    engine.write_text(engine.read_text().replace("gpu_only = true", 'gpu_only = "yes"'))
    with pytest.raises(ManifestError, match="gpu_only"):
        load_manifest(engine)


def test_the_two_card_example_in_the_docs_is_a_config_that_loads(tmp_path):
    doc = (Path(show.__file__).parents[2] / "docs" / "adding-a-config.md").read_text()
    example = doc.split("**Two cards: a Radeon and an NVIDIA card.**")[1]
    snippet = example.split("```toml\n")[1].split("```")[0]
    lines = [line.strip() for line in snippet.splitlines()]
    top = lines[:2]
    shipped = CONFIGS["amd-12b-48k"].path.read_text().splitlines()
    kept = [line for line in shipped if not line.startswith(("name =", "memory_peak_gib ="))]
    path = tmp_path / "configs" / "amd-12b-two-cards.toml"
    path.parent.mkdir()
    path.write_text("\n".join(top + kept + lines[2:]) + "\n")
    out = shown(tmp_path, "", config=load_config(path))
    assert out["roles"]["asr"]["card"] == "nvidia"
    assert out["roles"]["asr"]["needs"][0].endswith("/bin/audiocpp-cuda/audiocpp_server")
    assert [c["peak_gib"] for c in out["cards"]] == [11.0, 2.0]


# ---------------------------------------------------------------- the command


def run_cli(capsys, *args) -> tuple[int, str]:
    code = cli.main(["config", "show", *args])
    return code, capsys.readouterr().out


def test_the_command_prints_one_line_of_json_for_a_named_config(capsys):
    code, out = run_cli(capsys, "--config", "amd-e4b-48k", "--json")
    assert code == 0
    assert len(out.splitlines()) == 1
    shown = json.loads(out)
    assert shown["roles"]["llm"]["engine"] == "llm/llamacpp-amd-e4b"
    assert shown["cards"][0]["peak_gib"] == 9.3


def test_the_command_shows_the_gpu_guard_from_the_config(capsys, monkeypatch):
    from speakrail import config

    monkeypatch.setattr(
        config,
        "gpu_guard",
        lambda home: {"max_used_gb": 5.0, "max_used_gb_by_gpu": {"nvidia": 1.0}},
    )
    code, out = run_cli(capsys, "--config", "amd-e4b-48k", "--json")
    assert code == 0
    assert json.loads(out)["gpu_guard"] == {
        "max_used_gb": 5.0,
        "max_used_gb_by_gpu": {"nvidia": 1.0},
    }


def test_the_command_takes_params_as_run_does(capsys):
    param = "asr/audiocpp-amd:audiocpp_dir=/elsewhere"
    code, out = run_cli(capsys, "--config", "amd-e4b-48k", "--json", "--param", param)
    assert code == 0
    assert json.loads(out)["roles"]["asr"]["needs"][0] == "/elsewhere/audiocpp_server"


def test_the_command_finds_a_personal_config_in_the_home(capsys):
    from speakrail.config import CFG

    personal = Path(CFG.home) / "configs" / "amd-12b-two-cards.toml"
    personal.parent.mkdir(parents=True, exist_ok=True)
    personal.write_text(TWO_CARD_CONFIG)
    try:
        code, out = run_cli(capsys, "--config", "amd-12b-two-cards", "--json")
    finally:
        personal.unlink()
    assert code == 0
    assert json.loads(out)["roles"]["asr"]["card"] == "nvidia"


@pytest.mark.parametrize(
    "args, says",
    [
        (["--config", "no-such-config", "--json"], "no config named 'no-such-config'"),
        (["--json"], "--config"),
        (["--config", "amd-e4b-48k", "--param", "nonsense"], "--param wants engine:key=value"),
    ],
)
def test_the_command_says_what_is_wrong_and_exits_2(capsys, args, says):
    code, out = run_cli(capsys, *args)
    assert code == 2
    assert says in out


def way_in(tmp_path, probe: str) -> subprocess.CompletedProcess:
    """`python -m speakrail.show` as novactl runs it, in a clean environment on the tests' home"""
    from speakrail.config import CFG

    return subprocess.run(
        [sys.executable, "-c", probe, "--config", "amd-e4b-48k", "--json"],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "NOVA_HOME": CFG.home,
             "PYTHONPATH": str(Path(show.__file__).parent.parent)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )  # fmt: skip


RUN_SHOW = "import runpy, sys; runpy.run_module('speakrail.show', run_name='__main__')"


def test_novactls_way_in_prints_what_the_command_prints(capsys, tmp_path):
    _, through_cli = run_cli(capsys, "--config", "amd-e4b-48k", "--json")
    done = way_in(tmp_path, RUN_SHOW)
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout) == json.loads(through_cli)


def test_novactls_way_in_leaves_the_benchmarks_imports_out(tmp_path):
    says = "import atexit, sys; atexit.register(lambda: print('scipy' in sys.modules))"
    probe = f"{says}; {RUN_SHOW}"
    done = way_in(tmp_path, probe)
    assert done.stdout.splitlines()[-1] == "False", done.stdout + done.stderr


@pytest.mark.parametrize("action", ["explain", "list", "gpus"])
def test_json_is_refused_for_the_other_config_commands(capsys, monkeypatch, action):
    from speakrail import doctor, gpus

    def ran(args):  # refused before it runs: these commands detect this machine's hardware
        raise AssertionError(f"config {action} ran")

    for module, name in ((doctor, "explain_main"), (doctor, "list_main"), (gpus, "main")):
        monkeypatch.setattr(module, name, ran)
    code = cli.main(["config", action, "--json"])
    assert code == 2
    assert "--json" in capsys.readouterr().out


def test_without_json_it_prints_the_same_json_indented(capsys):
    _, one_line = run_cli(capsys, "--config", "amd-e4b-48k", "--json")
    code, indented = run_cli(capsys, "--config", "amd-e4b-48k")
    assert code == 0
    assert json.loads(indented) == json.loads(one_line)
    assert len(indented.splitlines()) > 1

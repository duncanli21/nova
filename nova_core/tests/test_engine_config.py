"""speakrail engine run|test|fidelity --config: the engine starts with the params and the GPU
placement a real start of that config gives it. No engine starts and no GPU is read: the hardware,
the Vulkan and CUDA probes and the supervisor are fakes."""

import dataclasses
from pathlib import Path

import pytest
from speakrail import cli, gpus, run
from speakrail.hardware import Hardware
from speakrail.supervisor import EngineError

RADEON_SLOT, GEFORCE_SLOT = "0000:01:00.0", "0000:02:00.0"
GEFORCE_UUID = "GPU-00000000-1111-2222-3333-444444444444"
RADEON = gpus.VulkanDevice(0, gpus.VENDORS["amd"], "AMD Radeon Example", RADEON_SLOT)
GEFORCE = gpus.VulkanDevice(1, gpus.VENDORS["nvidia"], "NVIDIA GeForce Example", GEFORCE_SLOT)
HARDWARE = Hardware("amd", "AMD Radeon Example", 16.0, 15.0, "VRAM", 1.0, pci_slot=RADEON_SLOT)

# the recognizer on a CUDA build on the NVIDIA card, the rest on the Radeon
TWO_CARD_CONFIG = """
name = "two-cards"
status = "experimental"
platform = "amd"
memory_peak_gib = 11.0
[engines]
asr = "asr/audiocpp-amd"
tts = "tts/pocket-linux"
llm = "llm/llamacpp-amd"
[params."asr/audiocpp-amd"]
audiocpp_dir = "${home}/bin/audiocpp-cuda"
backend = "cuda"
[params."llm/llamacpp-amd"]
ngl = "20"
[gpu]
asr = "nvidia"
[gpu_peak_gib]
nvidia = 1.9
"""


def drivers(tmp_path: Path) -> dict[str, Path]:
    return {name: tmp_path / "icd" / f"{name}_icd.json" for name in ("radeon", "nvidia")}


def on(manifest: Path, index: str, **more) -> dict[str, str]:
    return {
        "VK_DRIVER_FILES": str(manifest),
        "VK_ICD_FILENAMES": str(manifest),
        "GGML_VK_VISIBLE_DEVICES": index,
        **more,
    }


class FakeSupervisor:
    """records what it was asked to start, and the GPU environment the engine would get"""

    made: list = []

    def __init__(self, on_event=None, placement=None, **_):
        self.placement = placement
        self.on_event = on_event
        FakeSupervisor.made.append(self)

    def start(self, engine, params=None, python=None):
        self.engine, self.params = engine, params
        self.env = self.placement.env(engine.role) if self.placement else None
        raise EngineError("not started: a test")

    def close(self):
        pass


@pytest.fixture
def host(tmp_path, monkeypatch, cfg):
    """a Radeon beside a GeForce, a home holding the two-card config"""
    home = tmp_path / "home"
    (home / "configs").mkdir(parents=True)
    (home / "configs" / "two-cards.toml").write_text(TWO_CARD_CONFIG)
    cfg(home=str(home), models_dir="")
    monkeypatch.setattr(run, "detect", lambda: HARDWARE)
    icd = drivers(tmp_path)
    real = gpus.Placement.for_resolved

    listed = {
        icd["radeon"]: [dataclasses.replace(RADEON, index=0)],
        icd["nvidia"]: [dataclasses.replace(GEFORCE, index=0)],
    }

    def for_resolved(resolved):
        """the real one's card, [gpu] table and platform, with this host's probes"""
        p = real(resolved)
        return gpus.Placement(
            p.slot,
            p.gpu,
            p.platform,
            probe=lambda: [RADEON, GEFORCE],
            displays=lambda: [RADEON_SLOT, GEFORCE_SLOT],
            drivers=lambda: list(icd.values()),
            probe_driver=listed.get,
            probe_cuda=lambda: {GEFORCE_SLOT: GEFORCE_UUID},
        )

    monkeypatch.setattr(gpus.Placement, "for_resolved", staticmethod(for_resolved))
    FakeSupervisor.made = []
    monkeypatch.setattr(cli, "Supervisor", FakeSupervisor)
    return icd


COMMANDS = {
    "run": [],
    "test": [],
    "fidelity": ["--reference", "x"],
}


@pytest.mark.parametrize("command", COMMANDS)
def test_an_engine_sent_to_the_geforce_gets_its_driver_and_cuda_card(host, command):
    args = ["engine", command, "asr/audiocpp-amd", *COMMANDS[command], "--config", "two-cards"]
    if command == "fidelity":
        args[2] = "llm/llamacpp-amd"
    assert cli.main(args) == 1
    (sup,) = FakeSupervisor.made
    if command == "fidelity":
        assert sup.env == on(host["radeon"], "0")
        assert sup.params == {"ngl": "20"}
    else:
        assert sup.env == on(host["nvidia"], "0", CUDA_VISIBLE_DEVICES=GEFORCE_UUID)
        assert sup.params == {"audiocpp_dir": "${home}/bin/audiocpp-cuda", "backend": "cuda"}


def test_an_engine_on_the_main_card_loads_only_the_radeons_driver(host):
    assert cli.main(["engine", "test", "llm/llamacpp-amd", "--config", "two-cards"]) == 1
    (sup,) = FakeSupervisor.made
    assert sup.env == on(host["radeon"], "0")


def test_the_commands_own_param_beats_the_configs(host):
    args = ["engine", "test", "llm/llamacpp-amd", "--config", "two-cards", "--param", "ngl=99"]
    assert cli.main([*args, "--param", "threads=4"]) == 1
    assert FakeSupervisor.made[0].params == {"ngl": "99", "threads": "4"}


def test_without_a_config_the_engine_gets_only_its_params_and_the_detected_card(host):
    assert cli.main(["engine", "test", "asr/audiocpp-amd", "--param", "threads=2"]) == 1
    (sup,) = FakeSupervisor.made
    assert sup.placement is None  # the supervisor makes the detected card's, as before
    assert sup.params == {"threads": "2"}


def test_a_config_that_does_not_use_the_engine_is_refused(host):
    with pytest.raises(SystemExit) as refused:
        cli.main(["engine", "test", "tts/breeze-cpp", "--config", "two-cards"])
    assert refused.value.code == (
        "two-cards does not use tts/breeze-cpp; its engines are "
        "asr/audiocpp-amd, tts/pocket-linux, llm/llamacpp-amd"
    )
    assert FakeSupervisor.made == []


def test_a_config_that_cannot_run_here_is_refused_with_the_resolvers_reason(host):
    with pytest.raises(SystemExit) as refused:
        cli.main(["engine", "run", "asr/audiocpp-amd", "--config", "nope"])
    assert str(refused.value.code).startswith("no config named 'nope'")
    assert FakeSupervisor.made == []


@pytest.mark.parametrize("command", ["test", "fidelity"])
def test_a_url_with_a_config_is_refused(host, monkeypatch, command):
    """--url starts nothing, so a config's params and placement could not apply"""
    monkeypatch.setattr(run, "detect", lambda: pytest.fail("the hardware was detected"))
    args = ["engine", command, "llm/llamacpp-amd", *COMMANDS[command]]
    with pytest.raises(SystemExit) as refused:
        cli.main([*args, "--url", "http://127.0.0.1:1", "--config", "two-cards"])
    assert refused.value.code == "--config starts the engine; --url tests one already running"
    assert FakeSupervisor.made == []

"""What each GPU holds and which engine holds it: the NVIDIA platform's per-process memory, an
engine measured with the platform of the card it runs on, and the per-card readings. Fake sysfs,
fake nvidia-smi and fake ps; no GPU is read."""

import subprocess
from pathlib import Path

import pytest
from speakrail import gpus, hardware, host, service
from speakrail.hardware import _load_detect

CUDA = Path(__file__).resolve().parent.parent / "platforms" / "cuda"
GIB = 2**30
SLOT_AMD, SLOT_NVIDIA = "0000:01:00.0", "0000:02:00.0"


def cuda_module(monkeypatch, output: str | None, returncode: int = 0):
    """the cuda detect.py with an nvidia-smi that prints `output` (None: no such program)"""
    module = _load_detect(CUDA)
    monkeypatch.setattr(
        module.shutil, "which", lambda name: "/fake/nvidia-smi" if output is not None else None
    )
    asked = []

    def fake_run(cmd, **_):
        asked.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout=output, stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    module.asked = asked
    return module


# ---------------------------------------------------------------- the cuda platform, per process
def test_cuda_memory_by_pid_reads_the_compute_apps(monkeypatch):
    module = cuda_module(monkeypatch, "4242, 3072\n4243, 512\n")
    assert module.memory_by_pid() == {4242: 3.0, 4243: 0.5}
    assert module.asked == [
        [
            "/fake/nvidia-smi",
            "--query-compute-apps=pid,used_memory",
            "--format=csv,noheader,nounits",
        ]
    ]


def test_cuda_memory_by_pid_adds_up_a_process_on_two_cards(monkeypatch):
    module = cuda_module(monkeypatch, "4242, 1024\n4242, 2048\n")
    assert module.memory_by_pid() == {4242: 3.0}


def test_cuda_memory_by_pid_skips_a_reading_nvidia_smi_does_not_give(monkeypatch):
    module = cuda_module(monkeypatch, "4242, [N/A]\n4243, 1024\nnot a line\n")
    assert module.memory_by_pid() == {4243: 1.0}


@pytest.mark.parametrize("output, returncode", [(None, 0), ("", 0), ("4242, 1024\n", 9)])
def test_cuda_memory_by_pid_is_empty_when_nvidia_smi_is_missing_or_fails(
    monkeypatch, output, returncode
):
    assert cuda_module(monkeypatch, output, returncode).memory_by_pid() == {}


# ---------------------------------------------------------------- an engine, on its own card
def fake_platforms(root: Path, **by_pid: dict[int, float]) -> list[Path]:
    """platform folders whose memory_by_pid() answers with the given readings"""
    for name, readings in by_pid.items():
        folder = root / name
        folder.mkdir()
        (folder / "platform.toml").write_text(
            f'name = "{name}"\nmemory_kind = "dedicated"\nreserve_gib = 1.0\n'
        )
        (folder / "detect.py").write_text(f"def memory_by_pid():\n    return {readings!r}\n")
    return [root]


def fake_ps(monkeypatch, rows: str) -> None:
    def run(cmd, **_):
        return subprocess.CompletedProcess(cmd, 0, stdout=rows, stderr="")

    monkeypatch.setattr(hardware.subprocess, "run", run)


def test_each_engine_is_measured_with_the_platform_of_its_card(monkeypatch, tmp_path):
    paths = fake_platforms(tmp_path, amd={100: 2.0, 200: 9.0}, cuda={200: 3.0})
    fake_ps(monkeypatch, "100 100\n200 200\n201 200\n")
    held = hardware.engine_memory(
        {"llm": [100], "asr": [200]}, {"llm": "amd", "asr": "cuda"}, paths
    )
    assert held == {"llm": 2.0, "asr": 3.0}


def test_an_engine_on_a_card_without_a_reading_falls_back_to_rss(monkeypatch, tmp_path):
    fake_ps(monkeypatch, "100 100\n")
    monkeypatch.setattr(hardware, "_rss_by_pid", lambda: {100: 0.25})
    assert hardware.engine_memory({"tts": [100]}, {"tts": "intel"}, [tmp_path]) == {"tts": 0.25}


def test_the_children_of_an_engine_count(monkeypatch, tmp_path):
    paths = fake_platforms(tmp_path, cuda={300: 1.0, 301: 0.5})
    fake_ps(monkeypatch, "300 300\n301 300\n")
    assert hardware.engine_memory({"asr": [300]}, {"asr": "cuda"}, paths) == {"asr": 1.5}


def test_an_engine_nvidia_smi_does_not_list_is_measured_by_rss(monkeypatch, tmp_path):
    paths = fake_platforms(tmp_path, cuda={999: 4.0})  # a pid that is not this engine's
    fake_ps(monkeypatch, "300 300\n301 300\n")
    monkeypatch.setattr(hardware, "_rss_by_pid", lambda: {300: 0.5, 301: 0.25})
    assert hardware.engine_memory({"asr": [300]}, {"asr": "cuda"}, paths) == {"asr": 0.75}


def test_an_engine_is_measured_by_rss_when_nvidia_smi_is_missing(monkeypatch):
    module = cuda_module(monkeypatch, None)
    fake_ps(monkeypatch, "300 300\n")  # after the module: both fake the shared subprocess.run
    monkeypatch.setattr(hardware, "_rss_by_pid", lambda: {300: 0.5})
    monkeypatch.setattr(hardware, "platform_module", lambda platform, paths=None: module)
    assert hardware.engine_memory({"asr": [300]}, {"asr": "cuda"}) == {"asr": 0.5}


def test_only_the_engine_without_a_reading_falls_back_to_rss(monkeypatch, tmp_path):
    paths = fake_platforms(tmp_path, cuda={300: 3.0})
    fake_ps(monkeypatch, "300 300\n400 400\n")
    monkeypatch.setattr(hardware, "_rss_by_pid", lambda: {300: 9.0, 400: 0.5})
    held = hardware.engine_memory(
        {"asr": [300], "tts": [400]}, {"asr": "cuda", "tts": "cuda"}, paths
    )
    assert held == {"asr": 3.0, "tts": 0.5}


def test_an_engine_missing_from_the_platforms_is_measured_by_rss(monkeypatch, tmp_path):
    fake_ps(monkeypatch, "100 100\n")
    monkeypatch.setattr(hardware, "_rss_by_pid", lambda: {100: 0.25})
    assert hardware.engine_memory({"tts": [100]}, {}, [tmp_path]) == {"tts": 0.25}


def test_cuda_memory_by_pid_is_empty_when_nvidia_smi_hangs(monkeypatch):
    module = cuda_module(monkeypatch, "")

    def hang(cmd, **_):
        raise subprocess.TimeoutExpired(cmd, 10)

    monkeypatch.setattr(module.subprocess, "run", hang)
    assert module.memory_by_pid() == {}


# ---------------------------------------------------------------- which card an engine runs on
def two_cards(**gpu) -> gpus.Placement:
    """a placement on the AMD card (the main one), the other card an NVIDIA one"""
    devices = [
        gpus.VulkanDevice(0, gpus.VENDORS["amd"], "AMD Radeon Example", SLOT_AMD),
        gpus.VulkanDevice(1, gpus.VENDORS["nvidia"], "NVIDIA GeForce Example", SLOT_NVIDIA),
    ]
    return gpus.Placement(
        SLOT_AMD,
        gpu,
        "amd",
        probe=lambda: devices,
        displays=lambda: [SLOT_AMD, SLOT_NVIDIA],
        drivers=list,
    )


def test_an_engine_sent_to_the_nvidia_card_is_on_the_cuda_platform():
    assert two_cards(asr="nvidia").card("asr") == ("cuda", SLOT_NVIDIA)


def test_an_engine_sent_to_a_slot_is_on_the_platform_of_that_card():
    assert two_cards(asr=SLOT_NVIDIA).card("asr") == ("cuda", SLOT_NVIDIA)


def test_an_engine_not_sent_anywhere_is_on_the_main_card():
    assert two_cards(asr="nvidia").card("llm") == ("amd", SLOT_AMD)


def test_a_machine_with_one_card_has_every_engine_on_it():
    one = gpus.Placement(SLOT_AMD, {"asr": "nvidia"}, "amd", displays=lambda: [SLOT_AMD])
    assert one.card("asr") == ("amd", SLOT_AMD)


def test_an_engine_on_a_vendor_without_a_platform_is_on_no_platform():
    devices = [
        gpus.VulkanDevice(0, gpus.VENDORS["amd"], "AMD Radeon Example", SLOT_AMD),
        gpus.VulkanDevice(1, gpus.VENDORS["intel"], "Intel Example", SLOT_NVIDIA),
    ]
    placement = gpus.Placement(
        SLOT_AMD,
        {"tts": "intel"},
        "amd",
        probe=lambda: devices,
        displays=lambda: [SLOT_AMD, SLOT_NVIDIA],
        drivers=list,
    )
    assert placement.card("tts") == ("", SLOT_NVIDIA)


# ---------------------------------------------------------------- the stack measures them so
class Sup:
    def state(self, _):
        return "ready"

    def error(self, _):
        return ""

    def pids(self, engine):
        return {"main": {"llm": 100, "asr": 200}[engine]}


class Engine:
    def __init__(self, id: str, role: str):
        self.id, self.role = id, role


def main_card() -> hardware.Hardware:
    return hardware.Hardware("amd", "AMD Radeon Example", 16.0, 12.0, "dedicated", 1.5)


def test_the_stack_measures_an_engine_with_the_platform_of_its_card(monkeypatch):
    seen = {}

    def measured(groups, platforms):
        seen.update(groups=groups, platforms=platforms)
        return {"llm": 2.0, "asr": 3.2}

    monkeypatch.setattr(host, "engine_memory", measured)
    where = {"llm": ("amd", SLOT_AMD), "asr": ("cuda", SLOT_NVIDIA)}
    stack = host.Stack(
        Sup(),
        [Engine("llm", "llm"), Engine("asr", "asr")],
        {},
        10.0,
        hardware=main_card,
        where=where.__getitem__,
    )
    status = stack.status(memory=True)
    assert seen == {
        "groups": {"llm": [100], "asr": [200]},
        "platforms": {"llm": "amd", "asr": "cuda"},
    }
    assert [e["memory_gib"] for e in status["engines"].values()] == [2.0, 3.2]


def test_the_stack_without_a_placement_measures_every_engine_on_the_main_card(monkeypatch):
    seen = {}
    monkeypatch.setattr(host, "engine_memory", lambda g, platforms: seen.update(platforms) or {})
    stack = host.Stack(Sup(), [Engine("llm", "llm")], {}, 10.0, hardware=main_card)
    stack.status(memory=True)
    assert seen == {"llm": "amd"}


# ---------------------------------------------------------------- novactl status, per card
def status_lines(**changes) -> list[str]:
    base = {
        "state": "ready",
        "reason": None,
        "sessions": 0,
        "idle_in_s": None,
        "idle_offload_s": 0,
        "peak_gib": 10.0,
        "warning": "",
        "error": "",
        "machine": {"free_gib": 11.0, "total_gib": 16.0, "kind": "dedicated", "pressure": "normal"},
        "engines": {},
        "gpus": [],
    }
    return service.describe({**base, **changes})


def engine_line(engine: dict) -> str:
    return next(line for line in status_lines(engines={"asr": engine}) if "asr" in line)


def test_status_has_a_line_per_gpu_with_what_it_gives():
    gpus_ = [
        {
            "name": "AMD Radeon Example",
            "vendor": "amd",
            "pci_slot": SLOT_AMD,
            "used_gb": 5.0,
            "total_gb": 16.0,
            "busy_pct": 37,
            "temperature_c": 54,
            "power_w": 112.5,
        },
        {
            "name": "NVIDIA GeForce Example",
            "vendor": "nvidia",
            "pci_slot": SLOT_NVIDIA,
            "used_gb": 3.2,
            "total_gb": 6.0,
        },
    ]
    lines = status_lines(gpus=gpus_)
    assert lines[-2:] == [
        "GPU       AMD Radeon Example  5.0 of 16.0 GB used, 37% busy, 54 C, 112.5 W",
        "GPU       NVIDIA GeForce Example  3.2 of 6.0 GB used",
    ]


def test_status_names_a_card_without_readings_alone():
    card = {"name": "Intel Example", "vendor": "intel", "pci_slot": SLOT_AMD}
    assert status_lines(gpus=[card])[-1] == "GPU       Intel Example"


def test_status_from_a_host_that_sends_no_gpus_is_as_before():
    assert not any(line.startswith("GPU") for line in status_lines())


def test_status_says_which_card_holds_an_engine():
    engine = {
        "role": "asr",
        "state": "ready",
        "error": "",
        "memory_gib": 3.2,
        "gb": 3.2,
        "gpu": "NVIDIA GeForce Example",
    }
    assert engine_line(engine) == "  asr                ready  3.2 GB  on NVIDIA GeForce Example"


def test_status_of_an_engine_not_measured_is_as_before():
    engine = {"role": "asr", "state": "stopped", "error": ""}
    assert engine_line(engine) == "  asr                stopped"


# ---------------------------------------------------------------- the status says it per card
CARDS = [
    {"name": "AMD Radeon Example", "vendor": "amd", "pci_slot": SLOT_AMD, "used_gb": 5.0},
    {"name": "NVIDIA GeForce Example", "vendor": "nvidia", "pci_slot": SLOT_NVIDIA},
]


def two_card_stack(read_gpus=lambda: CARDS) -> host.Stack:
    where = {"llm": ("amd", SLOT_AMD), "asr": ("cuda", SLOT_NVIDIA)}
    return host.Stack(
        Sup(),
        [Engine("llm", "llm"), Engine("asr", "asr")],
        {},
        10.0,
        hardware=main_card,
        where=where.__getitem__,
        read_gpus=read_gpus,
    )


def test_the_status_lists_every_gpu(monkeypatch):
    monkeypatch.setattr(host, "engine_memory", lambda g, platforms: dict.fromkeys(g, 1.0))
    assert two_card_stack().status()["gpus"] == CARDS


def test_each_engine_says_which_card_it_is_on_and_how_much_it_holds(monkeypatch):
    monkeypatch.setattr(host, "engine_memory", lambda g, platforms: {"llm": 2.0, "asr": 3.2})
    engines = two_card_stack().status(memory=True)["engines"]
    assert engines == {
        "llm": {
            "role": "llm",
            "state": "ready",
            "error": "",
            "memory_gib": 2.0,
            "gb": 2.0,
            "gpu": "AMD Radeon Example",
        },
        "asr": {
            "role": "asr",
            "state": "ready",
            "error": "",
            "memory_gib": 3.2,
            "gb": 3.2,
            "gpu": "NVIDIA GeForce Example",
        },
    }


def test_an_engine_on_a_card_that_is_not_listed_has_an_empty_gpu(monkeypatch):
    monkeypatch.setattr(host, "engine_memory", lambda g, platforms: {"llm": 2.0, "asr": 3.2})
    engines = two_card_stack(read_gpus=list).status(memory=True)["engines"]
    assert [e["gpu"] for e in engines.values()] == ["", ""]


def test_an_engine_that_is_not_measured_has_no_memory_or_gpu():
    engines = two_card_stack().status()["engines"]
    assert list(engines["llm"]) == ["role", "state", "error"]


def test_the_drawer_snapshot_lists_every_gpu(monkeypatch):
    from speakrail import gpu_stats
    from speakrail.harness import drawer

    stats = gpu_stats.GpuStats(lambda: CARDS)
    monkeypatch.setattr(gpu_stats, "STATS", stats)
    monkeypatch.setattr(drawer, "gpu", lambda: None)
    assert drawer.snapshot()["gpus"] == []  # the first reading is still on its way
    stats.worker.join(10)
    assert drawer.snapshot()["gpus"] == CARDS


def test_making_the_stack_starts_the_first_gpu_reading():
    asked = []
    host.Stack(Sup(), [], {}, 10.0, hardware=main_card, read_gpus=lambda: asked.append(1) or [])
    assert asked == [1]


def test_the_machine_line_stays_as_it_was(monkeypatch):
    monkeypatch.setattr(host, "engine_memory", lambda g, platforms: {})
    machine = two_card_stack().status(memory=True)["machine"]
    assert machine == {
        "free_gib": 12.0,
        "total_gib": 16.0,
        "kind": "dedicated",
        "pressure": "normal",
    }

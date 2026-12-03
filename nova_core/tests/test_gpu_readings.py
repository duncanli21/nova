"""The per-card readings: every GPU by name with its memory, load, temperature and power, from a
fake sysfs tree and a fake nvidia-smi; and their cache. No GPU is read."""

import subprocess
import threading
from pathlib import Path

import pytest
from speakrail import gpu_stats

GIB = 2**30
AMD_SLOT, NVIDIA_SLOT, INTEL_SLOT = "0000:01:00.0", "0000:02:00.0", "0000:00:02.0"


def card_dir(pci: Path, slot: str, vendor: str) -> Path:
    dev = pci / slot
    dev.mkdir(parents=True)
    (dev / "vendor").write_text(vendor + "\n")
    (dev / "class").write_text("0x030000\n")
    return dev


def amd_card(pci: Path, used_gib: int = 3, total_gib: int = 16, hwmon: bool = True) -> None:
    dev = card_dir(pci, AMD_SLOT, "0x1002")
    (dev / "mem_info_vram_total").write_text(f"{total_gib * GIB}\n")
    (dev / "mem_info_vram_used").write_text(f"{used_gib * GIB}\n")
    (dev / "gpu_busy_percent").write_text("37\n")
    if hwmon:
        sensors = dev / "hwmon" / "hwmon4"
        sensors.mkdir(parents=True)
        (sensors / "temp1_input").write_text("54000\n")
        (sensors / "power1_average").write_text("112500000\n")


def smi_says(*rows: str):
    """an nvidia-smi that prints these lines whatever it is asked"""

    def run(cmd, **_):
        return subprocess.CompletedProcess(
            cmd, 0, stdout="".join(r + "\n" for r in rows), stderr=""
        )

    return run


def missing(cmd, **_):
    raise FileNotFoundError(cmd[0])


NVIDIA_ROW = "00000000:02:00.0, NVIDIA GeForce Example, 3072, 6144, 48.34, 47.34, 12"


def name_of(slot: str, vendor: str) -> str:
    return f"{vendor} card at {slot}"


# ---------------------------------------------------------------- one reading of every card
def test_an_amd_card_reports_memory_load_temperature_and_power(tmp_path):
    amd_card(tmp_path)
    found = gpu_stats.read_cards(tmp_path, smi_says(), name_of)
    assert found == [
        {
            "name": f"amd card at {AMD_SLOT}",
            "vendor": "amd",
            "pci_slot": AMD_SLOT,
            "used_gb": 3.0,
            "total_gb": 16.0,
            "busy_pct": 37,
            "temperature_c": 54,
            "power_w": 112.5,
        }
    ]


def test_an_nvidia_card_reports_what_nvidia_smi_gives(tmp_path):
    card_dir(tmp_path, NVIDIA_SLOT, "0x10de")
    found = gpu_stats.read_cards(tmp_path, smi_says(NVIDIA_ROW), name_of)
    assert found == [
        {
            "name": "NVIDIA GeForce Example",
            "vendor": "nvidia",
            "pci_slot": NVIDIA_SLOT,
            "used_gb": 3.0,
            "total_gb": 6.0,
            "busy_pct": 12,
            "temperature_c": 48,
            "power_w": 47.3,
        }
    ]


def test_every_card_is_listed_in_slot_order(tmp_path):
    amd_card(tmp_path)
    card_dir(tmp_path, NVIDIA_SLOT, "0x10de")
    found = gpu_stats.read_cards(tmp_path, smi_says(NVIDIA_ROW), name_of)
    assert [(c["vendor"], c["pci_slot"]) for c in found] == [
        ("amd", AMD_SLOT),
        ("nvidia", NVIDIA_SLOT),
    ]


def test_a_card_without_sensors_leaves_those_fields_out(tmp_path):
    amd_card(tmp_path, hwmon=False)
    (tmp_path / AMD_SLOT / "gpu_busy_percent").unlink()
    [found] = gpu_stats.read_cards(tmp_path, smi_says(), name_of)
    assert list(found) == ["name", "vendor", "pci_slot", "used_gb", "total_gb"]


def test_a_reading_nvidia_smi_does_not_give_is_left_out(tmp_path):
    card_dir(tmp_path, NVIDIA_SLOT, "0x10de")
    row = "00000000:02:00.0, NVIDIA GeForce Example, 3072, 6144, [N/A], [Not Supported], [N/A]"
    [found] = gpu_stats.read_cards(tmp_path, smi_says(row), name_of)
    assert found == {
        "name": "NVIDIA GeForce Example",
        "vendor": "nvidia",
        "pci_slot": NVIDIA_SLOT,
        "used_gb": 3.0,
        "total_gb": 6.0,
    }


def test_an_nvidia_card_without_nvidia_smi_is_listed_by_its_pci_name(tmp_path):
    card_dir(tmp_path, NVIDIA_SLOT, "0x10de")
    found = gpu_stats.read_cards(tmp_path, missing, name_of)
    assert found == [
        {"name": f"nvidia card at {NVIDIA_SLOT}", "vendor": "nvidia", "pci_slot": NVIDIA_SLOT}
    ]


def test_a_card_nvidia_smi_lists_and_sysfs_does_not_is_still_listed(tmp_path):
    [found] = gpu_stats.read_cards(tmp_path, smi_says(NVIDIA_ROW), name_of)
    assert (found["vendor"], found["pci_slot"], found["used_gb"]) == ("nvidia", NVIDIA_SLOT, 3.0)


def test_a_card_of_another_vendor_is_listed_by_name_alone(tmp_path):
    card_dir(tmp_path, INTEL_SLOT, "0x8086")
    found = gpu_stats.read_cards(tmp_path, smi_says(), name_of)
    assert found == [
        {"name": f"intel card at {INTEL_SLOT}", "vendor": "intel", "pci_slot": INTEL_SLOT}
    ]


def test_no_gpu_is_an_empty_list(tmp_path):
    assert gpu_stats.read_cards(tmp_path, smi_says(), name_of) == []


RADEON_LINE = (
    "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] "
    "Navi 99 [Radeon RX 9999 Example] (rev c0)"
)


@pytest.mark.parametrize(
    "lspci, vendor, name",
    [
        (RADEON_LINE, "amd", "AMD Radeon RX 9999 Example"),
        ("03:00.0 VGA compatible controller: Some Vendor Example", "amd", "AMD GPU"),
        ("", "nvidia", "NVIDIA GPU"),
    ],
)
def test_the_pci_name_of_a_card(lspci, vendor, name):
    def run(cmd, **_):
        return subprocess.CompletedProcess(cmd, 0, stdout=lspci, stderr="")

    assert gpu_stats.lspci_name(AMD_SLOT, vendor, run) == name


def test_a_missing_lspci_gives_the_generic_name():
    assert gpu_stats.lspci_name(AMD_SLOT, "intel", missing) == "Intel GPU"


# ---------------------------------------------------------------- the cache
class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def counting_stats(clock: Clock, max_age: float = 3.0):
    reads = []

    def read():
        reads.append(clock.now)
        return [{"name": "Example", "used_gb": float(len(reads))}]

    return gpu_stats.GpuStats(read, max_age, clock), reads


def warm(stats) -> list[dict]:
    """the cards once the reading a call started has come in"""
    stats.cards()
    stats.worker.join(10)
    return stats.cards()


def test_the_first_call_does_not_read_in_its_own_thread():
    release = threading.Event()
    stats = gpu_stats.GpuStats(lambda: release.wait(30) and [{"name": "Example"}])
    try:
        assert stats.cards() == []  # returned while the read is still waiting
    finally:
        release.set()
    stats.worker.join(10)
    assert stats.cards() == [{"name": "Example"}]


def test_callers_before_the_first_reading_start_one_read_between_them():
    release, reads = threading.Event(), []

    def read():
        reads.append(1)
        release.wait(30)
        return []

    stats = gpu_stats.GpuStats(read)
    for _ in range(5):
        stats.cards()
    release.set()
    stats.worker.join(10)
    assert reads == [1]


def test_a_fresh_reading_is_not_read_again():
    clock = Clock()
    stats, reads = counting_stats(clock)
    assert warm(stats) == [{"name": "Example", "used_gb": 1.0}]
    clock.now = 2.9
    assert stats.cards() == [{"name": "Example", "used_gb": 1.0}]
    assert reads == [0.0]


def test_a_stale_call_returns_the_old_reading_and_refreshes_in_a_thread():
    clock = Clock()
    stats, reads = counting_stats(clock)
    warm(stats)
    clock.now = 3.0
    assert stats.cards() == [{"name": "Example", "used_gb": 1.0}]  # not waited for
    stats.worker.join(10)
    assert reads == [0.0, 3.0]
    assert stats.cards() == [{"name": "Example", "used_gb": 2.0}]


def test_calls_while_a_refresh_runs_start_no_second_one():
    clock = Clock()
    stats, reads = counting_stats(clock)
    warm(stats)
    clock.now = 10.0
    stats.cards()
    stats.cards()
    stats.worker.join(10)
    assert reads == [0.0, 10.0]


def test_the_caller_cannot_change_the_cache():
    stats, _ = counting_stats(Clock())
    warm(stats)[0]["name"] = "changed"
    assert stats.cards()[0]["name"] == "Example"


def test_a_reading_that_fails_keeps_the_last_one_and_does_not_raise():
    clock = Clock()
    results = [[{"name": "Example"}], RuntimeError("no")]

    def read():
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    stats = gpu_stats.GpuStats(read, 3.0, clock)
    warm(stats)
    clock.now = 5.0
    stats.cards()
    stats.worker.join(10)
    assert stats.cards() == [{"name": "Example"}]


def test_a_first_reading_that_fails_is_an_empty_list():
    def read():
        raise RuntimeError("no")

    assert warm(gpu_stats.GpuStats(read)) == []


# ---------------------------------------------------------------- what a refresh costs
def test_a_card_is_named_by_lspci_once(monkeypatch):
    asked = []
    monkeypatch.setattr(gpu_stats, "_NAMES", {})
    monkeypatch.setattr(
        gpu_stats, "lspci_name", lambda slot, vendor: asked.append(slot) or "Example"
    )
    assert gpu_stats.known_name(AMD_SLOT, "amd") == gpu_stats.known_name(AMD_SLOT, "amd")
    assert asked == [AMD_SLOT]


def test_the_nvidia_read_is_bounded_to_a_few_seconds(tmp_path):
    seen = []

    def run(cmd, **kwargs):
        seen.append(kwargs["timeout"])
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    gpu_stats.read_cards(tmp_path, run, name_of)
    assert seen == [gpu_stats.SMI_TIMEOUT_S] and gpu_stats.SMI_TIMEOUT_S <= 3.0


def test_a_card_name_with_a_comma_keeps_its_readings(tmp_path):
    card_dir(tmp_path, NVIDIA_SLOT, "0x10de")
    row = "00000000:02:00.0, NVIDIA Example, Edition, 3072, 6144, 48.34, 47.34, 12"
    [found] = gpu_stats.read_cards(tmp_path, smi_says(row), name_of)
    assert (found["name"], found["used_gb"], found["busy_pct"]) == (
        "NVIDIA Example, Edition",
        3.0,
        12,
    )

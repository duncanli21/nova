"""The AMD platform: detect.py on a fake amdgpu sysfs tree, and its memory rules. No GPU is read."""

import argparse
import subprocess
import tomllib
from pathlib import Path

import pytest
from speakrail import run
from speakrail.hardware import _load_detect
from speakrail.resolver import ResolveError

AMD = Path(__file__).resolve().parent.parent / "platforms" / "amd"
GIB = 2**30
LSPCI_LINE = (
    "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] "
    "Navi 48 [Radeon RX 9070/9070 XT/9070 GRE] (rev c0)"
)


# the PCI slot each fake card's device link points at, as in /sys/class/drm/<card>/device
SLOTS = {"card0": "0000:01:00.0", "card1": "0000:07:00.0", "card1-DP-1": "0000:0a:00.0"}


def card(drm: Path, name: str, vendor: str, total: int, used: int) -> None:
    dev = drm.parent / "pci" / SLOTS[name]
    dev.mkdir(parents=True)
    (drm / name).mkdir(parents=True)
    (drm / name / "device").symlink_to(dev)
    (dev / "vendor").write_text(vendor + "\n")
    (dev / "mem_info_vram_total").write_text(f"{total}\n")
    (dev / "mem_info_vram_used").write_text(f"{used}\n")


def amd_detect(monkeypatch, tmp_path: Path, lspci=None):
    """the AMD detect.py reading tmp_path/drm"""
    module = _load_detect(AMD)
    monkeypatch.setattr(module, "DRM", tmp_path / "drm")

    def fake_run(cmd, **_):
        if lspci is None:
            raise OSError("lspci: not found")
        return subprocess.CompletedProcess(cmd, 0, stdout=lspci, stderr="")

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    return module


def test_picks_the_amd_card_with_most_vram(monkeypatch, tmp_path):
    card(tmp_path / "drm", "card0", "0x1002", 8 * GIB, 1 * GIB)
    card(tmp_path / "drm", "card1", "0x1002", 16 * GIB, 3 * GIB)
    card(tmp_path / "drm", "card1-DP-1", "0x1002", 32 * GIB, 0)
    found = amd_detect(monkeypatch, tmp_path, LSPCI_LINE).detect()
    assert found == {
        "name": "AMD Radeon RX 9070/9070 XT/9070 GRE",
        "memory_gib": 16.0,
        "free_memory_gib": (16 * GIB - 3 * GIB) / GIB,
        "pci_slot": "0000:07:00.0",
    }


def test_ignores_a_lone_small_igpu(monkeypatch, tmp_path):
    card(tmp_path / "drm", "card0", "0x1002", 512 * 2**20, 100 * 2**20)
    assert amd_detect(monkeypatch, tmp_path, LSPCI_LINE).detect() is None


def test_ignores_a_lone_card_of_another_vendor(monkeypatch, tmp_path):
    card(tmp_path / "drm", "card0", "0x8086", 16 * GIB, 0)
    assert amd_detect(monkeypatch, tmp_path, LSPCI_LINE).detect() is None


def test_ignores_a_lone_amd_card_of_exactly_8gib(monkeypatch, tmp_path):
    card(tmp_path / "drm", "card0", "0x1002", 8 * GIB, 0)
    assert amd_detect(monkeypatch, tmp_path, LSPCI_LINE).detect() is None


def test_an_nvidia_card_beside_it_does_not_hide_the_radeon(monkeypatch, tmp_path):
    # hardware.detect weighs the platforms against each other; this one only says what it sees
    card(tmp_path / "drm", "card0", "0x1002", 16 * GIB, 0)
    card(tmp_path / "drm", "card1", "0x10de", 8 * GIB, 0)
    found = amd_detect(monkeypatch, tmp_path, LSPCI_LINE).detect()
    assert found == {
        "name": "AMD Radeon RX 9070/9070 XT/9070 GRE",
        "memory_gib": 16.0,
        "free_memory_gib": 16.0,
        "pci_slot": "0000:01:00.0",
    }


def test_no_drm_dir_returns_none(monkeypatch, tmp_path):
    assert amd_detect(monkeypatch, tmp_path, LSPCI_LINE).detect() is None


def test_lspci_missing_still_names_the_card(monkeypatch, tmp_path):
    card(tmp_path / "drm", "card0", "0x1002", 16 * GIB, 0)
    found = amd_detect(monkeypatch, tmp_path, lspci=None).detect()
    assert found == {
        "name": "AMD Radeon GPU",
        "memory_gib": 16.0,
        "free_memory_gib": 16.0,
        "pci_slot": "0000:01:00.0",
    }


def test_platform_toml_values():
    info = tomllib.loads((AMD / "platform.toml").read_text())
    assert info["name"] == "amd"
    assert info["reserve_gib"] == 1.5
    assert info["idle_offload_min"] == 0
    assert info["memory_kind"] == "dedicated"


def test_with_no_hardware_found_the_known_platforms_name_amd(monkeypatch):
    monkeypatch.setattr(run, "detect", lambda: None)
    with pytest.raises(ResolveError) as refused:
        run.setup(argparse.Namespace())
    assert str(refused.value).endswith(
        ": Apple Silicon, NVIDIA through nvidia-smi, and AMD (Vulkan) through amdgpu sysfs."
    )

"""Which platform a machine with more than one GPU runs on. The real platform detect.py files read
a fake sysfs tree and a fake nvidia-smi; no GPU is read."""

import subprocess
from dataclasses import replace
from pathlib import Path

from speakrail import hardware

ROOT = Path(__file__).resolve().parent.parent
PLATFORMS = ROOT / "platforms"
GIB = 2**30
AMD, NVIDIA = "0x1002", "0x10de"
DISPLAY = "0x030000"
RADEON = ("0000:01:00.0", 16, 2)  # slot, GiB of VRAM, GiB used
GEFORCE = ("0000:02:00.0", "NVIDIA GeForce Example", 6144, 5632)  # slot, name, MiB, MiB free
RTX_4090 = ("0000:02:00.0", "NVIDIA GeForce RTX 4090", 24564, 24000)


def _amd_card(root: Path, number: int, slot: str, gib: int, used_gib: int) -> None:
    dev = root / "pci" / slot
    dev.mkdir(parents=True)
    (dev / "vendor").write_text(AMD + "\n")
    (dev / "class").write_text(DISPLAY + "\n")
    (dev / "mem_info_vram_total").write_text(f"{gib * GIB}\n")
    (dev / "mem_info_vram_used").write_text(f"{used_gib * GIB}\n")
    card = root / "drm" / f"card{number}"
    card.mkdir(parents=True)
    (card / "device").symlink_to(dev)


def _nvidia_card(root: Path, slot: str) -> None:
    dev = root / "pci" / slot
    dev.mkdir(parents=True)
    (dev / "vendor").write_text(NVIDIA + "\n")
    (dev / "class").write_text(DISPLAY + "\n")


def fake_host(monkeypatch, tmp_path: Path, amd=(), nvidia=(), has_smi=True) -> Path:
    """the real amd, cuda and apple detect.py on a fake machine: amd cards as (slot, GiB, GiB used),
    nvidia cards as (slot, name, MiB, MiB free); has_smi=False is the nouveau driver (no
    nvidia-smi). Returns the fake sysfs root."""
    (tmp_path / "drm").mkdir(exist_ok=True)
    (tmp_path / "pci").mkdir(exist_ok=True)
    for number, (slot, gib, used) in enumerate(amd):
        _amd_card(tmp_path, number, slot, gib, used)
    for slot, *_ in nvidia:
        _nvidia_card(tmp_path, slot)

    def smi(cmd, **_):
        """nvidia-smi answering the columns asked for, its bus id with an 8-digit domain"""
        columns = next(c for c in cmd if c.startswith("--query-gpu=")).split("=")[1].split(",")
        values = [
            {"name": name, "memory.total": mib, "memory.free": free, "pci.bus_id": f"0000{slot}"}
            for slot, name, mib, free in nvidia
        ]
        out = "".join(", ".join(str(v[c]) for c in columns) + "\n" for v in values)
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    real_load = hardware._load_detect

    def load(folder: Path):
        module = real_load(folder)
        if folder.name == "amd":
            monkeypatch.setattr(module, "DRM", tmp_path / "drm")
            monkeypatch.setattr(module, "_name", lambda dev: f"AMD card at {dev.resolve().name}")
        elif folder.name == "cuda":
            monkeypatch.setattr(
                module.shutil, "which", lambda name: "/fake/nvidia-smi" if has_smi else None
            )
            monkeypatch.setattr(module, "is_wsl", lambda *_: False)
            monkeypatch.setattr(module.subprocess, "run", smi)
        elif folder.name == "apple":
            monkeypatch.setattr(module, "detect", lambda: None)
        return module

    monkeypatch.setattr(hardware, "_load_detect", load)
    return tmp_path


def fake_platform(root: Path, folder: str, name: str, found: dict | None) -> None:
    d = root / folder
    d.mkdir(parents=True)
    (d / "platform.toml").write_text(
        f'name = "{name}"\nmemory_kind = "dedicated"\nreserve_gib = 1.0\n'
    )
    (d / "detect.py").write_text(f"def detect():\n    return {found!r}\n")


def card(gib: float, name: str = "card") -> dict:
    return {"name": name, "memory_gib": gib, "free_memory_gib": gib}


# ---------------------------------------------------------------- choosing between platforms


def test_the_platform_with_the_most_memory_wins(tmp_path):
    fake_platform(tmp_path, "amd", "amd", card(16))
    fake_platform(tmp_path, "cuda", "cuda", card(6))
    assert hardware.detect([tmp_path]).platform == "amd"


def test_a_bigger_card_later_in_the_order_wins(tmp_path):
    fake_platform(tmp_path, "amd", "amd", card(16))
    fake_platform(tmp_path, "cuda", "cuda", card(24))
    assert hardware.detect([tmp_path]).platform == "cuda"


def test_the_platform_order_breaks_a_tie(tmp_path):
    fake_platform(tmp_path, "amd", "amd", card(16))
    fake_platform(tmp_path, "cuda", "cuda", card(16))
    assert hardware.detect([tmp_path]).platform == "amd"


def test_a_platform_that_finds_nothing_is_skipped(tmp_path):
    fake_platform(tmp_path, "amd", "amd", None)
    fake_platform(tmp_path, "cuda", "cuda", card(6))
    assert hardware.detect([tmp_path]).platform == "cuda"


def test_nothing_found_is_none(tmp_path):
    fake_platform(tmp_path, "amd", "amd", None)
    assert hardware.detect([tmp_path]) is None


def test_a_pinned_platform_wins_over_a_bigger_card(tmp_path):
    fake_platform(tmp_path, "amd", "amd", card(16))
    fake_platform(tmp_path, "cuda", "cuda", card(24))
    assert hardware.detect([tmp_path], pin="amd").platform == "amd"


def test_a_pinned_platform_that_finds_nothing_is_none_with_a_warning(tmp_path, caplog):
    fake_platform(tmp_path, "amd", "amd", None)
    fake_platform(tmp_path, "cuda", "cuda", card(6))
    assert hardware.detect([tmp_path], pin="amd") is None
    assert "platform is pinned to amd" in caplog.text


def test_a_pin_naming_no_platform_is_none_with_a_warning(tmp_path, caplog):
    fake_platform(tmp_path, "cuda", "cuda", card(6))
    assert hardware.detect([tmp_path], pin="tpu") is None
    assert "platform is pinned to tpu" in caplog.text


def test_the_pin_comes_from_the_platform_setting(monkeypatch, tmp_path):
    fake_platform(tmp_path, "amd", "amd", card(16))
    fake_platform(tmp_path, "cuda", "cuda", card(24))
    monkeypatch.setattr(hardware, "CFG", replace(hardware.CFG, platform="amd"))
    assert hardware.detect([tmp_path]).platform == "amd"


# ---------------------------------------------------------------- the real platforms, faked hosts


def test_amd_only(monkeypatch, tmp_path):
    fake_host(monkeypatch, tmp_path, amd=[RADEON])
    hw = hardware.detect([PLATFORMS])
    assert (hw.platform, hw.name, hw.memory_gib, hw.free_memory_gib) == (
        "amd",
        "AMD card at 0000:01:00.0",
        16.0,
        14.0,
    )


def test_nvidia_only_is_cuda(monkeypatch, tmp_path):
    fake_host(monkeypatch, tmp_path, nvidia=[GEFORCE])
    hw = hardware.detect([PLATFORMS])
    assert (hw.platform, hw.name, hw.memory_gib) == ("cuda", "NVIDIA GeForce Example", 6.0)


def test_amd_16gb_beside_nvidia_6gb_is_amd(monkeypatch, tmp_path):
    fake_host(monkeypatch, tmp_path, amd=[RADEON], nvidia=[GEFORCE])
    hw = hardware.detect([PLATFORMS])
    assert (hw.platform, hw.memory_gib) == ("amd", 16.0)


def test_amd_beside_an_nvidia_card_on_nouveau_is_amd(monkeypatch, tmp_path):
    fake_host(monkeypatch, tmp_path, amd=[RADEON], nvidia=[GEFORCE], has_smi=False)
    assert hardware.detect([PLATFORMS]).platform == "amd"


def test_nvidia_24gb_beside_amd_16gb_is_cuda(monkeypatch, tmp_path):
    fake_host(monkeypatch, tmp_path, amd=[RADEON], nvidia=[RTX_4090])
    hw = hardware.detect([PLATFORMS])
    assert (hw.platform, hw.name) == ("cuda", "NVIDIA GeForce RTX 4090")


def test_a_pin_to_amd_wins_over_a_bigger_nvidia_card(monkeypatch, tmp_path):
    fake_host(monkeypatch, tmp_path, amd=[RADEON], nvidia=[RTX_4090])
    hw = hardware.detect([PLATFORMS], pin="amd")
    assert (hw.platform, hw.memory_gib) == ("amd", 16.0)


# ---------------------------------------------------------------- the chosen card's PCI slot


def test_the_chosen_radeon_reports_its_pci_slot(monkeypatch, tmp_path):
    fake_host(monkeypatch, tmp_path, amd=[RADEON], nvidia=[GEFORCE])
    assert hardware.detect([PLATFORMS]).pci_slot == "0000:01:00.0"


def test_the_chosen_geforce_reports_its_pci_slot_with_a_4_digit_domain(monkeypatch, tmp_path):
    fake_host(monkeypatch, tmp_path, amd=[RADEON], nvidia=[RTX_4090])
    assert hardware.detect([PLATFORMS]).pci_slot == "0000:02:00.0"


def test_a_platform_without_a_slot_reports_none(tmp_path):
    fake_platform(tmp_path, "apple", "apple", card(16))
    assert hardware.detect([tmp_path]).pci_slot == ""


def test_nvidia_smi_lines_with_a_bus_id_give_the_slot():
    cuda = hardware._load_detect(PLATFORMS / "cuda")
    lines = "NVIDIA GeForce Example, 6144, 5632, 00000000:02:00.0\n"
    assert cuda.parse_nvidia_smi(lines) == {
        "name": "NVIDIA GeForce Example",
        "memory_gib": 6.0,
        "free_memory_gib": 5632 / 1024,
        "pci_slot": "0000:02:00.0",
    }

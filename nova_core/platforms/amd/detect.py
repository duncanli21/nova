"""AMD: the discrete Radeon with the most VRAM, read from amdgpu sysfs. Read-only; touches no GPU state.

Return shape mirrors platforms/cuda/detect.py:
{"name", "memory_gib", "free_memory_gib"}. free = (total - used) / 2^30, which is what host.fit_problem() gates loading on.
"""
import re
import subprocess
from pathlib import Path

DRM = Path("/sys/class/drm")
AMD_VENDOR = "0x1002"
MIN_VRAM = 8 * 2**30          # dedicated cards only, not an iGPU with a small carve-out


def _read(p: Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""


def _name(dev: Path) -> str:
    slot = dev.resolve().name               # e.g. 0000:03:00.0
    try:
        out = subprocess.run(["lspci", "-s", slot], capture_output=True, text=True, timeout=5).stdout.strip()
        # "03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 48 [Radeon RX 9070/9070 XT/9070 GRE] (rev c0)"
        m = re.search(r"\[(Radeon[^\]]*)\]", out)
        if m:
            return f"AMD {m.group(1)}"
    except (OSError, subprocess.SubprocessError):
        pass
    return "AMD Radeon GPU"


def _devices(vendor: str):
    """the PCI device dirs of the DRM cards from this vendor, in card order"""
    for card in sorted(DRM.glob("card[0-9]*")):
        if re.fullmatch(r"card\d+", card.name) and _read(card / "device" / "vendor") == vendor:   # skip connectors like card1-DP-1
            yield card / "device"


def cards():
    """-> [(device dir, total bytes, used bytes)] for AMD cards with enough VRAM"""
    out = []
    for dev in _devices(AMD_VENDOR):
        total, used = _read(dev / "mem_info_vram_total"), _read(dev / "mem_info_vram_used")
        if total.isdigit() and used.isdigit() and int(total) > MIN_VRAM:
            out.append((dev, int(total), int(used)))
    return out


def detect():
    """the biggest Radeon, also beside another vendor's GPU: hardware.detect() weighs the platforms against each other"""
    found = cards()
    if not found:
        return None
    dev, total, used = max(found, key=lambda c: c[1])
    return {"name": _name(dev), "memory_gib": total / 2**30, "free_memory_gib": max(0, total - used) / 2**30, "pci_slot": dev.resolve().name}


UNITS = {"": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30}


def memory_by_pid() -> dict[int, float]:
    """pid -> GiB of VRAM, from DRM fdinfo `drm-total-vram`, counted once per client id within a process.
    Not drm-memory-vram / drm-resident-vram: on kernel 7.3 amdgpu they read absurd values (134 GB resident for a
    538 MB client, checked 2026-11-20). Shared/imported buffers may count in more than one process."""
    by_pid: dict[int, float] = {}
    for fdinfo in Path("/proc").glob("[0-9]*/fdinfo"):
        pid = int(fdinfo.parent.name)
        seen, total = set(), 0
        try:
            entries = list(fdinfo.iterdir())
        except OSError:
            continue
        for f in entries:
            text = _read(f)
            if "drm-driver:\tamdgpu" not in text:
                continue
            client = re.search(r"drm-client-id:\s*(\d+)", text)
            vram = re.search(r"drm-total-vram:\s*(\d+)\s*([KMG]iB)?", text)
            if not vram or (client and client.group(1) in seen):
                continue
            if client:
                seen.add(client.group(1))
            total += int(vram.group(1)) * UNITS[vram.group(2) or ""]
        if total:
            by_pid[pid] = total / 2**30
    return by_pid


if __name__ == "__main__":
    print(detect())

# Modified by the Nova project; see nova_core/CHANGES.md.
"""What machine this is. Each folder in platforms/ knows how to recognise its own hardware."""
from __future__ import annotations

import importlib.util
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import CFG, REPO_ROOT, platform_info

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Hardware:
    platform: str
    name: str
    memory_gib: float
    free_memory_gib: float
    memory_kind: str
    reserve_gib: float
    disk_free_gib: float = 0.0
    wsl: bool = False
    memory_pressure: str = "normal"      # normal, warn or critical; only platforms that have such a signal report anything else
    idle_offload_min: float = 0.0
    pci_slot: str = ""                   # the chosen card's, like 0000:01:00.0; "" where the platform has none (Apple)

    def describe(self) -> str:
        wsl = ", under WSL2" if self.wsl else ""
        return f"{self.name}, {self.memory_gib:.0f} GB {self.memory_kind} memory{wsl}"


def platform_dirs(paths=None) -> list[Path]:
    roots = paths if paths is not None else [REPO_ROOT / "platforms", Path(CFG.home) / "platforms"]
    return [d for root in roots if Path(root).is_dir() for d in sorted(Path(root).iterdir()) if (d / "platform.toml").exists()]


def _load_detect(folder: Path):
    spec = importlib.util.spec_from_file_location(f"speakrail_platform_{folder.name}", folder / "detect.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def platform_module(platform: str, paths=None):
    """the detect.py of a named platform, or None"""
    for folder in platform_dirs(paths):
        if platform_info(folder)["name"] == platform:
            return _load_detect(folder)
    return None


def detect(paths=None, pin: str | None = None) -> Hardware | None:
    """the platform with the most memory among those that recognise this machine, or None. A machine with two GPUs (a big
    Radeon beside a small GeForce) runs on the bigger one; the folder order only breaks a tie. `pin` (default: the
    `platform` setting) names the only platform asked."""
    pin = CFG.platform if pin is None else pin
    hits = []
    for folder in platform_dirs(paths):
        info = platform_info(folder)
        if pin and info["name"] != pin:
            continue
        found = _load_detect(folder).detect()
        if found:
            hits.append((info, found))
    if not hits:
        if pin:
            log.warning("the platform is pinned to %s (setting stack.platform, NOVA_PLATFORM), and it found no hardware", pin)
        return None
    info, found = max(hits, key=lambda hit: hit[1]["memory_gib"])      # max keeps the first of equals
    home = Path(CFG.home)
    probe = next((p for p in (home, *home.parents) if p.exists()), Path("/"))
    return Hardware(platform=info["name"], name=found["name"], memory_gib=found["memory_gib"], free_memory_gib=found["free_memory_gib"],
                    memory_kind=info["memory_kind"], reserve_gib=float(info["reserve_gib"]), disk_free_gib=shutil.disk_usage(probe).free / 2**30,
                    wsl=bool(found.get("wsl")), memory_pressure=found.get("memory_pressure", "normal"), idle_offload_min=float(info.get("idle_offload_min", 0)),
                    pci_slot=found.get("pci_slot", ""))


def idle_minutes(hw: Hardware) -> float:
    return CFG.idle_offload_min if CFG.idle_offload_min >= 0 else hw.idle_offload_min


def _rss_by_pid() -> dict[int, float]:
    out = subprocess.run(["ps", "-axo", "pid=,rss="], capture_output=True, text=True, timeout=10).stdout
    return {int(a): int(b) / 2**20 for a, b in (line.split() for line in out.splitlines())}


def engine_memory(groups: dict[str, list[int]], platforms: dict[str, str], paths=None) -> dict[str, float]:
    """name -> GiB held by these process groups, each measured with the platform of the card its engine runs on (`platforms`: name -> platform).
    A platform's detect.py can offer memory_by_pid() where RSS misses memory that counts."""
    by_platform = {p: getattr(platform_module(p, paths), "memory_by_pid", _rss_by_pid)() for p in set(platforms.values())}
    # an engine missing from `platforms` (or on a platform that is None) is measured by RSS
    out = subprocess.run(["ps", "-axo", "pid=,pgid="], capture_output=True, text=True, timeout=10).stdout
    members: dict[int, list[int]] = {}
    for line in out.splitlines():
        pid, pgid = line.split()
        members.setdefault(int(pgid), []).append(int(pid))
    rss: dict[int, float] | None = None
    held = {}
    for name, leaders in groups.items():
        pids = [p for leader in leaders for p in members.get(leader, [leader])]
        by_pid = by_platform.get(platforms.get(name, ""), {})
        held[name] = sum(by_pid.get(p, 0.0) for p in pids)
        if not held[name]:      # the card gives no reading for this engine (a Vulkan engine beside CUDA's list, WSL2, no nvidia-smi): RSS, not a false 0
            rss = _rss_by_pid() if rss is None else rss
            held[name] = sum(rss.get(p, 0.0) for p in pids)
    return held

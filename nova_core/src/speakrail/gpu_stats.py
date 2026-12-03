"""What each GPU holds and how it is doing right now, for every card in the machine, by name.

AMD cards come from amdgpu sysfs (memory, load, hwmon temperature and power), NVIDIA cards from one
`nvidia-smi --query-gpu` call, which takes 50 to 100 ms: so the readings are cached and refreshed in
a thread, never on the caller's path once there are some. A reading a card does not give (no
nvidia-smi, no hwmon, an integrated GPU) is left out of its entry; nothing here raises.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .config import child_env
from .gpus import PCI, VENDORS, display_controllers, nvidia_slot, nvidia_smi

log = logging.getLogger(__name__)

# a drawer polling every second or two must not run nvidia-smi each time
MAX_AGE_S = 3.0
NVIDIA_QUERY = [
    "--query-gpu=pci.bus_id,name,memory.used,memory.total,temperature.gpu,power.draw,utilization.gpu",
    "--format=csv,noheader,nounits",
]
READINGS = 5  # the columns of NVIDIA_QUERY after the name
# nvidia-smi and lspci answer in well under a second; these reads run in a thread, but a hung
# driver must not keep the thread (and so the first reading) for the 15 s vulkaninfo is given
SMI_TIMEOUT_S = 3.0
UNNAMED = {"amd": "AMD GPU", "nvidia": "NVIDIA GPU", "intel": "Intel GPU"}
_RADEON = re.compile(r"\[(Radeon[^\]]*)\]")
GIB = 2**30
MIB = 2**20
MILLI = 1000  # amdgpu's temperature is in millidegrees
MICRO = 10**6  # and its power in microwatts


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _number(text: str) -> float | None:
    """a reading as a number, None for what is not one (nvidia-smi prints [N/A])"""
    try:
        return float(text)
    except ValueError:
        return None


def lspci_name(slot: str, vendor: str, run: Callable | None = None) -> str:
    """what lspci calls the card at this slot (a Radeon's model), or a generic name for its
    vendor"""
    try:
        out = (run or subprocess.run)(
            ["lspci", "-s", slot],
            capture_output=True,
            text=True,
            timeout=SMI_TIMEOUT_S,
            env=child_env(),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    if found := _RADEON.search(out):
        return f"AMD {found.group(1)}"
    return UNNAMED.get(vendor, "GPU")


def _amd(dev: Path) -> dict:
    """the readings of an amdgpu card, from its sysfs folder"""
    found = {}
    used, total = (
        _number(_read(dev / "mem_info_vram_used")),
        _number(_read(dev / "mem_info_vram_total")),
    )
    if used is not None and total:
        found["used_gb"], found["total_gb"] = round(used / GIB, 2), round(total / GIB, 2)
    if (busy := _number(_read(dev / "gpu_busy_percent"))) is not None:
        found["busy_pct"] = round(busy)
    hwmon = sorted((dev / "hwmon").glob("hwmon*"))
    for folder in hwmon[:1]:
        if (temp := _number(_read(folder / "temp1_input"))) is not None:
            found["temperature_c"] = round(temp / MILLI)
        power = _number(_read(folder / "power1_average")) or _number(_read(folder / "power1_input"))
        if power is not None:
            found["power_w"] = round(power / MICRO, 1)
    return found


def _nvidia(rows: list[list[str]]) -> dict[str, dict]:
    """slot -> the name and readings of each NVIDIA card nvidia-smi lists"""
    found = {}
    for row in rows:
        # the name is the only free text and may hold a comma: the readings count from the right
        if len(row) < len(NVIDIA_QUERY[0].split(",")) or not (slot := nvidia_slot(row[0])):
            continue
        name = ", ".join(row[1:-READINGS])
        used, total, temp, power, busy = (_number(v) for v in row[-READINGS:])
        card: dict = {"name": name} if name else {}
        if used is not None and total:
            card["used_gb"], card["total_gb"] = (
                round(used * MIB / GIB, 2),
                round(total * MIB / GIB, 2),
            )
        if busy is not None:
            card["busy_pct"] = round(busy)
        if temp is not None:
            card["temperature_c"] = round(temp)
        if power is not None:
            card["power_w"] = round(power, 1)
        found[slot] = card
    return found


_NAMES: dict[tuple[str, str], str] = {}


def known_name(slot: str, vendor: str) -> str:
    """`lspci_name`, asked once per card: a card's name does not change, and a refresh every few
    seconds must not start an lspci each time"""
    if (slot, vendor) not in _NAMES:
        _NAMES[slot, vendor] = lspci_name(slot, vendor)
    return _NAMES[slot, vendor]


def read_cards(
    pci: Path = PCI, run: Callable | None = None, name_of: Callable = known_name
) -> list[dict]:
    """every GPU, by PCI slot: name, vendor, pci_slot, then used_gb and total_gb (GiB), busy_pct,
    temperature_c and power_w for what the card gives"""
    by_id = {pci_id: vendor for vendor, pci_id in VENDORS.items()}
    smi = _nvidia(nvidia_smi(NVIDIA_QUERY, run, SMI_TIMEOUT_S) or [])
    cards = []
    slots = display_controllers(pci)
    # a GPU that nvidia-smi lists and sysfs does not (WSL2 has no PCI tree) is still a GPU
    slots += sorted(set(smi) - set(slots))
    for slot in slots:
        vendor = by_id.get(_read(pci / slot / "vendor"), "nvidia" if slot in smi else "")
        readings = _amd(pci / slot) if vendor == "amd" else smi.get(slot, {})
        name = readings.pop("name", "") or name_of(slot, vendor)
        cards.append({"name": name, "vendor": vendor, "pci_slot": slot, **readings})
    return cards


class GpuStats:
    """cached readings of every card, read by one thread at a time: a call returns what was read
    and, when there is none yet or it is older than `max_age`, starts the thread to read again."""

    def __init__(
        self,
        read: Callable[[], list[dict]] = read_cards,
        max_age: float = MAX_AGE_S,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.read, self.max_age, self.clock = read, max_age, clock
        self.lock = threading.Lock()
        self.found: list[dict] | None = None
        self.at = 0.0
        self.worker: threading.Thread | None = None

    def _refresh(self) -> None:
        try:
            found = self.read()
        except Exception:  # noqa: BLE001 -- a reading that fails must not take the caller down
            log.warning("reading the GPUs failed", exc_info=True)
            found = self.found or []
        with self.lock:
            self.found, self.at = found, self.clock()

    def cards(self) -> list[dict]:
        """what was last read, `[]` before the first reading is in; never reads in the caller's
        thread, so an event loop can call it"""
        with self.lock:
            running = self.worker is not None and self.worker.is_alive()
            if not running and (self.found is None or self.clock() - self.at >= self.max_age):
                self.worker = threading.Thread(target=self._refresh, daemon=True, name="gpu-stats")
                self.worker.start()
            return [dict(card) for card in self.found or []]


STATS = GpuStats()


def cards() -> list[dict]:
    """the cached readings of every GPU on this machine"""
    return STATS.cards()

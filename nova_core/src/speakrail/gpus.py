"""Which GPU each engine runs on, on a machine with more than one.

ggml's Vulkan backend (llama-server, audio.cpp, Breeze-TTS-2.cpp) uses every GPU it finds unless
GGML_VK_VISIBLE_DEVICES lists the ones to use, as indices into the Vulkan loader's device list
(`enumeratePhysicalDevices`, before ggml's own filtering). That list's order is the loader's, not
the PCI bus's, so the index of the chosen card is read from `vulkaninfo`, which prints the same list
with each device's PCI bus info. Anything that goes wrong leaves the engines unpinned, with a
warning: a GPU that cannot be pinned must not stop Nova from starting.

The index alone still lets the loader load every vendor's driver into the engine, and a GeForce's
driver loaded beside a Radeon slows the Radeon's engines (measured: the LLM's replies took more than
twice as long as with the Radeon's driver alone). So each engine also gets VK_DRIVER_FILES naming
the one driver manifest whose device list holds its card, found by running vulkaninfo with each
manifest alone; the index is then the card's place in that driver's list.

A CUDA build ignores both: an engine on an NVIDIA card also gets CUDA_VISIBLE_DEVICES naming the
card by its GPU UUID (from nvidia-smi), which no reordering of the CUDA device list can change.
"""

from __future__ import annotations

import argparse
import logging
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from .config import child_env, vulkan_driver_dirs
from .hardware import Hardware, detect

log = logging.getLogger(__name__)

VISIBLE_DEVICES = "GGML_VK_VISIBLE_DEVICES"
DRIVER_FILES = "VK_DRIVER_FILES"
ICD_FILENAMES = "VK_ICD_FILENAMES"  # what Vulkan loaders older than 1.3.207 read instead
CUDA_DEVICES = "CUDA_VISIBLE_DEVICES"
NVIDIA_SMI = "nvidia-smi"
PCI = Path("/sys/bus/pci/devices")
DISPLAY_CLASS = "0x03"  # PCI base class 03 (display), not a card's HDMI audio function
# vulkaninfo answers in well under a second; a hung driver must not hold start-up for longer
VULKANINFO_TIMEOUT_S = 15.0
_GPU = re.compile(r"GPU(\d+):")
_FIELD = re.compile(r"\s+(vendorID|deviceName|pciDomain|pciBus|pciDevice|pciFunction)\s+= (.*)")
_BUS = ("pciDomain", "pciBus", "pciDevice", "pciFunction")
FULL_SLOT = re.compile(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]")
SHORT_SLOT = re.compile(r"[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]")  # as lspci prints it
VENDORS = {"amd": "0x1002", "nvidia": "0x10de", "intel": "0x8086"}  # PCI vendor ids
# a platform's cards are this vendor's: how a platform that gives no slot is still pinned
PLATFORM_VENDORS = {"amd": "amd", "cuda": "nvidia"}
VENDOR_PLATFORMS = {vendor: platform for platform, vendor in PLATFORM_VENDORS.items()}


@dataclass(frozen=True)
class VulkanDevice:
    index: int  # in the loader's list: what GGML_VK_VISIBLE_DEVICES takes
    vendor: str  # PCI vendor id, like 0x1002
    name: str
    pci_slot: str  # like 0000:01:00.0; "" when the driver gives no PCI bus info


def _device(index: int, fields: dict[str, str]) -> VulkanDevice:
    slot = ""
    if all(k in fields and fields[k].isdigit() for k in _BUS):
        domain, bus, device, function = (int(fields[k]) for k in _BUS)
        slot = f"{domain:04x}:{bus:02x}:{device:02x}.{function:x}"
    return VulkanDevice(index, fields.get("vendorID", ""), fields.get("deviceName", ""), slot)


def parse_vulkaninfo(text: str) -> list[VulkanDevice]:
    """the devices of `vulkaninfo`'s text output, from its GPU<n>: blocks (the first value of each
    field in a block counts)"""
    blocks: dict[int, dict[str, str]] = {}
    current = None
    for line in text.splitlines():
        if header := _GPU.fullmatch(line):
            current = blocks.setdefault(int(header.group(1)), {})
        elif current is not None and (field := _FIELD.fullmatch(line)):
            current.setdefault(field.group(1), field.group(2).strip())
    return [_device(index, fields) for index, fields in sorted(blocks.items())]


def driver_env(manifest: Path) -> dict[str, str]:
    """the variables that let the Vulkan loader load only the driver of this manifest"""
    return {DRIVER_FILES: str(manifest), ICD_FILENAMES: str(manifest)}


def vulkan_devices(
    run: Callable = subprocess.run, driver: Path | None = None
) -> list[VulkanDevice] | None:
    """the Vulkan devices in the loader's order, with every driver or only the one of the `driver`
    manifest, or None when vulkaninfo is missing or fails"""
    env = child_env(**driver_env(driver)) if driver else None
    try:
        out = run(
            ["vulkaninfo"], capture_output=True, text=True, timeout=VULKANINFO_TIMEOUT_S, env=env
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return parse_vulkaninfo(out.stdout) or None


def driver_manifests(dirs: list[Path] | None = None) -> list[Path]:
    """the Vulkan driver manifests in the loader's search folders (`vulkan_driver_dirs`), folder
    by folder, each one once"""
    found: dict[Path, Path] = {}
    for folder in vulkan_driver_dirs() if dirs is None else dirs:
        if folder.is_dir():
            for manifest in sorted(folder.glob("*.json")):
                found.setdefault(manifest.resolve(), manifest)
    return list(found.values())


def driver_devices(manifest: Path) -> list[VulkanDevice] | None:
    """the Vulkan devices of this driver manifest alone"""
    return vulkan_devices(driver=manifest)


def nvidia_smi(
    args: list[str], run: Callable | None = None, timeout: float = VULKANINFO_TIMEOUT_S
) -> list[list[str]] | None:
    """the comma-separated fields of each line nvidia-smi prints for these arguments, or None when
    it is missing, fails or hangs (bounded like vulkaninfo unless `timeout` says less)"""
    try:
        out = (run or subprocess.run)(
            [NVIDIA_SMI, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=child_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return [[part.strip() for part in line.split(",")] for line in out.stdout.splitlines()]


def nvidia_slot(bus_id: str) -> str:
    """nvidia-smi's `00000000:02:00.0` (8-digit domain) in sysfs form, or "" when it is not one"""
    domain, _, rest = bus_id.strip().lower().partition(":")
    try:
        return normal_slot(f"{int(domain, 16):04x}:{rest}")
    except ValueError:
        return ""


def cuda_uuids(run: Callable | None = None) -> dict[str, str] | None:
    """PCI slot -> GPU UUID of each NVIDIA card, or None when nvidia-smi gives none"""
    rows = nvidia_smi(["--query-gpu=pci.bus_id,uuid", "--format=csv,noheader"], run) or []
    found = {
        nvidia_slot(row[0]): row[1]
        for row in rows
        if len(row) == 2 and nvidia_slot(row[0]) and row[1].startswith("GPU-")
    }
    return found or None


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def display_controllers(pci: Path = PCI) -> list[str]:
    """the PCI slots of the display controllers (one per GPU), sorted"""
    if not pci.is_dir():
        return []
    return sorted(d.name for d in pci.iterdir() if _read(d / "class").startswith(DISPLAY_CLASS))


def normal_slot(text: str) -> str:
    """a PCI slot in sysfs form (`02:00.0` gets the domain `0000:`), or "" when it is not one"""
    text = text.strip().lower()
    if SHORT_SLOT.fullmatch(text):
        text = "0000:" + text
    return text if FULL_SLOT.fullmatch(text) else ""


def is_gpu_name(text: str) -> bool:
    """what a config's [gpu] table may name: a vendor (amd, nvidia, intel) or a PCI slot"""
    return text in VENDORS or bool(normal_slot(text))


@dataclass(frozen=True)
class CardMemory:
    name: str  # as the config's [gpu] table names the card
    vendor: str  # amd, nvidia or intel; "" when no card answers to the name
    pci_slot: str  # "" when the name does not tell one card
    free_gib: float | None  # None when it cannot be read
    why: str = ""  # why it cannot be read


def find_card(name: str, pci: Path = PCI) -> tuple[str, str, str]:
    """(vendor, PCI slot, why not) of the card a config names by vendor or slot, from sysfs"""
    if name in VENDORS:
        slots = [s for s in display_controllers(pci) if _read(pci / s / "vendor") == VENDORS[name]]
        if len(slots) == 1:
            return name, slots[0], ""
        if not slots:
            return name, "", f"no {name} GPU here"
        return name, "", f"{len(slots)} {name} GPUs here: name the one in [gpu] by its PCI slot"
    slot = normal_slot(name)
    by_id = {pci_id: vendor for vendor, pci_id in VENDORS.items()}
    if vendor := by_id.get(_read(pci / slot / "vendor"), ""):
        return vendor, slot, ""
    return "", slot, f"no AMD, NVIDIA or Intel GPU at {slot}"


def card_memory(name: str, pci: Path = PCI, run: Callable | None = None) -> CardMemory:
    """the free memory of the card a config names: amdgpu sysfs for AMD, nvidia-smi for NVIDIA"""
    vendor, slot, why = find_card(name, pci)
    if why:
        return CardMemory(name, vendor, slot, None, why)
    if vendor == "amd":
        total, used = (_read(pci / slot / f"mem_info_vram_{k}") for k in ("total", "used"))
        if total.isdigit() and used.isdigit():
            return CardMemory(name, vendor, slot, max(0, int(total) - int(used)) / 2**30)
        return CardMemory(name, vendor, slot, None, f"amdgpu gives no VRAM reading for {slot}")
    if vendor == "nvidia":
        args = ["--query-gpu=pci.bus_id,memory.free", "--format=csv,noheader,nounits"]
        rows = nvidia_smi(args, run) or []
        mib = [r[1] for r in rows if len(r) == 2 and nvidia_slot(r[0]) == slot and r[1].isdigit()]
        if mib:
            return CardMemory(name, vendor, slot, int(mib[0]) / 1024)
        return CardMemory(name, vendor, slot, None, f"nvidia-smi gives no free memory for {slot}")
    why = f"the memory of AMD and NVIDIA GPUs can be read, not of {vendor}"
    return CardMemory(name, vendor, slot, None, why)


def card_problem(peaks: dict[str, float], read: Callable[[str], CardMemory] = card_memory) -> str:
    """why the config's cards beside the main one cannot hold their peaks now, or \"\""""
    problems = []
    for name, peak in peaks.items():
        mem = read(name)
        if mem.free_gib is None:
            problems.append(f"the free memory of the GPU {name} cannot be read ({mem.why})")
        elif mem.free_gib < peak:
            free = f"{mem.free_gib:.1f} GB free"
            problems.append(f"it peaks at {peak:.1f} GB on the GPU {name}, which has {free}")
    return "; ".join(problems)


def memory_lines(config, hw: Hardware, read: Callable[[str], CardMemory] | None = None) -> list:
    """what `speakrail config gpus` says about memory: each card's peak and what is free now"""
    read = read or card_memory
    lines = ["GPU memory, the config's peak and what is free now:"]
    main = f"peak {config.memory_peak_gib:.1f} GB, {hw.free_memory_gib:.1f} GB free"
    lines.append(f"  main card  {hw.platform}  {hw.pci_slot or '-'}  {main}")
    for name, peak in config.gpu_peak_gib.items():
        mem = read(name)
        if mem.free_gib is None:
            free = f"free memory unknown: {mem.why}"
        else:
            free = f"{mem.free_gib:.1f} GB free"
        card = f"{name}  {mem.vendor or '-'}  {mem.pci_slot or '-'}"
        lines.append(f"  {card}  peak {peak:.1f} GB, {free}")
    return lines


class Placement:
    """the GPU environment of each engine: every engine on the card at `slot` (found by the
    platform's vendor when the platform gives no slot), except a role that `gpu` sends to another
    card by vendor or PCI slot. One per Supervisor; vulkaninfo runs at most once with every
    driver and once per driver manifest, nvidia-smi at most once and only when an engine is on an
    NVIDIA card, and both only on a machine with more than one display controller."""

    def __init__(
        self,
        slot: str,
        gpu: dict[str, str] | None = None,
        platform: str = "",
        probe: Callable[[], list[VulkanDevice] | None] = vulkan_devices,
        displays: Callable[[], list[str]] = display_controllers,
        drivers: Callable[[], list[Path]] = driver_manifests,
        probe_driver: Callable[[Path], list[VulkanDevice] | None] = driver_devices,
        probe_cuda: Callable[[], dict[str, str] | None] = cuda_uuids,
    ):
        self.slot = slot
        self.gpu = dict(gpu or {})
        self.platform = platform
        self.devices = cache(probe)
        self.displays = cache(displays)
        self.drivers = cache(drivers)
        self.driver_devices = cache(probe_driver)
        self.cuda_uuids = cache(probe_cuda)
        self._warned: set[str] = set()

    @classmethod
    def for_hardware(cls, hw: Hardware | None) -> Placement:
        return cls(hw.pci_slot, platform=hw.platform) if hw else cls("")

    @classmethod
    def for_resolved(cls, resolved) -> Placement:
        """the detected card, and the config's [gpu] table"""
        hw = resolved.hardware
        return cls(hw.pci_slot, resolved.config.gpu, hw.platform)

    @staticmethod
    def for_host() -> Placement:
        return Placement.for_hardware(detect())

    def _warn(self, message: str) -> None:
        if message not in self._warned:
            self._warned.add(message)
            log.warning(message)

    @staticmethod
    def _find(want: str, devices: list[VulkanDevice]) -> VulkanDevice | None:
        """the first device of a vendor (amd, nvidia, intel), or the one at a PCI slot"""
        if want in VENDORS:
            return next((d for d in devices if d.vendor == VENDORS[want]), None)
        return next((d for d in devices if d.pci_slot and d.pci_slot == normal_slot(want)), None)

    def device(self, role: str) -> VulkanDevice | None:
        """the device an engine of this role is pinned to, or None when it is not pinned"""
        chosen = self.slot or (self.platform if self.platform in PLATFORM_VENDORS else "")
        if not chosen or len(self.displays()) < 2:
            return None
        devices = self.devices()
        if devices is None:
            self._warn("vulkaninfo gave no device list, so the engines may use every GPU")
            return None
        if len(devices) < 2:
            return None
        if want := self.gpu.get(role):
            if found := self._find(want, devices):
                return found
            self._warn(f"[gpu] {role} = {want}: Vulkan lists no such GPU; it runs on the main card")
        found = self._find(PLATFORM_VENDORS.get(chosen, chosen), devices)
        if found is None:
            self._warn(f"Vulkan lists no GPU at {chosen}, so the engines may use every GPU")
        return found

    def card(self, role: str) -> tuple[str, str]:
        """(platform, PCI slot) of the card an engine of this role runs on, which is how its memory
        is measured; the main card's when the engine is not pinned. A vendor without a platform
        gives an empty platform name."""
        found = self.device(role)
        if found is None:
            return self.platform, self.slot
        vendor = next((name for name, pci_id in VENDORS.items() if pci_id == found.vendor), "")
        return VENDOR_PLATFORMS.get(vendor, ""), found.pci_slot

    def driver(self, found: VulkanDevice) -> tuple[Path, VulkanDevice] | None:
        """the driver manifest whose own device list holds this card, and the card in that list;
        when two drivers list it (AMDVLK beside RADV), the first in the loader's search order, with
        a warning naming them"""
        owners = [
            (manifest, device)
            for manifest in (self.drivers() if found.pci_slot else [])
            for device in self.driver_devices(manifest) or []
            if device.pci_slot == found.pci_slot
        ]
        if len(owners) > 1:
            names = ", ".join(str(manifest) for manifest, _ in owners)
            self._warn(
                f"more than one Vulkan driver lists the GPU at {found.pci_slot} ({names}): "
                "its engines load the first"
            )
        if owners:
            return owners[0]
        where = found.pci_slot or found.name
        self._warn(f"no Vulkan driver alone lists the GPU at {where}: its engines load every one")
        return None

    def cuda_uuid(self, found: VulkanDevice) -> str:
        """the GPU UUID of an NVIDIA card, or "" (with a warning) when nvidia-smi gives none"""
        if uuid := (self.cuda_uuids() or {}).get(found.pci_slot, ""):
            return uuid
        where = found.pci_slot or found.name
        self._warn(f"nvidia-smi gave no UUID for the GPU at {where}: CUDA may use every NVIDIA GPU")
        return ""

    def env(self, role: str) -> dict[str, str]:
        """what to add to an engine's environment"""
        found = self.device(role)
        if found is None:
            return {}
        if own := self.driver(found):
            manifest, device = own
            env = {**driver_env(manifest), VISIBLE_DEVICES: str(device.index)}
        else:
            env = {VISIBLE_DEVICES: str(found.index)}
        if found.vendor == VENDORS["nvidia"] and (uuid := self.cuda_uuid(found)):
            env[CUDA_DEVICES] = uuid
        return env


def dry_run(placement: Placement, engines: dict[str, str]) -> list[str]:
    """what `speakrail config gpus` prints: the Vulkan devices, then what each engine (role ->
    engine id) gets added to its environment"""
    if len(placement.displays()) < 2:
        lines = ["Vulkan devices: not probed (one GPU)"]
    elif (devices := placement.devices()) is None:
        lines = ["Vulkan devices: none listed (vulkaninfo missing or failed)"]
    else:
        lines = ["Vulkan devices, in the loader's order:"]
        lines += [f"  {d.index}  {d.pci_slot or '-'}  {d.name}" for d in devices]
    for role, engine in engines.items():
        found, env = placement.device(role), placement.env(role)
        env.pop(ICD_FILENAMES, None)  # always the same file as VK_DRIVER_FILES
        shown = " ".join(f"{name}={value}" for name, value in env.items())
        added = f"{shown}  ({found.pci_slot})" if found else ""
        lines.append(f"{role}  {engine}  {added or 'nothing added: it may use every GPU'}")
    return lines


def main(args) -> int:
    """`speakrail config gpus`: the dry run for the config `speakrail run` would start"""
    from .resolver import ResolveError
    from .run import setup  # run imports the supervisor, which imports this module
    from .ui import error, say

    try:
        # as if forced: a card too full to start on is what the memory lines below show
        resolved, _, _ = setup(argparse.Namespace(**{**vars(args), "force": True}))
    except (ResolveError, ValueError) as e:
        error(e)
        return 2
    hw = resolved.hardware
    say(f"{resolved.config.name} on {hw.platform}: {hw.describe()}, at {hw.pci_slot or '-'}")
    engines = {role: engine.id for role, engine in resolved.engines.items()}
    for line in dry_run(Placement.for_resolved(resolved), engines):
        say(line)
    for line in memory_lines(resolved.config, hw):
        say(line)
    return 0

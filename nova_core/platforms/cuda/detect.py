# Modified by the Nova project; see nova_core/CHANGES.md.
"""NVIDIA: the largest GPU that nvidia-smi reports. Also on WSL2, where the GPU comes through from the Windows driver."""
import shutil
import subprocess
from pathlib import Path


def pci_slot(bus_id):
    """nvidia-smi's `00000000:02:00.0` (8-digit domain) -> sysfs's `0000:02:00.0`"""
    domain, _, rest = bus_id.strip().lower().partition(":")
    return f"{int(domain, 16):04x}:{rest}" if rest else ""


def parse_nvidia_smi(text):
    """lines of `name, memory.total, memory.free[, pci.bus_id]`, in MiB -> the GPU with the most memory"""
    gpus = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) in (3, 4) and parts[1].isdigit() and parts[2].isdigit():
            gpu = {"name": parts[0], "memory_gib": int(parts[1]) / 1024, "free_memory_gib": int(parts[2]) / 1024}
            if len(parts) == 4:
                gpu["pci_slot"] = pci_slot(parts[3])
            gpus.append(gpu)
    return max(gpus, key=lambda g: g["memory_gib"]) if gpus else None


def is_wsl(version_text=None):
    if version_text is None:
        p = Path("/proc/version")
        version_text = p.read_text() if p.exists() else ""
    return "microsoft" in version_text.lower()


WSL_NVIDIA_SMI = "/usr/lib/wsl/lib/nvidia-smi"     # where WSL2 puts it, not always on PATH (NVIDIA's WSL guide)


def _smi():
    return shutil.which("nvidia-smi") or (WSL_NVIDIA_SMI if Path(WSL_NVIDIA_SMI).exists() else None)


def memory_by_pid():
    """pid -> GiB of GPU memory, from the compute apps nvidia-smi lists, added up over the cards a process is on. A
    process that nvidia-smi shows no memory for (WSL2 prints [N/A]) is left out."""
    smi = _smi()
    if not smi:
        return {}
    try:
        out = subprocess.run([smi, "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {}
    by_pid = {}
    for line in out.stdout.splitlines() if out.returncode == 0 else []:
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            by_pid[int(parts[0])] = by_pid.get(int(parts[0]), 0.0) + int(parts[1]) / 1024
    return by_pid


def detect():
    smi = _smi()
    if not smi:
        return None
    out = subprocess.run([smi, "--query-gpu=name,memory.total,memory.free,pci.bus_id", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10)
    if out.returncode != 0:
        return None
    gpu = parse_nvidia_smi(out.stdout)
    if gpu and is_wsl():
        gpu["wsl"] = True
    return gpu

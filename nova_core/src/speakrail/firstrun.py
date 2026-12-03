"""`novactl.sh doctor`: can this machine run the config, and what is the one step that fixes it.

Read only: it reads the layout, the files each engine needs, sysfs, /proc and Nova's settings, and
starts nothing. Each row is PASS, WARN or FAIL; a WARN or FAIL carries the one step that fixes it.
Exit 0 when nothing failed, 1 when something did.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path

PASS, WARN, FAIL = "PASS", "WARN", "FAIL"
# the floor nova_core/pyproject.toml gives (requires-python)
MIN_PYTHON = (3, 12)
# what novactl starts when nothing names a config (novactl.sh's DEFAULT_CONFIG), for a bare run
DEFAULT_CONFIG = "amd-12b-48k"
# sysfs and procfs, both read only; a test points these at its own copy
PCI = Path("/sys/bus/pci/devices")
NET_TCP = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))
DEV = Path("/dev")
# the one step that fixes a missing engine file, by what kind it is
BUILD_FIX = "build it: nova_core/docs/amd.md, 'Build order'"
BREEZE_FIX = "make it: nova_core/docs/amd.md, 'Breeze-TTS-2.cpp (by hand)'"
MODEL_FIX = "fetch the models: nova_core/docs/amd.md, 'Model files' (scripts/amd/fetch_models.py)"
ENV_FIX = "scripts/amd/novactl.sh install"
AREA_WIDTH = 12


@dataclass(frozen=True)
class Row:
    status: str
    area: str
    what: str
    fix: str = ""


def line(row: Row) -> str:
    """one printed line: the status, the area, what was found, and the fix when there is one"""
    text = f"{row.status}  {row.area:<{AREA_WIDTH}} {row.what}"
    return f"{text} (fix: {row.fix})" if row.fix else text


def render(rows: list[Row], out=None) -> int:
    """print the rows and a count; the exit code: 0 when nothing failed"""
    out = sys.stdout if out is None else out
    for row in rows:
        print(line(row), file=out)
    failed = sum(row.status == FAIL for row in rows)
    warned = sum(row.status == WARN for row in rows)
    print(f"{len(rows) - failed - warned} passed, {warned} warned, {failed} failed", file=out)
    return 1 if failed else 0


def _in_venv() -> bool:
    return sys.prefix != sys.base_prefix


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _python_row() -> Row:
    version = sys.version_info
    need = f"{MIN_PYTHON[0]}.{MIN_PYTHON[1]}"
    if version[:2] < MIN_PYTHON:
        return Row(
            FAIL,
            "python",
            f"Python {version[0]}.{version[1]}, but {need} is required",
            "install it and run doctor with .venv/bin/python (docs/install.md, 'Checks')",
        )
    found = f"Python {version[0]}.{version[1]}.{version[2]}"
    if not _in_venv():
        return Row(
            WARN,
            "python",
            f"{found}, not in a virtual environment",
            "use the checkout's .venv: python3.12 -m venv .venv && "
            ".venv/bin/pip install -e nova_core",
        )
    return Row(PASS, "python", f"{found} in .venv")


def _settings_row(toml: Path | None, home: Path) -> Row:
    if toml is None:
        return Row(
            WARN,
            "settings",
            "no nova.toml: the defaults, with a shipped layout",
            f"cp config/nova.example.toml {home}/nova.toml (optional)",
        )
    return Row(PASS, "settings", str(toml))


def _config_row(config) -> Row:
    return Row(PASS, "config", f"{config.name} ({config.status}, {config.platform} platform)")


def _tokenizer_row(config, home: Path, models: Path) -> Row:
    from .config import CFG
    from .manifest import render as fill

    raw = config.harness.get("tokenizer_dir") or CFG.tokenizer_dir
    where = Path(fill(raw, {"models": str(models), "home": str(home)})) if "$" in raw else Path(raw)
    if (where / "tokenizer.json").is_file():
        return Row(PASS, "tokenizer", f"tokenizer.json in {where}")
    return Row(FAIL, "tokenizer", f"no tokenizer.json in {where}", MODEL_FIX)


def _is_build(need: str, home: Path) -> bool:
    return Path(need).is_relative_to(home / "bin")


def _present(need: str, home: Path) -> bool:
    path = Path(need)
    if _is_build(need, home):
        return path.is_file() and os.access(path, os.X_OK)
    return path.is_file() and path.stat().st_size > 0


def _engine_row(role: str, plan: dict, home: Path) -> Row:
    engine = plan["roles"][role]["engine"]
    needs = plan["roles"][role]["needs"]
    missing = next((need for need in needs if not _present(need, home)), "")
    if missing:
        if _is_build(missing, home):
            fix = BREEZE_FIX if "breeze" in missing else BUILD_FIX
        else:
            fix = MODEL_FIX
        return Row(FAIL, f"engine {role}", f"{engine}: missing {missing}", fix)
    return Row(PASS, f"engine {role}", f"{engine}: {len(needs)} files present")


def _env_rows(plan: dict) -> list[Row]:
    rows = []
    for role in ("asr", "tts", "llm"):
        python = plan["roles"][role]["python"]
        if not python:
            continue
        engine = plan["roles"][role]["engine"]
        if Path(python).is_file():
            rows.append(Row(PASS, f"env {role}", f"{engine}: environment at {python}"))
        else:
            rows.append(Row(FAIL, f"env {role}", f"{engine}: no environment at {python}", ENV_FIX))
    return rows


@dataclass(frozen=True)
class _Card:
    total_gib: float | None
    used_gib: float | None
    driver: str
    why: str = ""


def _card(slot: str, vendor: str, pci: Path, smi_run) -> _Card:
    driver = ""
    link = pci / slot / "driver"
    if link.exists():
        driver = Path(os.path.realpath(link)).name
    if vendor == "nvidia":
        return _nvidia_card(slot, driver, smi_run)
    total = _read(pci / slot / "mem_info_vram_total")
    used = _read(pci / slot / "mem_info_vram_used")
    if total.isdigit() and used.isdigit():
        return _Card(int(total) / 2**30, int(used) / 2**30, driver)
    return _Card(None, None, driver, "the kernel driver gives no VRAM reading")


def _nvidia_card(slot: str, driver: str, smi_run) -> _Card:
    from .gpus import nvidia_slot, nvidia_smi

    rows = (
        nvidia_smi(
            [
                "--query-gpu=pci.bus_id,memory.used,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            smi_run,
        )
        or []
    )
    for row in rows:
        if len(row) == 4 and nvidia_slot(row[0]) == slot and row[1].isdigit() and row[2].isdigit():
            return _Card(int(row[2]) / 1024, int(row[1]) / 1024, row[3])
    return _Card(None, None, driver, "nvidia-smi gives no VRAM reading")


def _runtime_row(slot: str, vendor: str, driver: str, icd: list[Path], dev: Path) -> Row:
    """the driver and runtime the engines need for this card: Vulkan, or CUDA on an NVIDIA one"""
    if vendor == "nvidia":
        if "nvidia" in driver and (dev / "nvidia0").exists():
            return Row(PASS, "runtime", f"{slot}: CUDA ready (NVIDIA driver {driver})")
        return Row(
            FAIL,
            "runtime",
            f"{slot}: no NVIDIA driver loaded",
            "install the NVIDIA driver, which brings CUDA (docs/amd.md, 'Requirements')",
        )
    hint = "radeon" if vendor == "amd" else vendor
    for manifest in icd:
        if hint in f"{manifest.name} {_read(manifest)}".lower():
            return Row(PASS, "runtime", f"{slot}: Vulkan ready ({manifest.name})")
    wanted = "RADV" if vendor == "amd" else "Vulkan"
    fix = (
        "install Mesa's Vulkan driver and vulkan-tools: mesa-vulkan-drivers vulkan-tools "
        "(docs/amd.md, 'Requirements')"
    )
    return Row(FAIL, "runtime", f"{slot}: no {wanted} driver found", fix)


def _vram_row(name: str, peak: float | None, card: _Card) -> Row:
    if peak is None or card.total_gib is None or card.used_gib is None:
        return Row(PASS, "vram", f"{name}: no VRAM peak to check")
    free = max(0.0, card.total_gib - card.used_gib)
    if card.total_gib < peak:
        return Row(
            FAIL,
            "vram",
            f"{name}: peaks at {peak} GB, the card has {card.total_gib:.1f} GB",
            "name a layout that fits this card: amd-e4b-48k needs 9.3 GB "
            "(docs/amd.md, 'The three configs')",
        )
    if free < peak:
        return Row(
            WARN,
            "vram",
            f"{name}: peaks at {peak} GB, {free:.1f} GB free now",
            "close what else uses the GPU, or start with --force (it may be slow)",
        )
    return Row(PASS, "vram", f"{name}: peaks at {peak} GB, {free:.1f} GB free")


def _gpu_rows(plan: dict, pci: Path, icd: list[Path], dev: Path, smi_run) -> list[Row]:
    rows = []
    for card in plan["cards"]:
        name, vendor, slot = card["name"], card["vendor"], card["pci_slot"]
        if not slot:
            rows.append(
                Row(
                    FAIL,
                    "gpu",
                    f"no {vendor or 'display'} GPU seen",
                    "check the card is in the machine and its driver is loaded "
                    "(amdgpu for AMD); docs/amd.md, 'Requirements'",
                )
            )
            continue
        reading = _card(slot, vendor, pci, smi_run)
        if reading.total_gib is None:
            rows.append(
                Row(
                    FAIL,
                    "gpu",
                    f"{vendor} {slot}: {reading.why}",
                    "check the kernel driver is loaded; docs/amd.md, 'Requirements'",
                )
            )
        else:
            rows.append(
                Row(
                    PASS,
                    "gpu",
                    f"{vendor} {slot}: {reading.total_gib:.1f} GB VRAM, "
                    f"driver {reading.driver or 'unknown'}",
                )
            )
        rows.append(_runtime_row(slot, vendor, reading.driver, icd, dev))
        rows.append(_vram_row(name, card["peak_gib"], reading))
    return rows


def _breeze_rows(
    config,
    engines: dict,
    plan: dict,
    home: Path,
    models: Path,
    voice: str,
    voices: Path,
    default_voices: bool,
) -> list[Row]:
    from .harness import default_voices as shipped
    from .manifest import values_for

    tts = engines[config.engines["tts"]]
    if tts.harness.get("worker") != "breeze":
        return []
    rows = []
    values = values_for(tts, home, models, home / "run" / tts.slug, plan["roles"]["tts"]["params"])
    folder = Path(values.get("voices_dir", ""))
    name = voice or config.harness.get("voice") or ""
    # a shipped voice is a reference WAV registered on the server at start, not a saved .breeze
    saved = name and not (default_voices and name in shipped.SHIPPED)
    if saved and "/" not in name and not name.endswith(".wav"):
        if (folder / f"{name}.breeze").is_file():
            rows.append(Row(PASS, "breeze", f"{name}.breeze in {folder}"))
        else:
            rows.append(
                Row(
                    FAIL, "breeze", f"Breeze voice {name}.breeze is missing in {folder}", BREEZE_FIX
                )
            )
    if default_voices:
        missing = [one for one in shipped.SHIPPED if not (voices / one / "reference.wav").is_file()]
        if missing:
            rows.append(
                Row(
                    FAIL,
                    "breeze",
                    f"shipped voices missing: {', '.join(missing)}",
                    "reinstall from a complete checkout: they ship in "
                    "nova_core/src/speakrail/harness/voices",
                )
            )
        else:
            rows.append(
                Row(
                    PASS,
                    "breeze",
                    f"{len(shipped.SHIPPED)} shipped voices ready "
                    "(registered on the Breeze server at start)",
                )
            )
    return rows


def _access_row(home: Path, key: str, require_key: bool) -> Row:
    from .harness.access import MIN_KEY_CHARS, key_strength_problem

    if not require_key:
        return Row(PASS, "access key", "not required (access.require_key = false, loopback only)")
    if key_strength_problem(key, require_key):
        return Row(
            FAIL,
            "access key",
            f"SPEAKRAIL_ACCESS_KEY is empty or shorter than {MIN_KEY_CHARS} characters",
            f"put one in {home}/secrets.env (make one: python3 -c "
            "'import secrets;print(secrets.token_urlsafe(32))')",
        )
    return Row(PASS, "access key", "SPEAKRAIL_ACCESS_KEY is set and long enough")


def _listening(paths: tuple[Path, ...]) -> set[int]:
    """the local ports a socket listens on, from /proc/net/tcp and tcp6; nothing is connected to"""
    ports = set()
    for path in paths:
        for text in _read(path).splitlines()[1:]:
            parts = text.split()
            if len(parts) > 3 and parts[3] == "0A":
                ports.add(int(parts[1].rsplit(":", 1)[1], 16))
    return ports


def _free_above(port: int, busy: set[int]) -> int:
    return next((one for one in range(port + 100, port + 200) if one not in busy), port + 100)


def _port_rows(plan: dict | None, ui_port: int, busy: set[int]) -> list[Row]:
    rows = []
    checked = [(ui_port, "page", "", "")]
    if plan:
        for role in ("asr", "tts", "llm"):
            engine = plan["roles"][role]["engine"]
            for name, port in plan["roles"][role]["ports"].items():
                checked.append((port, "engine", engine, name))
    for port, kind, engine, name in checked:
        if port not in busy:
            continue
        free = _free_above(port, busy)
        if kind == "page":
            rows.append(
                Row(
                    FAIL,
                    "ports",
                    f"{port} (the page) is in use",
                    f"stop the program using it, or set [stack] ui_port = {free} in nova.toml",
                )
            )
        else:
            rows.append(
                Row(
                    FAIL,
                    "ports",
                    f"{port} ({engine} {name}) is in use",
                    "stop the program using it, or move the engine: "
                    f"speakrail run --param {engine}:port_{name}={free}",
                )
            )
    if not rows:
        ports = ", ".join(str(port) for port, *_ in checked)
        rows.append(Row(PASS, "ports", f"free: {ports}"))
    return rows


def _base_rows(toml: Path | None, home: Path) -> list[Row]:
    """the rows that need no config: they still run when the config cannot be read"""
    return [_python_row(), _settings_row(toml, home)]


def check(
    config,
    engines: dict,
    home: Path,
    models: Path,
    *,
    nova_toml: Path | None = None,
    key: str | None = None,
    require_key: bool | None = None,
    ui_port: int | None = None,
    voice: str | None = None,
    default_voices: bool | None = None,
    pci: Path = PCI,
    proc_net: tuple[Path, ...] | None = None,
    icd_dirs: list[Path] | None = None,
    voices: Path | None = None,
    smi_run=None,
    dev: Path = DEV,
) -> list[Row]:
    """every row for a config already parsed and its engines found"""
    from . import config as settings
    from . import show
    from .gpus import driver_manifests
    from .harness import default_voices as shipped

    require_key = settings.CFG.require_key if require_key is None else require_key
    key = settings.secret("SPEAKRAIL_ACCESS_KEY") if key is None else key
    ui_port = settings.CFG.ui_port if ui_port is None else ui_port
    voice = settings.CFG.voice if voice is None else voice
    if default_voices is None:
        default_voices = settings.CFG.default_voices
    icd = driver_manifests(settings.vulkan_driver_dirs() if icd_dirs is None else icd_dirs)
    voices = shipped.VOICES_DIR if voices is None else voices
    proc_net = NET_TCP if proc_net is None else proc_net
    plan = show.show(config, engines, home, models, pci=pci)
    rows = [
        *_base_rows(nova_toml, home),
        _config_row(config),
        _tokenizer_row(config, home, models),
        *[_engine_row(role, plan, home) for role in ("asr", "tts", "llm")],
        *_env_rows(plan),
        *_gpu_rows(plan, pci, icd, dev, smi_run),
        *_breeze_rows(config, engines, plan, home, models, voice, voices, default_voices),
        _access_row(home, key, require_key),
        *_port_rows(plan, ui_port, _listening(proc_net)),
        Row(
            PASS, "microphone", "the page asks the browser for it; no local audio device is needed"
        ),
    ]
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="novactl.sh doctor", description="is this machine ready for the config (read only)"
    )
    parser.add_argument("--config", help="check this config instead of nova.toml's layout")
    args = parser.parse_args(argv)
    try:
        from .config import CFG, layout_choice
    except ValueError as error:  # SettingsError: the file and key, one line, no traceback
        return render(
            [
                Row(
                    FAIL,
                    "settings",
                    str(error),
                    "fix the line shown; docs/configuration.md documents each key",
                )
            ]
        )
    from . import layout, manifest
    from .manifest import ManifestError
    from .resolver import ConfigError

    home = Path(CFG.home)
    models = Path(CFG.models_dir or home / "models")
    toml, choice = layout_choice()
    name = args.config or choice.preset or DEFAULT_CONFIG
    try:
        configs, _ = layout.discover(home)
        if name not in configs:
            known = ", ".join(sorted(configs))
            raise ConfigError(f"no config named {name!r}; known: {known}")
        config, engines = configs[name], manifest.discover()
    except (ConfigError, ManifestError) as error:
        rows = [
            *_base_rows(toml, home),
            Row(
                FAIL,
                "config",
                str(error),
                "name a shipped layout or a file that exists (docs/configuration.md, 'The layout')",
            ),
        ]
        rows += [
            _access_row(home, _key(), CFG.require_key),
            *_port_rows(None, CFG.ui_port, _listening(NET_TCP)),
        ]
        return render(rows)
    return render(check(config, engines, home, models, nova_toml=toml))


def _key() -> str:
    from .config import secret

    return secret("SPEAKRAIL_ACCESS_KEY")


if __name__ == "__main__":
    sys.exit(main())

"""Fixed read-only system checks (disk, memory, gpu, the assistant's own health, network,
updates): fixed commands with a timeout and reads of /proc and /sys; nothing here changes
state."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import glob
import json
import os
import re
import shutil

from speakrail.plugin_api import child_env

CHECK_TOOL = "system_check"
CHECKS = ("disk", "memory", "gpu", "nova", "network", "updates")
CHECK_SPEC = {
    "domain": "system",
    "mode": "sync",
    "args": {"check": "enum:" + "|".join(CHECKS)},
    "arg_descriptions": {"check": "one of: " + ", ".join(CHECKS)},
    "returns": "short summary with numbers",
    "description": "Quick read-only health checks, answered in a second or two. PREFER this over "
    "handing off to claude_code for these questions. check=disk: free space on / and /home. "
    "memory: RAM and swap. gpu: VRAM used, GPU load, temperature. nova: {name}'s own health "
    "(speech engines, how full her context is). network: is the internet up, latency. updates: "
    "how many system updates are pending. Use it for 'how's the disk', 'am I online', 'how's your "
    "context', 'are there updates waiting'.",
}
REMOVED_CHECKS = frozenset({"server", "pihole"})  # the model was trained to emit these
TIMEOUT = 8
# The slowest check's own limit: checkupdates syncs a copy of the package database.
UPDATES_TIMEOUT_S = 20
GB = 1024**3


async def _run(*argv, timeout=TIMEOUT) -> tuple[int, str]:
    p = await asyncio.create_subprocess_exec(
        *argv,
        # Nova: the plugin API's environment, so `ping`, `checkupdates` and the owner's status
        # command never see Nova's own secrets
        env=child_env(),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
    )
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            p.kill()
        await p.wait()
        raise TimeoutError(f"{argv[0]} timed out after {timeout}s") from None
    return p.returncode, out.decode(errors="replace")


def _read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def _disk_one(path):
    u = shutil.disk_usage(path)
    return {
        "used_pct": round(u.used / u.total * 100),
        "free_gb": round(u.free / GB, 1),
        "total_gb": round(u.total / GB),
    }


async def _disk():
    out = {"root": _disk_one("/")}
    try:
        if os.path.ismount("/home"):
            out["home"] = _disk_one("/home")
        else:
            out["home"] = "same filesystem as root"
    except OSError as e:
        print(f"[system_check] /home mount check failed: {e!r}", flush=True)
    return out


async def _memory():
    m = {}
    for line in (_read("/proc/meminfo") or "").splitlines():
        k, _, v = line.partition(":")
        m[k] = int(v.split()[0]) * 1024 if v.split() else 0
    tot, av = m["MemTotal"], m["MemAvailable"]
    st, sf = m.get("SwapTotal", 0), m.get("SwapFree", 0)
    return {
        "ram_used_gb": round((tot - av) / GB, 1),
        "ram_total_gb": round(tot / GB, 1),
        "ram_used_pct": round((tot - av) / tot * 100),
        "swap_used_gb": round((st - sf) / GB, 1),
        "swap_total_gb": round(st / GB, 1),
    }


async def _gpu():
    base = next(
        (
            d
            for d in ["/sys/class/drm/card1/device"]
            + sorted(glob.glob("/sys/class/drm/card*/device"))
            if os.path.exists(d + "/mem_info_vram_used")
        ),
        None,
    )
    if base is None:
        return {"error": "no GPU found"}
    used, total = (
        int(_read(base + "/mem_info_vram_used")),
        int(_read(base + "/mem_info_vram_total")),
    )
    out = {
        "vram_used_gb": round(used / GB, 1),
        "vram_total_gb": round(total / GB, 1),
        "vram_used_pct": round(used / total * 100),
    }
    busy = _read(base + "/gpu_busy_percent")
    if busy is not None:
        out["gpu_busy_pct"] = int(busy)
    for f in sorted(glob.glob(base + "/hwmon/hwmon*/temp1_input")):
        v = _read(f)
        if v:
            out["temp_c"] = round(int(v) / 1000)
            break
    return out


async def _nova(config):
    out = {}
    sessions_dir = config["sessions_dir"]
    if not sessions_dir:
        out["sessions_error"] = "no sessions directory set"
    try:
        sess = (
            sorted(
                glob.glob(os.path.join(glob.escape(sessions_dir), "*", "status.json")),
                key=os.path.getmtime,
            )
            if sessions_dir
            else []
        )
    except OSError:  # a session closed while sorting; its error would name the path
        sess = []
    if sess:
        try:
            with open(sess[-1]) as f:
                s = json.load(f)
            out["context_pct"] = round(s.get("ctx_pct", 0))
            out["context_tokens"] = s.get("ctx_tokens")
            out["context_limit"] = s.get("ctx_limit")
            out["session_minutes"] = round(s.get("session_s", 0) / 60)
            out["session_closed"] = bool(s.get("closed"))
        except (OSError, ValueError):
            pass
    # Without a status command the engines part is left out: there is nothing to ask.
    if not config["status_command"]:
        return out
    try:
        rc, txt = await _run(*config["status_command"])
        lines = [re.sub(r"\s+", " ", line).strip() for line in txt.splitlines() if line.strip()]
        out["engines_up"] = rc == 0 and any(line.lower().startswith("running") for line in lines)
        out["engine_status"] = [line[:110] for line in lines[:6]]
    except Exception as e:
        # The exception's own text can name the command's path.
        out["engines_error"] = type(e).__name__
    return out


async def _network():
    out = {}
    try:
        rc, txt = await _run("ping", "-c", "3", "-W", "2", "1.1.1.1")
        m = re.search(r"= [\d.]+/([\d.]+)/", txt)
        loss = re.search(r"(\d+)% packet loss", txt)
        out["internet_up"] = rc == 0
        out["ping_ms"] = round(float(m.group(1)), 1) if m else None
        out["packet_loss_pct"] = int(loss.group(1)) if loss else None
    except Exception as e:
        out["internet_up"] = False
        out["ping_error"] = type(e).__name__  # its text can name a path
    return out


async def _updates():
    if not shutil.which("checkupdates"):
        return {"error": "checkupdates not installed"}
    rc, txt = await _run(
        "checkupdates", timeout=UPDATES_TIMEOUT_S
    )  # read-only: syncs a private copy of the db, not the system one
    if rc == 2:
        return {"pending": 0}
    if rc != 0:
        return {"error": "checkupdates failed", "detail": txt.strip()[:100]}
    names = [line.split()[0] for line in txt.splitlines() if line.strip()]
    return {
        "pending": len(names),
        "includes_kernel": any(
            n.startswith("linux") and not n.startswith("linux-firmware") for n in names
        ),
        "examples": names[:4],
    }


_CHECK_FN = {
    "disk": _disk,
    "memory": _memory,
    "gpu": _gpu,
    "nova": _nova,
    "network": _network,
    "updates": _updates,
}


async def system_check(config, check="") -> dict:
    key = str(check or "").strip().lower()
    if key in REMOVED_CHECKS:
        return {"error": "that check is not available"}
    fn = {**_CHECK_FN, "nova": functools.partial(_nova, config)}.get(key)
    if fn is None:
        return {"error": f"unknown check; use one of {', '.join(CHECKS)}"}
    try:
        return {"check": key, **await fn()}
    except Exception as e:
        return {"check": key, "error": type(e).__name__}  # its text can name a path

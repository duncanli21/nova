"""What the plugin runs of `tailscale`: `serve status`, `serve on` and `serve off`.

Only ever `serve`, only point at the plugin's own Unix socket, only HTTPS: Funnel is the one
mode that puts the assistant on the internet, and it is never named here. The program's own
output is read for its JSON alone and never shown or logged, since it carries machine and
account names.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from speakrail.plugin_api import child_env

# `tailscale serve status` answers over the local daemon's socket; a wedged one is given up on so
# a drawer poll cannot pile up behind it.
TIMEOUT_S = 8.0
# 443 is the port a browser reaches without writing one.
HTTPS_FLAG = "--https=443"
# What the owner runs once if the daemon refuses this account: the plugin never runs sudo.
OPERATOR = "sudo tailscale set --operator=$USER"
USAGE = "usage: tailscale status | tailscale serve on|off"


class ServeError(Exception):
    """The program could not be run, refused, or answered badly.

    The message is fixed text of ours: it never carries the program's output, which names
    machines and accounts.
    """


@dataclass(frozen=True)
class Status:
    """What `serve status` says of one host: where it sends visitors, and whether Funnel is on."""

    url: str = ""  # https://host, "" when that host has no handler
    target: str = ""  # the "/" proxy on that host, "" when there is none
    ours: bool = False  # the target is this plugin's socket
    funnel: bool = False
    others: tuple[str, ...] = ()  # every other handler's target on that host


def _run(binary: str, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [binary, *args],
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            # A child never gets Nova's secrets, as every other child of a plugin.
            env=child_env(),
        )
    except (OSError, subprocess.SubprocessError):
        raise ServeError("the tailscale program could not be run") from None


def _refused(proc: subprocess.CompletedProcess) -> ServeError:
    text = f"{proc.stderr}\n{proc.stdout}".casefold()
    if "operator" in text or "access denied" in text or "permission" in text:
        return ServeError(f"serve is not allowed for this account; run once: {OPERATOR}")
    return ServeError("tailscale serve did not answer")


def _proxy(entry: object, path: str) -> str:
    handlers = entry.get("Handlers") if isinstance(entry, dict) else None
    handler = handlers.get(path) if isinstance(handlers, dict) else None
    target = handler.get("Proxy") if isinstance(handler, dict) else None
    return target if isinstance(target, str) else ""


def _host(name: str) -> str:
    """`host:443` -> `host`; any other port stays as it is."""
    return name[: -len(":443")] if name.endswith(":443") else name


def read_status(data: object, our_target: str, wanted: str) -> Status:
    """What serve says of the host that carries `our_target`, or of the one named `wanted`.

    A host we did not set is not ours: its target and URL are left out, so a status line or a
    reset can never describe (or be decided by) another site's handler."""
    web = data.get("Web") if isinstance(data, dict) else None
    if not isinstance(web, dict):
        return Status()
    entries = [(name, entry) for name, entry in web.items() if _proxy(entry, "/")]
    chosen = next((name for name, entry in entries if _proxy(entry, "/") == our_target), "")
    if not chosen and wanted:
        chosen = next((name for name, _ in entries if name == wanted), "")
    if not chosen:
        # None of them is ours and none is the host we were told to look at: report only what
        # their handlers are, never one of them as this plugin's.
        return Status(
            others=tuple(
                target
                for _, entry in entries
                for target in [
                    handler.get("Proxy")
                    for handler in (entry.get("Handlers") or {}).values()
                    if isinstance(handler, dict) and isinstance(handler.get("Proxy"), str)
                ]
            )
        )
    entry = web[chosen]
    handlers = entry.get("Handlers") if isinstance(entry, dict) else {}
    handlers = handlers if isinstance(handlers, dict) else {}
    targets = [
        handler["Proxy"]
        for handler in handlers.values()
        if isinstance(handler, dict) and isinstance(handler.get("Proxy"), str)
    ]
    allowed = data.get("AllowFunnel")
    funnel = bool(allowed.get(chosen)) if isinstance(allowed, dict) else False
    if not funnel and isinstance(entry.get("AllowFunnel"), bool):
        funnel = entry["AllowFunnel"]
    return Status(
        url=f"https://{_host(chosen)}",
        target=_proxy(entry, "/"),
        ours=_proxy(entry, "/") == our_target,
        funnel=funnel,
        others=tuple(target for target in targets if target != our_target),
    )


def status(binary: str, socket: Path, hostname: str = "") -> Status:
    """What serve says now; raises `ServeError` when it cannot be asked."""
    proc = _run(binary, "serve", "status", "--json")
    if proc.returncode != 0:
        raise _refused(proc)
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        raise ServeError("tailscale serve status did not answer with JSON") from None
    return read_status(data, f"unix:{socket}", f"{hostname}:443" if hostname else "")


def turn_on(binary: str, socket: Path, hostname: str = "") -> None:
    """Point serve at the plugin's socket, in the background, over HTTPS.

    Refused while Funnel is on for that host: the page, its voice and `/v1/live` would then be
    reachable from the internet, and this plugin never turns Funnel on or off for anyone.
    """
    now = status(binary, socket, hostname)
    if now.funnel:
        raise ServeError(
            f"Funnel is on for {now.url}: turn it off first, with `tailscale funnel reset`, "
            "then turn serve on again"
        )
    proc = _run(binary, "serve", "--bg", HTTPS_FLAG, f"unix:{socket}")
    if proc.returncode != 0:
        raise _refused(proc)


def turn_off(binary: str, socket: Path, hostname: str = "") -> None:
    """Clear serve's config, but only while the plugin's own handler is all there is.

    `tailscale serve reset` clears the node's whole serve config, which may hold handlers the
    owner set by hand, so anything else is refused and left for them to remove.
    """
    now = status(binary, socket, hostname)
    if not now.target and not now.others:
        return
    if not now.ours or now.others:
        raise ServeError(
            "serve holds entries this plugin did not set, so it will not wipe them; "
            "clear them yourself with: tailscale serve reset"
        )
    proc = _run(binary, "serve", "reset")
    if proc.returncode != 0:
        raise _refused(proc)

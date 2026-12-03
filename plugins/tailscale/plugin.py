"""Tailscale: the assistant on your tailnet over HTTPS, tailnet only, with the tailnet logins you
list trusted as the owner, plus the drawer and the commands that run `tailscale serve`.

The plugin never uses Funnel, which is the one mode that puts the assistant on the internet, and
it never runs sudo: when the daemon refuses this account it says the one command the owner runs.
Trust is decided in core: it serves this plugin's own Unix socket, which a browser cannot open,
and asks `trust` below only about requests that arrived there.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import string
from pathlib import Path

from speakrail.plugin_api import Listener, Plugin, TrustRequest

from . import serve

plugin = Plugin()

# The socket core opens for this plugin; serve alone is pointed at it (never at the loopback port).
# It goes in a folder of its own, which core makes 0700: nothing else may put a socket there.
SOCKET_FOLDER = "ingress"
SOCKET_NAME = "ingress.sock"
# A tailscale login: an email or a username, one word, no spaces.
LOGIN_NAME = re.compile(r"\S+")
# The tailnet's own DNS name, as `tailscale serve status` shows it.
TAILNET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*\.ts\.net", re.IGNORECASE)
# Where serve says who is visiting; believed only on this plugin's socket, never on the port.
LOGIN_HEADER = "tailscale-user-login"
# serve marks a Funnel request with this: whatever it carries is never trusted.
FUNNEL_HEADER = "tailscale-funnel-request"
# Tailscale folds a login case with ASCII only, so a Unicode fold here would let two different
# names match (the Kelvin sign folding to k, for one); non-ASCII logins are Q-encoded by serve
# and never arrive as themselves.
ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def _fold(login: str) -> str:
    return login.strip().translate(ASCII_LOWER)


def socket_path(ctx) -> Path:
    """Where core serves this plugin's listener; it must match `listener` below."""
    return ctx.data_dir / SOCKET_FOLDER / SOCKET_NAME


def _binary(ctx) -> str:
    return str(ctx.config["binary"]).strip()


def _hostname(ctx) -> str:
    return str(ctx.config["hostname"]).strip()


def _logins(ctx) -> tuple[str, ...]:
    return tuple(ctx.config["trusted_logins"])


@plugin.check
def ready(ctx) -> str | None:
    """The program must exist and the settings must name only what they may name."""
    binary = _binary(ctx)
    if not binary:
        return "binary is not set"
    if not (Path(binary).is_file() or shutil.which(binary)):
        return "the tailscale program was not found"
    host = _hostname(ctx)
    if host and not TAILNET_NAME.fullmatch(host):
        return "hostname must be a tailnet name like host.tailnet.ts.net"
    if not all(LOGIN_NAME.fullmatch(login) for login in _logins(ctx)):
        return "every trusted login must be text without spaces"
    return None


@plugin.listener("tailscale")
def listener(ctx) -> Listener:
    """The socket serve alone is pointed at; the trust provider is asked only on it."""
    host = _hostname(ctx)
    return Listener(unix_path=socket_path(ctx), origins=(host,) if host else ())


@plugin.trust("tailscale")
def trust(request: TrustRequest, config) -> bool:
    """Whether this tailnet visitor is one of the listed logins.

    Core asks only about requests on the socket above, so the header is serve's own here; a
    forged one on the loopback port never reaches this. A Funnel request is refused however it
    is addressed.
    """
    if request.headers.get(FUNNEL_HEADER):
        return False
    login = request.headers.get(LOGIN_HEADER, "").strip()
    if not login:
        return False
    listed = {_fold(str(name)) for name in config["trusted_logins"]}
    return _fold(login) in listed


def status_lines(ctx) -> tuple[int, list[str]]:
    """The status command's lines and exit code; never the program's own text."""
    try:
        now = serve.status(_binary(ctx), socket_path(ctx), _hostname(ctx))
    except serve.ServeError as error:
        return 1, [f"error: {error}"]
    lines = []
    if not now.target and now.others:
        lines.append("serve: on for another site, not this plugin's socket (left alone)")
    elif not now.target:
        lines.append("serve: off")
    elif now.ours:
        lines.append(f"serve: on {now.url} (tailnet only)")
    else:
        lines.append(
            f"serve: on {now.url} -> {now.target} "
            "(the port, not the plugin's own socket: no login trust)"
        )
    if now.others:
        lines.append(f"serve: {len(now.others)} other target(s) on that host, left alone")
    if now.funnel:
        lines.append(f"funnel: on for {now.url} (this plugin never turns it on; turn it off)")
    lines.append(f"trusted logins: {len(_logins(ctx))}")
    return 0, lines


def turn(ctx, on_off: str) -> tuple[bool, str]:
    """Run `serve on|off` and say what serve does now; never an exception into a command."""
    binary, sock, host = _binary(ctx), socket_path(ctx), _hostname(ctx)
    try:
        if on_off == "on":
            serve.turn_on(binary, sock, host)
        else:
            serve.turn_off(binary, sock, host)
        now = serve.status(binary, sock, host)
    except serve.ServeError as error:
        return False, str(error)
    return True, f"serve: on {now.url}" if now.ours else "serve: off"


@plugin.command("status", "show whether serve exposes the assistant and its URL")
def status_command(ctx, args) -> int:
    if args:
        print(serve.USAGE)
        return 2
    code, lines = status_lines(ctx)
    for line in lines:
        print(line)
    return code


@plugin.command("serve", "serve on|off: expose the assistant to your tailnet over HTTPS")
def serve_command(ctx, args) -> int:
    words = [word.strip().casefold() for word in args]
    if "funnel" in words:
        # Refused before anything runs: Funnel is the one mode that leaves the tailnet.
        print("funnel is not available: this plugin never exposes the assistant to the internet")
        return 2
    if words not in (["on"], ["off"]):
        print(serve.USAGE)
        return 2
    ok, message = turn(ctx, words[0])
    print(message)
    return 0 if ok else 1


@plugin.panel("Tailscale")
def panel(ctx) -> list[dict]:
    # Sync, so it runs on a thread: asking the daemon must not hold the event loop.
    count = len(_logins(ctx))
    trust_row = {
        "id": "trust",
        "text": f"Trusted logins: {count}" if count else "Trusted logins: none",
        "detail": (
            "trusted_logins in nova.toml; every other tailnet visitor gets the keyless session "
            "(no agents, no drawer)"
        ),
    }
    try:
        now = serve.status(_binary(ctx), socket_path(ctx), _hostname(ctx))
    except serve.ServeError as error:
        return [{"id": "serve", "text": "Serve: unknown", "detail": str(error)}, trust_row]
    if now.ours:
        row = {
            "id": "serve",
            "text": f"Serve: on {now.url}",
            "detail": "tailnet only, HTTPS; a trusted login opens without the key",
            "actions": ["serve_off"],
        }
    elif now.target:
        row = {
            "id": "serve",
            "text": f"Serve: on {now.url}",
            "detail": f"points at {now.target}, not the plugin's own socket",
            "actions": ["serve_on"],
        }
    elif now.others:
        row = {
            "id": "serve",
            "text": "Serve: on for another site",
            "detail": "not this plugin's socket, so no tailnet login is trusted through it",
            "actions": ["serve_on"],
        }
    else:
        row = {
            "id": "serve",
            "text": "Serve: off",
            "detail": "turn it on to reach the assistant on your tailnet, HTTPS only",
            "actions": ["serve_on"],
        }
    return [row, trust_row]


@plugin.action("serve_on", label="Turn on", confirm="Expose {name} to your tailnet over HTTPS?")
async def serve_on(ctx, row_id: str) -> dict:
    ok, message = await asyncio.to_thread(turn, ctx, "on")
    return {"serve": "on", "message": message} if ok else {"error": message}


@plugin.action("serve_off", label="Turn off", confirm="Stop serving {name} on your tailnet?")
async def serve_off(ctx, row_id: str) -> dict:
    ok, message = await asyncio.to_thread(turn, ctx, "off")
    return {"serve": "off", "message": message} if ok else {"error": message}

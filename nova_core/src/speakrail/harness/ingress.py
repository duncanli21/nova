# Modified by the Nova project; see nova_core/CHANGES.md.
"""The Unix sockets a plugin's listener names, served beside the main one.

A proxy on this computer forwards its requests to one; the server gives it the same routes, and
tags each request with the listener's name and origins, which only the access check and the
Origin check read. A web page in any browser can reach a loopback port and send any header; it
cannot open a Unix socket, so this is where a proxy's identity headers may be believed.

The socket is private to the account Nova runs as, and so is the folder that holds it: it is
bound and chmodded before anything can connect, inside a folder this account created and alone
can reach, which another account cannot replace with a socket of its own.
"""

from __future__ import annotations

import logging
import os
import socket
import stat
from collections.abc import Callable, Sequence
from pathlib import Path

from aiohttp import web

from ..gateway.live import TAG_LISTENER, TAG_ORIGINS  # noqa: F401 re-export (tests read them)
from ..plugin_api import Listener

log = logging.getLogger(__name__)
# The socket is opened by this account only: a socket's mode is what a connect is checked against.
SOCKET_MODE = 0o600
# The socket's own folder: nobody else may list it, so nobody else can replace what is in it.
FOLDER_MODE = 0o700
# A connect is checked against the socket's mode, so it must be 0600 before the first listen: the
# umask is narrowed around bind and chmod, since a permissive one would make it world-writable.
BIND_UMASK = 0o077
# How many connections the kernel may queue before accept; one page's sockets and the proxy's.
BACKLOG = 128
# A live socket takes a connection at once; one left by a crash refuses it.
CONNECT_TIMEOUT_S = 0.5


def own_uid() -> int:
    """The account this process runs as; a seam for the tests."""
    return os.geteuid()


# What serve puts on a request it let in from the internet when Funnel is on; such a request is
# refused here, before any route sees it, whatever the plugin's trust says.
FUNNEL_HEADER = "Tailscale-Funnel-Request"


def _tag(name: str, origins: tuple[str, ...]):
    @web.middleware
    async def tag(request, handler):
        if request.headers.get(FUNNEL_HEADER):
            return web.json_response({"error": "this listener never serves Funnel"}, status=403)
        request[TAG_LISTENER] = name
        request[TAG_ORIGINS] = origins
        return await handler(request)

    return tag


def _listening(path: Path) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(CONNECT_TIMEOUT_S)
    try:
        probe.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def _ours(info: os.stat_result) -> bool:
    return stat.S_ISSOCK(info.st_mode) and info.st_uid == own_uid()


def _folder(folder: Path, *, exact: bool, make: bool) -> None:
    """Refuse a folder other accounts can reach or replace; `make` creates it 0700 if it is not
    there. `exact` is the socket's own folder, which no one else may even list."""
    if make and not folder.exists():
        folder.mkdir(mode=FOLDER_MODE, parents=False)
        os.chmod(folder, FOLDER_MODE)
    info = os.lstat(folder)
    if stat.S_ISLNK(info.st_mode):
        raise OSError("the folder it goes in is a symlink")
    if not stat.S_ISDIR(info.st_mode):
        raise OSError("the path it goes in is not a folder")
    if info.st_uid != own_uid():
        raise OSError("the folder it goes in belongs to another account")
    open_bits = 0o077 if exact else 0o022
    if stat.S_IMODE(info.st_mode) & open_bits:
        raise OSError("the folder it goes in is open to other accounts")


def _clear(path: Path) -> None:
    """Remove the socket file a crash left; never a file of any other kind, never one another
    server is listening on, and never one another account left."""
    if not path.exists() and not path.is_symlink():
        return
    info = os.lstat(path)
    if not _ours(info):
        raise OSError("a file that is not this account's socket is in the way")
    if _listening(path):
        raise OSError("another server is listening on it")
    path.unlink()


def _bind(path: Path) -> socket.socket:
    """A listening socket at `path`, 0600 from the moment it has a name: the umask narrowed so
    the file cannot be created open to others, and chmodded before the first listen, so a
    connection that arrives before `start` returns finds the private mode, not a loose one."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(BIND_UMASK)
    try:
        sock.bind(str(path))
        os.chmod(path, SOCKET_MODE)
        sock.listen(BACKLOG)
    except OSError:
        sock.close()
        raise
    finally:
        os.umask(old)
    return sock


async def start(
    listeners: Sequence[tuple[str, Listener]], routes: Callable[[web.Application], None]
) -> list[tuple[web.AppRunner, Path]]:
    """Serve `routes` on each listener's socket; one that cannot open is logged and left out, so
    the main listener and every other plugin carry on. Returns what `stop` takes."""
    started: list[tuple[web.AppRunner, Path]] = []
    for name, listener in listeners:
        path = listener.unix_path
        try:
            _folder(path.parent, exact=True, make=True)
            _folder(path.parent.parent, exact=False, make=False)
            _clear(path)
        except OSError as error:
            log.error("listener %s: not opened (%s)", name, type(error).__name__)
            continue
        app = web.Application(middlewares=[_tag(name, listener.origins)])
        routes(app)
        runner = web.AppRunner(app, handle_signals=False, access_log=None)
        sock = None
        try:
            await runner.setup()
            sock = _bind(path)
            await web.SockSite(runner, sock).start()
        except OSError as error:
            if sock is not None:
                sock.close()
            await runner.cleanup()
            if path.exists() and _ours(os.lstat(path)):
                path.unlink()
            log.error("listener %s: not opened (%s)", name, type(error).__name__)
            continue
        started.append((runner, path))
    return started


async def stop(started: Sequence[tuple[web.AppRunner, Path]]) -> None:
    """Stop serving each socket and remove its file, which aiohttp leaves behind."""
    for runner, path in started:
        await runner.cleanup()
        if path.exists() and _ours(os.lstat(path)):
            path.unlink()

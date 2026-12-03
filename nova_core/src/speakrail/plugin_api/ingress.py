"""Trust for requests that arrive on a socket only a local proxy can reach.

A proxy on this computer that speaks for a network forwards its requests to a Unix socket the
server listens on. A web page in any browser can reach a loopback port and send any header it
likes; it cannot open a Unix socket, and another account cannot open one this account made
private. So a request that arrives on such a socket is the proxy's, and the identity it names in
its headers may be believed. A plugin registers the socket (`Plugin.listener`) and the one test
that decides which of those identities it believes (`Plugin.trust`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

# The name goes into log lines and the registry only, never into a URL or a file name.
LISTENER_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
# An origin is a bare host name as a browser writes one, without scheme, port or path.
ORIGIN_HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")


@dataclass(frozen=True)
class Listener:
    """A Unix socket core listens on for a local proxy, set up by the plugin that names it.

    `unix_path` must be in the plugin's own data folder: a socket there is the plugin's to give,
    and none else's. `origins` are host names a browser page may come from when the proxy carries
    its requests: a proxy may rewrite the Host header, so core's Origin check accepts one of
    these instead. Empty means the proxy keeps the visitor's own host name.
    """

    unix_path: Path
    origins: tuple[str, ...] = ()


@dataclass(frozen=True)
class TrustRequest:
    """What a trust provider is told about one request: facts, never the request itself.

    `listener` is the name the plugin registered. `peer` is the connection's network address,
    None for a Unix socket, which has none. `host` is the Host header as it arrived. `headers`
    holds every header with a lower-case name, so `headers.get("x-name")` works as written. The
    provider is given the plugin's own `[config]` beside it, so it keeps no state.
    """

    listener: str
    peer: str | None
    host: str
    headers: Mapping[str, str]

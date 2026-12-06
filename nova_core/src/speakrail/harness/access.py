"""The page's access key: core's own check, used by the websocket and the drawer."""

from __future__ import annotations

import hmac
import ipaddress
import math
import time

from aiohttp import web

from ..config import CFG, secret
from ..gateway.control import local_host
from ..gateway.live import listener_of, origin_allowed


def _bytes(text: str) -> bytes:
    # surrogatepass: aiohttp and the process environment hand over bytes that are not UTF-8 as
    # lone surrogates, and a check must answer False to them rather than raise.
    return text.encode("utf-8", "surrogatepass")


# Headers a proxy adds; one that adds none cannot be told from a local client.
PROXY_HEADERS = ("forwarded", "x-real-ip", "via")


def proxied(request) -> bool:
    """Whether the request carries a header only a proxy adds."""
    return any(
        name.lower() in PROXY_HEADERS or name.lower().startswith("x-forwarded-")
        for name in request.headers
    )


def peer_is_loopback(request) -> bool:
    """Whether the socket the request arrived on is a connection from this computer. The peer
    address of the socket, not a header: a client on the network can send any Host."""
    transport = getattr(request, "transport", None)
    peer = transport.get_extra_info("peername") if transport is not None else None
    if not isinstance(peer, tuple) or not peer:
        return False  # a Unix socket (a plugin's proxy) or no socket at all
    try:
        address = ipaddress.ip_address(str(peer[0]).split("%")[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_loopback


def desktop_client(request, key_ok: bool) -> bool:
    """Whether a client may act on this computer's desktop (type into a window, read what is
    highlighted): it is trusted (`key_ok`: the access key, or no key required on loopback), came
    in on the main listener from a loopback socket, names this machine, and went through no proxy.
    A tailnet, LAN or proxied client never passes, whatever it sends."""
    return bool(
        key_ok
        and request is not None
        and not listener_of(request)
        and peer_is_loopback(request)
        and local_host(request)
        and not proxied(request)
    )


def open_request(request) -> bool:
    """With the key not required: a request is trusted only when it names this machine and did not
    come through a proxy. The bind address is not enough: a rebinding site or a reverse proxy on
    this computer reaches the loopback socket with another Host or a forwarding header."""
    if request is None or CFG.require_key or not local_host(request):
        return False
    return not proxied(request)


def check_key(given: str | None, request=None) -> bool:
    if open_request(request):
        return True
    if _trusted_here(request):
        return True
    return _key_opens(given)


def _key_opens(given: str | None) -> bool:
    """Whether the access key alone let a request in."""
    key = secret("SPEAKRAIL_ACCESS_KEY").strip()
    # In constant time, so how fast it answers does not tell a guess's right characters; on
    # bytes, which compare_digest takes whatever the characters are.
    return bool(key) and bool(given) and hmac.compare_digest(_bytes(given.strip()), _bytes(key))


def _trusted_here(request) -> bool:
    """Whether a plugin's trust provider trusts this request, from the socket it arrived on.

    It can only add: the key is compared either way, and a request on the main listener has no
    listener name, so a header forged to the loopback port never reaches a provider.

    What a provider trusts is the device, not the page: its login header names whoever the proxy
    saw connect, and anything else running on that device can send a request too. So a request
    that does something (a mutation, a websocket) is trusted only when the browser says it is the
    page itself; otherwise the key is required, as for every other client.
    """
    if not provider_trust(request):
        return False
    return not _acts(request) or _page_itself(request)


def provider_gave(given: str | None, request) -> bool:
    """Whether a plugin's provider, and not the key, is what let a request in.

    A key that is given and right always counts first, so a session opened with it keeps the
    session its key gave: a provider that later says no must never end that one."""
    if request is None or not listener_of(request) or _key_opens(given):
        return False
    return _trusted_here(request)


def provider_trust(request) -> bool:
    """Whether the provider of the listener this request arrived on trusts it, now.

    Asked again for every control message of a live session (server.py), so a listener that is
    no longer there, or a provider that changed its mind, ends a session it once trusted."""
    name = listener_of(request) if request is not None else ""
    if not name:
        return False
    # Imported here: the registry is built after the harness modules load.
    from .. import plugins

    return plugins.trusted(name, request)


def _acts(request) -> bool:
    """Whether this request can change something or open a session."""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        return True
    return request.headers.get("Upgrade", "").strip().lower() == "websocket"


def _page_itself(request) -> bool:
    """Whether the browser says this request comes from the page served here: a fetch site only
    browsers set, or the Origin a cross-site request could not fake."""
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        return site.strip().lower() == "same-origin"
    # No Origin is not "not a browser" here: it is a client that cannot prove where it comes from.
    return request.headers.get("Origin") is not None and origin_allowed(request)


# Guessing the key through the check endpoint: a few wrong keys are answered at once (a typo, a
# stale saved key), then each further wrong key doubles the wait from BASE_DELAY_S up to
# MAX_DELAY_S, about one try a minute. Per process and not per address: behind a proxy every
# visitor has the same address.
FREE_TRIES = 5
BASE_DELAY_S = 1
MAX_DELAY_S = 60
_now = time.monotonic  # replaced in tests
_failures = 0
_locked_until = 0.0


async def check_endpoint(request: web.Request) -> web.Response:
    """POST {"key": ...} -> {"ok": true} (200), {"ok": false} (401, or 429 with Retry-After
    while a guesser waits). Nothing else is said, and nothing here reads or saves the key."""
    global _failures, _locked_until
    if not origin_allowed(request):
        return web.json_response({"error": "this origin may not use this server"}, status=403)
    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"error": "bad JSON"}, status=400)
    given = body.get("key") if isinstance(body, dict) else None
    if not isinstance(given, str) or not given.strip():
        # What a page asks on load to learn whether it needs a key at all: not a guess.
        open_page = check_key(None, request)
        return web.json_response({"ok": open_page}, status=200 if open_page else 401)
    wait = _locked_until - _now()
    if wait > 0:  # not compared: an answer during the wait would still be a guess made
        return web.json_response(
            {"ok": False}, status=429, headers={"Retry-After": str(math.ceil(wait))}
        )
    if check_key(given, request):
        _failures = 0
        return web.json_response({"ok": True})
    _failures += 1
    if _failures >= FREE_TRIES:
        _locked_until = _now() + min(BASE_DELAY_S * 2 ** (_failures - FREE_TRIES), MAX_DELAY_S)
    return web.json_response({"ok": False}, status=401)


# Nothing throttles a guess on /ws or /api, so the key's length is the defence: 24 characters of
# a random urlsafe string is far beyond guessing, and `secrets.token_urlsafe(32)` gives 43.
MIN_KEY_CHARS = 24


def key_strength_problem(key: str, require_key: bool) -> str:
    """The message for a key that is required and empty or shorter than MIN_KEY_CHARS, else "".

    Its own function so a read-only check (`novactl.sh doctor`) can say the same thing without
    raising; the message never holds the key."""
    if not require_key or len(key.strip()) >= MIN_KEY_CHARS:
        return ""
    return (
        f"SPEAKRAIL_ACCESS_KEY is empty or shorter than {MIN_KEY_CHARS} characters. Make one with: "
        "python3 -c 'import secrets;print(secrets.token_urlsafe(32))' and put it in secrets.env "
        "as SPEAKRAIL_ACCESS_KEY=<that>. (Or set access.require_key = false, loopback only.)"
    )


def check_key_strength(require_key: bool) -> None:
    """ValueError when the key is required and the configured one is empty or shorter than
    MIN_KEY_CHARS; the message never holds the key."""
    if problem := key_strength_problem(secret("SPEAKRAIL_ACCESS_KEY"), require_key):
        raise ValueError(problem)


def is_loopback(host: str) -> bool:
    name = host.strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:  # another name, or empty (every interface): not this computer alone
        return False


def check_binding(host: str, require_key: bool) -> None:
    """ValueError when the key is not required and `host` can be reached from beyond this
    computer: every page would be trusted, and a trusted page runs agents that can run code."""
    if require_key or is_loopback(host):
        return
    raise ValueError(
        f"access.require_key = false is refused while the web interface listens on {host!r}, "
        "which other computers can reach. Set stack.ui_host to 127.0.0.1, or remove "
        "access.require_key (NOVA_REQUIRE_KEY) so the access key is required."
    )

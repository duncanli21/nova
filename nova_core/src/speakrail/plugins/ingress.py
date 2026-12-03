"""The sockets a plugin sets up for a local proxy, and who is trusted on them.

Core serves each one beside the main listener (`harness/ingress.py`) and, for a request that
arrives there, asks the plugin's one provider whether this visitor is trusted. A provider can
only add trust: the access key is checked first and on every request, and a request on the main
listener never reaches a provider at all.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import MappingProxyType

from ..plugin_api import Listener, TrustRequest
from ..plugin_api.ingress import ORIGIN_HOST
from .registry import PLUGIN_ERRORS, Loaded, Registry, current, log


def _path_problem(path: object, data_dir: Path) -> str:
    """Why the socket cannot be served there, or ""."""
    if not isinstance(path, Path) or not path.is_absolute():
        return "unix_path must be an absolute Path"
    if path.name in ("", ".", ".."):
        return "unix_path must name a socket file"
    try:
        # Resolved as a folder, which exists: the socket itself is made later.
        parent, home = Path(os.path.realpath(path.parent)), Path(os.path.realpath(data_dir))
    except OSError:
        return "unix_path could not be read"
    # Its own folder inside the data folder is what core makes 0700 (harness/ingress.py); the
    # data folder itself is only taken if it is already that private.
    if parent != home and parent.parent != home:
        return "the socket must be in the plugin's data folder"
    return ""


def _origins_problem(origins: object) -> str:
    if not isinstance(origins, tuple) or not all(
        isinstance(origin, str) and ORIGIN_HOST.fullmatch(origin) for origin in origins
    ):
        return "origins must be bare host names, with no scheme, port or path"
    return ""


def listener_problem(
    loaded: Loaded, context, registry: Registry
) -> tuple[str, dict[str, Listener]]:
    """Why the plugin's listeners cannot be served, or "", and the ones it declared.

    A listener nobody trusts is refused rather than opened: a socket that adds no trust is a
    surface with no use. A factory that returns None offers no socket this load (the plugin still
    loads, and nothing is trusted on its name), and one claimed by an earlier plugin is refused,
    so no request can be trusted by two plugins' rules at once.
    """
    plugin = loaded.plugin
    if not plugin.listeners:
        return "", {}
    for name in plugin.listeners:
        if name not in plugin.trusts:
            return f"listener {name!r} has no trust provider: a socket nobody trusts", {}
        if (owner := registry.owner_of_listener(name)) is not None:
            return f"listener {name!r} is already provided by plugin {owner!r}", {}
    try:
        ctx = context(loaded)
        data_dir = Path(ctx.data_dir)
    except PLUGIN_ERRORS as error:
        return f"no context could be built: {type(error).__name__}", {}
    built: dict[str, Listener] = {}
    for name, make in plugin.listeners.items():
        try:
            listener = make(ctx)
        except PLUGIN_ERRORS as error:
            return f"listener {name!r} failed ({type(error).__name__})", {}
        if listener is None:
            continue  # not offered this load; nothing is trusted on the name
        if not isinstance(listener, Listener):
            return f"listener {name!r} must return a Listener or None", {}
        if problem := _path_problem(listener.unix_path, data_dir):
            return f"listener {name!r}: {problem}", {}
        if problem := _origins_problem(listener.origins):
            return f"listener {name!r}: {problem}", {}
        built[name] = listener
    return "", built


def ingress_listeners() -> list[tuple[str, Listener]]:
    """The sockets to serve now: each listener's name and where it goes."""
    return current().ingress_listeners()


def _complain(loaded: Loaded, name: str, error: type[BaseException]) -> None:
    plugin = loaded.manifest.name
    registry = current()
    if plugin not in registry.trust_complaints:
        registry.trust_complaints.add(plugin)
        log.warning(
            "plugin %s: the trust provider for listener %r failed (%s); no trust was added",
            plugin,
            name,
            error.__name__,
        )


def trusted(name: str, request) -> bool:
    """Whether the plugin serving listener `name` trusts this request.

    Only the request's facts go to the provider (its listener, peer, host and lower-case
    headers), with the plugin's own config. Anything but a plain True adds no trust, and a
    provider that raises is logged once and adds none either.
    """
    found = current().ingress_provider(name)
    if found is None:
        return False
    loaded, provider = found
    facts = TrustRequest(
        listener=name,
        peer=getattr(request, "remote", None) or None,
        host=getattr(request, "host", "") or "",
        headers=MappingProxyType(
            {str(key).lower(): str(value) for key, value in request.headers.items()}
        ),
    )
    try:
        return provider(facts, loaded.config) is True
    except PLUGIN_ERRORS as error:
        _complain(loaded, name, type(error))
        return False

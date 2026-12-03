"""The registration checks `Plugin` runs, and the argument filter built on the same reading."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from types import MappingProxyType

from .errors import PluginError

# The one argument a lead tool declares (`Plugin.tool(..., lead=True)`): core reads only it.
LEAD_ARGS = MappingProxyType({"query": "string"})


def _label(fn) -> str:
    return getattr(fn, "__name__", repr(fn))


def _require_arity(kind: str, fn, count: int) -> None:
    """A function that cannot take the documented arguments would only fail when called."""
    try:
        inspect.signature(fn).bind(*[None] * count)
    except TypeError:
        raise PluginError(
            f"{kind} {_label(fn)!r} must accept {count} positional argument(s)"
        ) from None
    except ValueError:
        return  # no signature to inspect (a builtin): trust it


def _require_text(kind: str, value) -> None:
    if not isinstance(value, str) or not value.strip():
        raise PluginError(f"{kind} must be non-empty text")


def _require_sync(kind: str, fn) -> None:
    # Core calls these without awaiting, so a coroutine would never run.
    if inspect.iscoroutinefunction(fn):
        raise PluginError(f"{kind} {_label(fn)!r} must be a sync function, not async")


def _declared(spec: Mapping | Callable) -> set[str]:
    """Argument names a spec declares; `parameters` wins over `args` (as toolschema does). A spec
    callable is a lead tool's, which declares only LEAD_ARGS (checked at load)."""
    if callable(spec):
        return set(LEAD_ARGS)
    parameters = spec.get("parameters")
    if isinstance(parameters, dict):
        properties = parameters.get("properties")
        return set(properties) if isinstance(properties, dict) else set()
    args = spec.get("args")
    return {name.rstrip("?") for name in args} if isinstance(args, dict) else set()


def _check_signature(name: str, fn, spec: Mapping) -> None:
    params = list(inspect.signature(fn).parameters.values())
    if not params or params[0].kind not in (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ):
        raise PluginError(f"tool {name!r} must take the context as its first parameter")
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params):
        return
    accepted = {
        p.name
        for p in params[1:]
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    for arg in sorted(_declared(spec) - accepted):
        raise PluginError(f"tool {name!r} declares argument {arg!r} but its function lacks it")

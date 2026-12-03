"""The check every tool result passes before the session sees it, and the shape a long
background task's answer must have."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from itertools import islice

from .registry import PLUGIN_ERRORS

# A tool result is something a voice model reads: more than this, or nested deeper, is a mistake.
MAX_RESULT_NODES = 5000
MAX_RESULT_DEPTH = 32
# A result is read by a voice model, and tokenising megabytes would block the event loop.
MAX_RESULT_CHARS = 32_000
_TOO_LARGE = f"too large (over {MAX_RESULT_CHARS} characters)"
# What the voice model reads of a long task's answer: the cuts the old runners made.
ANSWER_MAX_CHARS = 1500
ERROR_MAX_CHARS = 400
# A confidence is one word: high, medium or low.
CONFIDENCE_MAX_CHARS = 20
_ANSWER_CUTS = {
    "answer": ANSWER_MAX_CHARS,
    "error": ERROR_MAX_CHARS,
    "confidence": CONFIDENCE_MAX_CHARS,
}
_ANSWER_SHAPES = (["answer"], ["error"], ["answer", "confidence"])  # the keys, sorted


def cut(text: str, most: int | None) -> str:
    """The first `most` characters (None: all of them), by the base type's slice: a str subclass
    runs no code."""
    return str.__getitem__(text, slice(0, most))


def usable_answer(value: object, *, whole: bool = False) -> dict | None:
    """A long task's answer as the model may read it, or None.

    It is a dict with exactly one non-blank text `answer` or `error`; a text `confidence` may go
    with an answer only, and comes back after it whatever the provider's order. The check reads
    at most three keys and each value by its base type only, and cuts every text before
    `vet_result` sees the copy. With `whole=True` (a code job's answer, which the plugin reads
    and the model never does) the texts are kept whole and no size limit applies: the copy is
    plain `str` values under the fixed keys.
    """
    if not isinstance(value, dict):
        return None
    keys = list(islice(dict.__iter__(value), len(_ANSWER_CUTS)))
    # Exact str first: a subclass key's own comparison never runs.
    if not all(type(key) is str and key in _ANSWER_CUTS for key in keys):
        return None
    if sorted(keys) not in _ANSWER_SHAPES:
        return None
    texts = [dict.__getitem__(value, key) for key in keys]
    if not all(isinstance(text, str) for text in texts):
        return None
    given = dict(zip(keys, texts, strict=True))
    # _ANSWER_CUTS's order, never the provider's: the model reads one shape per outcome.
    limits = dict.fromkeys(_ANSWER_CUTS) if whole else _ANSWER_CUTS
    plain = {key: cut(given[key], most) for key, most in limits.items() if key in given}
    if not all(text.strip() for text in plain.values()):
        return None
    if whole:
        return plain
    vetted = vet_result(plain)
    return None if isinstance(vetted, str) else vetted


@dataclass
class _Walk:
    """What the walk over one result has visited so far."""

    nodes: int = 0
    chars: int = 0


def vet_result(result: object) -> dict | str:
    """A result as the session will get it, or the reason it is refused (never the value).

    The walk reads each of the plugin's containers once, within the limits, and builds a plain copy
    of what it read; the encoding and everything after it use that copy, never the plugin's own
    objects. The encoding then makes the copy the session receives (frozen against later changes
    by the plugin) and runs the calls the session makes later on it, so what passes cannot raise
    there whatever the value is.
    """
    # Imported here: harness modules import this one.
    from ..harness import protocol

    try:
        if not isinstance(result, dict):
            return f"a {type(result).__name__}, not a dict"
        problem, plain = _shape_problem(result, 1, _Walk())
        if problem:
            return problem
        text = json.dumps(plain, ensure_ascii=False, allow_nan=False)
        if len(text) > MAX_RESULT_CHARS:
            return _TOO_LARGE
        text.encode("utf-8")
        copy = json.loads(text)
        protocol.tool_result_text("tool", copy).encode("utf-8")
        json.dumps(copy)
    except PLUGIN_ERRORS as error:  # whatever the walk or encoders raise, the session would too
        if isinstance(error, RecursionError | ValueError | TypeError | UnicodeError):
            return f"cannot be encoded ({type(error).__name__})"
        return "cannot be read"
    return copy


def _shape_problem(value: object, depth: int, walk: _Walk) -> tuple[str, object]:
    """The first problem with the shape or size of `value` (counted over the whole walk) and a
    plain copy of it: dict, list, str, int, float, bool or None only. A tuple becomes a list, as
    the encoder always made it; a subclass becomes its base type."""
    walk.nodes += 1
    if walk.nodes > MAX_RESULT_NODES:
        return f"too large (over {MAX_RESULT_NODES} values)", None
    if isinstance(value, float) and not math.isfinite(value):
        return "a number that is not finite", None
    # Sizes and copies both come from the base types' own methods, so a subclass's overrides are
    # never run: what is counted is what is copied.
    if isinstance(value, str):
        walk.chars += str.__len__(value)
    elif isinstance(value, int):
        walk.chars += int.bit_length(value) * 3 // 10 + 1  # digits, without converting to text
    if walk.chars > MAX_RESULT_CHARS:
        return _TOO_LARGE, None
    if value is None or isinstance(value, bool):
        return "", value
    if isinstance(value, str):
        return "", str.__str__(value)
    if isinstance(value, int):
        return "", int.__int__(value)
    if isinstance(value, float):
        return "", float.__float__(value)
    if not isinstance(value, dict | list | tuple):
        return f"a value of type {type(value).__name__}", None
    if depth > MAX_RESULT_DEPTH:
        return f"nested more than {MAX_RESULT_DEPTH} levels", None
    return _container_copy(value, depth, walk)


def _container_copy(value: dict | list | tuple, depth: int, walk: _Walk) -> tuple[str, object]:
    """`_shape_problem` for a container: each is iterated once, and only as far as the limit."""
    # Each child counts as a node, so reading one more than the nodes left already proves the
    # value is over the limit; a container that never ends is not read to its end.
    most = MAX_RESULT_NODES - walk.nodes + 1
    if isinstance(value, dict):
        keys = list(islice(iter(value), most))
        if bad := {type(key).__name__ for key in keys if not isinstance(key, str)}:
            return f"keys of type {', '.join(sorted(bad))}, not str", None
        walk.chars += sum(str.__len__(key) for key in keys)
        if walk.chars > MAX_RESULT_CHARS:  # before a value is read or a key copied
            return _TOO_LARGE, None
        children = list(islice(iter(value.values()), most))
        plain_keys = [str.__str__(key) for key in keys]
    else:
        children = list(islice(iter(value), most))
        plain_keys = None
    copies = []
    for child in children:
        problem, plain = _shape_problem(child, depth + 1, walk)
        if problem:
            return problem, None
        copies.append(plain)
    if plain_keys is None:
        return "", copies
    return "", dict(zip(plain_keys, copies, strict=False))  # keys and values are read apart

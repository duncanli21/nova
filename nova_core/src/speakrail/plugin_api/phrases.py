"""Spoken phrases a plugin registers (`Plugin.phrase`) or makes (`Plugin.phrase_maker`): how one
is read and what is kept of it."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass

from ._checks import _require_arity, _require_sync
from .errors import PluginError

# The longest phrase a plugin may register, and so how many heard words core keeps to match on.
PHRASE_MAX_WORDS = 6


@dataclass(frozen=True)
class Phrase:
    text: str  # as the plugin wrote it: what its handler is given
    words: tuple[str, ...]  # as core compares it with what the user says
    fn: Callable


def phrase_words(text: str) -> tuple[str, ...]:
    """`text` as core compares it: lower case, letters and digits only, apostrophes and hyphens
    dropped and a comma inside a number too. Core's `cascade.heard_words` reads the user's words
    by the same rules (a test keeps the two alike); this module imports no core."""
    text = re.sub(r"(?<=\d),(?=\d)", "", text.lower().replace("-", "").replace("'", ""))
    return tuple(re.findall(r"[a-z]+|\d+", text))


def phrase_key(text: object) -> tuple[str, ...]:
    """The words of a phrase a plugin registers; PluginError when it could never be matched."""
    if not isinstance(text, str):
        raise PluginError(f"a phrase must be text, not {type(text).__name__}")
    if not text.strip():
        raise PluginError("a phrase must be non-empty text")
    words = phrase_words(text)
    if not words:
        raise PluginError(f"phrase {text!r} has no letters or digits")
    if len(words) > PHRASE_MAX_WORDS:
        raise PluginError(f"phrase {text!r} is longer than {PHRASE_MAX_WORDS} words")
    return words


def made_phrases(
    made: object, taken: Collection[tuple[str, ...]]
) -> tuple[list[Phrase], list[str]]:
    """What a phrase maker gave (`Plugin.phrase_maker`), as core keeps it: the phrases it may
    have, and why each other one was left out. `taken` are the words the plugin has already."""
    if not isinstance(made, Mapping):
        return [], [f"gave {type(made).__name__}, not a mapping of phrases to handlers"]
    kept: list[Phrase] = []
    problems: list[str] = []
    seen = set(taken)
    for text, fn in made.items():
        try:
            words = phrase_key(text)
            if words in seen:
                raise PluginError(f"phrase {text!r} is registered twice")
            _require_sync("phrase handler", fn)
            _require_arity("phrase handler", fn, 2)
        except PluginError as error:
            problems.append(str(error))
            continue
        seen.add(words)
        kept.append(Phrase(text, words, fn))
    return kept, problems

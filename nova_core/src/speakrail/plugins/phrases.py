"""Matches the plugins' spoken phrases on what one session hears, and calls their handlers."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass

from .. import config
from ..plugin_api import PHRASE_MAX_WORDS, Phrase, made_phrases, phrase_words
from ..plugin_api._checks import _label
from .registry import PLUGIN_ERRORS, Loaded, Work, _plugin_log, current
from .runtime import NO_HANDOFF, _Context


@dataclass(frozen=True)
class Ears:
    """What a session gives its phrase matcher. The callables hold the session weakly, so a
    handler that keeps its context does not keep the session."""

    key: str  # the session's `session_key`
    work: Work  # the session's: what a handler spawns ends with it
    line: Callable[[str], None]  # one timeline line
    sleep_after_reply: Callable[[str], bool]  # the wake gate's, False without one
    persona: Callable[[], str]  # the persona the conversation runs as
    # Switch to this persona from the next reply; False when the session is gone.
    use_persona: Callable[[str], bool]
    personas: Callable[[], Collection[str]]  # the listed personas, read when asked
    voices: Callable[[], Collection[str]]  # the TTS voices listed at session start, as cached
    # Pick this voice (None: the default) from the next reply; False when nothing changes.
    use_voice: Callable[[str | None], bool]


class _PhraseContext(_Context):
    def __init__(self, loaded: Loaded, ears: Ears):
        super().__init__(loaded, ears.work)
        # A session's context: code jobs start only from the server's.
        self.tasks = NO_HANDOFF
        self.session_key = ears.key
        self._ears = ears

    @property
    def persona(self) -> str:
        return self._ears.persona()

    @property
    def personas(self) -> tuple[str, ...]:
        return tuple(self._ears.personas())

    @property
    def voices(self) -> tuple[str, ...]:
        return tuple(self._ears.voices())

    def use_voice(self, name: str | None) -> bool:
        if name is not None and not isinstance(name, str):
            return False
        return self._ears.use_voice(name)

    def sleep_after_reply(self, why: str) -> bool:
        return self._ears.sleep_after_reply(str(why))

    def use_persona(self, name: str) -> bool:
        if not isinstance(name, str) or (name and name not in self._ears.personas()):
            return False
        target = name or config.CFG.persona
        if self._ears.persona() == target:
            return False
        return self._ears.use_persona(target)


class Phrases:
    """One session's last PHRASE_MAX_WORDS heard words, kept across transcript events, and the
    phrases matched on them: each one the window ends with fires once, as the word arrives."""

    # A longer silence between two words ends what was being said: words minutes apart never join.
    PHRASE_GAP_S = 2.0

    def __init__(self, ears: Ears):
        self._ears = ears
        self._window: list[str] = []
        self._last_end_ms: float | None = None  # where the last heard word ended, on the ASR clock
        # What each plugin's phrase makers gave this session, by plugin name.
        self._made: dict[str, tuple[Loaded, list[Phrase], tuple[str, ...]]] = {}

    def clear(self) -> None:
        """Forget the words heard so far: a phrase never spans a wake, a sleep, a reset or a long
        pause."""
        self._window = []
        self._last_end_ms = None

    def heard(self, words: Sequence[Mapping]) -> None:
        """The words of a final transcript event the session takes as the user's."""
        registered = self._phrases()
        if not registered:
            return
        for word in words:
            start, end = word.get("start"), word.get("end")
            last = self._last_end_ms
            gap_ms = self.PHRASE_GAP_S * 1000
            if last is not None and isinstance(start, int | float) and start - last > gap_ms:
                self.clear()
            if isinstance(end, int | float):
                self._last_end_ms = end
            for part in phrase_words(str(word.get("text", ""))):
                self._window = [*self._window, part][-PHRASE_MAX_WORDS:]
                tail = tuple(self._window)
                for loaded, phrase in registered:
                    if tail[-len(phrase.words) :] == phrase.words:
                        self._fire(loaded, phrase)

    def _phrases(self) -> list[tuple[Loaded, Phrase]]:
        """Every phrase to match: in config order, each plugin's registered ones, then its made
        ones."""
        found: list[tuple[Loaded, Phrase]] = []
        for loaded in current().loaded():
            found += [(loaded, phrase) for phrase in loaded.plugin.phrases.values()]
            found += [(loaded, phrase) for phrase in self._made_by(loaded)]
        return found

    def _made_by(self, loaded: Loaded) -> list[Phrase]:
        if not loaded.plugin.phrase_makers:
            return []
        # Made again when the voice list changed: the session's first request can answer after
        # the first word was heard.
        voices = tuple(self._ears.voices())
        kept = self._made.get(loaded.manifest.name)
        if kept is None or kept[0] is not loaded or kept[2] != voices:
            kept = self._made[loaded.manifest.name] = (loaded, self._make(loaded), voices)
        return kept[1]

    def _make(self, loaded: Loaded) -> list[Phrase]:
        name, log = loaded.manifest.name, _plugin_log(loaded)
        made: list[Phrase] = []
        taken = set(loaded.plugin.phrases)
        for maker in loaded.plugin.phrase_makers:
            try:
                given = maker(_PhraseContext(loaded, self._ears))
            except PLUGIN_ERRORS as error:
                log.error("plugin %s: phrase maker %s failed", name, _label(maker), exc_info=error)
                continue
            kept, problems = made_phrases(given, taken)
            for problem in problems:
                log.warning("plugin %s: phrase maker %s: %s", name, _label(maker), problem)
            taken |= {phrase.words for phrase in kept}
            made += kept
        return made

    def _fire(self, loaded: Loaded, phrase: Phrase) -> None:
        name = loaded.manifest.name
        # The phrase as registered, never the words around it: those were not said to a plugin.
        self._ears.line(f"(phrase: {name} heard '{phrase.text}')")
        try:
            phrase.fn(_PhraseContext(loaded, self._ears), phrase.text)
        except PLUGIN_ERRORS as error:
            _plugin_log(loaded).error(
                "plugin %s: phrase handler %s failed", name, _label(phrase.fn), exc_info=error
            )

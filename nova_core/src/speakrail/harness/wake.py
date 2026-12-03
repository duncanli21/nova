"""amd-port: wake-word gate (SPEAKRAIL_WAKE=<word>). Asleep, every ASR event is dropped before the session sees it: no words in
the context, no turns, no idle check-ins. A transcript word that is a wake name at the start of an utterance (after a gap,
or after hey/ok/hi) wakes the session; that word and the rest of the utterance go through. So does a wake name later in
the utterance that the recogniser's punctuation marks as addressed ("Dude, <name>, ..."; "yeah. <name> play"), the
words before it dropped, unless the name ends the event with ? . or ! (like: is that right, <name>?): then the event's earlier words
go through too. A possessive (<name>'s) never wakes this way. SPEAKRAIL_WAKE_IN_PHRASE=0 turns this off. Awake, "bye <name>" (goodbye,
good night, bye-bye) lets the turn through, so the model answers, then sleeps when that reply has played (Nova: a plugin's
phrase asks for the same, sleep_after_reply). Awake and idle
(no open user turn, no reply playing) for SPEAKRAIL_WAKE_TIMEOUT_S seconds (default 10) after the last user word or the
end of our last reply: asleep. Async task results are not ASR events, so they are still spoken while asleep.
Asleep, a near miss (a wake name that did not wake, a spelling one letter off, a name split in two words) gets one
timeline line and one `wake_miss` event holding only the candidate word or the two joined words of a split name, at most
one every NEAR_MISS_EVERY_S seconds.
Env: SPEAKRAIL_WAKE (comma-separated names; the first is the canonical one), SPEAKRAIL_WAKE_VARIANTS (more spellings),
SPEAKRAIL_WAKE_TIMEOUT_S, SPEAKRAIL_WAKE_GAP_MS (silence before the name, default 350), SPEAKRAIL_WAKE_IN_PHRASE (default on)."""
from __future__ import annotations

import asyncio
import re
import time

from ..config import CFG

LEAD = {"hey", "ok", "okay", "hi", "hello", "yo", "so", "um", "uh", "oh"}
BYE = {"bye", "goodbye", "byebye", "night", "goodnight", "later", "cya"}
VARIANTS = {"nova": {"nova", "novah", "noval", "novas", "nava", "novo"}, "ada": {"ada", "aida", "ayda", "adah", "adas"}}
NEAR_MISS_EVERY_S = 2.0     # a conversation that keeps using the word must not flood the timeline
NEAR_MISS_MIN_LETTERS = 4   # shorter words are one letter off a short name too often to mean anything
NOT_AT_START = "not at the start of a phrase"
NOT_ADDRESSED = "not addressed"   # the reason once a name in a phrase can wake: the name was there, nothing addressed it
NOT_KNOWN = "not a known spelling"
NAME_MISSES = (NOT_AT_START, NOT_ADDRESSED)
# the recogniser punctuates its word tokens ("<name>," / "yeah."): a vocative comma or a sentence break is how a name said
# to us differs from a name said about us in running speech
ADDRESSED_AFTER = (",", ".", "!", "?", "…")
ADDRESSED_BEFORE = (",", ".", "!", "?", "…", ";", ":", "-", "–", "—")
ENDS_A_SENTENCE = ("?", ".", "!")   # a name that ends the phrase this way is the end of a question put to us
CLOSERS = "\"”’'»)]"   # a quote or bracket closing after the punctuation does not hide it
POSSESSIVE = re.compile(r"['’]s", re.I)   # a possessive talks about the name, however it is punctuated
WHY_MAX_CHARS = 60   # Nova: a reason a plugin gives for the sleep is a few words of one timeline line


def norm(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower().replace("’", "'").split("'")[0])


def ends(text: str, marks: tuple) -> bool:
    return text.rstrip().rstrip(CLOSERS).rstrip().endswith(marks)


def one_edit(a: str, b: str) -> bool:
    """a and b differ by exactly one letter changed, added or dropped"""
    if a == b or abs(len(a) - len(b)) > 1: return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]: i += 1
    return a[i + (len(a) >= len(b)):] == b[i + (len(b) >= len(a)):]


def default_word() -> str:
    """the word in force when the gate is on and none is configured: the assistant's own name"""
    return CFG.assistant_name.lower()


_WARNED: set[str] = set()   # a gate is built for every session and drawer toggle: say it once per word


def warn_if_unmatchable(words: list[str], explicit: bool) -> None:
    """a heard word is reduced by norm() to a-z and compared whole, so a word norm() cannot produce never matches"""
    lost = [w for w in words if norm(w) != w and w not in _WARNED]
    if lost:
        _WARNED.update(lost)
        source = "wake word setting" if explicit else "assistant name, used as the wake word"
        print(f"[wake] the {source} {', '.join(map(repr, lost))} can never be heard: set [wake] word to a single plain word (letters a-z)", flush=True)


class WakeGate:
    def __init__(self, session):
        self.s = session
        names = [n.strip().lower() for n in CFG.wake.split(",") if n.strip()]
        self.name = names[0] if names else default_word()
        warn_if_unmatchable(names or [self.name], explicit=bool(names))
        self.names = set()
        self.bases = names or [self.name]
        for n in self.bases:
            self.names |= VARIANTS.get(n, {n})
        self.names |= {norm(v) for v in CFG.wake_variants.split(",") if v.strip()}
        self.timeout = CFG.wake_timeout_s
        self.gap_ms = CFG.wake_gap_ms
        self.in_phrase = CFG.wake_in_phrase
        self.awake = False
        self.last = time.monotonic()
        self.bye_at: float | None = None
        self.prev_end_ms = -1e9; self.prev_word = ""; self.prev_text = ""
        self.miss_at: dict[str, float] = {}
        self.recent: list[str] = []
        self.task: asyncio.Task | None = None
        self.n_wakes = 0

    # ---------------------------------------------------------------- events
    def filter(self, kind, ev, t):
        """the ASR event to pass on to the session, or None to drop it"""
        if kind == "transcript":
            words = ev.get("words", [])
            if not self.awake:
                misses = []
                for i, w in enumerate(words):
                    n = norm(w.get("text", ""))
                    prev_end = words[i - 1]["end"] if i else self.prev_end_ms
                    prev = norm(words[i - 1]["text"]) if i else self.prev_word
                    prev_text = words[i - 1].get("text", "") if i else self.prev_text
                    text = w.get("text", "")
                    addressed = self.in_phrase and not POSSESSIVE.search(text) and (ends(text, ADDRESSED_AFTER)
                                                                                    or ends(prev_text, ADDRESSED_BEFORE))
                    if n in self.names and (w["start"] - prev_end >= self.gap_ms or prev in LEAD or addressed):
                        keep = words[i - 1:] if (i and prev in LEAD) else words[i:]
                        # a name that ends the phrase puts the question before it to us: the same event, never an earlier one
                        if addressed and i == len(words) - 1 and ends(text, ENDS_A_SENTENCE): keep = words
                        self._wake(w.get("text", n), t)
                        ev = dict(ev, words=keep)
                        break
                    # words of one event, or right after the last one: a pair is not made across a silence
                    near = i or w.get("start", 0) - prev_end < self.gap_ms
                    if miss := self._near_miss(n, w.get("text", ""), prev, prev_text, near):
                        misses.append(miss)
                else:
                    self._record(misses, t)
                    if words:
                        self.prev_end_ms = words[-1]["end"]; self.prev_word = norm(words[-1].get("text", ""))
                        self.prev_text = words[-1].get("text", "")
                    return None
            if ev.get("words"):
                self.last = time.monotonic()
                self.prev_end_ms = ev["words"][-1]["end"]
                for w in ev["words"]:
                    self.recent = (self.recent + [norm(w.get("text", ""))])[-4:]
                    if self.bye_at is None and self.recent[-1] in self.names and any(x in BYE for x in self.recent[-3:-1]):
                        self.sleep_after_reply("goodbye heard")
            return ev
        if kind in ("turn", "transcript.peek"):
            return ev if self.awake else None
        return ev

    def sleep_after_reply(self, why: str) -> bool:
        """Nova: the one way to sleep once the reply has played (on_speech_end; loop() sleeps after 8 s when no reply comes):
        the goodbye path and a plugin's phrase (PhraseContext.sleep_after_reply). False, and nothing changes, asleep or with a
        sleep already pending."""
        if not self.awake or self.bye_at is not None: return False
        self.bye_at = time.monotonic()
        self.s._line(f"(wake gate: {why[:WHY_MAX_CHARS]}, sleeping after the reply)")
        return True

    def on_speech_end(self):
        self.last = time.monotonic()
        if self.bye_at is not None:
            self._sleep("goodbye")

    def _near_miss(self, n, text, prev, prev_text, joinable):
        """(the word(s) as heard, why) when this word nearly woke us; never the words around it, which the household
        did not address to us"""
        if n in self.names:
            return text.strip(), NOT_ADDRESSED if self.in_phrase else NOT_AT_START
        if joinable and prev and n and prev + n in self.names:
            return f"{prev_text.strip()} {text.strip()}", NOT_KNOWN
        if len(n) >= NEAR_MISS_MIN_LETTERS and any(one_edit(n, b) for b in self.bases):
            return text.strip(), NOT_KNOWN
        return None

    # ---------------------------------------------------------------- state
    def _record(self, misses, t):
        """one record per event: a name that did not wake before a fuzzy spelling, each reason limited on its own, so
        a guess never hides the evidence the household most needs"""
        for word, why in sorted(misses, key=lambda m: m[1] not in NAME_MISSES):
            if t - self.miss_at.get(why, -1e9) >= NEAR_MISS_EVERY_S:
                return self._miss(word, why, t)

    def _miss(self, word, why, t):
        self.miss_at[why] = t
        self.s._line(f"(wake gate: near miss {word!r}, {why})")
        self.s.send({"type": "wake_miss", "word": word, "why": why, "name": self.name})

    def _wake(self, word, t):
        self.awake = True; self.bye_at = None; self.last = time.monotonic(); self.recent = []; self.n_wakes += 1
        if (heard := getattr(self.s, "phrases", None)) is not None: heard.clear()   # Nova: a plugin's phrase never spans a wake
        self.s._line(f"(wake gate: awake on {word!r})")
        self.s.send({"type": "wake", "state": "awake", "word": word, "name": self.name})

    def _sleep(self, why):
        if not self.awake: return
        self.awake = False; self.bye_at = None; self.recent = []
        self.prev_end_ms = -1e9; self.prev_word = ""; self.prev_text = ""
        if (end := getattr(self.s, "end_plugin_conversation", None)): end()   # Nova: the plugins' conversation state
        self.s._line(f"(wake gate: asleep, {why})")
        self.s.send({"type": "wake", "state": "asleep", "why": why, "name": self.name})

    def _idle(self):
        s = self.s
        return s.turn is None and s.R is None and not getattr(s, "speaking", False)

    async def loop(self):
        self.s.send({"type": "wake", "state": "asleep", "why": "start", "name": self.name})
        while True:
            await asyncio.sleep(0.25)
            if not self.awake: continue
            now = time.monotonic()
            if self.bye_at is not None and now - self.bye_at > 8 and self._idle():
                self._sleep("goodbye (no reply)")
            elif self._idle() and now - self.last >= self.timeout:
                self._sleep(f"{self.timeout:.0f} s quiet")

    def start(self):
        self.task = asyncio.ensure_future(self.loop())

    def close(self):
        if self.task: self.task.cancel()


def make_gate(session):
    # amd-port: settings drawer: wake_on "on" / "off" overrides SPEAKRAIL_WAKE (names; the assistant's name when none)
    return WakeGate(session) if (CFG.wake_on == "on" or (CFG.wake and CFG.wake_on != "off")) else None

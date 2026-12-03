"""Voice moods: a reply may start with one mood tag, `[excited]`, that is never shown or spoken and
makes that reply's speech sound that way. With the switch on, a known mood tag is taken off
wherever it comes and any word in brackets at the start; with it off, only a leading known one."""

import re
import time

from speakrail.plugin_api import Delivery, Fed, Plugin, PromptContext, ReplyContext

plugin = Plugin()

# Breeze's guidance: 1.0 is off (the instruction changes nothing), and above about 2 it adds
# harshness.
CFG_MIN = 1.0
CFG_MAX = 2.0
# What goes between the brackets of a tag. A mood name is a word; the rest is room for the model's
# slips (`[excited!]`) that must not be read aloud.
TAG_INNER_MAX_CHARS = 20
TAG = re.compile(rf"\[([^\[\]\n]{{1,{TAG_INNER_MAX_CHARS}}})\]")
# A tag that may still be closed by what has not arrived yet. The reply's first audio waits for
# the decision, so a tag that does not close within these characters is plain text.
OPEN_TAG = re.compile(rf"\[[^\[\]\n]{{0,{TAG_INNER_MAX_CHARS}}}")
# The other end of that wait: a closing bracket that arrives later than this is plain text too, so
# a model that stalls after `[` cannot hold the reply's first audio.
TAG_HOLD_S = 0.3
MOOD_PREFIX = "mood_"

FACT = (
    "You may start a reply with one mood tag that changes how it is spoken: {tags}. The tag is "
    "never read aloud. Tag a reply only when a non-neutral delivery clearly fits; most replies "
    "have no tag. Never more than one tag, and only at the very start of the reply."
)


def now() -> float:
    """The clock the time bound reads: monotonic, so a clock step cannot let a tag out early."""
    return time.monotonic()


def moods(config) -> dict[str, str]:
    """The moods the user has not blanked, each with the instruction it sends."""
    return {
        key.removeprefix(MOOD_PREFIX): text.strip()
        for key, text in config.items()
        if key.startswith(MOOD_PREFIX) and text.strip()
    }


def cfg_scale(config) -> float:
    value = config["cfg_scale"]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("cfg_scale must be a number")
    # A NaN fails both comparisons: it falls to the lower bound.
    return max(CFG_MIN, min(CFG_MAX, value)) if value == value else CFG_MIN


def voice_may_have_moods(config, voice: str) -> bool:
    allowed = config["voices_allow"]
    return (not allowed or voice in allowed) and voice not in config["voices_deny"]


def may_be_mood_tag(text: str, names) -> bool:
    """Whether `text`, from its `[`, may still close into one of the mood `names`."""
    inner = text[1:].lower()
    return "]" not in inner and any(name.startswith(inner) for name in names)


class MoodFilter:
    """Reads the reply's first tag, then takes a known mood tag off wherever it comes."""

    def __init__(self, ctx: ReplyContext):
        self._on = ctx.voice_moods and voice_may_have_moods(ctx.config, ctx.voice)
        self._moods = moods(ctx.config)
        self._names = tuple(self._moods)
        # Only a mood the user left in can be a tag after the first one; the longest first, so a
        # name that is another's prefix still matches whole.
        longest = sorted(self._names, key=len, reverse=True)
        self._known = (
            re.compile(rf"\[({'|'.join(map(re.escape, longest))})\]", re.I) if longest else None
        )
        # The model was told it may tag only while the switch is on and a mood is left.
        self._announced = ctx.voice_moods and bool(self._moods)
        self._cfg_scale = cfg_scale(ctx.config)
        self._head: str | None = ""  # the start of the reply while the tag is undecided
        self._head_at: float | None = None  # when that wait began
        self._pending = ""  # a possible mood tag in the middle that has not closed yet
        self._pending_at: float | None = None  # when that wait began

    def feed(self, text: str, final: bool = False) -> Fed:
        if self._head is None:
            return Fed(self._strip(text, final))
        self._head += text
        start = self._head.lstrip()
        if not start:
            head, self._head = self._head, ""  # whitespace cannot start a tag: it waits for nothing
            return Fed(head)
        if start.startswith("[") and self._known is not None and not self._late(self._head_at):
            tag = (TAG if self._announced else self._known).match(start)
            if tag:
                head, self._head, self._head_at = start[tag.end() :], None, None
                delivery, kept = self._decide(tag.group(1))
                return Fed(self._strip(head.lstrip(), final), delivery, kept)
            if not final and self._may_close_head(start):
                if self._head_at is None:
                    self._head_at = now()
                return Fed("")
        head, self._head, self._head_at = self._head, None, None
        return Fed(self._strip(head, final))

    def _may_close_head(self, start: str) -> bool:
        """Whether the reply's start may still become a tag: any word when the model was told it may
        tag, else one of the mood names."""
        if self._announced:
            return OPEN_TAG.fullmatch(start) is not None
        return may_be_mood_tag(start, self._names)

    @staticmethod
    def _late(since: float | None) -> bool:
        return since is not None and now() - since >= TAG_HOLD_S

    def _decide(self, name: str) -> tuple[Delivery | None, str]:
        name = name.strip().lower()
        instruction = self._moods.get(name)
        if instruction is None or not self._announced:
            return None, ""
        # The model's own context keeps a tag it was told it may write, so it goes on writing them
        # at the rate its prompt asks, whether or not this voice speaks them.
        delivery = Delivery(instruction, self._cfg_scale) if self._on else None
        return delivery, f"[{name}]"

    def _strip(self, text: str, final: bool) -> str:
        """`text` without its known mood tags, holding back one that may close in the next piece."""
        since, text = self._pending_at, self._pending + text
        self._pending, self._pending_at = "", None
        # Off, or already past the first tag: no later bracket is taken for one.
        if self._known is None or not self._announced or final:
            return text
        text = self._known.sub("", text)
        at = text.rfind("[")
        if at < 0 or not may_be_mood_tag(text[at:], self._names):
            return text
        since = now() if since is None else since
        if now() - since >= TAG_HOLD_S:
            return text
        self._pending, self._pending_at = text[at:], since
        return text[:at]


@plugin.reply_filter
def reply_filter(ctx: ReplyContext) -> MoodFilter:
    return MoodFilter(ctx)


@plugin.prompt_fact
def moods_fact(ctx: PromptContext) -> str | None:
    if not ctx.voice_moods:
        return None
    names = moods(ctx.config)
    if not names:
        return None
    return FACT.format(tags=", ".join(f"[{name}]" for name in names))

"""Voice switch: changing the assistant's TTS voice by voice. "Switch to <voice> voice" and "use
<voice> voice" pick any voice the speech server lists; "switch back to normal voice" returns to
the voice the settings give. It is the setting the drawer's voice list saves, so the pick
lasts, and the reply to the phrase is already in the new voice."""

from functools import partial

from speakrail.plugin_api import (
    PHRASE_MAX_WORDS,
    PhraseContext,
    Plugin,
    PromptContext,
    phrase_words,
)

plugin = Plugin()
# Core asks the speech server for its voice list at the start of each session only when a loaded
# plugin says it wants one.
plugin.wants_voices = True

# A phrase fires mid-sentence as soon as it is heard, so every form has a verb before the name
# and "voice" after it: "I like the anna voice actors" and "the anna voice" are not phrases.
# People say "switch to your anna voice": each form also takes one of these before the name.
# (Copied from persona_switch: a plugin may not import another.)
DETERMINERS = ("your", "the", "my")
# What the way back is called. A voice named like one of these gets no phrase of its own, so
# "switch to normal voice" always means the way back.
NORMAL_WORDS = ("normal", "default")


def with_determiners(*forms: str) -> tuple[str, ...]:
    """Each form as written, then with each determiner before the name's slot."""
    slots = ("{}", *(f"{det} {{}}" for det in DETERMINERS))
    return tuple(form.replace("{}", slot) for form in forms for slot in slots)


SWITCH_TO = with_determiners("switch to {} voice", "use {} voice")
# "use the normal voice" is left out: said as "I use the default voice" it would fire.
BACK = tuple(
    form.format(word)
    for word in NORMAL_WORDS
    for form in with_determiners("switch back to {} voice", "switch to {} voice")
)
# A speech recogniser may write a digit as a word, so a name with one is also made with the word.
DIGIT_WORDS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")


def spoken(name: str) -> str:
    """A voice's id as it is said: `-` and `_` are spaces, in lower case."""
    return " ".join(name.replace("-", " ").replace("_", " ").lower().split())


def said_as(name: str) -> tuple[str, ...]:
    """The ways a voice's name may be heard: as spoken, and with each single digit as its word."""
    base = spoken(name)
    words = " ".join(
        DIGIT_WORDS[int(w)] if len(w) == 1 and w.isdigit() else w for w in base.split()
    )
    return (base,) if words == base else (base, words)


# Without it the model refuses a switch it cannot see ("I don't have a bogo voice") or claims one
# the plugin did not make.
VOICES_FACT = (
    'Voices the user can switch you to by saying "switch to <name> voice" (back with "switch back '
    'to your normal voice"): {names}. Only the system switches voices, so never say a switch '
    "happened unless it did; asked for a voice not listed, tell the user these names."
)
# A server can hold many voices; a fact longer than `plugin_fact_max_chars` (4000 by default) is
# left out whole, so the names stop well short of that.
NAMES_MAX_CHARS = 600
NAMES_ELLIPSIS = "and others"


def names_said(names: tuple[str, ...]) -> str:
    """The spoken names, cut to NAMES_MAX_CHARS with "and others" when they do not all fit."""
    said = [spoken(name) for name in names]
    if len(", ".join(said)) <= NAMES_MAX_CHARS:
        return ", ".join(said)
    kept: list[str] = []
    for name in said:
        if len(", ".join([*kept, name, NAMES_ELLIPSIS])) > NAMES_MAX_CHARS:
            break
        kept.append(name)
    return ", ".join([*kept, NAMES_ELLIPSIS])


@plugin.prompt_fact
def voices_fact(ctx: PromptContext) -> str | None:
    if not ctx.voices:
        return None
    return VOICES_FACT.format(names=names_said(ctx.voices))


# In the voice the settings give these change nothing: use_voice answers False there.
@plugin.phrase(*BACK)
def back_to_normal(ctx: PhraseContext, phrase: str) -> None:
    ctx.use_voice(None)


def switch_to(voice: str, ctx: PhraseContext, phrase: str) -> None:
    ctx.use_voice(voice)


@plugin.phrase_maker
def per_voice(ctx: PhraseContext) -> dict:
    made = {}
    taken = {phrase_words(text) for text in BACK}
    for voice in ctx.voices:
        if spoken(voice) in NORMAL_WORDS:
            continue
        for name in said_as(voice):
            for form in SWITCH_TO:
                text = form.format(name)
                words = phrase_words(text)
                # A name too long to say in a phrase gets none, and of two names said alike
                # (`a-b` and `a_b`) the first listed keeps the phrase.
                if len(words) > PHRASE_MAX_WORDS or words in taken:
                    continue
                taken.add(words)
                made[text] = partial(switch_to, voice)
    return made

"""Persona switch: changing the assistant's persona by voice, for the session. "Switch to <persona>
mode" and its other forms pick any listed persona, built-in or file; "switch back to normal mode"
and "<persona> mode off" bring the user's own back. The conversation keeps what was said and goes
on as the new persona from the next reply."""

from functools import partial

from speakrail.plugin_api import (
    PHRASE_MAX_WORDS,
    PhraseContext,
    Plugin,
    PromptContext,
    phrase_words,
)

plugin = Plugin()

# Back to the user's own persona (the `persona` setting).
USERS_OWN = ""
# Every form ends the name with "mode" or "persona", and the way back says "normal mode" or
# "normal persona": a phrase fires mid-sentence as soon as it is heard and a switch starts the
# conversation over, so "switch to coach class" or "things went back to normal" must not be one.
# People say "switch to your butler persona": each form with a verb before the name also takes one
# of these before it. "{} mode on" and "{} mode off" do not: a phrase matches the end of what is
# heard, so "the noir mode on" already ends with "noir mode on".
DETERMINERS = ("your", "the", "my")


def with_determiners(*forms: str) -> tuple[str, ...]:
    """Each form as written, then with each determiner before the name's slot."""
    slots = ("{}", *(f"{det} {{}}" for det in DETERMINERS))
    return tuple(form.replace("{}", slot) for form in forms for slot in slots)


SWITCH_TO = (
    *with_determiners("switch to {} mode", "switch to {} persona"),
    "{} mode on",
    *with_determiners("activate {} mode", "enable {} mode"),
)
SWITCH_OFF = ("{} mode off", *with_determiners("disable {} mode"))
BACK = tuple(
    form.format("normal")
    for form in with_determiners("switch back to {} mode", "switch back to {} persona")
)


def spoken(name: str) -> str:
    """A persona's name as it is said: `-` and `_` are spaces."""
    return " ".join(name.replace("-", " ").replace("_", " ").split())


# Without it the model refuses a switch it cannot see ("I don't have a butler mode") or claims one
# the plugin did not make.
PERSONAS_FACT = (
    'Personas the user can switch you to by saying "switch to <name> mode": {names}. Only the '
    "system switches personas, so never say a switch happened unless it did."
)
# User persona files make the list unbounded; a fact longer than `plugin_fact_max_chars` (4000 by
# default) is left out whole, so the names stop well short of that.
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
def personas_fact(ctx: PromptContext) -> str | None:
    if not ctx.personas:
        return None
    return PERSONAS_FACT.format(names=names_said(ctx.personas))


# Said in normal mode these change nothing: use_persona answers False when she is already there.
@plugin.phrase(*BACK)
def back_to_normal(ctx: PhraseContext, phrase: str) -> None:
    ctx.use_persona(USERS_OWN)


def switch_to(name: str, ctx: PhraseContext, phrase: str) -> None:
    ctx.use_persona(name)


def switch_off(name: str, ctx: PhraseContext, phrase: str) -> None:
    # "noir mode off" said as another persona must not end that one.
    if ctx.persona == name:
        ctx.use_persona(USERS_OWN)


@plugin.phrase_maker
def per_persona(ctx: PhraseContext) -> dict:
    made = {}
    taken = {phrase_words(text) for text in BACK}
    for name in ctx.personas:
        for forms, handler in ((SWITCH_TO, switch_to), (SWITCH_OFF, switch_off)):
            for form in forms:
                text = form.format(spoken(name))
                words = phrase_words(text)
                # A name too long to say in a phrase gets none, and of two names said alike
                # (`a-b` and `a_b`) the first listed keeps the phrase.
                if len(words) > PHRASE_MAX_WORDS or words in taken:
                    continue
                taken.add(words)
                made[text] = partial(handler, name)
    return made

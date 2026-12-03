"""The persona_switch plugin as a plugin author sees it: its manifest, its phrases for each listed
persona, and what each does."""

import tomllib
from pathlib import Path

import pytest
from speakrail.plugin_api import PHRASE_MAX_WORDS, made_phrases, phrase_words
from speakrail.plugin_api.testing import FakeContext, FakePhraseContext, call_phrase, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
LISTED = ("butler", "calm", "coach", "evil", "noir", "nova", "nova-witty", "my_pirate")
DETERMINERS = ["your", "the", "my"]


def determined(forms):
    """each form as it is said bare and with each determiner before the name"""
    slots = ["{}", *(f"{det} {{}}" for det in DETERMINERS)]
    return [form.replace("{}", slot) for form in forms for slot in slots]


ON = [
    *determined(["switch to {} mode", "switch to {} persona"]),
    "{} mode on",
    *determined(["activate {} mode", "enable {} mode"]),
]
OFF = ["{} mode off", *determined(["disable {} mode"])]
BACK = [
    text.format("normal")
    for text in determined(["switch back to {} mode", "switch back to {} persona"])
]


def ctx(persona="nova", personas=LISTED):
    return FakePhraseContext(persona=persona, personas=personas, user_persona="nova")


def test_the_manifest_contacts_nothing_and_needs_no_secret_or_setting():
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    assert manifest["name"] == "persona_switch"
    assert manifest["contacts"] == [] and manifest["secrets"] == []
    assert manifest["hosted_model"] is False
    assert manifest["config"] == {}


def test_it_registers_back_to_normal_and_makes_the_rest_for_each_persona():
    plugin = load_plugin(FOLDER)
    assert [p.text for p in plugin.phrases.values()] == BACK
    assert len(plugin.phrase_makers) == 1
    assert not plugin.tools and len(plugin.prompt_facts) == 1


def test_the_prompt_fact_names_each_persona_as_it_is_said_and_who_does_the_switching():
    (fact,) = load_plugin(FOLDER).prompt_facts
    text = fact(FakeContext(personas=("butler", "nova-witty", "my_pirate")))
    assert "butler, nova witty, my pirate" in text
    assert "switch to <name> mode" in text
    assert text == (
        'Personas the user can switch you to by saying "switch to <name> mode": '
        "butler, nova witty, my pirate. Only the system switches personas, "
        "so never say a switch happened unless it did."
    )


def test_a_long_persona_list_is_cut_so_the_fact_is_never_left_out_for_its_size():
    (fact,) = load_plugin(FOLDER).prompt_facts
    names = tuple(f"persona-number-{n}" for n in range(500))
    text = fact(FakeContext(personas=names))
    assert ", and others. Only the system" in text
    assert "persona number 0," in text and "persona number 499" not in text
    assert len(text) < 800  # far under plugin_fact_max_chars (4000)
    short = fact(FakeContext(personas=names[:3]))
    assert "and others" not in short and "persona number 2." in short


def test_the_prompt_fact_says_nothing_without_a_listed_persona():
    (fact,) = load_plugin(FOLDER).prompt_facts
    assert fact(FakeContext(personas=())) is None


def made(personas):
    plugin = load_plugin(FOLDER)
    given = plugin.phrase_makers[0](ctx(personas=personas))
    kept, problems = made_phrases(given, set(plugin.phrases))
    assert problems == []  # it never gives a phrase core would leave out
    return [p.text for p in kept]


def test_it_makes_each_form_for_each_persona_with_its_name_spoken():
    assert made(("noir", "nova-witty", "my_pirate")) == [
        form.format(spoken) for spoken in ("noir", "nova witty", "my pirate") for form in ON + OFF
    ]


@pytest.mark.parametrize("form", ON)
@pytest.mark.parametrize(("name", "spoken"), [("noir", "noir"), ("nova-witty", "nova WITTY")])
def test_each_on_phrase_switches_to_that_persona(form, name, spoken):
    plugin, phrase_ctx = load_plugin(FOLDER), ctx()
    call_phrase(plugin, form.format(spoken), phrase_ctx)
    assert phrase_ctx.personas_used == [name]
    assert phrase_ctx.persona == name


def test_a_name_with_an_underscore_is_spoken_with_a_space():
    plugin, phrase_ctx = load_plugin(FOLDER), ctx()
    call_phrase(plugin, "switch to my pirate mode", phrase_ctx)
    assert phrase_ctx.persona == "my_pirate"


@pytest.mark.parametrize("form", OFF)
def test_each_off_phrase_goes_back_from_that_persona(form):
    plugin, phrase_ctx = load_plugin(FOLDER), ctx(persona="nova-witty")
    call_phrase(plugin, form.format("nova witty"), phrase_ctx)
    assert phrase_ctx.personas_used == [""]
    assert phrase_ctx.persona == "nova"


@pytest.mark.parametrize("form", OFF)
def test_an_off_phrase_for_another_persona_changes_nothing(form):
    plugin, phrase_ctx = load_plugin(FOLDER), ctx(persona="evil")
    call_phrase(plugin, form.format("noir"), phrase_ctx)
    assert phrase_ctx.personas_used == []
    assert phrase_ctx.persona == "evil"


@pytest.mark.parametrize("said", BACK)
def test_back_to_normal_from_a_switched_persona_and_from_normal(said):
    plugin = load_plugin(FOLDER)
    switched, normal = ctx(persona="evil"), ctx()
    call_phrase(plugin, said, switched)
    call_phrase(plugin, said, normal)
    assert switched.personas_used == [""] and switched.persona == "nova"
    assert normal.personas_used == [] and normal.persona == "nova"


def test_a_persona_that_is_not_listed_has_no_phrase():
    plugin = load_plugin(FOLDER)
    with pytest.raises(LookupError, match="no phrase 'switch to pirate mode'"):
        call_phrase(plugin, "switch to pirate mode", ctx())


# Each would fire mid-sentence ("switch to coach class") and start the conversation over.
@pytest.mark.parametrize(
    "said",
    [
        "switch to coach",
        "switch to your coach",
        "switch to nova witty",
        "back to normal",
        "back to the normal mode",
        "normal mode",
        "the normal mode",
        "your normal persona",
    ],
)
def test_a_name_or_normal_without_mode_or_persona_after_it_is_no_phrase(said):
    plugin = load_plugin(FOLDER)
    with pytest.raises(LookupError, match=f"no phrase '{said}'"):
        call_phrase(plugin, said, ctx(persona="evil"))


def test_a_name_too_long_for_a_phrase_gets_only_the_forms_that_fit():
    long = "-".join("abcd")  # four words spoken: "a b c d mode on" is six, "switch to ..." seven
    assert made((long,)) == [
        "a b c d mode on",
        "activate a b c d mode",
        "enable a b c d mode",
        "a b c d mode off",
        "disable a b c d mode",
    ]
    longer = "-".join("abcde")
    assert made((longer,)) == []
    assert all(len(phrase_words(p)) <= PHRASE_MAX_WORDS for p in made(LISTED))


def test_two_names_spoken_alike_give_the_phrases_to_the_first_listed():
    plugin, phrase_ctx = load_plugin(FOLDER), ctx(personas=("nova-witty", "nova_witty"))
    assert made(("nova-witty", "nova_witty")) == [form.format("nova witty") for form in ON + OFF]
    call_phrase(plugin, "switch to nova witty mode", phrase_ctx)
    assert phrase_ctx.persona == "nova-witty"

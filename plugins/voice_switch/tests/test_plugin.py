"""The voice_switch plugin as a plugin author sees it: its manifest, its phrases for each listed
voice, and what each does."""

import tomllib
from pathlib import Path

import pytest
from speakrail.plugin_api import PHRASE_MAX_WORDS, made_phrases, phrase_words
from speakrail.plugin_api.testing import FakeContext, FakePhraseContext, call_phrase, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
LISTED = ("anna", "bogo", "cartoon-evil", "voice_two", "narrator-3")
DETERMINERS = ["your", "the", "my"]


def determined(forms):
    """each form as it is said bare and with each determiner before the name"""
    slots = ["{}", *(f"{det} {{}}" for det in DETERMINERS)]
    return [form.replace("{}", slot) for form in forms for slot in slots]


ON = determined(["switch to {} voice", "use {} voice"])
BACK = [
    text.format(word)
    for word in ("normal", "default")
    for text in determined(["switch back to {} voice", "switch to {} voice"])
]


def ctx(voice="anna", voices=LISTED, default=""):
    return FakePhraseContext(voice=voice, voices=voices, default_voice=default)


def test_it_says_it_wants_the_voice_list_so_core_asks_the_server_for_it():
    assert load_plugin(FOLDER).wants_voices is True


def test_the_manifest_contacts_nothing_and_needs_no_secret_or_setting():
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    assert manifest["name"] == "voice_switch"
    assert manifest["contacts"] == [] and manifest["secrets"] == []
    assert manifest["hosted_model"] is False
    assert manifest["config"] == {}


def test_it_registers_the_way_back_and_makes_the_rest_for_each_voice():
    plugin = load_plugin(FOLDER)
    assert sorted(p.text for p in plugin.phrases.values()) == sorted(BACK)
    assert len(plugin.phrase_makers) == 1
    assert not plugin.tools and len(plugin.prompt_facts) == 1


def made(voices):
    plugin = load_plugin(FOLDER)
    given = plugin.phrase_makers[0](ctx(voices=voices))
    kept, problems = made_phrases(given, set(plugin.phrases))
    assert problems == []  # it never gives a phrase core would leave out
    return [p.text for p in kept]


def test_it_makes_each_form_for_each_voice_with_its_name_spoken():
    assert made(("anna", "cartoon-evil", "voice_two")) == [
        form.format(spoken) for spoken in ("anna", "cartoon evil", "voice two") for form in ON
    ]


@pytest.mark.parametrize("form", ON)
@pytest.mark.parametrize(
    ("name", "spoken"),
    [("bogo", "bogo"), ("cartoon-evil", "Cartoon EVIL"), ("voice_two", "voice two")],
)
def test_each_phrase_switches_to_that_voice(form, name, spoken):
    plugin, phrase_ctx = load_plugin(FOLDER), ctx()
    call_phrase(plugin, form.format(spoken), phrase_ctx)
    assert phrase_ctx.voices_used == [name]
    assert phrase_ctx.voice == name


@pytest.mark.parametrize("form", ON)
@pytest.mark.parametrize("said", ["narrator 3", "narrator three"])
def test_a_digit_in_a_name_is_heard_as_the_digit_or_the_word(form, said):
    plugin, phrase_ctx = load_plugin(FOLDER), ctx()
    call_phrase(plugin, form.format(said), phrase_ctx)
    assert phrase_ctx.voices_used == ["narrator-3"]


@pytest.mark.parametrize("said", BACK)
def test_back_to_normal_from_a_picked_voice_and_when_already_there(said):
    plugin = load_plugin(FOLDER)
    picked, normal = ctx(voice="bogo", default="anna"), ctx(voice="anna", default="anna")
    call_phrase(plugin, said, picked)
    call_phrase(plugin, said, normal)
    assert picked.voices_used == [None] and picked.voice == "anna"
    assert normal.voices_used == [] and normal.voice == "anna"


def test_a_voice_that_is_not_listed_has_no_phrase():
    plugin = load_plugin(FOLDER)
    with pytest.raises(LookupError, match="no phrase 'switch to pirate voice'"):
        call_phrase(plugin, "switch to pirate voice", ctx())


# Each would fire mid-sentence ("I like the anna voice actors") and change the voice.
@pytest.mark.parametrize(
    "said",
    [
        "switch to anna",
        "switch to your anna",
        "anna voice",
        "the anna voice",
        "anna voice please",
        "i like the anna voice actors",
        "back to normal",
        "your normal voice",
        "use the normal voice",
        "use the default voice",
    ],
)
def test_a_name_without_a_verb_or_without_voice_after_it_is_no_phrase(said):
    plugin = load_plugin(FOLDER)
    with pytest.raises(LookupError, match=f"no phrase '{said}'"):
        call_phrase(plugin, said, ctx(voice="bogo"))


def test_a_name_too_long_for_a_phrase_gets_only_the_forms_that_fit():
    long = "-".join("abcd")  # four words spoken: "switch to a b c d voice" is eight, "use ..." six
    assert made((long,)) == ["use a b c d voice"]
    assert made(("-".join("abcde"),)) == []
    assert all(len(phrase_words(p)) <= PHRASE_MAX_WORDS for p in made(LISTED))


def test_two_names_spoken_alike_give_the_phrases_to_the_first_listed():
    plugin, phrase_ctx = load_plugin(FOLDER), ctx(voices=("a-b", "a_b", "A B"))
    assert made(("a-b", "a_b", "A B")) == [form.format("a b") for form in ON]
    call_phrase(plugin, "switch to a b voice", phrase_ctx)
    assert phrase_ctx.voices_used == ["a-b"]
    reversed_ctx = ctx(voices=("A B", "a-b"))
    call_phrase(plugin, "switch to a b voice", reversed_ctx)
    assert reversed_ctx.voices_used == ["A B"]


def test_a_voice_called_normal_or_default_never_takes_the_way_back():
    assert made(("normal", "default", "anna")) == [form.format("anna") for form in ON]


def test_a_name_that_two_voices_give_with_a_determiner_goes_to_the_first_listed():
    plugin, phrase_ctx = load_plugin(FOLDER), ctx(voice="bogo", voices=("anna", "my-anna"))
    call_phrase(plugin, "switch to my anna voice", phrase_ctx)
    assert phrase_ctx.voices_used == ["anna"]


def test_the_phrases_are_made_from_the_voices_listed_when_asked():
    plugin = load_plugin(FOLDER)
    assert plugin.phrase_makers[0](ctx(voices=())) == {}
    assert "switch to bogo voice" in plugin.phrase_makers[0](ctx(voices=("bogo",)))


def test_the_prompt_fact_names_each_voice_as_it_is_said_and_who_does_the_switching():
    (fact,) = load_plugin(FOLDER).prompt_facts
    text = fact(FakeContext(voices=("anna", "cartoon-evil", "voice_two")))
    assert text == (
        'Voices the user can switch you to by saying "switch to <name> voice" (back with '
        '"switch back to your normal voice"): anna, cartoon evil, voice two. Only the system '
        "switches voices, so never say a switch happened unless it did; asked for a voice not "
        "listed, tell the user these names."
    )


def test_a_long_voice_list_is_cut_so_the_fact_is_never_left_out_for_its_size():
    (fact,) = load_plugin(FOLDER).prompt_facts
    names = tuple(f"voice-number-{n}" for n in range(500))
    text = fact(FakeContext(voices=names))
    assert ", and others. Only the system" in text
    assert "voice number 0," in text and "voice number 499" not in text
    assert len(text) < 1000  # far under plugin_fact_max_chars (4000)
    short = fact(FakeContext(voices=names[:3]))
    assert "and others" not in short and "voice number 2." in short


def test_the_prompt_fact_says_nothing_without_a_listed_voice():
    (fact,) = load_plugin(FOLDER).prompt_facts
    assert fact(FakeContext(voices=())) is None

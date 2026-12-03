"""Plugins act on phrases the user says (`Plugin.phrase`): what may be registered, how a phrase is
normalised, and the test helpers for a handler."""

import pytest
from speakrail.harness import cascade
from speakrail.plugin_api import PHRASE_MAX_WORDS, Plugin, PluginError, phrase_words
from speakrail.plugin_api.testing import FakePhraseContext, call_phrase

# ---------------------------------------------------------------- registration


def handler(ctx, phrase):
    return None


@pytest.mark.parametrize(
    ("phrases", "message"),
    [
        ((), "at least one phrase"),
        (("",), "non-empty text"),
        (("   ",), "non-empty text"),
        (("--- '",), "no letters or digits"),
        ((" ".join(["word"] * (PHRASE_MAX_WORDS + 1)),), f"longer than {PHRASE_MAX_WORDS} words"),
        ((5,), "must be text"),
        ((None,), "must be text"),
        (("go away", "Go away!"), "registered twice"),
    ],
)
def test_a_phrase_that_cannot_be_matched_is_refused_at_registration(phrases, message):
    with pytest.raises(PluginError, match=message):
        Plugin().phrase(*phrases)(handler)


def test_the_longest_phrase_is_accepted():
    plugin = Plugin()
    plugin.phrase(" ".join(["word"] * PHRASE_MAX_WORDS))(handler)
    assert list(plugin.phrases) == [("word",) * PHRASE_MAX_WORDS]


def test_the_same_phrase_in_two_registrations_of_one_plugin_is_refused():
    plugin = Plugin()
    plugin.phrase("go away")(handler)
    with pytest.raises(PluginError, match="registered twice"):
        plugin.phrase("GO-away now", "go, away")(handler)
    assert list(plugin.phrases) == [("go", "away")]


def test_an_async_handler_is_refused():
    async def handler(ctx, phrase): ...

    with pytest.raises(PluginError, match="sync"):
        Plugin().phrase("go away")(handler)


def test_a_handler_must_take_the_context_and_the_phrase():
    def handler(ctx): ...

    with pytest.raises(PluginError, match="2 positional"):
        Plugin().phrase("go away")(handler)


def test_a_phrase_is_kept_as_written_with_its_words_normalised():
    plugin = Plugin()
    plugin.phrase("Don't LISTEN", "turn it up 11")(handler)
    assert [(p.text, p.words) for p in plugin.phrases.values()] == [
        ("Don't LISTEN", ("dont", "listen")),
        ("turn it up 11", ("turn", "it", "up", "11")),
    ]


@pytest.mark.parametrize(
    "text", ["Go away!", "don't stop-listening", "31,169 is the number", "U.S. go 2day", "Nova,”"]
)
def test_phrases_are_normalised_by_the_rules_of_heard_words(text):
    assert phrase_words(text) == tuple(cascade.heard_words(text))


def test_call_phrase_runs_the_handler_registered_for_a_phrase():
    plugin = Plugin()
    seen = []
    plugin.phrase("go away", "stop listening")(lambda ctx, phrase: seen.append(phrase))
    ctx = FakePhraseContext()
    call_phrase(plugin, "stop listening", ctx)
    assert seen == ["stop listening"]
    with pytest.raises(LookupError, match="no phrase"):
        call_phrase(plugin, "go to sleep", ctx)


def test_the_fake_phrase_context_records_each_sleep():
    ctx = FakePhraseContext(sleep_result=False)
    assert ctx.sleep_after_reply("dismissed") is False
    assert ctx.sleeps == ["dismissed"]

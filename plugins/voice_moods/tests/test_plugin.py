"""The voice_moods plugin as a plugin author sees it: its manifest, how its filter reads and
strips a mood tag, the delivery it chooses, and its prompt fact."""

import sys
import tomllib
from pathlib import Path

import pytest
from speakrail.plugin_api import Delivery, Fed
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
MOODS = ("warm", "excited", "dry", "calm", "whisper", "serious")


def module():
    """the plugin's module, where its clock and bounds are (its import name is the loader's)"""
    load_plugin(FOLDER)
    return sys.modules["nova_plugins.voice_moods"]


class Reply:
    """what core's `ReplyContext` is: the plugin's context and the reply's voice and switch"""

    def __init__(self, config=None, voice="alpha", voice_moods=True):
        defaults = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
        self.config = {**defaults, **(config or {})}
        self.voice, self.voice_moods = voice, voice_moods


def make(**kwargs):
    return load_plugin(FOLDER).reply_filters[0](Reply(**kwargs))


def run(chunks, final=True, **kwargs):
    """feed the chunks in turn; what came out as text, delivery and kept text"""
    one = make(**kwargs)
    out, delivery, kept = "", None, ""
    results = [one.feed(chunk) for chunk in chunks]
    if final:
        results.append(one.feed("", True))
    for fed in results:
        out += fed.text
        delivery = delivery or fed.delivery
        kept = kept or fed.kept
    return out, delivery, kept


def test_the_manifest_contacts_nothing_and_needs_no_secret():
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    assert manifest["name"] == "voice_moods"
    assert manifest["contacts"] == [] and manifest["secrets"] == []
    assert manifest["hosted_model"] is False


def test_the_defaults_are_the_six_moods_a_cfg_scale_and_empty_voice_lists():
    config = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    assert [k.removeprefix("mood_") for k in config if k.startswith("mood_")] == list(MOODS)
    assert all(config[f"mood_{m}"].strip() for m in MOODS)
    assert config["cfg_scale"] == 1.8
    assert config["on"] is True
    assert config["voices_allow"] == [] and config["voices_deny"] == []


def test_it_registers_a_filter_and_a_fact_and_nothing_else():
    plugin = load_plugin(FOLDER)
    assert len(plugin.reply_filters) == 1 and len(plugin.prompt_facts) == 1
    assert not plugin.tools and not plugin.phrases and not plugin.events


@pytest.mark.parametrize("mood", MOODS)
def test_a_first_tag_is_stripped_and_gives_that_moods_delivery(mood):
    config = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    out, delivery, kept = run([f"[{mood}] Well, hello there."])
    assert out == "Well, hello there."
    assert delivery == Delivery(config[f"mood_{mood}"], 1.8)
    assert kept == f"[{mood}]"


def test_a_tag_split_across_chunks_is_held_then_stripped():
    one = make()
    chunks = ["[", "exc", "ited", "] Oh ", "nice."]
    results = [one.feed(c) for c in chunks]
    assert [r.text for r in results] == ["", "", "", "Oh ", "nice."]
    assert results[3].delivery is not None and results[3].kept == "[excited]"
    assert results[4].delivery is None


def test_the_tag_may_follow_leading_space_and_is_read_in_any_case():
    out, delivery, _ = run(["  [Whisper]  Closer now."])
    assert out == "Closer now." and delivery.instruction.startswith("Whisper")


def test_a_reply_without_a_tag_is_released_at_once_unchanged():
    one = make()
    assert one.feed("Hello there. ") == Fed("Hello there. ")
    assert one.feed("More.") == Fed("More.")


def test_an_unknown_tag_is_stripped_and_the_delivery_stays_the_default():
    out, delivery, kept = run(["[giddy] Hello there."])
    assert (out, delivery, kept) == ("Hello there.", None, "")


@pytest.mark.parametrize("tag", ["[excited!]", "[two words]", "[ ]"])
def test_a_tag_that_is_not_a_listed_mood_is_stripped_with_the_default_delivery(tag):
    out, delivery, _ = run([f"{tag} Hello there."])
    assert out == "Hello there." and delivery is None


def test_an_opening_bracket_that_does_not_close_soon_is_left_alone():
    opening = "[excited Hello there, friend of mine."
    out, delivery, _ = run([opening[:12], opening[12:]])
    assert (out, delivery) == (opening, None)


def test_an_unclosed_bracket_is_released_by_the_bound_not_held_for_the_whole_reply():
    one = make()
    first = one.feed("[excited and then some long words follow")
    assert first.text.startswith("[excited and") and first.delivery is None


def test_the_wait_for_a_tag_is_bounded_by_the_characters_held():
    one = make()
    assert one.feed("[exci").text == ""
    released = one.feed("ted and calm and more").text
    assert released == "[excited and calm and more"


def test_a_short_reply_that_ends_inside_a_possible_tag_is_released_at_the_end():
    out, delivery, _ = run(["[exc"])
    assert out == "[exc" and delivery is None


def test_a_tag_in_the_middle_is_stripped_and_changes_nothing():
    out, delivery, kept = run(["Fine. [excited] Really fine."])
    assert (out, delivery, kept) == ("Fine.  Really fine.", None, "")


def test_a_tag_in_the_middle_split_across_chunks_is_stripped_too():
    out, delivery, _ = run(["Fine. [exc", "ited] Really", " fine."])
    assert out == "Fine.  Really fine." and delivery is None


def test_a_second_tag_after_the_first_is_stripped_and_does_not_change_the_delivery():
    out, delivery, _ = run(["[calm] Slowly. [excited] Still slowly."])
    assert out == "Slowly.  Still slowly."
    assert (
        delivery.instruction
        == tomllib.loads((FOLDER / "plugin.toml").read_text())["config"]["mood_calm"]
    )


def test_a_bracket_that_is_never_closed_in_the_middle_comes_out_at_the_end():
    out, _, _ = run(["Fine. [exc"])
    assert out == "Fine. [exc"


def test_with_the_switch_off_only_a_leading_mood_tag_is_taken_off():
    out, delivery, kept = run(["[excited] Hello. [calm] There."], voice_moods=False)
    assert (out, delivery, kept) == ("Hello. [calm] There.", None, "")


@pytest.mark.parametrize(
    "text",
    ["Fine. [1] Really.", "See [link](http://x) now.", "A [Verse 1] line.", "Array [0] is first."],
)
def test_a_bracket_in_the_middle_that_is_not_a_mood_is_left_alone(text):
    out, delivery, _ = run([text])
    assert out == text and delivery is None


def test_with_the_switch_off_a_leading_bracket_that_is_not_a_mood_stays():
    out, _, _ = run(["[1] See this. And [calm] that."], voice_moods=False)
    assert out == "[1] See this. And [calm] that."


def test_the_wait_for_a_tag_ends_after_the_time_bound(monkeypatch):
    clock = [0.0]
    loads = module()
    monkeypatch.setattr(loads, "now", lambda: clock[0])
    one = loads.MoodFilter(Reply())
    assert one.feed("[exc").text == ""  # within the bound: held for the decision
    clock[0] = loads.TAG_HOLD_S + 0.1
    fed = one.feed("ited] Hi.")
    # too late for a mood, and the tag still goes
    assert (fed.text.strip(), fed.delivery) == ("Hi.", None)


def test_leading_whitespace_is_not_held_and_the_head_stays_open():
    one = make()
    assert one.feed(" ").text == " "
    assert one.feed("[exc").text == ""
    fed = one.feed("ited] Hi.")
    assert (fed.text, fed.delivery is not None) == ("Hi.", True)


def test_a_cfg_scale_that_is_not_a_number_is_refused():
    with pytest.raises(ValueError):
        make(config={"cfg_scale": True})


@pytest.mark.parametrize(("value", "sent"), [(3.0, 2.0), (0.4, 1.0), (1.5, 1.5), (2.0, 2.0)])
def test_cfg_scale_is_held_to_1_through_2(value, sent):
    _, delivery, _ = run(["[warm] Hi."], config={"cfg_scale": value})
    assert delivery.cfg_scale == sent


def test_a_blank_mood_is_not_offered_and_a_tag_for_it_gets_the_default():
    out, delivery, _ = run(["[dry] Hi."], config={"mood_dry": " "})
    assert (out, delivery) == ("Hi.", None)


@pytest.mark.parametrize(
    ("allow", "deny", "voice", "moody"),
    [
        ([], [], "alpha", True),
        (["alpha"], [], "alpha", True),
        (["beta"], [], "alpha", False),
        ([], ["alpha"], "alpha", False),
        ([], ["beta"], "alpha", True),
        (["alpha"], ["alpha"], "alpha", False),
    ],
)
def test_the_voice_lists_decide_which_voices_get_a_mood(allow, deny, voice, moody):
    out, delivery, _ = run(
        ["[warm] Hi."], config={"voices_allow": allow, "voices_deny": deny}, voice=voice
    )
    assert out == "Hi."  # the tag never reaches speech either way
    assert (delivery is not None) is moody


def test_each_reply_gets_a_filter_of_its_own():
    plugin = load_plugin(FOLDER)
    first, second = plugin.reply_filters[0](Reply()), plugin.reply_filters[0](Reply())
    first.feed("[warm] Hi.")
    assert second.feed("[calm] Hi.").delivery is not None


def test_the_fact_lists_the_moods_and_asks_for_few_tags_only_while_the_switch_is_on():
    plugin = load_plugin(FOLDER)
    fact = plugin.prompt_facts[0]
    text = fact(FakeContext.for_plugin(FOLDER, voice_moods=True))
    assert all(f"[{m}]" in text for m in MOODS)
    assert "most replies" in text and "one tag" in text and "very start" in text
    assert fact(FakeContext.for_plugin(FOLDER)) is None


def test_the_fact_leaves_out_a_mood_the_user_blanked():
    fact = load_plugin(FOLDER, config={"mood_dry": ""}).prompt_facts[0]
    text = fact(FakeContext.for_plugin(FOLDER, config={"mood_dry": ""}, voice_moods=True))
    assert "[dry]" not in text and "[warm]" in text


def test_the_fact_is_short_and_names_no_assistant():
    text = load_plugin(FOLDER).prompt_facts[0](FakeContext.for_plugin(FOLDER, voice_moods=True))
    assert len(text) < 500
    assert FakeContext().assistant_name not in text

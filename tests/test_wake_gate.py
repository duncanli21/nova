"""The wake gate asleep: which heard phrases wake it, which words go through, and the one-line
record of a near miss (the candidate word only, never the speech around it)."""

import pytest
from speakrail.harness import wake

WORD_MS = 200
STEP_MS = 250  # 50 ms between words, well inside the 350 ms gap: only the first starts a phrase
START = "not at the start of a phrase"
ADDRESSED = "not addressed"
SPELLING = "not a known spelling"


class FakeSession:
    def __init__(self):
        self.lines, self.sent = [], []

    def _line(self, text):
        self.lines.append(text)

    def send(self, obj):
        self.sent.append(obj)


@pytest.fixture
def gate(cfg):
    cfg(assistant_name="Nova", wake="", wake_variants="", wake_on="on")
    return wake.WakeGate(FakeSession())


@pytest.fixture
def gate_off(cfg):
    cfg(assistant_name="Nova", wake="", wake_variants="", wake_on="on", wake_in_phrase=False)
    return wake.WakeGate(FakeSession())


def events(*phrases, start=0):
    """one transcript event per phrase, each word right after the one before"""
    out = []
    for phrase in phrases:
        words = []
        for text in phrase.split():
            words.append({"text": text, "start": start, "end": start + WORD_MS})
            start += STEP_MS
        out.append({"type": "transcript", "text": phrase, "words": words})
    return out


def hear(gate, *phrases, t=100.0):
    """the words the gate passes on"""
    passed = []
    for ev in events(*phrases):
        out = gate.filter("transcript", ev, t)
        passed += [w["text"] for w in out["words"]] if out else []
    return passed


def miss_line(word, why):
    return f"(wake gate: near miss {word!r}, {why})"


def miss_event(word, why):
    return {"type": "wake_miss", "word": word, "why": why, "name": "nova"}


SAME = "the same with the in-phrase rule off"
ROWS = [
    # (transcript events, (words passed on (None: stays asleep), near-miss record) with the
    # in-phrase rule on, the same with it off)
    (("Nova play a sound",), (["Nova", "play", "a", "sound"], None), SAME),
    (("hey Nova play a sound",), (["hey", "Nova", "play", "a", "sound"], None), SAME),
    (
        ("Dude, Nova, that did not work",),
        (["Nova,", "that", "did", "not", "work"], None),
        (None, ("Nova,", START)),
    ),
    (("yeah. Nova play a sound",), (["Nova", "play", "a", "sound"], None), (None, ("Nova", START))),
    (
        ("Hey there Nova.",),
        (["Hey", "there", "Nova."], None),
        (None, ("Nova.", START)),
    ),
    (("I named it Nova because",), (None, ("Nova", ADDRESSED)), (None, ("Nova", START))),
    (("we saw a supernova, last night",), (None, None), SAME),
    (("is that Nova's lamp",), (None, ("Nova's", ADDRESSED)), (None, ("Nova's", START))),
    (("that is Nova's, lamp",), (None, ("Nova's,", ADDRESSED)), (None, ("Nova's,", START))),
    (
        ("Dude, Nova's, lamp",),
        (None, ("Nova's,", ADDRESSED)),
        (None, ("Nova's,", START)),
    ),
    (
        ("all right then Nova,” play it",),
        (["Nova,”", "play", "it"], None),
        (None, ("Nova,”", START)),
    ),
    (
        ("all right then Nova... play it",),
        (["Nova...", "play", "it"], None),
        (None, ("Nova...", START)),
    ),
    (
        ("all right then Nova… play it",),
        (["Nova…", "play", "it"], None),
        (None, ("Nova…", START)),
    ),
    (("Novah what time is it",), (["Novah", "what", "time", "is", "it"], None), SAME),
    (
        ("well, Novah, what time is it",),
        (["Novah,", "what", "time", "is", "it"], None),
        (None, ("Novah,", START)),
    ),
    (("I said no va play a sound",), (None, ("no va", SPELLING)), SAME),
    (("ask nover for the time",), (None, None), SAME),
    (("Nowa play a sound",), (None, ("Nowa", SPELLING)), SAME),
    (("well, Nowa, play a sound",), (None, ("Nowa,", SPELLING)), SAME),
    (("turn it up no", "va play a sound"), (None, ("no va", SPELLING)), SAME),
    (
        ("that did not work.", "Nova play a sound"),
        (["Nova", "play", "a", "sound"], None),
        (None, ("Nova", START)),
    ),
    (
        ("is that right, Nova?",),
        (["is", "that", "right,", "Nova?"], None),
        (None, ("Nova?", START)),
    ),
    (
        ("is that right", "Nova?"),
        (["Nova?"], None),
        (None, ("Nova?", START)),
    ),
    (
        ("wait - Nova play a sound",),
        (["Nova", "play", "a", "sound"], None),
        (None, ("Nova", START)),
    ),
    (("wait— Nova play a sound",), (["Nova", "play", "a", "sound"], None), (None, ("Nova", START))),
    (("one more thing: Nova play",), (["Nova", "play"], None), (None, ("Nova", START))),
    (("one more thing; Nova play",), (["Nova", "play"], None), (None, ("Nova", START))),
    (("wait– Nova play a sound",), (["Nova", "play", "a", "sound"], None), (None, ("Nova", START))),
    (("I told her Nova,",), (["Nova,"], None), (None, ("Nova,", START))),
    (
        ("so what hey Nova?",),
        (["so", "what", "hey", "Nova?"], None),
        (["hey", "Nova?"], None),
    ),
    (
        ("all right then Nova! lights off",),
        (["Nova!", "lights", "off"], None),
        (None, ("Nova!", START)),
    ),
]
TRAILING = {
    ("Hey there Nova.",): "Hey there Nova. passes the whole event under the trailing-name rule",
    ("is that right, Nova?",): "the trailing name keeps the question",
    ("is that right", "Nova?"): "an earlier event is never passed on",
}
IDS = [TRAILING.get(r[0], " | ".join(r[0])) for r in ROWS]


def check(gate, phrases, passed, record):
    got = hear(gate, *phrases)

    assert gate.awake == (passed is not None)
    assert got == (passed or [])
    lines = [miss_line(*record)] if record else []
    if passed:
        woke_on = next(w for w in passed if wake.norm(w) in gate.names)
        lines.append(f"(wake gate: awake on {woke_on!r})")
    assert gate.s.lines == lines
    misses = [e for e in gate.s.sent if e["type"] != "wake"]
    assert misses == ([miss_event(*record)] if record else [])


@pytest.mark.parametrize(("phrases", "on", "off"), ROWS, ids=IDS)
def test_what_wakes_the_gate_and_what_is_recorded(gate, phrases, on, off):
    check(gate, phrases, *on)


@pytest.mark.parametrize(("phrases", "on", "off"), ROWS, ids=IDS)
def test_with_the_in_phrase_rule_off_only_the_start_of_a_phrase_wakes(gate_off, phrases, on, off):
    check(gate_off, phrases, *(on if off == SAME else off))


@pytest.mark.parametrize(
    ("value", "on"), [("", True), ("1", True), ("0", False), ("off", False), ("false", False)]
)
def test_the_in_phrase_rule_has_a_switch(value, on):
    from speakrail import config

    assert config.load(env={}).wake_in_phrase is True
    assert config.load(env={"SPEAKRAIL_WAKE_IN_PHRASE": value}).wake_in_phrase is on


def test_nova_toml_switches_the_in_phrase_rule_off(tmp_path):
    from speakrail import config

    (tmp_path / "nova.toml").write_text("[wake]\nin_phrase = false\n")
    assert config.load(env={"NOVA_HOME": str(tmp_path)}).wake_in_phrase is False


def test_the_record_has_one_shape(gate):
    hear(gate, "I named it Nova because")
    hear(gate, "I said no va play a sound", t=200.0)
    assert [list(e) for e in gate.s.sent] == [["type", "word", "why", "name"]] * 2


def test_unrelated_speech_leaves_no_trace(gate):
    talk = (
        "we should get more milk tomorrow",
        "no idea what that was about",
        "Well, the bus was late. Again!",
        "Kids, are you coming?",
    )
    for n, phrase in enumerate(talk):
        assert hear(gate, phrase, t=100.0 + 5 * n) == []
    assert gate.s.lines == [] and gate.s.sent == []
    assert not gate.awake


def test_at_most_one_record_every_two_seconds(gate):
    for t in (10.0, 11.0, 11.99, 12.0, 13.5, 14.0):
        hear(gate, "I named it Nova because", t=t)
    assert gate.s.lines == [miss_line("Nova", ADDRESSED)] * 3
    assert wake.NEAR_MISS_EVERY_S == 2.0


def test_a_fuzzy_near_miss_in_the_same_event_does_not_hide_a_true_one(gate):
    hear(gate, "novi and then I said Nova")
    assert gate.s.lines == [miss_line("Nova", ADDRESSED)]


def test_a_fuzzy_near_miss_does_not_hide_a_true_one_within_two_seconds(gate):
    hear(gate, "novi play now", t=10.0)
    hear(gate, "I named it Nova because", t=10.5)
    assert gate.s.lines == [miss_line("novi", SPELLING), miss_line("Nova", ADDRESSED)]


def test_the_limit_holds_for_each_reason_separately(gate):
    for t in (10.0, 10.5, 11.0):
        hear(gate, "novi play now", t=t)
    assert gate.s.lines == [miss_line("novi", SPELLING)]


def test_a_pair_of_words_across_a_long_silence_is_not_a_name(gate):
    hear(gate, "buy milk no")
    for ev in events("va is a nice name", start=15 * 60 * 1000):
        assert gate.filter("transcript", ev, 100.0) is None
    assert gate.s.lines == [] and gate.s.sent == []


def test_a_pair_of_words_right_after_each_other_across_two_events_is_recorded(gate):
    hear(gate, "buy milk no", "va is a nice name")
    assert gate.s.lines == [miss_line("no va", SPELLING)]


def test_an_awake_gate_records_no_near_miss(gate):
    hear(gate, "Nova play a sound")
    for n, phrase in enumerate(("I named it Nova because", "novi play now", "I said no va again")):
        hear(gate, phrase, t=200.0 + 5 * n)
    assert gate.s.lines == ["(wake gate: awake on 'Nova')"]
    assert [e["type"] for e in gate.s.sent] == ["wake"]


def test_a_three_letter_word_one_off_a_name_is_not_recorded(gate):
    assert hear(gate, "we said nov again") == []
    assert gate.s.lines == [] and gate.s.sent == []


def test_a_word_one_off_a_variant_only_is_not_recorded(gate):
    assert hear(gate, "we said novahs again") == []
    assert gate.s.lines == [] and gate.s.sent == []


def test_after_going_to_sleep_the_words_heard_before_the_wake_do_not_count(gate):
    hear(gate, "buy milk no")
    assert hear(gate, "hey Nova play") == ["hey", "Nova", "play"]
    gate._sleep("timeout")
    assert hear(gate, "Nova play a sound") == ["Nova", "play", "a", "sound"]


def test_a_miss_earlier_in_an_event_that_then_wakes_leaves_no_record(gate):
    assert hear(gate, "I named it Nova because yeah. Nova play") == ["Nova", "play"]
    assert gate.s.lines == ["(wake gate: awake on 'Nova')"]
    assert [e["type"] for e in gate.s.sent] == ["wake"]

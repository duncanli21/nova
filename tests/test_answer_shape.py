"""The shape a long task's answer must have before the model reads it: `result.usable_answer`."""

import pytest
from speakrail.plugins.result import (
    ANSWER_MAX_CHARS,
    CONFIDENCE_MAX_CHARS,
    ERROR_MAX_CHARS,
    usable_answer,
)


@pytest.mark.parametrize(
    "given,keys",
    [
        ({"answer": "Yes."}, ["answer"]),
        ({"error": "no answer (length)"}, ["error"]),
        ({"answer": "Yes.", "confidence": "high"}, ["answer", "confidence"]),
        ({"confidence": "low", "answer": "Maybe."}, ["answer", "confidence"]),
    ],
)
def test_a_usable_answer_comes_back_as_a_plain_copy_with_the_answer_first(given, keys):
    """the model reads one order whatever the provider's: a small model copies what it sees"""
    got = usable_answer(given)
    assert list(got) == keys and got == given and got is not given


JUNK = [
    None,
    "The disk is full.",
    ["answer"],
    {},
    {"answer": 1},
    {"error": 404},
    {"answer": None},
    {"answer": "a", "error": "b"},
    {"answer": "a", "extra": "b"},
    {"confidence": "high"},
    {"error": "busy", "confidence": "low"},
    {"answer": "a", "confidence": 0.9},
    {"answer": "a", "confidence": "high", "error": "b"},
    {1: "a"},
    {"answer": ""},
    {"answer": " \n\t "},
    {"error": ""},
    {"answer": "a", "confidence": " "},
    {"answer": "half a surrogate \ud800"},
]


@pytest.mark.parametrize("junk", JUNK, ids=[repr(j)[:30] for j in JUNK])
def test_any_other_shape_is_not_usable(junk):
    assert usable_answer(junk) is None


def test_each_text_is_cut_at_its_limit():
    long = {"answer": "a" * 100_000, "confidence": "c" * 100}
    assert usable_answer(long) == {
        "answer": "a" * ANSWER_MAX_CHARS,
        "confidence": "c" * CONFIDENCE_MAX_CHARS,
    }
    assert usable_answer({"error": "e" * 100_000}) == {"error": "e" * ERROR_MAX_CHARS}
    assert (ANSWER_MAX_CHARS, ERROR_MAX_CHARS, CONFIDENCE_MAX_CHARS) == (1500, 400, 20)


def test_the_check_reads_the_base_types_never_the_providers_overrides():
    class Sly(dict):
        def __iter__(self):
            raise AssertionError("iterated")

        def __getitem__(self, key):
            raise AssertionError("indexed")

        def keys(self):
            raise AssertionError("keys")

    class Text(str):
        def __getitem__(self, key):
            raise AssertionError("sliced")

        def __len__(self):
            raise AssertionError("measured")

    got = usable_answer(Sly(answer=Text("x" * 2000)))
    assert type(got["answer"]) is str and got == {"answer": "x" * 1500}


def test_a_key_of_a_str_subclass_is_refused_without_being_compared():
    class Key(str):
        __hash__ = str.__hash__

        def __eq__(self, other):
            raise AssertionError("compared")

    assert usable_answer({Key("answer"): "x"}) is None


def test_an_answer_among_very_many_other_keys_is_not_usable():
    many = {f"k{i}": "v" for i in range(200_000)}
    many["answer"] = "x"
    assert usable_answer(many) is None

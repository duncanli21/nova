"""The failure wordings live in the plugin API, once: core's own error answers use the same
objects, so what a plugin agent says and what core says cannot drift apart."""

from speakrail.plugin_api import wordings
from speakrail.plugins import runtime, tasks


def test_a_plugin_can_import_the_wordings_and_their_helpers():
    from speakrail.plugin_api.wordings import (  # noqa: F401 -- importable is the point
        COULD_NOT_START,
        DETAIL_MAX_CHARS,
        FAILED,
        NICE_NOT_STARTED,
        REFUSED,
        TIMEOUT,
        UNAVAILABLE,
        UNREADABLE,
        exception_text,
        failed,
        run_failure,
    )


def test_cores_error_answers_hold_the_wordings_themselves():
    assert runtime.TOOL_FAILED["error"] is wordings.FAILED
    assert runtime.TIMED_OUT["error"] is wordings.TIMEOUT
    assert runtime.UNREACHABLE["error"] is wordings.UNAVAILABLE
    assert tasks.NO_ANSWER["error"] is wordings.UNREADABLE


def test_the_wordings_say_what_they_said_before_the_move():
    said = (
        wordings.COULD_NOT_START,
        wordings.FAILED,
        wordings.UNREADABLE,
        wordings.TIMEOUT,
        wordings.REFUSED,
        wordings.UNAVAILABLE,
    )
    assert said == (
        "could not start",
        "failed",
        "returned no usable answer",
        "timed out",
        "refused by the service",
        "could not reach the service",
    )

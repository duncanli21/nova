"""Who hears a self-improvement outcome: the sessions that presented the access key, each kept by
its session key from its start to its end; with none, the outcome waits for the next one and goes
to the phone."""

import asyncio
import json
from pathlib import Path

import pytest
from speakrail.plugin_api import NO_SESSION_ID
from speakrail.plugin_api.testing import FakeContext

FOLDER = Path(__file__).resolve().parent.parent
RESULT = {"job_id": "j1", "status": "ready", "say": "a fix is ready", "next": "Ask the user."}

# the plugin's modules, set for each test by conftest.py (MODULES)
A = SV = MS = None


@pytest.fixture
def session(tmp_path, core):
    """session(key, trusted=True, said=1, sid="live-<key>") -> the context a session's event gets"""

    def make(key: str, *, trusted: bool = True, said: int = 1, sid: str = "") -> FakeContext:
        return FakeContext.for_plugin(
            FOLDER,
            data_dir=tmp_path / "data",
            core=core,
            session_id=sid or f"live-{key}",
            session_key=key,
            trusted=trusted,
            say_now_result=said,
        )

    return make


@pytest.fixture
def phone(app):
    pushed = []

    class Phone:
        async def notify(self, http, text, *, title=""):
            pushed.append(text)
            return True

    app.slots["notify"] = Phone()
    return pushed


def emit(event, ctx):
    """run the plugin's handlers of `event` as core does"""
    for fn in MS.plugin.events[event]:
        out = fn(ctx, []) if event == "session_end" else fn(ctx)
        if asyncio.iscoroutine(out):
            asyncio.run(out)


def deliver(result=RESULT, phone_text="the phone text") -> int:
    return asyncio.run(A.deliver(SV.current(), result, phone_text))


def test_announcements_wait_in_the_data_folder(app, tmp_path):
    A.add_announcement(RESULT)
    assert json.loads((tmp_path / "data" / "announce.json").read_text()) == [RESULT]
    assert not (tmp_path / "data" / "jobs" / "announce.json").exists()


def test_keyed_session_hears_queued_announcements_once(app, session):
    first = {"job_id": "j1", "status": "installed", "say": "one", "next": "Tell."}
    second = {"job_id": "j2", "status": "failed", "say": "two", "next": "Tell."}
    A.add_announcement(first)
    A.add_announcement(second)
    a, b = session("s1"), session("s2")
    emit("session_start", a)
    emit("session_start", b)
    assert a.said_now == [("improve_yourself", first, ""), ("improve_yourself", second, "")]
    assert b.said_now == [] and A.take_announcements() == []


def test_an_announcement_the_session_did_not_take_waits_for_the_next(app, session):
    A.add_announcement(RESULT)
    closing = session("s1", said=0)
    emit("session_start", closing)
    assert A.take_announcements() == [RESULT]
    assert SV.current().sessions == {}


def test_a_keyed_session_without_a_log_folder_hears_results_but_takes_none_waiting(
    app, session, phone
):
    A.add_announcement(RESULT)
    unlogged = session("s1", sid=NO_SESSION_ID)
    emit("session_start", unlogged)
    assert unlogged.said_now == [] and A.take_announcements() == [RESULT]
    assert deliver() == 1 and unlogged.said_now == [("improve_yourself", RESULT, "")]


def test_live_result_reaches_every_keyed_session_and_no_guest(app, session, phone):
    a, b, guest = session("s1"), session("s2"), session("s3", trusted=False)
    for ctx in (a, b, guest):
        emit("session_start", ctx)
    assert deliver() == 2
    assert a.said_now == b.said_now == [("improve_yourself", RESULT, "")]
    assert guest.said_now == [] and app.said == []
    assert phone == [] and A.take_announcements() == []


def test_closed_session_leaves_the_set(app, session, phone):
    a, b = session("s1"), session("s2")
    emit("session_start", a)
    emit("session_start", b)
    # each event of a session gets a context of its own; the key is what they share
    emit("session_end", session("s1"))
    assert list(SV.current().sessions) == ["s2"]
    b.say_now_result = 0  # closed without its end reaching the plugin yet
    assert deliver() == 0
    assert SV.current().sessions == {} and a.said_now == []
    assert A.take_announcements() == [RESULT] and phone == ["the phone text"]


def test_another_sessions_end_leaves_the_keyed_sessions(app, session):
    emit("session_start", session("s1"))
    emit("session_end", session("s2"))
    emit("session_end", session("s3", trusted=False))
    assert list(SV.current().sessions) == ["s1"]


def test_a_guest_session_end_builds_nothing(session):
    emit("session_end", session("s1", trusted=False))
    assert SV._shared == {}


def test_a_guest_start_leaves_waiting_announcements(app, session):
    first = {"job_id": "j1", "status": "installed", "say": "one", "next": "Tell."}
    A.add_announcement(first)
    A.add_announcement(RESULT)
    guest = session("s1", trusted=False)
    emit("session_start", guest)
    assert guest.said_now == [] and SV.current().sessions == {}
    assert A.take_announcements() == [first, RESULT]


def test_requeued_announcements_keep_their_order(app, session):
    items = [{"job_id": f"j{n}", "status": "failed", "say": "s", "next": "n"} for n in (1, 2, 3)]
    for item in items:
        A.add_announcement(item)
    emit("session_start", session("s1", said=0))
    assert A.take_announcements() == items


def test_a_session_closing_while_told_keeps_the_rest_in_order(app, session):
    items = [{"job_id": f"j{n}", "status": "failed", "say": "s", "next": "n"} for n in (1, 2, 3)]
    for item in items:
        A.add_announcement(item)
    closing = session("s1")
    answers = iter([1, 0, 0])  # it closes after the first

    async def say_now(kind, result, *, notice=""):
        closing.said_now.append((kind, result, notice))
        return next(answers)

    closing.say_now = say_now
    emit("session_start", closing)
    assert A.take_announcements() == items[1:]
    assert SV.current().sessions == {}


def test_an_announcement_refused_twice_is_dropped_and_logged(app, session, caplog):
    A.add_announcement(RESULT)
    emit("session_start", session("s1", said=0))  # a session closing as it starts: kept
    assert A.take_announcements() == [RESULT]
    A.add_announcement(RESULT)
    emit("session_start", session("s2", said=0))  # refused again: a result no session can say
    assert A.take_announcements() == []
    assert "announcement for job j1 dropped" in caplog.text
    later = session("s3")
    emit("session_start", later)
    assert later.said_now == []


def test_no_keyed_session_queues_and_pushes_the_phone(app, session, phone):
    emit("session_start", session("s9", trusted=False))
    assert deliver() == 0
    assert A.take_announcements() == [RESULT] and phone == ["the phone text"]
    assert app.said == []

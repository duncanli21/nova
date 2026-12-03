"""The reminders in the settings drawer: a `Reminders` panel with a `delete` action (they used to
be a slot core listed itself). Offline: the store is the plugin's own, in a temp data folder."""

import asyncio
import datetime
import inspect

import pytest
from speakrail.plugin_api import when
from speakrail.plugin_api.testing import call_action


def run(coro):
    return asyncio.run(coro)


def rows_of(A):
    """what the drawer gets from the plugin's one panel"""
    ((_, fn),) = A.plugin.panels.items()
    return run(fn(A.ctx))


def test_the_panel_runs_on_the_loop_not_in_a_thread_so_it_cannot_race_the_reminder_loop(ha):
    A = ha()
    assert inspect.iscoroutinefunction(A.plugin.panels["Reminders"])


def in_home(minutes):
    """a time `minutes` from now as the home zone writes it, with no offset"""
    now = datetime.datetime.now(when.home_tz())
    return (now + datetime.timedelta(minutes=minutes)).replace(tzinfo=None)


def aware(minutes):
    return datetime.datetime.now().astimezone() + datetime.timedelta(minutes=minutes)


def store_of(A):
    return A.module._service(A.ctx).reminders


def test_one_panel_called_reminders_with_one_delete_action(ha):
    A = ha()
    assert list(A.plugin.panels) == ["Reminders"]
    assert list(A.plugin.actions) == ["delete"]
    delete = A.plugin.actions["delete"]
    assert (delete.label, delete.confirm) == ("Delete", "")


def test_rows_come_soonest_first_with_the_time_left_or_overdue(ha):
    A = ha()
    store = store_of(A)
    later = store.add("call mum", aware(30))
    soon = store.add("take bins out", aware(10))
    gone = store.add("feed the cat", aware(-5))
    assert rows_of(A) == [
        {"id": gone["id"], "text": "feed the cat", "detail": "overdue", "actions": ["delete"]},
        {"id": soon["id"], "text": "take bins out", "detail": "in 10 min", "actions": ["delete"]},
        {"id": later["id"], "text": "call mum", "detail": "in 30 min", "actions": ["delete"]},
    ]


@pytest.mark.parametrize(
    ("minutes", "detail"),
    [
        (0.5, "in 30 s"),
        (89 / 60, "in 89 s"),
        (60, "in 60 min"),
        (100, "in 1.7 h"),
        (180, "in 3.0 h"),
    ],
)
def test_the_time_left_is_said_in_seconds_minutes_or_hours(ha, minutes, detail):
    A = ha()
    store_of(A).add("x", aware(minutes))
    assert [row["detail"] for row in rows_of(A)] == [detail]


def test_a_stored_time_without_an_offset_is_read_in_the_home_zone(ha):
    A = ha()
    store = store_of(A)
    store.add("with an offset", aware(20))
    store._items.append(
        {"id": "naive", "text": "naive", "due": in_home(10).isoformat(), "list": "", "tries": 0}
    )
    assert [(row["text"], row["detail"]) for row in rows_of(A)] == [
        ("naive", "in 10 min"),
        ("with an offset", "in 20 min"),
    ]


GOOD = {"id": "g1", "text": "good", "due": "2031-01-02T03:04:05+00:00", "tries": 0}


@pytest.mark.parametrize(
    "bad",
    [
        {"text": "no id", "due": GOOD["due"]},
        {"id": 7, "text": "id not text", "due": GOOD["due"]},
        {"id": "", "text": "empty id", "due": GOOD["due"]},
        {"id": "b", "due": GOOD["due"]},
        {"id": "b", "text": 5, "due": GOOD["due"]},
        {"id": "b", "text": "no time"},
        {"id": "b", "text": "t", "due": "not a time"},
        {"id": "b", "text": "t", "due": 5},
        {"id": "b", "text": "t", "due": None},
        "not a dict",
        None,
        ["a"],
    ],
)
def test_an_entry_that_is_malformed_is_left_out_and_the_rest_listed(ha, bad):
    A = ha()
    store = store_of(A)
    store.pending()
    store._items[:] = [GOOD, bad, {**GOOD, "id": "g2", "text": "also good"}]
    assert [row["id"] for row in rows_of(A)] == ["g1", "g2"]


def test_a_text_is_passed_whole_for_the_drawer_to_cut(ha):
    A = ha()
    store_of(A).add("x" * 300, aware(5))
    assert [len(row["text"]) for row in rows_of(A)] == [300]


def test_delete_removes_the_reminder_and_says_how_many(ha):
    A = ha()
    store = store_of(A)
    keep = store.add("call mum", aware(30))
    gone = store.add("take bins out", aware(10))
    assert run(call_action(A.plugin, "delete", A.ctx, gone["id"])) == {"deleted": 1}
    assert [row["id"] for row in rows_of(A)] == [keep["id"]]


def test_delete_of_an_id_that_is_unknown_or_already_gone_is_an_answer(ha):
    A = ha()
    gone = store_of(A).add("take bins out", aware(10))
    assert run(call_action(A.plugin, "delete", A.ctx, "nope")) == {"error": "no such reminder"}
    run(call_action(A.plugin, "delete", A.ctx, gone["id"]))
    assert run(call_action(A.plugin, "delete", A.ctx, gone["id"])) == {"error": "no such reminder"}


def test_with_reminders_off_the_panel_is_hidden_and_delete_changes_nothing(ha):
    A = ha(config={"reminders": False})
    assert rows_of(A) is None
    assert run(call_action(A.plugin, "delete", A.ctx, "any")) == {"error": "reminders are off"}
    assert not (A.data / "reminders.json").exists()

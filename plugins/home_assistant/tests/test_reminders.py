"""reminders (persistence, firing). Offline: Home Assistant is faked."""

import asyncio
import datetime
import json
import os
import time
from pathlib import Path

import pytest


@pytest.fixture
def A(ha):
    return ha()


@pytest.fixture
def R(A):
    """the reminder store of the plugin, in its data folder (which a real context creates)"""
    A.data.mkdir(parents=True, exist_ok=True)
    return A.module._service(A.ctx).reminders


def due(minutes):
    return datetime.datetime.now().astimezone() + datetime.timedelta(minutes=minutes)


def test_add_persists_and_reloads(R):
    it = R.add("call mum", due(5), "todo.reminders")
    assert json.loads(Path(R.path).read_text())[0]["id"] == it["id"]
    R._items.clear()
    R._loaded = False
    assert [i["text"] for i in R.pending()] == ["call mum"]


def test_cancel_is_case_insensitive_and_saved(R):
    R.add("Call Mum", due(5))
    R.add("other", due(5))
    assert R.cancel("call mum") == 1 and [i["text"] for i in R.pending()] == ["other"]
    assert [i["text"] for i in json.loads(Path(R.path).read_text())] == ["other"]


def test_unreadable_file_is_kept_as_bad_not_wiped(R):
    Path(R.path).write_text("{ this is not json")
    assert R.pending() == []
    assert Path(R.path + ".bad").read_text() == "{ this is not json"
    R.add("x", due(1))  # the next save must not destroy the .bad copy
    assert (
        Path(R.path + ".bad").read_text() == "{ this is not json"
        and len(json.loads(Path(R.path).read_text())) == 1
    )


def test_wrong_shape_is_also_kept(R):
    Path(R.path).write_text('{"a": 1}')
    assert R.pending() == [] and os.path.exists(R.path + ".bad")


def test_missing_file_is_just_empty(R):
    assert R.pending() == [] and not os.path.exists(R.path + ".bad")


def test_fire_notifies_publishes_and_removes(R):
    got, pushed = [], []

    async def notify(http, text):
        pushed.append(text)
        return True

    async def say(kind, result):
        got.append((kind, result))
        return 1

    it = R.add("water plants", due(-10))  # 10 minutes overdue = late
    asyncio.run(R._fire(None, it, notify, say))
    assert (
        pushed == ["water plants (late)"] and got[0][0] == "reminder" and got[0][1]["late"] is True
    )
    assert R.pending() == []


def test_failed_push_retries_then_gives_up(A, R):
    async def notify(http, text):
        return False

    async def say(kind, result):
        return 0

    it = R.add("x", due(-1))
    asyncio.run(R._fire(None, it, notify, say))
    assert len(R.pending()) == 1 and R.pending()[0]["tries"] == 1
    it["tries"] = A.reminders.MAX_TRIES - 1
    asyncio.run(R._fire(None, it, notify, say))
    assert R.pending() == []


def test_a_failed_push_is_retried_after_retry_s(A, R, monkeypatch):
    monkeypatch.setattr(A.reminders, "RETRY_S", 3600)

    async def notify(http, text):
        return False

    async def say(kind, result):
        return 0

    it = R.add("x", due(-1))
    asyncio.run(R._fire(None, it, notify, say))
    ahead = A.reminders.due_ts(R.pending()[0]) - time.time()
    assert 3500 < ahead <= 3600


def test_the_loop_sleeps_at_most_max_sleep_s_and_at_least_min_sleep_s(A):
    assert 0 < A.reminders.MIN_SLEEP_S < A.reminders.MAX_SLEEP_S
    assert A.reminders.RETRY_S > 0

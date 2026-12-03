"""The core registry of long background tasks: ids, today's status and cancel shapes, and the
bounds around what a provider's `run` does."""

import asyncio
import contextlib
import gc
import json
import logging
import os
import stat
import time
import types
import weakref
from pathlib import Path

import pytest
from speakrail.plugins.held import HELD_FAILED, HELD_FINISHED, ORPHAN_KEEP_S
from speakrail.plugins.result import ANSWER_MAX_CHARS, ERROR_MAX_CHARS
from speakrail.plugins.task_hooks import DETAIL_MAX_CHARS
from speakrail.plugins.tasks import (
    LABEL_MAX_CHARS,
    ORPHANS_MAX,
    TASK_MARGIN_S,
    TaskRegistry,
)
from speakrail.plugins.tasks_store import LOST, STOPPED, TASKS_KEEP, TasksFile

SHORT = 0.1  # the margin (and limit) the bound tests use instead of the real ones
WAIT = 5.0  # how long a test waits for what must happen: well over 2 s past any bound it sets
SECRET = "/home/someone/.keys/abc123"  # stands for exception text that must never be logged


class Inbox:
    """A deliver callback that keeps what it got."""

    def __init__(self):
        self.got = []

    def __call__(self, tool, task_id, result, elapsed_s):
        self.got.append((tool, task_id, result, elapsed_s))

    def results(self):
        return [result for _, _, result, _ in self.got]


def returning(value):
    async def run(hooks):
        return value

    return run


def held():
    """A run that waits until `release` is set, then answers; and the event."""
    release = asyncio.Event()

    async def run(hooks):
        await release.wait()
        return {"answer": "late"}

    return run, release


def stubborn(release: asyncio.Event):
    """A run that swallows every cancellation until `release` is set."""

    async def run(hooks):
        while not release.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await release.wait()
        return {"answer": "ignored the cancel"}

    return run


def until_cancelled(cancelled: list):
    """A run that never ends by itself and records its id when it is cancelled."""

    async def run(hooks):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(hooks.task_id)
            raise

    return run


class Odd(BaseException):
    """Neither an Exception nor a SystemExit."""


async def until(predicate, timeout=WAIT):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


def start(reg, run, owner="s1", *, tool="hand_off", prefix="c", label="check the disk", limit_s=60):
    return reg.start(run, tool=tool, prefix=prefix, label=label, owner=owner, limit_s=limit_s)


def outcome(run, *, limit_s=60, **settings):
    """What the owner is given for one task, and the registry after it."""

    async def go():
        reg, inbox = TaskRegistry(**settings), Inbox()
        reg.attach("s1", inbox)
        start(reg, run, limit_s=limit_s)
        assert await until(lambda: inbox.got)
        await reg.stop()
        return inbox.got[0], reg

    return asyncio.run(go())


# ---------------------------------------------------------------- ids


def test_ids_count_per_prefix_from_one_for_the_servers_life_across_owners():
    """an adopted task never shares an id with the adopter's own"""

    async def go():
        reg = TaskRegistry()
        run, release = held()
        ids = [
            start(reg, run, "s1"),
            start(reg, run, "s1"),
            start(reg, run, "s1", tool="ask_more", prefix="f"),
            start(reg, run, "s2"),
            start(reg, run, "s1"),
        ]
        reg.detach("s1")
        ids += [start(reg, run, "s1"), start(reg, run, "s3", tool="ask_more", prefix="f")]
        release.set()
        await reg.stop()
        return ids

    assert asyncio.run(go()) == ["c1", "c2", "f1", "c3", "c4", "c5", "f2"]


def test_start_after_stop_is_refused():
    async def go():
        reg = TaskRegistry()
        await reg.stop()
        run = returning({"answer": "x"})
        with pytest.raises(RuntimeError):
            start(reg, run)

    asyncio.run(go())


# ---------------------------------------------------------------- results, key order included


def test_an_answer_comes_with_task_id_first_the_tool_and_the_elapsed_time():
    (tool, tid, result, elapsed), _ = outcome(returning({"answer": "The disk is 41% full."}))
    assert (tool, tid) == ("hand_off", "c1")
    assert list(result.items()) == [("task_id", "c1"), ("answer", "The disk is 41% full.")]
    assert type(elapsed) is float


@pytest.mark.parametrize(
    "given",
    [
        {"answer": "Yes.", "confidence": "high"},
        {"error": "no answer (length)"},
    ],
)
def test_the_providers_keys_follow_task_id(given):
    (_, _, result, _), _ = outcome(returning(dict(given)))
    assert list(result.items()) == [("task_id", "c1"), *given.items()]


def test_a_run_that_raises_gives_failed_and_logs_the_type_only(caplog):
    async def run(hooks):
        raise FileNotFoundError(SECRET)

    with caplog.at_level(logging.DEBUG):
        (_, _, result, _), reg = outcome(run)
    assert list(result.items()) == [("task_id", "c1"), ("error", "failed")]
    assert "FileNotFoundError" in caplog.text and SECRET not in caplog.text
    assert reg.status("s1")["tasks"][0]["status"] == "failed"


async def _exits(hooks):
    raise SystemExit(SECRET)


async def _raises_cancelled(hooks):
    raise asyncio.CancelledError(SECRET)


async def _cancels_its_own_task(hooks):
    asyncio.current_task().cancel()
    await asyncio.sleep(0)
    return {"answer": "never"}


async def _raises_odd(hooks):
    raise Odd(SECRET)


@pytest.mark.parametrize("run", [_exits, _raises_cancelled, _cancels_its_own_task, _raises_odd])
def test_a_run_that_exits_cancels_itself_or_raises_a_base_exception_gives_failed(run, caplog):
    with caplog.at_level(logging.DEBUG):
        (_, _, result, _), reg = outcome(run)
    assert list(result.items()) == [("task_id", "c1"), ("error", "failed")]
    assert reg.status("s1")["tasks"][0]["status"] == "failed"
    assert SECRET not in caplog.text


def test_a_run_that_hangs_is_cancelled_and_times_out_after_its_limit_and_the_margin(caplog):
    async def go():
        reg, inbox, cancelled = TaskRegistry(margin_s=SHORT), Inbox(), []
        reg.attach("s1", inbox)
        start(reg, until_cancelled(cancelled), limit_s=SHORT)
        assert await until(lambda: inbox.got)
        await asyncio.sleep(0)
        seen = list(cancelled)  # before stop, or asyncio.run's shutdown, could cancel it
        await reg.stop()
        return inbox.got[0], reg, seen

    with caplog.at_level(logging.DEBUG):
        (_, _, result, _), reg, cancelled = asyncio.run(go())
    assert list(result.items()) == [("task_id", "c1"), ("error", "timed out")]
    assert reg.status("s1")["tasks"][0]["status"] == "failed"
    assert cancelled == ["c1"]
    assert "c1" in caplog.text


def test_a_run_that_swallows_its_cancellation_is_named_by_its_watcher(caplog):
    """after a timeout (once the margin has passed again) and after a cancel (at its deadline),
    without waiting for stop"""

    async def go():
        reg, inbox = TaskRegistry(margin_s=SHORT), Inbox()
        reg.attach("s1", inbox)
        release = asyncio.Event()
        start(reg, stubborn(release), limit_s=SHORT, label="times out")
        start(reg, stubborn(release), limit_s=SHORT, label="is cancelled")
        await asyncio.sleep(0)
        reg.cancel("s1", "c2")
        named = await until(
            lambda: sum("did not stop" in r.getMessage() for r in caplog.records) == 2
        )
        release.set()
        await reg.stop()
        return named, inbox.results()

    with caplog.at_level(logging.DEBUG):
        named, results = asyncio.run(go())
    assert results == [{"task_id": "c1", "error": "timed out"}]
    assert named
    stuck = [r.getMessage() for r in caplog.records if "did not stop" in r.getMessage()]
    assert any("c1" in m and "times out" in m for m in stuck)
    assert any("c2" in m and "is cancelled" in m for m in stuck)


def test_the_margin_is_added_to_the_limit():
    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        reg.attach("s1", inbox)
        run, release = held()
        start(reg, run, limit_s=0)
        await asyncio.sleep(0.3)  # TASK_MARGIN_S (30 s) is still far off
        seen = (list(inbox.got), reg.status("s1")["tasks"][0]["status"])
        release.set()
        assert await until(lambda: inbox.got)
        await reg.stop()
        return seen, inbox.results()

    assert TASK_MARGIN_S == 30
    seen, results = asyncio.run(go())
    assert seen == ([], "running")
    assert results == [{"task_id": "c1", "answer": "late"}]


# A few of result.usable_answer's cases (tests/test_answer_shape.py has them all), end to end.
JUNK = [
    None,
    "The disk is full.",
    {"answer": 1},
    {"error": "busy", "confidence": "low"},
    {"answer": ""},
    {"answer": "half a surrogate \ud800"},
]


@pytest.mark.parametrize("junk", JUNK, ids=[repr(j)[:30] for j in JUNK])
def test_a_result_of_the_wrong_shape_gives_no_usable_answer(junk, caplog):
    with caplog.at_level(logging.DEBUG):
        (_, _, result, _), reg = outcome(returning(junk))
    assert list(result.items()) == [("task_id", "c1"), ("error", "returned no usable answer")]
    assert reg.status("s1")["tasks"][0]["status"] == "failed"
    assert "surrogate" not in caplog.text and "The disk" not in caplog.text


def test_a_confidence_given_first_reaches_the_model_after_the_answer():
    (_, _, result, _), _ = outcome(returning({"confidence": "low", "answer": "Maybe."}))
    assert list(result.items()) == [("task_id", "c1"), ("answer", "Maybe."), ("confidence", "low")]


def test_a_sync_run_returning_a_dict_is_taken_as_it_is():
    (_, _, result, _), _ = outcome(lambda hooks: {"answer": "at once"})
    assert result == {"task_id": "c1", "answer": "at once"}


def test_a_long_answer_and_a_long_error_are_cut():
    (_, _, answer, _), _ = outcome(returning({"answer": "a" * 100_000, "confidence": "high"}))
    (_, _, error, _), _ = outcome(returning({"error": "e" * 100_000}))
    assert answer == {"task_id": "c1", "answer": "a" * ANSWER_MAX_CHARS, "confidence": "high"}
    assert error == {"task_id": "c1", "error": "e" * ERROR_MAX_CHARS}
    assert (ANSWER_MAX_CHARS, ERROR_MAX_CHARS) == (1500, 400)


# ---------------------------------------------------------------- status and cancel: today's shapes


def test_status_running_then_done_with_and_without_an_id():
    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        reg.attach("s1", inbox)
        run, release = held()
        start(reg, run)
        running = [reg.status("s1"), reg.status("s1", "c1"), reg.status("s1", "c9")]
        unset = [reg.status("s1", ""), reg.status("s1", None)]
        release.set()
        assert await until(lambda: inbox.got)
        done = reg.status("s1")
        await reg.stop()
        return running, unset, done

    running, unset, done = asyncio.run(go())
    entry = {"task_id": "c1", "kind": "hand_off", "status": "running", "elapsed_s": 0}
    one = json.dumps({"tasks": [entry | {"session": ""}]})
    assert [json.dumps(r) for r in running] == [one, one, '{"error": "not found"}']
    assert [json.dumps(r) for r in unset] == [one, one]
    (t,) = done["tasks"]
    assert list(t) == ["task_id", "kind", "status", "elapsed_s", "session"]
    assert t["status"] == "done"
    assert type(t["elapsed_s"]) is float


def test_status_lists_each_prefix_together_in_prefix_order_as_today():
    async def go():
        reg = TaskRegistry()
        run, release = held()
        start(reg, run, tool="ask_more", prefix="f")
        start(reg, run)
        start(reg, run, tool="ask_more", prefix="f")
        start(reg, run)
        listed = reg.status("s1")
        release.set()
        await reg.stop()
        return listed

    rows = asyncio.run(go())["tasks"]
    assert [(r["task_id"], r["kind"]) for r in rows] == [
        ("c1", "hand_off"),
        ("c2", "hand_off"),
        ("f1", "ask_more"),
        ("f2", "ask_more"),
    ]


def test_status_with_no_tasks_is_an_empty_list():
    assert TaskRegistry().status("s1") == {"tasks": []}


def test_cancel_ok_then_already_done_then_not_found_and_nothing_is_delivered():
    async def go():
        reg, inbox, cancelled = TaskRegistry(), Inbox(), []
        reg.attach("s1", inbox)
        start(reg, until_cancelled(cancelled))
        await asyncio.sleep(0)
        answers = [reg.cancel("s1", "c1"), reg.cancel("s1", "c1"), reg.cancel("s1", "c9")]
        answers += [reg.cancel("s1", None), reg.cancel("s1", "")]
        await asyncio.sleep(0.1)  # a result would be delivered by now
        status = reg.status("s1", "c1")
        rows = reg.running()
        seen = list(cancelled)
        await reg.stop()
        return answers, inbox.got, status, rows, seen

    answers, got, status, rows, cancelled = asyncio.run(go())
    assert cancelled == ["c1"]
    assert [json.dumps(a) for a in answers] == [
        '{"ok": true}',
        '{"error": "already done"}',
        '{"error": "not found"}',
        '{"error": "not found"}',
        '{"error": "not found"}',
    ]
    assert got == [] and rows == []
    (t,) = status["tasks"]
    assert (t["task_id"], t["status"]) == ("c1", "cancelled")
    # as today: a cancelled task's elapsed_s is never frozen, so it reads as running time
    assert type(t["elapsed_s"]) is int


def test_cancel_of_a_finished_task_is_already_done():
    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        reg.attach("s1", inbox)
        start(reg, returning({"answer": "x"}))
        start(reg, returning({"error": "y"}))
        assert await until(lambda: len(inbox.got) == 2)
        answers = [reg.cancel("s1", "c1"), reg.cancel("s1", "c2")]
        await reg.stop()
        return answers

    assert asyncio.run(go()) == [{"error": "already done"}] * 2


def test_a_cancel_after_the_run_returned_but_before_it_was_marked_done_is_already_done():
    """as before, when the runner marked its task done in the step its work ended"""

    async def go():
        reg, inbox, returned = TaskRegistry(), Inbox(), []
        reg.attach("s1", inbox)

        async def run(hooks):
            await asyncio.sleep(0)
            returned.append(True)
            return {"answer": "the finished answer"}

        start(reg, run)
        while not returned:  # the step after the run's last one, before the registry's
            await asyncio.sleep(0)
        answer = reg.cancel("s1", "c1")
        assert await until(lambda: inbox.got)
        await reg.stop()
        return answer, inbox.results()

    answer, results = asyncio.run(go())
    assert answer == {"error": "already done"}
    assert results == [{"task_id": "c1", "answer": "the finished answer"}]


def test_status_and_cancel_see_only_the_owners_tasks():
    async def go():
        reg, mine, theirs = TaskRegistry(), Inbox(), Inbox()
        reg.attach("s1", mine)
        reg.attach("s2", theirs)
        run, release = held()
        start(reg, run, "s1")
        start(reg, run, "s1")
        seen = [reg.status("s2"), reg.status("s2", "c2"), reg.cancel("s2", "c2")]
        assert seen == [{"tasks": []}, {"error": "not found"}, {"error": "not found"}]
        assert reg.status("s1", "c2")["tasks"][0]["status"] == "running"
        release.set()
        assert await until(lambda: len(mine.got) == 2)
        await reg.stop()
        return theirs.got

    assert asyncio.run(go()) == []


# ---------------------------------------------------------------- running(), show, label


def test_running_rows_name_the_owner_kind_and_shown_text_while_it_runs():
    async def go():
        reg = TaskRegistry()
        release = asyncio.Event()

        async def run(hooks):
            hooks.show("model " + "m" * 200)
            hooks.show(7)  # not text: ignored
            await release.wait()
            return {"answer": "x"}

        start(reg, run, "s1")
        start(reg, returning({"answer": "y"}), "s2", tool="ask_more", prefix="f")
        await asyncio.sleep(0.1)
        rows = reg.running()
        release.set()
        await until(lambda: not reg.running())
        after = reg.running()
        await reg.stop()
        return rows, after

    rows, after = asyncio.run(go())
    (row,) = rows
    assert list(row) == ["owner", "task_id", "kind", "detail", "age_s", "session"]
    assert (row["owner"], row["task_id"], row["kind"]) == ("s1", "c1", "hand_off")
    assert row["detail"] == ("model " + "m" * 200)[:DETAIL_MAX_CHARS] and DETAIL_MAX_CHARS == 80
    assert type(row["age_s"]) is float and 0 <= row["age_s"] < WAIT
    assert after == []


def test_shown_text_is_one_line_of_printable_text():
    shown = []

    async def run(hooks):
        hooks.show("model\nwith\x00 a\ttab   and\r\nmore\x1b[31m")
        shown.append(hooks.detail)
        return {"answer": "x"}

    outcome(run)
    assert shown == ["model with a tab and more [31m"]


def test_hooks_carry_the_task_id():
    seen = []

    async def run(hooks):
        seen.append(hooks.task_id)
        return {"answer": "x"}

    outcome(run)
    assert seen == ["c1"]


# ---------------------------------------------------------------- delivery


def test_a_deliver_that_raises_breaks_nothing(caplog):
    async def go():
        reg = TaskRegistry()
        good = Inbox()

        def raises(*_):
            raise ValueError(SECRET)

        def odd(*_):
            raise Odd(SECRET)

        reg.attach("bad", raises)
        reg.attach("odd", odd)
        reg.attach("good", good)
        for owner in ("bad", "odd", "good"):
            start(reg, returning({"answer": owner}), owner)
        assert await until(lambda: good.got)
        await asyncio.sleep(0.05)
        statuses = [reg.status(o)["tasks"][0]["status"] for o in ("bad", "odd", "good")]
        start(reg, returning({"answer": "again"}), "good")
        assert await until(lambda: len(good.got) == 2)
        await reg.stop()
        return statuses, good.results()

    with caplog.at_level(logging.DEBUG):
        statuses, results = asyncio.run(go())
    assert statuses == ["done"] * 3
    assert results == [{"task_id": "c3", "answer": "good"}, {"task_id": "c4", "answer": "again"}]
    assert "ValueError" in caplog.text and "Odd" in caplog.text and SECRET not in caplog.text


def test_an_owner_attached_late_gets_the_result_and_one_never_attached_does_not():
    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        run, release = held()
        start(reg, run, "s1")
        start(reg, returning({"answer": "nobody"}), "s2")
        reg.attach("s1", inbox)
        release.set()
        assert await until(lambda: inbox.got)
        await asyncio.sleep(0.05)
        statuses = [reg.status(o)["tasks"][0]["status"] for o in ("s1", "s2")]
        await reg.stop()
        return inbox.results(), statuses

    results, statuses = asyncio.run(go())
    assert results == [{"task_id": "c1", "answer": "late"}] and statuses == ["done", "done"]


# ---------------------------------------------------------------- detach, stop, memory


def test_detach_cancels_nothing_and_the_orphans_result_is_held_not_handed_over():
    async def go():
        reg, mine, theirs, adopter, cancelled = TaskRegistry(), Inbox(), Inbox(), Inbox(), []
        reg.attach("s1", mine, adopts=True)
        reg.attach("s2", theirs)
        run, release = held()
        start(reg, returning({"answer": "x"}), "s1")
        assert await until(lambda: mine.got)
        start(reg, run, "s1")
        start(reg, until_cancelled(cancelled), "s2")
        await asyncio.sleep(0)
        reg.detach("s1")
        after = (reg.status("s1"), [(r["owner"], r["task_id"]) for r in reg.running()])
        release.set()
        assert await until(lambda: len(reg.running()) == 1)
        await asyncio.sleep(0.05)  # a result would be handed over by now
        reg.attach("s3", adopter)
        reg.adopt("s3", {"hand_off"})
        adopted = reg.status("s3")
        seen = list(cancelled)  # before stop, or asyncio.run's shutdown, could cancel it
        await reg.stop()
        return after, mine.results(), theirs.got, adopter.got, adopted, seen

    (status, rows), results, theirs, given, adopted, cancelled = asyncio.run(go())
    assert cancelled == []
    assert status == {"tasks": []}
    assert rows == [(None, "c2"), ("s2", "c3")]
    assert results == [{"task_id": "c1", "answer": "x"}] and theirs == []
    assert given == []  # a held result is never handed to the session that adopts it
    (entry,) = adopted["tasks"]
    assert list(entry) == ["task_id", "kind", "status", "elapsed_s", "session"]
    assert (entry["task_id"], entry["status"]) == ("c2", "done")


def test_adopt_takes_only_orphans_of_the_named_tools_and_running_ones_become_its_own():
    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        reg.attach("s1", Inbox(), adopts=True)
        run, release = held()
        start(reg, run, "s1")
        start(reg, run, "s1", tool="ask_more", prefix="f")
        reg.detach("s1")
        reg.attach("s2", inbox)
        reg.adopt("s2", {"ask_more"})
        mine = [t["task_id"] for t in reg.status("s2")["tasks"]]
        reg.adopt("s3", {"ask_more"})
        theirs = reg.status("s3")
        owners = [(r["owner"], r["task_id"]) for r in reg.running()]
        release.set()
        assert await until(lambda: reg.running() == [])
        await asyncio.sleep(0.05)
        await reg.stop()
        return mine, theirs, owners, inbox.got

    mine, theirs, owners, got = asyncio.run(go())
    assert mine == ["f1"] and theirs == {"tasks": []}
    assert owners == [(None, "c1"), ("s2", "f1")]
    assert got == []  # the asker is gone: its answer is not handed to the adopter


def test_a_run_that_swallows_cancellation_keeps_nobody_waiting_and_stop_names_it(caplog):
    async def go():
        reg, inbox = TaskRegistry(margin_s=SHORT), Inbox()
        reg.attach("s1", inbox)
        release = asyncio.Event()
        label = "reorganise the photo folders " * 4
        start(reg, stubborn(release), label=label)
        start(reg, stubborn(release), label="second")
        start(reg, stubborn(release), "s2", label="third")
        good, _ = held()
        start(reg, good, "s3", label="well behaved")
        await asyncio.sleep(0)
        t0 = time.monotonic()
        cancelled = reg.cancel("s1", "c1")
        reg.detach("s1")
        quick = time.monotonic() - t0
        t0 = time.monotonic()
        await reg.stop()
        stopping = time.monotonic() - t0
        await asyncio.sleep(0)
        # Only the three stuck runs are left: stop has ended its own watchers.
        left = len(asyncio.all_tasks() - {asyncio.current_task()})
        release.set()
        await asyncio.sleep(0.05)
        return cancelled, quick, stopping, label, inbox.got, left

    with caplog.at_level(logging.DEBUG):
        cancelled, quick, stopping, label, got, left = asyncio.run(go())
    assert cancelled == {"ok": True} and got == [] and left == 3
    assert quick < 2.0 and stopping < WAIT  # cancel and detach never wait; stop waits the margin
    stuck = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(stuck) == 3 and LABEL_MAX_CHARS == 60
    assert any("c1" in m and label[:LABEL_MAX_CHARS] in m for m in stuck)
    assert not any(label[: LABEL_MAX_CHARS + 1] in m for m in stuck)
    assert any("second" in m for m in stuck) and any("third" in m for m in stuck)
    assert not any("well behaved" in m for m in stuck)


class _RaisingName(type):
    @property
    def __name__(cls):
        raise cls.name_raises(SECRET)


class Nameless(Exception, metaclass=_RaisingName):
    """An exception whose class name raises when read, as the watcher's log line reads it."""

    name_raises = RuntimeError


class OddlyNameless(Exception, metaclass=_RaisingName):
    """The same, its name raising neither an Exception nor a SystemExit."""

    name_raises = Odd


@pytest.mark.parametrize("raised", [Nameless, OddlyNameless], ids=["exception", "base_exception"])
def test_a_watcher_that_dies_before_marking_its_task_leaves_it_failed_and_stop_cancels_the_rest(
    raised, caplog
):
    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        reg.attach("s1", inbox)
        cancelled = []

        async def nameless(hooks):
            raise raised

        start(reg, nameless)
        marked = await until(lambda: reg.status("s1")["tasks"][0]["status"] != "running")
        start(reg, until_cancelled(cancelled))
        await asyncio.sleep(0)
        answers = (reg.cancel("s1", "c1"), inbox.results())
        await reg.stop()
        statuses = [(t["task_id"], t["status"]) for t in reg.status("s1")["tasks"]]
        return marked, answers, cancelled, statuses

    with caplog.at_level(logging.DEBUG):
        marked, (cancel, results), cancelled, statuses = asyncio.run(go())
        gc.collect()  # a watcher left with its exception would be logged now, text and all
    assert SECRET not in caplog.text
    assert (marked, cancel) == (True, {"error": "already done"})
    assert results == [{"task_id": "c1", "error": "failed"}]
    assert cancelled == ["c2"] and statuses == [("c1", "failed"), ("c2", "cancelled")]


def test_a_watcher_that_dies_while_its_run_waits_cancels_the_run():
    """once the task is marked failed nothing else would bound its run: the dying watch ends it"""

    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        reg.attach("s1", inbox)
        reg.margin_s = "not a number"  # the watch's first sum raises before it waits
        cancelled = []
        start(reg, until_cancelled(cancelled))
        marked = await until(lambda: reg.status("s1")["tasks"][0]["status"] != "running")
        ended = await until(lambda: cancelled)
        return marked, ended, cancelled, inbox.results()

    marked, ended, cancelled, results = asyncio.run(go())
    assert (marked, ended, cancelled) == (True, True, ["c1"])
    assert results == [{"task_id": "c1", "error": "failed"}]


def test_stop_cancels_every_running_task_and_delivers_nothing():
    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        reg.attach("s1", inbox)
        cancelled = []

        async def run(hooks):
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                cancelled.append(hooks.task_id)
                raise

        start(reg, run)
        start(reg, run, "s2")
        reg.detach("s2")  # an orphan is cancelled too
        await asyncio.sleep(0)
        await reg.stop()
        return cancelled, inbox.got, reg.status("s1")

    cancelled, got, status = asyncio.run(go())
    assert cancelled == ["c1", "c2"] and got == []
    assert status["tasks"][0]["status"] == "cancelled"


def test_finished_tasks_are_kept_until_the_cap_then_the_oldest_go():
    async def go():
        reg, inbox = TaskRegistry(finished_max=2), Inbox()
        reg.attach("s1", inbox)
        run, release = held()
        start(reg, run)
        for n in range(3):
            start(reg, returning({"answer": str(n)}))
        assert await until(lambda: len(inbox.got) == 3)
        listed = [(t["task_id"], t["status"]) for t in reg.status("s1")["tasks"]]
        release.set()
        await reg.stop()
        return listed

    assert asyncio.run(go()) == [("c1", "running"), ("c3", "done"), ("c4", "done")]


def test_21_orphans_keep_the_newest_20_results_and_the_oldest_is_dropped_and_logged(caplog):
    async def go():
        reg = TaskRegistry()
        reg.attach("s1", Inbox(), adopts=True)
        run, release = held()
        for _ in range(ORPHANS_MAX + 1):
            start(reg, run)
        reg.detach("s1")
        release.set()
        assert await until(lambda: reg.running() == [])
        reg.adopt("s2", {"hand_off"})
        listed = [t["task_id"] for t in reg.status("s2")["tasks"]]
        await reg.stop()
        return listed

    with caplog.at_level(logging.INFO):
        listed = asyncio.run(go())
    assert ORPHANS_MAX == 20
    assert listed == [f"c{n}" for n in range(2, 22)]
    dropped = [r.getMessage() for r in caplog.records if "dropped" in r.getMessage()]
    assert dropped == ["task c1: its held result is dropped (more than 20 are kept)"]
    assert not any("late" in r.getMessage() for r in caplog.records)  # never the answer


def reachable_texts(root, texts):
    """the texts among `texts` that can be reached from `root` by following references"""
    seen, todo, found = set(), [root], set()
    while todo:
        obj = todo.pop()
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, str):
            found |= {obj} & texts
        elif not isinstance(obj, (type, types.ModuleType)):  # these lead to everything loaded
            todo.extend(gc.get_referents(obj))
    return found


def test_a_held_result_dropped_past_the_cap_keeps_no_answer_while_tasks_json_names_it(tmp_path):
    """tasks.json still keeps the dropped task's entry (expired): its answer must go all the same"""
    path = tmp_path / "tasks.json"
    texts = {f"held answer of c{n}" for n in range(1, ORPHANS_MAX + 2)}

    async def go():
        reg = life(path)
        reg.attach("s1", Inbox(), adopts=True)
        release = asyncio.Event()

        async def run(hooks):
            await release.wait()
            return {"answer": f"held answer of {hooks.task_id}"}

        for _ in range(ORPHANS_MAX + 1):
            start(reg, run)
        reg.detach("s1")
        release.set()
        assert await until(lambda: reg.running() == [])
        await asyncio.sleep(0)
        found = reachable_texts(reg, texts)
        await reg.stop()
        return found, statuses(path)

    found, on_file = asyncio.run(go())
    assert found == texts - {"held answer of c1"}
    assert on_file["c1"] == "expired"
    assert set(on_file.values()) == {"expired", "undelivered"}


# ---------------------------------------------------------------- held results (13B)

MARKER = "MARKER-41-percent"  # the run's own text: never in a notice
ERROR_MARKER = "ERRMARK-disk-unreadable"


class Clock:
    """A frozen monotonic clock that the test moves on by hand."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def notice(task_id, label, failed=False):
    text = (HELD_FAILED if failed else HELD_FINISHED).format(label=label)
    return ("hand_off", task_id, {"task_id": task_id, "answer": text})


async def orphans(reg, *runs):
    """`runs` as (run, label) started by s1, which may adopt, then detaches; once they have all
    ended"""
    reg.attach("s1", Inbox(), adopts=True)
    for run, label in runs:
        start(reg, run, label=label)
    await asyncio.sleep(0)
    reg.detach("s1")
    assert await until(lambda: reg.running() == [])


def test_an_adopter_gets_one_notice_per_held_task_and_never_its_answer_or_error():
    async def go():
        reg, inbox, notes, later = TaskRegistry(), Inbox(), [], []
        await orphans(
            reg,
            (returning({"answer": MARKER}), "check the disk"),
            (returning({"error": ERROR_MARKER}), "check the mail"),
        )
        reg.attach("s2", inbox, notify=lambda *n: notes.append(n))
        reg.adopt("s2", {"hand_off"})
        reg.detach("s2")  # a second reload: the notices were given
        reg.attach("s3", Inbox(), notify=lambda *n: later.append(n))
        reg.adopt("s3", {"hand_off"})
        await reg.stop()
        return notes, later, inbox.got

    notes, later, got = asyncio.run(go())
    assert notes == [notice("c1", "check the disk"), notice("c2", "check the mail", failed=True)]
    assert later == [] and got == []
    assert MARKER not in repr(notes) and ERROR_MARKER not in repr(notes)
    assert HELD_FINISHED == (
        'The task "{label}" finished after the chat that asked for it closed. Its answer is kept;'
        " ask for its status to hear it."
    )
    assert HELD_FAILED == 'The task "{label}" failed after the chat that asked for it closed.'


def test_a_running_orphan_that_ends_with_its_adopter_gives_the_notice_not_the_answer():
    async def go():
        reg, inbox, notes = TaskRegistry(), Inbox(), []
        reg.attach("s1", Inbox(), adopts=True)
        run, release = held()
        start(reg, run)
        await asyncio.sleep(0)
        reg.detach("s1")
        reg.attach("s2", inbox, notify=lambda *n: notes.append(n))
        reg.adopt("s2", {"hand_off"})
        before = list(notes)
        release.set()
        assert await until(lambda: notes)
        await reg.stop()
        return before, notes, inbox.got

    assert asyncio.run(go()) == ([], [notice("c1", "check the disk")], [])


def test_status_by_id_or_by_one_label_gives_the_answer_once_then_the_task_is_delivered():
    async def go():
        reg = TaskRegistry()
        await orphans(
            reg,
            (returning({"answer": MARKER}), "check the disk"),
            (returning({"error": ERROR_MARKER}), "check the mail"),
        )
        reg.adopt("s2", {"hand_off"})
        asked = [reg.status("s2", text) for text in ("CHECK", "Disk", "c1", "nothing like it")]
        asked += [reg.status("s2", "mail"), reg.status("s2", "c2")]
        await reg.stop()
        return asked

    several, disk, again, none, mail, mail_again = asyncio.run(go())
    plain = ["task_id", "kind", "status", "elapsed_s", "session"]
    assert [list(t) for t in several["tasks"]] == [plain, plain]  # two match: no answer
    assert MARKER not in repr(several) and ERROR_MARKER not in repr(several)
    (entry,) = disk["tasks"]
    assert list(entry) == [*plain, "answer"]
    assert (entry["task_id"], entry["status"], entry["answer"]) == ("c1", "done", MARKER)
    (entry,) = again["tasks"]  # delivered: the answer was given and is not kept
    assert list(entry) == plain and entry["status"] == "done"
    assert none == {"error": "not found"}
    (entry,) = mail["tasks"]
    assert list(entry) == [*plain, "error"]
    assert (entry["task_id"], entry["status"], entry["error"]) == ("c2", "failed", ERROR_MARKER)
    assert list(mail_again["tasks"][0]) == plain


def test_a_session_that_did_not_adopt_gets_no_answer_by_any_lookup():
    async def go():
        reg = TaskRegistry()
        await orphans(reg, (returning({"answer": MARKER}), "check the disk"))
        asked = [reg.status("s3", text) for text in ("c1", "disk")] + [reg.status("s3")]
        reg.adopt("s2", {"hand_off"})
        asked += [reg.status("s3", text) for text in ("c1", "disk")] + [reg.status("s3")]
        await reg.stop()
        return asked

    nf, empty = {"error": "not found"}, {"tasks": []}
    assert asyncio.run(go()) == [nf, nf, empty, nf, nf, empty]


def test_after_a_day_nothing_is_announced_and_the_task_is_expired_without_its_answer():
    async def go():
        clock, notes = Clock(), []
        reg = TaskRegistry(clock=clock)

        async def tracked(hooks):
            hooks.found_session("sess-7")
            return {"answer": MARKER}

        await orphans(
            reg,
            (tracked, "check the disk"),
            (returning({"error": ERROR_MARKER}), "check the mail"),
        )
        clock.now += ORPHAN_KEEP_S
        reg.attach("s3", Inbox(), notify=lambda *n: notes.append(n))
        reg.adopt("s3", {"hand_off"})
        asked = [reg.status("s3", text) for text in ("c1", "disk", "c2")] + [reg.status("s3")]
        kept = [t.held for t in reg._tasks.values()]
        await reg.stop()
        return notes, asked, kept

    notes, asked, kept = asyncio.run(go())
    assert notes == [] and kept == [None, None]
    assert MARKER not in repr(asked) and ERROR_MARKER not in repr(asked)
    one = {"task_id": "c1", "kind": "hand_off", "status": "expired", "elapsed_s": 0.0}
    one["session"] = "sess-7"
    two = {"task_id": "c2", "kind": "hand_off", "status": "expired", "elapsed_s": 0.0}
    two["session"] = ""
    assert [json.dumps(a) for a in asked] == [
        json.dumps({"tasks": [one]}),
        '{"error": "not found"}',  # an expired task is no longer held: the label finds nothing
        json.dumps({"tasks": [two]}),
        json.dumps({"tasks": [one, two]}),
    ]


def test_a_held_answer_expires_on_time_with_no_call_to_the_registry(tmp_path, monkeypatch):
    """three days on the registry's clock and nobody asks: the answer still goes, and the file
    says expired; the keeping time is cut to a fraction of a second so its timer fires here"""
    from speakrail.plugins import held as held_module

    monkeypatch.setattr(held_module, "ORPHAN_KEEP_S", 0.2)
    path, text = tmp_path / "tasks.json", f"{MARKER} of c1"

    async def go():
        clock = Clock()
        reg = TaskRegistry(clock=clock)
        reg.keep_in(TasksFile(path))
        reg.attach("s1", Inbox(), adopts=True)
        release = asyncio.Event()

        async def run(hooks):
            await release.wait()
            return {"answer": f"{MARKER} of {hooks.task_id}"}

        start(reg, run)
        reg.detach("s1")
        release.set()
        assert await until(lambda: statuses(path) == {"c1": "undelivered"})
        clock.now += 3 * 24 * 3600
        expired = await until(lambda: statuses(path) == {"c1": "expired"})
        found = reachable_texts(reg, {text})
        await reg.stop()
        return expired, found

    assert asyncio.run(go()) == (True, set())


def test_a_notified_answer_left_unasked_for_a_day_expires():
    async def go():
        clock, notes = Clock(), []
        reg = TaskRegistry(clock=clock)
        await orphans(reg, (returning({"answer": MARKER}), "check the disk"))
        reg.attach("s2", Inbox(), notify=lambda *n: notes.append(n))
        reg.adopt("s2", {"hand_off"})
        clock.now += ORPHAN_KEEP_S
        asked = reg.status("s2", "c1")
        await reg.stop()
        return notes, asked

    notes, asked = asyncio.run(go())
    assert notes == [notice("c1", "check the disk")]
    assert asked["tasks"][0]["status"] == "expired" and MARKER not in repr(asked)


def test_expired_task_is_dropped_on_detach_not_followed(tmp_path):
    """a held answer expires under its adopter A, which sees it expired; once A detaches, B, the
    next to adopt, is never offered it, and tasks.json no longer names it"""
    path = tmp_path / "tasks.json"

    async def go():
        clock = Clock()
        reg = life(path, clock=clock)
        await orphans(reg, (returning({"answer": MARKER}), "check the disk"))
        reg.attach("A", Inbox(), adopts=True)
        reg.adopt("A", {"hand_off"})
        clock.now += ORPHAN_KEEP_S
        seen_by_a = [(t["task_id"], t["status"]) for t in reg.status("A")["tasks"]]
        reg.detach("A")
        reg.attach("B", Inbox(), adopts=True)
        reg.adopt("B", {"hand_off"})
        seen_by_b = reg.status("B")
        on_file = statuses(path)
        await reg.stop()
        return seen_by_a, seen_by_b, on_file

    seen_by_a, seen_by_b, on_file = asyncio.run(go())
    assert seen_by_a == [("c1", "expired")]
    assert seen_by_b == {"tasks": []}
    assert on_file == {}


def test_only_an_asker_attached_as_an_adopter_hands_its_orphans_over_the_rest_are_dropped(caplog):
    """an owner that may not adopt (an API client, a page without the key) or was never attached:
    its orphan is never adopted, its result is dropped when it ends, before or after another
    owner adopts, and the drop is logged by its id alone; an owner's later claim changes nothing"""

    async def go():
        reg, notes, runs = TaskRegistry(), [], []
        reg.attach("page", Inbox(), adopts=True)
        reg.attach("api", Inbox())
        for owner in ("page", "api", "nobody"):
            for when in ("before", "after"):
                runs.append(held())
                start(reg, runs[-1][0], owner, label=f"{owner} {when} {MARKER}")
        reg.attach("api", Inbox(), adopts=True)  # a later claim: its tasks were asked without
        await asyncio.sleep(0)
        for owner in ("page", "api", "nobody"):
            reg.detach(owner)
        for _, release in runs[0::2]:
            release.set()
        assert await until(lambda: len(reg.running()) == 3)
        reg.attach("s4", Inbox(), notify=lambda *n: notes.append(n), adopts=True)
        reg.adopt("s4", {"hand_off"})
        early = [t["task_id"] for t in reg.status("s4")["tasks"]]  # c4 and c6 still run
        for _, release in runs[1::2]:
            release.set()
        assert await until(lambda: reg.running() == [])
        lookups = [reg.status("s4", text) for text in ("c3", "c4", "c5", "c6", "api", "nobody")]
        listed = [t["task_id"] for t in reg.status("s4")["tasks"]]
        kept = sorted(reg._tasks)
        await reg.stop()
        return notes, lookups, early, listed, kept

    with caplog.at_level(logging.DEBUG):
        notes, lookups, early, listed, kept = asyncio.run(go())
    label = "page {} " + MARKER
    assert notes == [notice("c1", label.format("before")), notice("c2", label.format("after"))]
    assert lookups == [{"error": "not found"}] * 6
    assert early == listed == kept == ["c1", "c2"]
    dropped = [r.getMessage() for r in caplog.records if "dropped" in r.getMessage()]
    drop = "task {} ended after its asker closed; its result is dropped"
    assert sorted(dropped) == [drop.format(n) for n in ("c3", "c4", "c5", "c6")]
    assert not any(MARKER in r.getMessage() or "before" in r.getMessage() for r in caplog.records)


def test_detach_forgets_the_owners_finished_tasks_and_keeps_its_running_ones():
    async def go():
        reg, inbox, cancelled = TaskRegistry(finished_max=1), Inbox(), []
        reg.attach("s1", inbox)
        start(reg, returning({"answer": "x"}))
        assert await until(lambda: inbox.got)
        start(reg, until_cancelled(cancelled))
        await asyncio.sleep(0)
        reg.detach("s1")
        await asyncio.sleep(0)
        after = reg.status("s1"), list(reg._finished), list(cancelled)
        await reg.stop()  # cancelling c2 pushes nothing of s1's out: it is forgotten
        return after, list(cancelled)

    assert asyncio.run(go()) == (({"tasks": []}, [], []), ["c2"])


def test_detach_and_the_end_of_a_task_keep_nothing_of_the_owner_or_the_runs_value():
    class Owner:
        """An owner object, so the test can see whether the registry still holds it."""

    class Value:
        """What a run returned: never usable, so the registry should not keep it."""

    async def go():
        reg, inbox = TaskRegistry(), Inbox()
        owner, value = Owner(), Value()
        reg.attach(owner, inbox)
        start(reg, returning(value), owner)
        assert await until(lambda: inbox.got)
        await asyncio.sleep(0)
        reg.detach(owner)
        refs = weakref.ref(owner), weakref.ref(value)
        del owner, value
        gc.collect()
        await reg.stop()
        return [ref() for ref in refs], inbox.results()

    alive, results = asyncio.run(go())
    assert results == [{"task_id": "c1", "error": "returned no usable answer"}]
    assert alive == [None, None]


GOOD_START = dict(tool="t", prefix="c", label="L", owner="s1", limit_s=5)


@pytest.mark.parametrize(
    "bad",
    [
        {"label": None},
        {"limit_s": "10"},
        {"limit_s": None},
        {"limit_s": float("nan")},
        {"limit_s": float("inf")},
        {"limit_s": -1},
        {"limit_s": True},
        {"prefix": "c1"},
        {"prefix": ""},
        {"prefix": 5},
        {"tool": None},
    ],
    ids=repr,
)
def test_start_refuses_bad_inputs_before_it_counts_or_runs_anything(bad):
    calls = []

    async def run(hooks):
        calls.append(hooks.task_id)
        return {"answer": "x"}

    async def go():
        reg = TaskRegistry()
        with pytest.raises((TypeError, ValueError)):
            reg.start(run, **{**GOOD_START, **bad})
        await asyncio.sleep(0.05)
        first = start(reg, returning({"answer": "x"}))
        await reg.stop()
        return first, reg.running()

    assert asyncio.run(go()) == ("c1", []) and calls == []


def test_start_without_a_running_loop_counts_nothing():
    reg = TaskRegistry()
    with pytest.raises(RuntimeError):
        start(reg, returning({"answer": "x"}))

    async def go():
        first = start(reg, returning({"answer": "x"}))
        await reg.stop()
        return first

    assert asyncio.run(go()) == "c1"


# ---------------------------------------------------------------- tasks.json (Task 14)

TAIL = "TAILMARK-past-sixty"  # in a task's text past its first 60 characters: never on disk
CONTEXT_MARK, TALK_MARK = "CTXMARK-the-context", "TALKMARK-the-conversation"


def on_disk(path):
    return json.loads(path.read_text(encoding="utf-8"))


def statuses(path):
    return {e["task_id"]: e["status"] for e in on_disk(path)}


def life(path, **settings):
    """a server's life: a registry that reads the file at `path`, then keeps it"""
    reg = TaskRegistry(**settings)
    reg.keep_in(TasksFile(path))
    return reg


def entry(task_id, status, tool="hand_off"):
    """a file entry as the registry writes one"""
    ended = None if status == "running" else 1_700_000_100
    return {
        "task_id": task_id,
        "tool": tool,
        "label": "check the disk",
        "asked_in": "session",
        "status": status,
        "started": 1_700_000_000,
        "ended": ended,
    }


@pytest.mark.parametrize("end", ["crash", "stop"])
def test_a_crash_or_a_clean_stop_gives_one_report_each_and_nothing_runs_again(tmp_path, end):
    path, runs = tmp_path / "tasks.json", []

    async def first_life():
        reg = life(path)
        reg.attach("s1", Inbox(), adopts=True)
        stays, ends = asyncio.Event(), asyncio.Event()

        async def run(hooks):
            runs.append(hooks.task_id)
            await (stays if hooks.task_id == "c1" else ends).wait()
            return {"answer": MARKER}

        start(reg, run, label="check the disk")
        start(reg, run, label="check the mail")
        await asyncio.sleep(0)
        reg.detach("s1")  # c2's answer is then held, in memory only
        ends.set()
        assert await until(lambda: statuses(path) == {"c1": "running", "c2": "undelivered"})
        crashed = path.read_bytes()
        await reg.stop()
        if end == "crash":
            path.write_bytes(crashed)  # as a crash leaves it: c1 still running
        return statuses(path)

    async def later_life():
        reg, other, told, later = life(path), Inbox(), Inbox(), Inbox()
        reg.attach("s0", other, notify=other, adopts=True)
        reg.adopt("s0", {"ask_more"})  # does not declare the tool: told nothing
        for owner, inbox in (("s2", told), ("s3", later)):
            reg.attach(owner, inbox, notify=inbox, adopts=True)
            reg.adopt(owner, {"hand_off"})
        await reg.stop()
        assert later.got == []  # told once only, to the first
        return other.got, [got[:3] for got in told.got]

    at_stop = asyncio.run(first_life())
    other, notes = asyncio.run(later_life())
    assert at_stop == {"c1": "running" if end == "crash" else "interrupted", "c2": "undelivered"}
    assert other == []
    lost = "finished, but its answer was lost in a restart"
    assert notes == [
        ("hand_off", "c1", {"task_id": "c1", "error": "stopped by a restart"}),
        ("hand_off", "c2", {"task_id": "c2", "error": lost}),
    ]
    assert [list(note[2]) for note in notes] == [["task_id", "error"]] * 2
    assert (notes[0][2]["error"], notes[1][2]["error"]) == (STOPPED, LOST)
    assert statuses(path) == {"c1": "reported", "c2": "reported"}
    assert asyncio.run(later_life()) == ([], [])  # a third life is told nothing
    assert runs == ["c1", "c2"]  # nothing ran again


def test_a_stop_marks_a_running_task_interrupted_before_it_is_cancelled(tmp_path):
    path, seen = tmp_path / "tasks.json", []

    async def go():
        reg = life(path)
        reg.attach("s1", Inbox(), adopts=True)

        async def run(hooks):
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                seen.append(statuses(path))
                raise

        start(reg, run)
        await asyncio.sleep(0)
        await reg.stop()

    asyncio.run(go())
    assert seen == [{"c1": "interrupted"}] and statuses(path) == {"c1": "interrupted"}


def test_the_file_holds_ids_and_a_label_never_the_rest_of_the_text_context_talk_or_result(
    tmp_path,
):
    from speakrail.harness.handoff_jobs import start_job

    path, texts = tmp_path / "tasks.json", []
    task = "check  the\n\tdisk " + "x" * 45 + TAIL
    assert TAIL not in " ".join(task.split())[:LABEL_MAX_CHARS]

    class Runner:
        limit_s = 60

        def __init__(self):
            self.gates = {}

        async def run(self, job):
            await self.gates.setdefault(job.task_id, asyncio.Event()).wait()
            return {"error": ERROR_MARKER} if job.task_id == "c3" else {"answer": MARKER}

    async def go():
        reg, runner, inbox = life(path), Runner(), Inbox()
        reg.attach("s1", inbox, adopts=True)
        ids = dict(session_id="sess-7", session_key="s1", conversation_key="s1#0")
        asked = dict(tool="hand_off", asker_private=False)
        for _ in range(3):
            start_job(reg, runner, task, CONTEXT_MARK, TALK_MARK, **ids, **asked)
        await asyncio.sleep(0)
        for task_id in ("c1", "c3"):  # one answer and one error, their asker there
            runner.gates.setdefault(task_id, asyncio.Event()).set()
        assert await until(lambda: len(inbox.got) == 2)
        texts.append(path.read_text(encoding="utf-8"))
        reg.detach("s1")
        runner.gates.setdefault("c2", asyncio.Event()).set()  # held: its asker is gone
        assert await until(lambda: statuses(path)["c2"] == "undelivered")
        texts.append(path.read_text(encoding="utf-8"))
        reg.attach("s2", Inbox(), adopts=True)
        reg.adopt("s2", {"hand_off"})
        given = reg.status("s2", "c2")
        texts.append(path.read_text(encoding="utf-8"))
        await reg.stop()
        return given

    given = asyncio.run(go())
    assert given["tasks"][0]["answer"] == MARKER  # the answer was there, in memory
    for text in texts:
        for mark in (TAIL, CONTEXT_MARK, TALK_MARK, MARKER, ERROR_MARKER):
            assert mark not in text
    label = " ".join(task.split())[:LABEL_MAX_CHARS]  # collapsed, then cut
    first, *_ = entries = on_disk(path)
    assert list(first) == ["task_id", "tool", "label", "asked_in", "status", "started", "ended"]
    assert [(e["task_id"], e["status"]) for e in entries] == [
        ("c1", "done"),
        ("c2", "delivered"),
        ("c3", "failed"),
    ]
    assert {(e["label"], e["asked_in"], e["tool"]) for e in entries} == {
        (label, "sess-7", "hand_off")
    }
    assert all(type(e["started"]) is int and e["ended"] >= e["started"] for e in entries)


@pytest.mark.parametrize("before", [None, 0o644], ids=["new", "looser"])
def test_the_file_is_0600_also_when_it_replaces_a_looser_one(tmp_path, before):
    path = tmp_path / "tasks.json"
    if before is not None:
        path.write_text("[]", encoding="utf-8")
        path.chmod(before)

    async def go():
        reg = life(path)
        reg.attach("s1", Inbox(), adopts=True)
        start(reg, returning({"answer": "x"}))
        assert await until(lambda: path.exists() and statuses(path) == {"c1": "done"})
        await reg.stop()

    asyncio.run(go())
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_at_the_start_a_looser_file_is_0600_and_a_dead_writes_temp_files_go(tmp_path):
    """before any write: a 0644 file left by hand, and the temp files of a write a crash cut
    short; another dot file in the folder is not the registry's and stays"""
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps([entry("c1", "done")]), encoding="utf-8")
    path.chmod(0o644)
    leftovers = [tmp_path / ".tasks.json.a1b2c3d4", tmp_path / ".tasks.json.zz_9"]
    for leftover in leftovers:
        leftover.write_text("[", encoding="utf-8")
    other = tmp_path / ".tasks.jsonl.keep"
    other.write_text("x", encoding="utf-8")
    life(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == [".tasks.jsonl.keep", "tasks.json"]
    assert statuses(path) == {"c1": "done"}


def test_each_write_replaces_the_whole_file_from_a_temp_file_in_its_folder(tmp_path, monkeypatch):
    path, moves, real = tmp_path / "tasks.json", [], os.replace

    def replace(src, dst):
        moves.append((Path(src), Path(dst), json.loads(Path(src).read_text(encoding="utf-8"))))
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)

    async def go():
        reg, inbox = life(path), Inbox()
        reg.attach("s1", inbox, adopts=True)
        start(reg, returning({"answer": "x"}))
        assert await until(lambda: inbox.got)
        await reg.stop()

    asyncio.run(go())
    assert [m[2][0]["status"] for m in moves] == ["running", "done"]
    assert all(dst == path and src.parent == tmp_path and src != path for src, dst, _ in moves)
    assert [p.name for p in tmp_path.iterdir()] == ["tasks.json"]


@pytest.mark.parametrize(
    "content",
    [
        b"not json {",
        b'{"tasks": []}',
        b'[{"task_id": "c1"}]',
        b"\xff\xfe",
        b'[1, "two"]',
        json.dumps([entry("c1", "done") | {"ended": None}]).encode(),
        b"[" * 100_000 + b"]" * 100_000,
    ],
    ids=["text", "object", "fields", "bytes", "items", "ended-null", "nested"],
)
def test_an_unreadable_file_is_set_aside_once_logged_by_name_and_the_registry_starts_empty(
    tmp_path, caplog, content
):
    path, bad = tmp_path / "tasks.json", tmp_path / "tasks.json.bad"
    path.write_bytes(content)
    with caplog.at_level(logging.INFO):
        life(path)
        moved = bad.read_bytes(), path.exists()
        life(path)  # the next start finds no file: nothing is set aside again

    async def go():
        reg, inbox = life(path), Inbox()
        reg.attach("s1", inbox, adopts=True)
        first = start(reg, returning({"answer": "x"}))
        assert await until(lambda: inbox.got)
        await reg.stop()
        return first

    assert moved == (content, False) and bad.read_bytes() == content
    logged = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(logged) == 1 and str(path) in logged[0] and "tasks.json.bad" in logged[0]
    assert asyncio.run(go()) == "c1" and statuses(path) == {"c1": "done"}


def test_an_unwritable_file_is_logged_once_and_the_registry_goes_on_in_memory(tmp_path, caplog):
    blocker = tmp_path / "home"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    path = blocker / "tasks.json"

    async def go():
        reg, inbox = life(path), Inbox()
        reg.attach("s1", inbox, adopts=True)
        start(reg, returning({"answer": "x"}))
        start(reg, returning({"answer": "y"}))
        assert await until(lambda: len(inbox.got) == 2)
        listed = [t["status"] for t in reg.status("s1")["tasks"]]
        await reg.stop()
        return inbox.results(), listed

    with caplog.at_level(logging.INFO):
        results, listed = asyncio.run(go())
    assert results == [{"task_id": "c1", "answer": "x"}, {"task_id": "c2", "answer": "y"}]
    assert listed == ["done", "done"]
    logged = [r.getMessage() for r in caplog.records if str(path) in r.getMessage()]
    assert len(logged) == 1 and "could not be written" in logged[0]


def test_the_counter_goes_on_past_the_highest_id_per_prefix_in_the_file(tmp_path):
    path = tmp_path / "tasks.json"
    written = [entry("c7", "done"), entry("f3", "reported"), entry("c2", "delivered")]
    path.write_text(json.dumps(written), encoding="utf-8")

    async def go():
        reg, inbox = life(path), Inbox()
        reg.attach("s1", inbox, adopts=True)
        ids = [start(reg, returning({"answer": "x"}), prefix=p) for p in ("c", "f", "x")]
        assert await until(lambda: len(inbox.got) == 3)
        await reg.stop()
        return ids

    assert asyncio.run(go()) == ["c8", "f4", "x1"]
    assert list(statuses(path)) == ["c7", "f3", "c2", "c8", "f4", "x1"]


def test_the_file_keeps_50_entries_dropping_the_oldest_finished_first(tmp_path):
    path = tmp_path / "tasks.json"

    async def go():
        reg, inbox = life(path), Inbox()
        reg.attach("s1", inbox, adopts=True)
        run, release = held()
        start(reg, run)  # the oldest, but it runs throughout
        for n in range(1, TASKS_KEEP + 1):  # each done before the next: there is one to drop
            start(reg, returning({"answer": "x"}))
            assert await until(lambda n=n: len(inbox.got) == n)
        kept = list(statuses(path))
        release.set()
        await reg.stop()
        return kept

    assert TASKS_KEEP == 50
    assert asyncio.run(go()) == ["c1"] + [f"c{n}" for n in range(3, TASKS_KEEP + 2)]


def told_at_the_next_start(path):
    """what the next life's first adopter of `hand_off` is told, as (task_id, error)"""

    async def go():
        reg, told = life(path), Inbox()
        reg.attach("s9", told, notify=told, adopts=True)
        reg.adopt("s9", {"hand_off"})
        await reg.stop()
        return [(task_id, result["error"]) for _, task_id, result, _ in told.got]

    return asyncio.run(go())


def test_an_entry_still_to_report_outlasts_every_newer_finished_one(tmp_path):
    path = tmp_path / "tasks.json"
    written = [entry("c1", "interrupted")] + [entry(f"c{n}", "done") for n in range(2, 51)]
    path.write_text(json.dumps(written), encoding="utf-8")

    async def go():
        reg, inbox = life(path), Inbox()
        reg.attach("s1", inbox, adopts=True)  # it never adopts: c1 is still owed
        start(reg, returning({"answer": "x"}))
        assert await until(lambda: inbox.got)
        await reg.stop()
        return list(statuses(path))

    assert asyncio.run(go()) == ["c1"] + [f"c{n}" for n in range(3, 52)]
    assert told_at_the_next_start(path) == [("c1", STOPPED)]
    assert told_at_the_next_start(path) == []  # once


def test_51_running_tasks_keep_the_file_at_50_dropping_the_oldest_running(tmp_path):
    path = tmp_path / "tasks.json"

    async def go():
        reg = life(path)
        reg.attach("s1", Inbox(), adopts=True)
        for _ in range(TASKS_KEEP + 1):
            start(reg, until_cancelled([]))
        await asyncio.sleep(0)
        running = statuses(path)
        await reg.stop()
        return running

    running = asyncio.run(go())
    kept = [f"c{n}" for n in range(2, TASKS_KEEP + 2)]
    assert running == dict.fromkeys(kept, "running")
    assert statuses(path) == dict.fromkeys(kept, "interrupted")
    assert told_at_the_next_start(path) == [(task_id, STOPPED) for task_id in kept]


def test_an_owed_report_outlasts_the_running_tasks_that_fill_the_file(tmp_path):
    """among entries that each still owe something, a running one goes first: its report is only
    possible, the interrupted one's is owed already"""
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps([entry("c1", "interrupted")]), encoding="utf-8")

    async def go():
        reg = life(path)
        reg.attach("s1", Inbox(), adopts=True)  # it never adopts: c1 is still owed
        for _ in range(TASKS_KEEP):
            start(reg, until_cancelled([]))
        await asyncio.sleep(0)
        running = statuses(path)
        await reg.stop()
        return running

    running = asyncio.run(go())
    kept = [f"c{n}" for n in range(3, TASKS_KEEP + 2)]
    assert running == {"c1": "interrupted"} | dict.fromkeys(kept, "running")
    assert told_at_the_next_start(path) == [("c1", STOPPED)] + [(t, STOPPED) for t in kept]


def test_a_task_whose_asker_may_not_adopt_is_never_written_nor_reported_after_a_restart(
    tmp_path,
):
    path = tmp_path / "tasks.json"

    async def first_life():
        reg = life(path)
        reg.attach("api", Inbox())  # an API client or a page without the key
        reg.attach("page", Inbox(), adopts=True)
        start(reg, until_cancelled([]), "api", label="the guest's question")
        start(reg, until_cancelled([]), "page", label="check the disk")
        await asyncio.sleep(0)
        await reg.stop()

    async def later_life():
        reg, told = life(path), Inbox()
        reg.attach("s2", told, notify=told, adopts=True)
        reg.adopt("s2", {"hand_off"})
        await reg.stop()
        return [got[:3] for got in told.got]

    asyncio.run(first_life())
    text = path.read_text(encoding="utf-8")
    assert list(statuses(path)) == ["c2"] and "guest" not in text
    assert asyncio.run(later_life()) == [("hand_off", "c2", {"task_id": "c2", "error": STOPPED})]


# ---------------------------------------------------------------- the agent's session (Task 15)

EARLY, FINAL = "20261125_140500_ab12cd", "20261125_140501_ef34gh"


def tracked_run(release: asyncio.Event):
    """a run whose agent names its session at once, then another at its end (which replaces it)"""

    async def run(hooks):
        hooks.found_session(EARLY)
        await release.wait()
        hooks.found_session(FINAL)
        return {"answer": "x"}

    return run


def test_task_status_names_the_agents_session_once_found_whatever_the_status():
    """`session` always follows `elapsed_s`: the agent's session once it named one, else "" """

    async def go():
        reg, inbox, release = TaskRegistry(clock=lambda: 100.0), Inbox(), asyncio.Event()
        reg.attach("s1", inbox)
        start(reg, tracked_run(release))
        start(reg, returning({"answer": "y"}), label="check the mail")
        assert await until(lambda: len(inbox.got) == 1)
        running = reg.status("s1")
        release.set()
        assert await until(lambda: len(inbox.got) == 2)
        done = reg.status("s1", "c1")
        await reg.stop()
        return running, done

    running, done = asyncio.run(go())
    c1 = {"task_id": "c1", "kind": "hand_off", "status": "running", "elapsed_s": 0}
    c2 = {"task_id": "c2", "kind": "hand_off", "status": "done", "elapsed_s": 0.0, "session": ""}
    assert json.dumps(running) == json.dumps({"tasks": [c1 | {"session": EARLY}, c2]})
    c1 |= {"status": "done", "elapsed_s": 0.0, "session": FINAL}
    assert json.dumps(done) == json.dumps({"tasks": [c1]})


def test_the_file_keeps_the_agents_session_at_once_and_never_for_a_task_without(tmp_path):
    path, keys = tmp_path / "tasks.json", ["task_id", "tool", "label", "asked_in", "status"]
    keys += ["started", "ended"]

    async def first_life():
        reg, release = life(path), asyncio.Event()
        reg.attach("s1", Inbox(), adopts=True)
        start(reg, tracked_run(release))
        start(reg, until_cancelled([]), label="check the mail")
        assert await until(lambda: on_disk(path)[0].get("agent_session") == EARLY)
        release.set()
        assert await until(lambda: statuses(path)["c1"] == "done")
        await reg.stop()

    async def later_life():
        await life(path).stop()

    asyncio.run(first_life())
    asyncio.run(later_life())  # read back and written again: the session is kept
    c1, c2 = on_disk(path)
    assert (list(c1), c1["agent_session"]) == ([*keys, "agent_session"], FINAL)
    assert list(c2) == keys


def test_the_drawers_rows_carry_the_agents_session_once_found_and_none_before():
    """running() and interrupted() rows end with `session`: None when no agent named one"""

    async def go():
        reg, release = TaskRegistry(clock=lambda: 100.0), asyncio.Event()
        reg.attach("s1", Inbox())
        start(reg, tracked_run(release))
        start(reg, until_cancelled([]), label="check the mail")
        await asyncio.sleep(0)
        rows = reg.running()
        await reg.stop()
        return rows

    shape = {"owner": "s1", "kind": "hand_off", "detail": "", "age_s": 0.0}
    assert asyncio.run(go()) == [
        {"task_id": "c1", **shape, "session": EARLY},
        {"task_id": "c2", **shape, "session": None},
    ]


def test_an_interrupted_row_carries_the_session_the_file_kept(tmp_path):
    path = tmp_path / "tasks.json"
    tracked = entry("c1", "interrupted") | {"agent_session": EARLY}
    path.write_text(json.dumps([tracked, entry("c2", "interrupted")]), encoding="utf-8")

    async def go():
        reg = life(path)
        reg.attach("s2", Inbox(), notify=Inbox(), adopts=True)
        reg.adopt("s2", {"hand_off"})
        rows = reg.interrupted("s2")
        await reg.stop()
        return rows

    assert asyncio.run(go()) == [
        {"task_id": "c1", "kind": "hand_off", "age_s": 100, "session": EARLY},
        {"task_id": "c2", "kind": "hand_off", "age_s": 100, "session": None},
    ]

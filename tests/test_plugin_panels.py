"""Drawer panels and actions as core runs them: `plugins.panels()` and `plugins.run_action()`."""

import asyncio
import dataclasses
import logging
import time
from pathlib import Path

import pytest
from speakrail import config, plugins
from speakrail.plugin_api import Plugin
from speakrail.plugins.panels import PANEL_ID_MAX, PANEL_MAX_ROWS, PANEL_SCAN_MAX, PANEL_TEXT_MAX

LIMIT = 0.2  # the panel time limit these tests use
MARGIN = 0.3  # what a call may take beyond its limit before something waited for it


def loaded(name: str, plugin: Plugin) -> plugins.Loaded:
    manifest = plugins.Manifest(
        name=name,
        description="d",
        version="1",
        contacts=(),
        hosted_model=False,
        secrets=(),
        python_requires=(),
        defaults={},
        folder=Path(name),
    )
    return plugins.Loaded(manifest, plugin, {})


@pytest.fixture
def enable(monkeypatch):
    """enable(demo=plugin, ...) makes those plugins, in that order, the active registry."""

    def go(**made: Plugin) -> None:
        registry = plugins.Registry()
        for name, plugin in made.items():
            registry.add(loaded(name, plugin))
        plugins.activate(registry)

    monkeypatch.setattr(
        config,
        "CFG",
        dataclasses.replace(
            config.CFG,
            plugin_panel_timeout_s=LIMIT,
            plugin_tool_timeout_s=LIMIT,
            assistant_name="Juno",
        ),
    )
    yield go
    plugins.activate(plugins.Registry())


async def _noop(ctx, row_id):
    return {}


def answers(enable, plugin: Plugin) -> list[dict]:
    enable(demo=plugin)
    return asyncio.run(plugins.panels())


def rows_of(plugin: Plugin, enable) -> list[dict]:
    (answer,) = answers(enable, plugin)
    return answer["rows"]


def plugin_with(rows, *, title="Things") -> Plugin:
    plugin = Plugin()
    plugin.panel(title)(lambda ctx: rows)
    return plugin


# ---------------------------------------------------------------- what a panel answers


def test_panels_come_in_registry_order_with_their_actions_and_the_name_filled_in(enable):
    first, second = Plugin(), Plugin()

    @first.panel("Reminders for {name}")
    def reminders(ctx):
        return [{"id": "a", "text": "call mum", "detail": "in 5 min", "actions": ["delete"]}]

    @first.action("delete", label="Delete {name}'s row", confirm="Delete? {name} will not remind")
    async def delete(ctx, row_id):
        return {}

    @second.panel("Zebras")
    async def zebras(ctx):
        return []

    enable(beta=second, alpha=first)
    answer = asyncio.run(plugins.panels())

    assert answer == [
        {"plugin": "beta", "title": "Zebras", "rows": [], "actions": {}},
        {
            "plugin": "alpha",
            "title": "Reminders for Juno",
            "rows": [{"id": "a", "text": "call mum", "detail": "in 5 min", "actions": ["delete"]}],
            "actions": {
                "delete": {"label": "Delete Juno's row", "confirm": "Delete? Juno will not remind"}
            },
        },
    ]


def test_a_panel_that_returns_none_is_hidden_and_one_that_returns_an_empty_list_is_shown(enable):
    hidden, empty = Plugin(), Plugin()
    hidden.panel("Hidden")(lambda ctx: None)
    empty.panel("Empty")(lambda ctx: [])
    enable(a=hidden, b=empty)

    assert [p["title"] for p in asyncio.run(plugins.panels())] == ["Empty"]


def test_a_row_without_detail_or_actions_gets_empty_ones(enable):
    assert rows_of(plugin_with([{"id": "a", "text": "x"}]), enable) == [
        {"id": "a", "text": "x", "detail": "", "actions": []}
    ]


def test_rows_without_a_text_id_or_text_are_dropped(enable):
    rows = [
        {"id": "ok", "text": "kept"},
        {"text": "no id"},
        {"id": 5, "text": "numeric id"},
        {"id": "", "text": "empty id"},
        {"id": "no-text"},
        {"id": "numeric-text", "text": 5},
        {"id": "empty-text", "text": ""},
        {"id": "x" * (PANEL_ID_MAX + 1), "text": "an id too long to send back"},
        {"id": "y" * PANEL_ID_MAX, "text": "the longest id"},
        "not a dict",
        None,
    ]
    assert [r["id"] for r in rows_of(plugin_with(rows), enable)] == ["ok", "y" * PANEL_ID_MAX]


def test_actions_the_plugin_did_not_register_are_dropped_from_a_row(enable):
    plugin = plugin_with([{"id": "a", "text": "x", "actions": ["delete", "launch", 7, "delete"]}])
    plugin.action("delete", label="Delete")(_noop)
    assert rows_of(plugin, enable)[0]["actions"] == ["delete"]


def test_a_plugin_cannot_name_another_plugins_action_on_its_row(enable):
    mine, theirs = plugin_with([{"id": "a", "text": "x", "actions": ["theirs"]}]), Plugin()
    theirs.action("theirs", label="Theirs")(_noop)
    enable(mine=mine, theirs=theirs)
    (answer,) = asyncio.run(plugins.panels())
    assert answer["rows"][0]["actions"] == []


def test_a_detail_that_is_not_text_is_left_out(enable):
    assert rows_of(plugin_with([{"id": "a", "text": "x", "detail": 5}]), enable)[0]["detail"] == ""


def test_rows_are_capped_in_number_and_text_by_the_named_constants(enable):
    assert (PANEL_MAX_ROWS, PANEL_TEXT_MAX) == (50, 200)
    long = "x" * 500
    many = [{"id": str(i), "text": long, "detail": long} for i in range(80)]
    rows = rows_of(plugin_with(many), enable)
    assert [r["id"] for r in rows] == [str(i) for i in range(50)]
    assert rows[0]["text"] == "x" * 200 and rows[0]["detail"] == "x" * 200


def test_an_ordinary_long_list_shows_its_first_fifty_rows_in_the_plugins_order(enable):
    ordinary = [
        {
            "id": f"fact{i}",
            "text": f"a fact worth sixty characters, number {i:>4} " + "x" * 20,
            "detail": "3 days ago",
            "actions": ["forget"],
        }
        for i in range(300)
    ]
    plugin = plugin_with(ordinary)
    plugin.action("forget", label="Forget")(_noop)
    rows = rows_of(plugin, enable)
    assert [r["id"] for r in rows] == [f"fact{i}" for i in range(50)]
    assert all(r["actions"] == ["forget"] for r in rows)


def test_a_huge_list_of_invalid_rows_does_not_hide_the_valid_ones_before_the_cap(enable):
    rows = [{"id": "a", "text": "ok"}] + [{"text": "no id"}] * 5000
    assert [r["id"] for r in rows_of(plugin_with(rows), enable)] == ["a"]


def test_only_the_first_panel_scan_max_items_are_looked_at(enable):
    invalid = [{"text": "no id"}] * PANEL_SCAN_MAX
    valid_beyond = [{"id": "late", "text": "beyond the bound"}]
    assert rows_of(plugin_with(invalid + valid_beyond), enable) == []
    assert [r["id"] for r in rows_of(plugin_with(invalid[:-1] + valid_beyond), enable)] == ["late"]


def test_an_endless_list_of_valid_rows_stops_at_the_cap_and_pulls_no_more_than_needed(enable):
    pulled = []

    class Endless(list):
        def __iter__(self):
            while True:
                pulled.append(1)
                yield {"id": str(len(pulled)), "text": "x"}

    assert len(rows_of(plugin_with(Endless()), enable)) == PANEL_MAX_ROWS
    assert len(pulled) <= PANEL_MAX_ROWS + 1


def test_a_callable_object_with_an_async_call_is_a_panel_too(enable):
    class Rows:
        async def __call__(self, ctx):
            return [{"id": "a", "text": "from an object"}]

    plugin = Plugin()
    plugin.panel("Object")(Rows())
    assert [r["text"] for r in rows_of(plugin, enable)] == ["from an object"]


# ---------------------------------------------------------------- a panel that goes wrong


def broken(make_rows) -> Plugin:
    plugin = Plugin()
    plugin.panel("Broken")(make_rows)
    return plugin


def good() -> Plugin:
    return plugin_with([{"id": "g", "text": "fine"}], title="Good")


def test_a_panel_that_raises_is_left_out_and_logged_by_plugin_without_its_text(enable, caplog):
    def boom(ctx):
        raise RuntimeError("/private/path key=abc123")

    enable(bad=broken(boom), fine=good())
    with caplog.at_level(logging.WARNING):
        answer = asyncio.run(plugins.panels())

    assert [(p["plugin"], p["title"]) for p in answer] == [("fine", "Good")]
    assert any("bad" in r.getMessage() and "Broken" in r.getMessage() for r in caplog.records)
    assert "abc123" not in "\n".join(r.getMessage() for r in caplog.records)


def test_a_panel_that_raises_system_exit_is_left_out_too(enable):
    def leave(ctx):
        raise SystemExit(3)

    enable(bad=broken(leave), fine=good())
    assert [p["plugin"] for p in asyncio.run(plugins.panels())] == ["fine"]


@pytest.mark.parametrize(
    "returned",
    [
        "a string",
        {"id": "a", "text": "a dict"},
        5,
    ],
)
def test_a_malformed_panel_is_left_out_and_logged(enable, caplog, returned):
    enable(bad=broken(lambda ctx: returned), fine=good())
    with caplog.at_level(logging.WARNING):
        answer = asyncio.run(plugins.panels())

    assert [p["plugin"] for p in answer] == ["fine"]
    assert any("bad" in r.getMessage() for r in caplog.records)


def test_what_a_row_carries_besides_its_fields_is_not_sent_and_cannot_hide_the_panel(enable):
    junk = {"id": "a", "text": "x", "detail": {1, 2}, "extra": float("nan"), 1: object()}
    assert rows_of(plugin_with([junk]), enable) == [
        {"id": "a", "text": "x", "detail": "", "actions": []}
    ]


def test_a_late_panel_is_left_out_and_the_others_still_show(enable, caplog):
    async def slow(ctx):
        await asyncio.sleep(30)

    enable(bad=broken(slow), fine=good())
    began = time.monotonic()
    with caplog.at_level(logging.WARNING):
        answer = asyncio.run(plugins.panels())

    assert [p["plugin"] for p in answer] == ["fine"]
    assert time.monotonic() - began < LIMIT + MARGIN
    assert any("bad" in r.getMessage() and "Broken" in r.getMessage() for r in caplog.records)


SWALLOWS = 0.8


def swallower(started: list) -> Plugin:
    async def stubborn(ctx):
        started.append(1)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(SWALLOWS)
            return [{"id": "late", "text": "late"}]

    return broken(stubborn)


def test_a_panel_that_swallows_cancellation_does_not_delay_the_answer_past_the_limit(enable):
    enable(bad=swallower([]), fine=good())
    began = time.monotonic()
    answer = asyncio.run(plugins.panels())

    assert time.monotonic() - began < LIMIT + MARGIN
    assert [p["plugin"] for p in answer] == ["fine"]


def test_a_panel_still_running_from_an_earlier_poll_is_not_started_again(enable):
    started: list = []
    enable(bad=swallower(started), fine=good())

    async def polls():
        first = await plugins.panels()
        second = await plugins.panels()  # the first is still unwinding
        await asyncio.sleep(SWALLOWS + 0.2)
        third = await plugins.panels()
        return first, second, third

    first, second, third = asyncio.run(polls())

    assert len(started) == 2  # polls one and three started it; poll two did not
    assert [p["plugin"] for p in first] == [p["plugin"] for p in second] == ["fine"]
    assert [p["plugin"] for p in third] == ["fine"]


THREAD_SLEEP = 0.8  # how long a blocking sync panel holds its thread


def blocker(started: list) -> Plugin:
    def block(ctx):
        started.append(1)
        if len(started) == 1:  # only the first call blocks, so the later one shows it came back
            time.sleep(THREAD_SLEEP)
        return [{"id": "late", "text": "late"}]

    return broken(block)


def test_a_sync_panel_that_blocks_is_left_out_on_time(enable):
    enable(bad=blocker([]), fine=good())
    took = []

    async def poll():
        began = time.monotonic()
        answer = await plugins.panels()
        took.append(time.monotonic() - began)  # asyncio.run then waits for the thread: not timed
        return answer

    answer = asyncio.run(poll())

    assert took[0] < LIMIT + MARGIN
    assert [p["plugin"] for p in answer] == ["fine"]


def test_a_blocking_sync_panel_is_not_started_again_while_its_thread_runs_and_returns_after(enable):
    started: list = []
    enable(bad=blocker(started), fine=good())

    async def polls():
        first = await plugins.panels()
        second = await plugins.panels()  # the first thread is still sleeping
        await asyncio.sleep(THREAD_SLEEP + 0.2)
        third = await plugins.panels()
        return first, second, third

    first, second, third = asyncio.run(polls())

    assert len(started) == 2  # polls one and three started it; poll two did not
    assert [p["plugin"] for p in first] == [p["plugin"] for p in second] == ["fine"]
    assert [p["plugin"] for p in third] == ["bad", "fine"]


def test_a_sync_panel_that_is_quick_shows_as_before(enable):
    assert rows_of(plugin_with([{"id": "a", "text": "x"}]), enable)[0]["text"] == "x"


class ExplodingList(list):
    def __iter__(self):
        raise RuntimeError("SECRET-ITER token=abc")


class ExplodingRow(dict):
    def get(self, *args):
        raise RuntimeError("SECRET-GET token=abc")


class SlowEndlessList(list):
    """an iteration that outlasts the limit; it sleeps, and ends after a while, so that the test
    itself stays small (the loop waits for its thread when it closes)"""

    def __iter__(self):
        end = time.monotonic() + THREAD_SLEEP
        while time.monotonic() < end:
            time.sleep(0.01)
            yield {"id": "a", "text": "x"}


@pytest.mark.parametrize(
    "answer",
    [
        ExplodingList([{"id": "a", "text": "x"}]),
        # an action name is not cut, so a row can still be too large
        [{"id": "a", "text": "x", "actions": ["x" * 40000]}],
        [{"id": str(n), "text": "x", "actions": [str(n) * 700]} for n in range(60)],
    ],
    ids=["iter-raises", "one-row-over-the-size-limit", "the-kept-rows-over-the-limit"],
)
def test_an_answer_that_fails_the_result_check_leaves_that_panel_out_without_the_text(
    enable, caplog, answer
):
    enable(bad=broken(lambda ctx: answer), fine=good())
    with caplog.at_level(logging.WARNING):
        out = asyncio.run(plugins.panels())

    assert [p["plugin"] for p in out] == ["fine"]
    records = [r for r in caplog.records if "bad" in r.getMessage()]
    assert records
    logged = "\n".join(
        r.getMessage() + (str(r.exc_info[1]) if r.exc_info else "") for r in caplog.records
    )
    assert "SECRET" not in logged and "abc" not in logged


def test_a_row_whose_get_raises_leaves_that_panel_out_with_the_error_type_only(enable, caplog):
    enable(bad=broken(lambda ctx: [ExplodingRow({"id": "a", "text": "x"})]), fine=good())
    with caplog.at_level(logging.WARNING):
        out = asyncio.run(plugins.panels())
    assert [p["plugin"] for p in out] == ["fine"]
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in logged and "SECRET" not in logged


def test_an_answer_that_takes_forever_to_check_does_not_hold_the_loop_and_is_left_out(enable):
    endless = SlowEndlessList([1])
    enable(bad=broken(lambda ctx: endless), fine=good())
    answered = []

    async def poll():
        began = time.monotonic()
        answered.append((await plugins.panels(), time.monotonic() - began))

    asyncio.run(poll())
    out, took = answered[0]
    assert took < LIMIT + MARGIN
    assert [p["plugin"] for p in out] == ["fine"]


def test_panels_run_side_by_side(enable):
    def napper(title):
        plugin = Plugin()

        async def nap(ctx):
            await asyncio.sleep(0.15)
            return []

        plugin.panel(title)(nap)
        return plugin

    enable(a=napper("A"), b=napper("B"), c=napper("C"))
    began = time.monotonic()
    answer = asyncio.run(plugins.panels())

    assert len(answer) == 3
    assert time.monotonic() - began < 0.3


def test_the_panel_time_limit_is_a_config_field_with_its_variable():
    assert config.Config().plugin_panel_timeout_s == 3.0
    assert config.load({"NOVA_HOME": "/nonexistent-nova-home"}).plugin_panel_timeout_s == 3.0
    env = {"NOVA_HOME": "/nonexistent-nova-home", "SPEAKRAIL_PLUGIN_PANEL_TIMEOUT_S": "1.5"}
    assert config.load(env).plugin_panel_timeout_s == 1.5


# ---------------------------------------------------------------- actions


def acting(body, **kwargs) -> Plugin:
    plugin = Plugin()
    plugin.action("go", label="Go", **kwargs)(body)
    return plugin


def act(row_id="r1", plugin="demo", action="go"):
    return asyncio.run(plugins.run_action(plugin, action, row_id))


def test_an_action_gets_the_context_and_the_row_id_and_its_dict_comes_back(enable):
    seen = []

    async def go(ctx, row_id):
        seen.append((ctx.name, row_id))
        return {"deleted": 1}

    enable(demo=acting(go))

    assert act("r7") == {"deleted": 1}
    assert seen == [("demo", "r7")]


def test_an_action_nobody_registered_is_none(enable):
    enable(demo=acting(_noop))
    assert act(plugin="nobody") is None
    assert act(action="stop") is None
    assert act(plugin="demo", action="go") == {}


def test_an_action_that_raises_is_the_fixed_failure_and_its_text_goes_only_to_the_log(
    enable, caplog
):
    async def go(ctx, row_id):
        raise RuntimeError("/private/path key=abc123")

    enable(demo=acting(go))
    with caplog.at_level(logging.ERROR):
        assert act() == plugins.TOOL_FAILED

    assert any(
        r.name == "nova_plugins.demo" and "action go" in r.getMessage() for r in caplog.records
    )
    assert "abc123" not in "\n".join(r.getMessage() for r in caplog.records)


def test_an_action_that_cannot_reach_its_service_says_so_without_the_text(enable):
    async def go(ctx, row_id):
        raise OSError("connect to 10.0.0.9 failed")

    enable(demo=acting(go))
    assert act() == plugins.UNREACHABLE


def test_a_late_action_is_timed_out_at_the_tool_limit(enable):
    async def go(ctx, row_id):
        await asyncio.sleep(30)

    enable(demo=acting(go))
    began = time.monotonic()
    assert act() == plugins.TIMED_OUT
    assert time.monotonic() - began < LIMIT + MARGIN


def test_an_action_that_swallows_cancellation_is_cut_at_the_limit_and_not_started_again(enable):
    started = []

    async def go(ctx, row_id):
        started.append(row_id)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            await asyncio.sleep(SWALLOWS)

    enable(demo=acting(go))

    async def twice():
        began = time.monotonic()
        first = await plugins.run_action("demo", "go", "a")
        took = time.monotonic() - began
        return first, took, await plugins.run_action("demo", "go", "b")

    first, took, second = asyncio.run(twice())
    assert first == plugins.TIMED_OUT and took < LIMIT + MARGIN
    assert second == plugins.STILL_BUSY and started == ["a"]


@pytest.mark.parametrize("returned", ["text", None, [1], {"x": {1, 2}}, {"x": float("inf")}])
def test_an_action_result_that_fails_the_tool_result_check_is_the_fixed_bad_result(
    enable, returned
):
    async def go(ctx, row_id):
        return returned

    enable(demo=acting(go))
    assert act() == plugins.BAD_RESULT


def test_a_result_is_a_plain_copy(enable):
    kept = {"n": 1}

    async def go(ctx, row_id):
        return kept

    enable(demo=acting(go))
    out = act()
    kept["n"] = 2
    assert out == {"n": 1}

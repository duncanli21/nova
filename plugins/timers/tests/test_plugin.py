"""The timers plugin as core sees it: its tools, what a timer does when it ends, its drawer panel,
and the timers outliving the session that set them."""

import asyncio

from speakrail.plugin_api.testing import FakeContext, call_action, call_tool, load_plugin

from .conftest import FOLDER, NAME


def test_the_three_tools_are_registered_in_order_and_the_two_that_change_state_wait():
    plugin = load_plugin(FOLDER)
    assert list(plugin.tools) == ["set_timer", "list_timers", "cancel_timer"]
    assert [t.stateful for t in plugin.tools.values()] == [True, False, True]


def test_set_timer_answers_a_fixed_error_before_the_server_has_started():
    plugin = load_plugin(FOLDER)

    async def go():
        ctx = FakeContext.for_plugin(FOLDER)
        return await call_tool(plugin, "set_timer", ctx, minutes=5, label="tea")

    assert asyncio.run(go()) == {"error": "timers are not running yet; try again in a moment"}


def test_the_24_hour_and_1_second_bounds_and_the_duplicate_label_keep_their_texts(timers):
    bounds = {"error": "timer must be between 1 second and 24 hours"}

    async def go():
        AT = timers().AT
        assert AT.set_timer(seconds=0.9) == bounds
        assert AT.set_timer(seconds=24 * 3600 + 1) == bounds
        assert AT.set_timer(seconds=1, label="short")["seconds"] == 1
        assert AT.set_timer(minutes=24 * 60, label="long")["seconds"] == 24 * 3600
        assert AT.set_timer(minutes=3, label="pasta")["set"] is True
        assert AT.set_timer(minutes=4, label="Pasta timer") == {
            "error": "a Pasta timer is already running; cancel it or use another label"
        }

    asyncio.run(go())


def test_a_timer_set_in_one_session_is_listed_and_cancelled_from_the_next(timers):
    async def go():
        T = timers()
        first = FakeContext.for_plugin(FOLDER, session_id="one")
        set_ = await call_tool(T.plugin, "set_timer", first, minutes=10, label="bread")
        await first.cancel_spawned()  # the first session closes
        second = FakeContext.for_plugin(FOLDER, session_id="two")
        listed = await call_tool(T.plugin, "list_timers", second)
        cancelled = await call_tool(T.plugin, "cancel_timer", second, label="bread")
        after = await call_tool(T.plugin, "list_timers", second)
        await asyncio.sleep(0)
        return set_, listed, cancelled, after, T.app.spawned

    set_, listed, cancelled, after, spawned = asyncio.run(go())
    assert set_["set"] is True and set_["label"] == "bread"
    assert [t["label"] for t in listed["timers"]] == ["bread"]
    assert cancelled == {"cancelled": ["bread"]}
    assert after == {"timers": []}
    assert len(spawned) == 1 and spawned[0].cancelled()


def test_at_its_end_a_timer_is_said_with_a_notice_and_the_result_text_kept(timers):
    async def go():
        T = timers()
        T.app.say_later_result = 1
        T.AT.set_timer(seconds=1, label="tea")
        await asyncio.wait_for(asyncio.gather(*T.app.spawned), 3)
        return T.app

    app = asyncio.run(go())
    assert app.said == [
        (
            "timer",
            {"timer": "tea", "done": True, "duration": "1 second", "say": "Your tea timer is done"},
        )
    ]
    assert app.notices == ["⏰ tea timer"]


def test_with_no_session_the_push_goes_through_notify_under_the_assistants_name(timers, notify):
    phone = notify()

    async def go():
        T = timers(slots={"notify": phone})
        T.AT.set_timer(seconds=5, label="tea")
        await T.AT._expire(next(iter(T.AT._timers)))

    asyncio.run(go())
    assert phone.calls == [(None, "Your tea timer is done", NAME)]


def test_a_push_that_hangs_is_given_up_after_the_named_limit(timers, notify, capsys):
    phone = notify(notify.HANG)

    async def go():
        T = timers(slots={"notify": phone})
        assert T.t.NOTIFY_TIMEOUT_S == 12
        T.t.NOTIFY_TIMEOUT_S = 0.05
        T.AT.set_timer(seconds=5, label="tea")
        await asyncio.wait_for(T.AT._expire(next(iter(T.AT._timers))), 2)

    asyncio.run(go())
    assert "[timers] fired 'tea' sessions=0 phone=False" in capsys.readouterr().out


def test_a_push_that_raises_counts_as_not_sent(timers, notify, capsys):
    phone = notify(notify.RAISE)

    async def go():
        T = timers(slots={"notify": phone})
        T.AT.set_timer(seconds=5, label="tea")
        await T.AT._expire(next(iter(T.AT._timers)))

    asyncio.run(go())
    assert "[timers] fired 'tea' sessions=0 phone=False" in capsys.readouterr().out


def test_the_panel_lists_each_timer_with_its_time_left_and_a_cancel_button(timers):
    async def go():
        T = timers()
        T.AT.set_timer(minutes=10, label="pasta")
        T.AT.set_timer(minutes=1, label="tea")
        (title, panel), *_ = T.plugin.panels.items()
        return title, await panel(T.app)

    title, rows = asyncio.run(go())
    assert title == "Timers"
    assert [(r["id"], r["text"], r["actions"]) for r in rows] == [
        ("tea", "tea", ["cancel"]),
        ("pasta", "pasta", ["cancel"]),
    ]
    assert rows[0]["detail"] in ("59 seconds", "1 minute")
    assert rows[1]["detail"] in ("9 minutes 59 seconds", "10 minutes")


def test_the_cancel_action_cancels_the_timer_of_its_row(timers):
    async def go():
        T = timers()
        T.AT.set_timer(minutes=10, label="pasta")
        T.AT.set_timer(minutes=10, label="pasta sauce")
        done = await call_action(T.plugin, "cancel", T.app, "pasta")
        return done, T.AT.list_timers()

    done, left = asyncio.run(go())
    assert done == {"cancelled": ["pasta"]}
    assert [t["label"] for t in left["timers"]] == ["pasta sauce"]


def test_server_stop_forgets_every_timer(timers):
    async def go():
        T = timers()
        T.AT.set_timer(minutes=10, label="pasta")
        T.AT.set_timer(minutes=1, label="tea")
        for handler in T.plugin.events["server_stop"]:
            handler(T.app)
        await T.app.cancel_spawned()  # as core does at stop
        ctx = FakeContext.for_plugin(FOLDER)
        listed = await call_tool(T.plugin, "list_timers", ctx)
        again = await call_tool(T.plugin, "set_timer", ctx, minutes=1, label="tea")
        return listed, again

    listed, again = asyncio.run(go())
    assert listed == {"timers": []}
    assert again == {"error": "timers are not running yet; try again in a moment"}


def test_cancel_on_the_row_of_a_timer_that_has_ended_cancels_no_other(timers):
    async def go():
        T = timers()
        T.AT.set_timer(minutes=10, label="pasta")
        T.AT.set_timer(minutes=10, label="pasta sauce")
        T.AT.cancel_timer("pasta")  # the row's timer ends before the drawer's next poll
        done = await call_action(T.plugin, "cancel", T.app, "pasta")
        return done, T.AT.list_timers()

    done, left = asyncio.run(go())
    assert done == {"cancelled": [], "error": "no pasta timer"}
    assert [t["label"] for t in left["timers"]] == ["pasta sauce"]


def test_cancel_on_a_row_matches_its_label_whatever_the_case(timers):
    async def go():
        T = timers()
        T.AT.set_timer(minutes=10, label="Pasta")
        return await call_action(T.plugin, "cancel", T.app, "pasta")

    assert asyncio.run(go()) == {"cancelled": ["Pasta"]}

"""The Home Assistant plugin as core uses it: tools, slots, settings, the reminder loop.
Offline: the server is faked at the http layer."""

import asyncio
import datetime
import json
import logging

import pytest
from speakrail.plugin_api import SlotUnavailable, slots
from speakrail.plugin_api.testing import FakeContext, call_tool

TOOLS = ["home_status", "home_control", "todo_list", "todo_done"]


def run(coro):
    return asyncio.run(coro)


def in_minutes(minutes):
    return datetime.datetime.now().astimezone() + datetime.timedelta(minutes=minutes)


def slot(A, name):
    return A.plugin.providers[name](A.ctx)


@pytest.fixture
def own_session(monkeypatch):
    """own_session(server): a client that opens its own session gets `server`"""

    class Session:
        def __init__(self, server):
            self.server = server

        async def __aenter__(self):
            return self.server

        async def __aexit__(self, *exc):
            return False

    def use(server):
        opened = []
        monkeypatch.setattr(
            "aiohttp.ClientSession", lambda *a, **k: (opened.append(1), Session(server))[1]
        )
        return opened

    return use


# ---- what the plugin offers


def test_four_tools_in_the_order_the_prompt_has_them(ha):
    A = ha()
    assert list(A.plugin.tools) == TOOLS
    assert {n for n, t in A.plugin.tools.items() if t.stateful} == {"home_control", "todo_done"}


def test_it_fills_the_three_slots_with_the_methods_core_asks_for(ha):
    A = ha()
    three = {"lists", "notify", "home_position"}  # not `helper`: another plugin's
    assert set(A.plugin.providers) == three <= set(slots.SLOTS)
    for name in three:
        provider = slot(A, name)
        assert all(callable(getattr(provider, m)) for m in slots.methods(name))


def test_the_manifest_contacts_only_the_users_own_server_and_sends_no_text_to_a_model(consts):
    import tomllib

    manifest = tomllib.loads((consts.FOLDER / "plugin.toml").read_text())
    assert manifest["hosted_model"] is False
    assert manifest["secrets"] == ["HA_TOKEN"]
    assert len(manifest["contacts"]) == 1 and "your own" in manifest["contacts"][0]
    assert set(manifest["config"]) == {"url", "allow", "area_floors", "notify", "reminders"}
    assert manifest["config"]["reminders"] is True


# ---- the slots


def test_lists_list_add_returns_homes_answer(ha, fake_server):
    A = ha(http=fake_server(items=["milk", "eggs"]))
    out = run(slot(A, "lists").list_add(A.http, "shopping", "eggs"))
    assert out == {"list": "Shopping", "added": "eggs", "count": 2}
    assert A.http.sent("/api/services/todo/add_item")


def test_lists_list_add_raises_slot_unavailable_when_the_server_cannot_be_reached(
    ha, fake_server, caplog, consts
):
    A = ha(http=fake_server(down=True))
    with caplog.at_level(logging.DEBUG), pytest.raises(SlotUnavailable) as raised:
        run(slot(A, "lists").list_add(A.http, "shopping", "milk"))
    text = str(raised.value) + " ".join(r.getMessage() for r in caplog.records)
    assert consts.URL not in text and "ha.invalid" not in text and consts.TOKEN not in text


def test_lists_todo_add_unreachable_makes_no_reminder(ha, fake_server):
    A = ha(http=fake_server(down=True))
    with pytest.raises(SlotUnavailable):
        run(slot(A, "lists").todo_add(A.http, "x", "tomorrow at 5pm", ""))
    assert not (A.data / "reminders.json").exists()


def test_lists_homes_own_errors_are_returned_not_hidden(ha):
    A = ha()
    assert run(slot(A, "lists").list_add(A.http, "shopping", "  ")) == {"error": "nothing to add"}


def test_lists_without_a_client_opens_its_own(ha, fake_server, own_session):
    A = ha()
    opened = own_session(fake_server())
    assert run(slot(A, "lists").list_add(None, "shopping", "milk"))["list"] == "Shopping"
    assert opened == [1]


def test_todo_add_takes_none_and_numbers_as_core_passes_them(ha):
    A = ha()
    lists = slot(A, "lists")
    assert run(lists.todo_add(A.http, "bins", None, None))["added"] == "bins"
    run(lists.todo_add(A.http, "bins", "", 5))
    assert A.http.sent("add_item")[-1]["item"] == "5: bins"
    assert run(lists.todo_add(A.http, 42, "", ""))["added"] == "42"


def test_notify_title_is_the_assistants_name_unless_one_is_given(ha):
    A = ha(config={"notify": "notify.phone"})
    notify = slot(A, "notify")
    assert run(notify.notify(A.http, "hi")) is True
    assert A.http.sent("/api/services/notify/phone")[-1] == {"title": "Juno", "message": "hi"}
    run(notify.notify(A.http, "hi", title="Other"))
    assert A.http.sent("/api/services/notify/phone")[-1]["title"] == "Other"


def test_notify_without_a_client_uses_its_own_session(ha, fake_server, own_session):
    A = ha(config={"notify": "notify.phone"})
    server = fake_server()
    own_session(server)
    assert run(slot(A, "notify").notify(None, "hi")) is True
    assert server.sent("/api/services/notify/phone")


def test_notify_is_false_when_the_server_refuses_or_is_down(ha, fake_server):
    for server in (fake_server(status=500), fake_server(down=True)):
        A = ha(config={"notify": "notify.phone"}, http=server)
        assert run(slot(A, "notify").notify(A.http, "hi")) is False


def test_home_position_reachable(ha):
    A = ha()
    assert run(slot(A, "home_position").home_position(A.http)) == (47.5, -122.25)


def test_home_position_failure_logs_the_status_number_not_the_url(ha, fake_server, caplog):
    A = ha(http=fake_server(status=401))
    with pytest.raises(SlotUnavailable):
        run(slot(A, "home_position").home_position(A.http))
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError 401" in text and "ha.invalid" not in text


# ---- the tools


def test_the_tools_answer_from_the_server(ha):
    A = ha()
    out = run(call_tool(A.plugin, "todo_list", A.ctx, list="shopping"))
    assert out == {"list": "Shopping", "items": ["milk"], "count": 1}
    assert "lists" in run(call_tool(A.plugin, "todo_list", A.ctx))


@pytest.mark.parametrize(
    "tool,args",
    [
        ("home_status", {"device": "kitchen"}),
        ("home_control", {"device": "kitchen", "action": "on"}),
        ("todo_list", {}),
        ("todo_done", {"item": "milk"}),
    ],
)
@pytest.mark.parametrize("mode", ["down", "refused"])
def test_a_failing_server_gives_the_model_a_fixed_error_with_no_address_or_token(
    ha, fake_server, consts, caplog, tool, args, mode
):
    server = fake_server(down=True) if mode == "down" else fake_server(status=500)
    A = ha(http=server)
    out = run(call_tool(A.plugin, tool, A.ctx, **args))
    kind = "OSError" if mode == "down" else "RuntimeError"
    assert out == {"error": f"home assistant unreachable: {kind}"}
    text = json.dumps(out) + " ".join(r.getMessage() for r in caplog.records)
    assert "ha.invalid" not in text and consts.TOKEN not in text


def test_two_sessions_share_one_plugin_without_sharing_their_state(ha, fake_server, consts):
    first = ha(http=fake_server(items=["milk"]))
    second = FakeContext.for_plugin(
        consts.FOLDER,
        config={"url": consts.URL},
        data_dir=first.data,
        secrets=consts.SECRETS,
        http=fake_server(items=["eggs", "bread"]),
        assistant_name="Other",
    )
    for _ in range(2):  # alternating
        a = run(call_tool(first.plugin, "todo_list", first.ctx, list="shopping"))
        b = run(call_tool(first.plugin, "todo_list", second, list="shopping"))
    assert a["items"] == ["milk"] and b["items"] == ["eggs", "bread"]
    assert first.http.calls and second.http.calls  # each used only its own client
    assert first.ctx.state == {} and second.state == {}  # the plugin keeps nothing per session
    assert first.module._service(first.ctx) is first.module._service(second)  # one shared instance


# ---- reminders


def test_the_reminders_file_is_in_the_data_folder_and_written_atomically(ha, monkeypatch):
    A = ha()
    store = A.module._service(A.ctx).reminders
    assert store.path == str(A.data / "reminders.json")
    store.add("first", in_minutes(5))
    before = (A.data / "reminders.json").read_text()

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(A.reminders.os, "replace", broken)
    with pytest.raises(OSError):
        store.add("second", in_minutes(6))
    # the old file is whole: the new text went to a temporary file that was never renamed over it
    assert (A.data / "reminders.json").read_text() == before
    assert json.loads(before)[0]["text"] == "first"


def test_a_timed_todo_makes_a_reminder_when_reminders_are_on(ha):
    A = ha()
    out = run(slot(A, "lists").todo_add(A.http, "take bins out", "tomorrow at 5pm", ""))
    assert out["reminder"] == "will notify your phone and tell you aloud" and "due" in out
    (item,) = json.loads((A.data / "reminders.json").read_text())
    assert item["text"] == "take bins out" and item["list"] == "todo.reminders"


def test_with_reminders_off_nothing_is_provided_or_started_and_the_todo_keeps_its_time(ha):
    A = ha(config={"reminders": False})
    (A.data).mkdir(parents=True, exist_ok=True)
    old = A.data / "reminders.json"
    old.write_text('[{"id": "x", "text": "take bins out", "due": "2031-01-02T03:04:05+00:00"}]')
    assert run(A.plugin.panels["Reminders"](A.ctx)) is None  # no drawer section

    async def start_and_look():
        A.module.start_reminders(A.ctx)
        return list(A.ctx.spawned)

    assert run(start_and_look()) == []  # no loop

    out = run(slot(A, "lists").todo_add(A.http, "take bins out", "tomorrow at 5pm", ""))
    assert "reminder" not in out and out["ok"] is True and "due" in out
    (sent,) = A.http.sent("add_item")
    assert sent["due_datetime"] and sent["entity_id"] == "todo.reminders"  # saved with its time
    run(call_tool(A.plugin, "todo_done", A.ctx, item="milk"))  # no local reminder to cancel
    assert json.loads(old.read_text())[0]["text"] == "take bins out"  # the file is untouched
    assert old.read_text().count("take bins out") == 1


def test_todo_done_cancels_the_local_reminder_only_when_reminders_are_on(ha, fake_server):
    A = ha(http=fake_server(items=["take bins out"]))
    store = A.module._service(A.ctx).reminders
    store.add("take bins out", in_minutes(10))
    # the fake server keeps the item open after the tick-off; the reminder is kept then
    assert (
        "couldn't tick off"
        in run(call_tool(A.plugin, "todo_done", A.ctx, item="bins", list="reminders"))["error"]
    )
    assert [i["text"] for i in store.pending()] == ["take bins out"]

    class Ticks(fake_server):
        def request(self, method, url, **kw):
            if "update_item" in url:
                self.items = []
            return super().request(method, url, **kw)

    B = ha(http=Ticks(items=["take bins out"]))
    store = B.module._service(B.ctx).reminders
    store.add("take bins out", in_minutes(10))
    assert (
        run(call_tool(B.plugin, "todo_done", B.ctx, item="bins", list="reminders"))["done"]
        == "take bins out"
    )
    assert store.pending() == []


def start_loop(A, monkeypatch, server):
    """what server start does, with the plugin's own http session replaced by `server`"""

    class Session:
        async def __aenter__(self):
            return server

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr("aiohttp.ClientSession", lambda *a, **k: Session())
    A.module.start_reminders(A.ctx)


async def until(condition, seconds=3.0):
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen in time")


def test_a_due_reminder_is_pushed_with_the_assistants_name_and_spoken(ha, fake_server, monkeypatch):
    A = ha(config={"notify": "notify.phone"})
    store = A.module._service(A.ctx).reminders
    server = fake_server()

    async def go():
        store.add("water plants", in_minutes(-10), "todo.reminders")  # missed while down
        start_loop(A, monkeypatch, server)
        await until(lambda: A.ctx.said)
        await until(lambda: not store.pending())
        await A.ctx.cancel_spawned()

    run(go())
    ((kind, result),) = A.ctx.said
    assert kind == "reminder"
    assert result["reminder"] == "water plants" and result["late"] is True
    assert result["pushed_to_phone"] is True
    assert server.sent("/api/services/notify/phone") == [
        {"title": "Juno", "message": "water plants (late)"}
    ]
    assert server.sent("update_item")[0]["status"] == "completed"  # ticked off in Home Assistant
    assert json.loads((A.data / "reminders.json").read_text()) == []


def test_a_reminder_due_while_the_server_stops_stays_in_the_file(ha, monkeypatch):
    A = ha(config={"notify": "notify.phone"})
    store = A.module._service(A.ctx).reminders
    pushing = []

    async def hang(text, **kw):
        pushing.append(text)
        await asyncio.sleep(30)

    monkeypatch.setattr(A.module._service(A.ctx).client, "notify", hang)

    async def go():
        store.add("water plants", in_minutes(-1))
        start_loop(A, monkeypatch, A.http)
        await until(lambda: pushing)
        await A.ctx.cancel_spawned()  # what server stop does
        return [t for t in A.ctx.spawned if not t.done()]

    assert run(go()) == []  # no task left running
    assert [i["text"] for i in json.loads((A.data / "reminders.json").read_text())] == [
        "water plants"
    ]
    assert A.ctx.said == []  # nothing was said for a push that never finished


def test_the_loop_survives_a_session_less_start_and_stops_with_the_server(ha, monkeypatch):
    A = ha()

    async def go():
        start_loop(A, monkeypatch, A.http)
        assert len(A.ctx.spawned) == 1
        await asyncio.sleep(0.05)
        await A.ctx.cancel_spawned()
        return all(t.done() for t in A.ctx.spawned)

    assert run(go())

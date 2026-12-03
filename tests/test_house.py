"""core reaches the house (lists, phone push) through `harness/house.py`,
which asks whichever plugin provides each slot. The providers here are fakes written to a temp
folder and loaded the way core loads plugins: nothing opens a socket.
"""

import asyncio
import sys

import pytest
from speakrail import config, plugins
from speakrail.harness import house
from speakrail.harness.tools import ToolBox

PROVIDER = """
import asyncio

from speakrail.plugin_api import Plugin, SlotUnavailable

plugin = Plugin()
CALLS = []
STATE = {"down": False, "hang": False, "answer": None}


async def check(name, *args):
    CALLS.append((name, args))
    if STATE["hang"]:
        await asyncio.sleep(30)
    if STATE["down"]:
        raise SlotUnavailable("unreachable")


class Lists:
    async def list_add(self, http, list_name, item):
        await check("list_add", list_name, item)
        if STATE["answer"] is not None:
            return STATE["answer"][0]
        if not str(item).strip():
            return {"error": "nothing to add"}
        return {"list": "Shopping", "added": item, "count": 1}

    async def todo_add(self, http, text, due, list_name):
        await check("todo_add", text, due, list_name)
        if STATE["answer"] is not None:
            return STATE["answer"][0]
        if not str(text).strip():
            return {"error": "nothing to add"}
        out = {"ok": True, "list": "To-do", "added": text, "count": 1}
        if due:
            out["reminder"] = "will notify your phone and tell you aloud"
        return out


class Notify:
    async def notify(self, http, text, *, title=""):
        await check("notify", http, text)
        return True


@plugin.provides("lists")
def lists(ctx):
    return Lists()


@plugin.provides("notify")
def notify(ctx):
    return Notify()
"""

MANIFEST = (
    'name = "fake_house"\ndescription = "d"\nversion = "1"\ncontacts = []\nhosted_model = false\n'
    "secrets = []\npython_requires = []\n[config]\n"
)


@pytest.fixture
def house_plugin(tmp_path):
    """the fake providers, loaded and active; the module they log into is returned"""
    folder = tmp_path / "plugins" / "fake_house"
    folder.mkdir(parents=True)
    (folder / "plugin.toml").write_text(MANIFEST, encoding="utf-8")
    (folder / "plugin.py").write_text(PROVIDER, encoding="utf-8")
    registry = plugins.load(
        [tmp_path / "plugins"],
        {"fake_house": {"enabled": True}},
        reserved_tools=set(),
        context=plugins.app_context,
    )
    assert [s.state for s in registry.statuses] == ["on"]
    plugins.activate(registry)
    yield sys.modules["nova_plugins.fake_house"]
    plugins.activate(plugins.Registry())


@pytest.fixture
def nobody():
    plugins.activate(plugins.Registry())


def run(coro):
    return asyncio.run(coro)


class Http:
    """a client handed through to the provider; core never uses it itself"""


# ---- nobody provides the slot: the answers a caller can rely on ---------------------------


def test_every_function_answers_nobody_with_its_empty_value(nobody):
    assert run(house.list_add(Http(), "shopping", "milk")) is None
    assert run(house.todo_add(Http(), "call mum", "", "")) is None
    assert run(house.notify(Http(), "hi")) is False


# ---- the provider answers -----------------------------------------------------------------


def test_list_add_returns_the_providers_answer(house_plugin):
    out = run(house.list_add(Http(), "shopping", "eggs"))
    assert out == {"list": "Shopping", "added": "eggs", "count": 1}
    assert house_plugin.CALLS == [("list_add", ("shopping", "eggs"))]


def test_list_add_providers_own_errors_are_returned_not_hidden(house_plugin):
    assert run(house.list_add(Http(), "shopping", "  ")) == {"error": "nothing to add"}


def test_todo_add_passes_the_values_untouched(house_plugin):
    run(house.todo_add(Http(), "bins", None, 5))
    assert house_plugin.CALLS == [("todo_add", ("bins", None, 5))]


def test_notify_reachable_is_true_and_hands_the_client_through(house_plugin):
    http = Http()
    assert run(house.notify(http, "hi")) is True
    assert [("notify", (http, "hi"))] == house_plugin.CALLS


def test_notify_without_a_client_hands_none(house_plugin):
    assert run(house.notify(None, "hi")) is True
    assert house_plugin.CALLS == [("notify", (None, "hi"))]


# ---- an answer that cannot be sent to the model counts as no answer ------------------------


def _deep(levels):
    value = 1
    for _ in range(levels):
        value = {"a": value}
    return value


UNSENDABLE = {
    "nan": {"count": float("nan")},
    "an object": {"list": object()},
    "not a dict": ["a list"],
    "a string": "done",
    "too deep": _deep(40),
    "bytes": {"x": b"y"},
    "key not text": {1: "x"},
}


@pytest.mark.parametrize("name", UNSENDABLE)
def test_an_answer_the_model_cannot_be_sent_is_no_answer_and_is_logged_by_type(
    house_plugin, caplog, name
):
    house_plugin.STATE["answer"] = (UNSENDABLE[name],)
    with caplog.at_level("WARNING"):
        assert run(house.list_add(Http(), "shopping", "milk")) is None
        assert run(house.todo_add(Http(), "x", "", "")) is None
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "lists" in messages and "milk" not in messages
    assert messages.count("list_add") == 1 and messages.count("todo_add") == 1


def test_a_good_answer_passes_as_the_session_will_get_it(house_plugin):
    house_plugin.STATE["answer"] = ({"list": "Shopping", "added": "é", "count": 2, "n": None},)
    assert run(house.list_add(Http(), "s", "x")) == {
        "list": "Shopping",
        "added": "é",
        "count": 2,
        "n": None,
    }


def test_the_tools_fall_back_when_the_providers_answer_cannot_be_sent(house_plugin):
    house_plugin.STATE["answer"] = ({"count": float("nan")},)
    box = ToolBox(Http())
    assert run(box.call("list_add", {"list": "shopping", "item": "milk"})) == {
        "list": "shopping",
        "count": 1,
    }
    assert run(box.call("todo_add", {"text": "call mum", "due": ""})) == {"ok": True, "count": 1}


# ---- the provider cannot be reached: the same answers as nobody ---------------------------


def test_unreachable_gives_the_empty_answers(house_plugin):
    house_plugin.STATE["down"] = True
    assert run(house.list_add(Http(), "shopping", "milk")) is None
    assert run(house.todo_add(Http(), "x", "tomorrow", "")) is None
    assert run(house.notify(Http(), "hi")) is False


# ---- the built-in tools keep today's results ----------------------------------------------


def test_list_add_tool_falls_back_to_the_sessions_list_without_home(nobody):
    box = ToolBox(Http())
    assert run(box.call("list_add", {"list": "Shopping", "item": "milk"})) == {
        "list": "Shopping",
        "count": 1,
    }
    assert run(box.call("list_add", {"list": "shopping", "item": "eggs"}))["count"] == 2


def test_list_add_tool_falls_back_when_home_is_unreachable(house_plugin):
    house_plugin.STATE["down"] = True
    box = ToolBox(Http())
    assert run(box.call("list_add", {"list": "packing", "item": "socks"})) == {
        "list": "packing",
        "count": 1,
    }


def test_list_add_tool_uses_homes_answer_when_reachable(house_plugin):
    box = ToolBox(Http())
    out = run(box.call("list_add", {"list": "shopping", "item": "milk"}))
    assert out == {"list": "Shopping", "added": "milk", "count": 1}


def test_todo_add_tool_falls_back_without_home(nobody):
    box = ToolBox(Http())
    assert run(box.call("todo_add", {"text": "call mum", "due": "friday"})) == {
        "ok": True,
        "count": 1,
    }
    assert box.todos == [{"text": "call mum", "due": "friday"}]


def test_todo_add_tool_falls_back_when_home_is_unreachable(house_plugin):
    house_plugin.STATE["down"] = True
    box = ToolBox(Http())
    assert run(box.call("todo_add", {"text": "call mum", "due": ""})) == {"ok": True, "count": 1}
    assert box.todos == [{"text": "call mum", "due": ""}]


def test_todo_add_tool_timed_keeps_the_reminder_wording(house_plugin):
    box = ToolBox(Http())
    out = run(box.call("todo_add", {"text": "bins", "due": "tomorrow at 5pm"}))
    assert out["ok"] is True and out["reminder"] == "will notify your phone and tell you aloud"
    assert box.todos == []


def test_todo_add_tool_passes_homes_error_through(house_plugin):
    box = ToolBox(Http())
    assert run(box.call("todo_add", {"text": " ", "due": ""})) == {"error": "nothing to add"}


@pytest.mark.parametrize(
    "due_arg,list_arg",
    [(None, ""), ("", None), (None, None), (None, 0), (0, None), ("", "")],
)
def test_todo_add_tool_treats_none_and_falsy_like_empty(house_plugin, due_arg, list_arg):
    box = ToolBox(Http())
    out = run(box.call("todo_add", {"text": "bins", "due": due_arg, "list": list_arg}))
    assert out == {"ok": True, "list": "To-do", "added": "bins", "count": 1}
    _, (text, due, name) = house_plugin.CALLS[-1]
    assert text == "bins" and not due and not name


# ---- time limits --------------------------------------------------------------------------


def test_the_lists_limit_covers_the_old_requests_and_the_default_is_not_enough():
    # reading the lists (8 s) plus two service calls (10 s each) in the old code
    assert house.MARGIN_S > 0
    assert house.LISTS_TIMEOUT_S == 8 + 2 * 10 + house.MARGIN_S
    assert house.NOTIFY_TIMEOUT_S == 10 + house.MARGIN_S
    assert config.CFG.plugin_slot_timeout_s < house.LISTS_TIMEOUT_S


def test_the_limits_are_handed_to_call_slot(monkeypatch):
    seen = {}

    async def spy(slot, method, *args, default=None, timeout_s=None, **kw):
        seen[method] = timeout_s
        return default

    monkeypatch.setattr(plugins, "call_slot", spy)
    run(house.list_add(None, "a", "b"))
    run(house.todo_add(None, "a", "", ""))
    run(house.notify(None, "a"))
    assert seen == {
        "list_add": house.LISTS_TIMEOUT_S,
        "todo_add": house.LISTS_TIMEOUT_S,
        "notify": house.NOTIFY_TIMEOUT_S,
    }


# ---- a cancelled task stays cancelled -----------------------------------------------------


def test_cancellation_propagates_from_every_function(house_plugin):
    house_plugin.STATE["hang"] = True

    async def cancelled(make):
        task = asyncio.ensure_future(make())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    for make in (
        lambda: house.list_add(Http(), "shopping", "milk"),
        lambda: house.todo_add(Http(), "x", "", ""),
        lambda: house.notify(None, "hi"),
    ):
        run(cancelled(make))


def test_the_tools_hand_the_named_list_and_values_to_the_provider(house_plugin):
    box = ToolBox(Http())
    run(box.call("todo_add", {"text": "bins", "due": "friday", "list": "shopping"}))
    run(box.call("todo_add", {"text": "plain"}))
    run(box.call("list_add", {"list": "Packing", "item": "socks"}))
    assert house_plugin.CALLS == [
        ("todo_add", ("bins", "friday", "shopping")),
        ("todo_add", ("plain", "", "")),
        ("list_add", ("Packing", "socks")),
    ]

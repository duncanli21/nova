"""What a changed secret, a bad stored entry, a slow follow-up read or the host's time zone must not
break. Offline: the server is faked at the http layer."""

import asyncio
import datetime
import json
import os
import time
import zoneinfo

import pytest
from speakrail.plugin_api import PluginError, when
from speakrail.plugin_api.testing import call_tool, load_plugin

from .conftest import FakeHA


def run(coro):
    return asyncio.run(coro)


def in_minutes(minutes):
    return datetime.datetime.now().astimezone() + datetime.timedelta(minutes=minutes)


def slot(A, name):
    return A.plugin.providers[name](A.ctx)


# ---- one service per loaded plugin


def test_a_changed_secret_keeps_one_store_and_is_used_on_the_next_request(ha):
    A = ha()
    first = A.module._service(A.ctx)
    first.reminders.add("call mum", in_minutes(30))
    A.ctx.secrets["HA_TOKEN"] = "tok-the-fixed-one"  # the user fixed it after a 401
    second = A.module._service(A.ctx)
    assert second is first and second.reminders is first.reminders
    second.reminders.add("second", in_minutes(40))
    # what a running loop saves later must still hold both
    first.reminders.cancel("nothing like this")
    first.reminders._save()
    stored = json.loads((A.data / "reminders.json").read_text())
    assert [i["text"] for i in stored] == ["call mum", "second"]
    run(call_tool(A.plugin, "todo_list", A.ctx, list="shopping"))
    assert A.http.calls[-1][3]["Authorization"] == "Bearer tok-the-fixed-one"


# ---- a provider declines its slot


def test_reminders_off_hides_the_panel_by_returning_none(ha):
    A = ha(config={"reminders": False})
    assert run(A.plugin.panels["Reminders"](A.ctx)) is None
    for name in ("lists", "notify", "home_position"):
        assert A.plugin.providers[name](A.ctx) is not None
    assert A.plugin.checks == [A.module.configured]  # a check only decides whether it loads


# ---- stored entries


def stored(A, entries):
    A.data.mkdir(parents=True, exist_ok=True)
    (A.data / "reminders.json").write_text(json.dumps(entries))
    return A.module._service(A.ctx).reminders


GOOD = {"id": "g1", "text": "good", "due": "2031-01-02T03:04:05+00:00"}


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "x", "text": "t", "due": "not a time"},
        {"text": "no id", "due": "2031-01-02T03:04:05+00:00"},
        {"id": "y", "text": "no due"},
        {"id": "z", "text": "wrong due", "due": 5},
        "a string",
        None,
    ],
)
def test_one_unreadable_entry_is_set_aside_and_the_rest_kept(ha, caplog, bad):
    A = ha()
    store = stored(A, [GOOD, bad, {**GOOD, "id": "g2", "text": "also good"}])
    assert [i["id"] for i in store.pending()] == ["g1", "g2"]
    assert json.loads((A.data / "reminders.json.bad").read_text()) == [bad]
    assert [i["id"] for i in json.loads((A.data / "reminders.json").read_text())] == ["g1", "g2"]
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "1 " in messages and "no id" not in messages and "not a time" not in messages


def test_a_loop_with_one_bad_entry_still_fires_the_good_one(ha):
    A = ha()
    store = stored(
        A,
        [
            {"id": "x", "text": "t", "due": "not a time"},
            {"id": "g", "text": "go", "due": in_minutes(-1).isoformat()},
        ],
    )
    fired = []

    async def notify(http, text):
        fired.append(text)
        return True

    async def say(kind, result):
        return 1

    async def go():
        store._load()
        for it in list(store._items):
            await store._fire(None, it, notify, say)

    run(go())
    assert fired == ["go"] and store.pending() == []


def test_a_second_bad_file_does_not_overwrite_the_first(ha):
    A = ha()
    (A.data).mkdir(parents=True, exist_ok=True)
    (A.data / "reminders.json.bad").write_text("earlier")
    stored(A, [GOOD, {"id": "x"}]).pending()
    assert (A.data / "reminders.json.bad").read_text() == "earlier"
    assert len(list(A.data.glob("reminders.json.bad.*"))) == 1


def test_the_temp_file_is_flushed_and_synced_before_it_replaces_the_file(ha, monkeypatch):
    A = ha()
    store = A.module._service(A.ctx).reminders
    order = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(A.reminders.os, "fsync", lambda fd: (order.append("fsync"), real_fsync(fd)))
    monkeypatch.setattr(
        A.reminders.os, "replace", lambda a, b: (order.append("replace"), real_replace(a, b))
    )
    store.add("x", in_minutes(5))
    assert order == ["fsync", "replace"]
    assert json.loads((A.data / "reminders.json").read_text())[0]["text"] == "x"


# ---- the home time zone, not the host's


@pytest.mark.parametrize("tz", ["UTC", "Asia/Tokyo", "America/Los_Angeles"])
@pytest.mark.parametrize(
    "stored_due", ["2031-01-02T03:04:05", "2031-01-02", "2031-01-02T03:04:05+09:00"]
)
def test_a_stored_time_means_the_same_instant_whatever_the_hosts_zone(
    ha, monkeypatch, tz, stored_due
):
    A = ha()
    monkeypatch.setenv("TZ", tz)
    time.tzset()
    try:
        got = A.reminders.due_ts({"due": stored_due})
    finally:
        monkeypatch.undo()
        time.tzset()
    parsed = datetime.datetime.fromisoformat(stored_due)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=when.home_tz())
    assert got == parsed.timestamp()


def test_the_home_zone_decides_a_naive_value(ha):
    A = ha()
    naive = datetime.datetime(2031, 1, 2, 3, 4, 5)
    expected = naive.replace(tzinfo=when.home_tz()).timestamp()
    assert A.reminders.due_ts({"due": naive.isoformat()}) == expected
    assert isinstance(when.home_tz(), zoneinfo.ZoneInfo)


# ---- a finished write is never reported as failed


class ReadsFail(FakeHA):
    """add_item and update_item work; reading the list back afterwards does not"""

    def __init__(self, *, after=None, **kw):
        super().__init__(**kw)
        self.after, self.armed = after, after is None

    def request(self, method, url, **kw):
        if self.after and self.after in url:
            self.armed = True
        elif self.armed and "get_items" in url:
            self.calls.append((method, url, kw.get("json"), kw.get("headers")))
            raise TimeoutError
        return super().request(method, url, **kw)


def test_list_add_succeeds_without_a_count_when_the_read_back_fails(ha):
    A = ha(http=ReadsFail())
    out = run(slot(A, "lists").list_add(A.http, "shopping", "milk"))
    assert out == {"list": "Shopping", "added": "milk"}
    assert len(A.http.sent("add_item")) == 1


def test_todo_add_succeeds_without_a_count_and_still_keeps_its_reminder(ha):
    A = ha(http=ReadsFail())
    out = run(slot(A, "lists").todo_add(A.http, "bins", "tomorrow at 5pm", ""))
    assert out["ok"] is True and "count" not in out
    assert out["reminder"] == "will notify your phone and tell you aloud"
    assert len(json.loads((A.data / "reminders.json").read_text())) == 1


def test_todo_done_is_done_when_only_the_check_afterwards_fails(ha):
    A = ha(http=ReadsFail(after="update_item", items=["take bins out"]))
    store = A.module._service(A.ctx).reminders
    store.add("take bins out", in_minutes(10))
    out = run(call_tool(A.plugin, "todo_done", A.ctx, item="bins", list="reminders"))
    assert out == {"done": "take bins out", "list": "Reminders"}
    assert store.pending() == []


# ---- time limits have a margin and todo_done bounds its reads


def test_every_limit_is_its_requests_plus_the_margin(ha):
    A = ha()
    m = A.module.CALL_MARGIN_S
    assert m > 0
    tools = A.plugin.tools
    assert tools["home_status"].timeout_s == 18 + m
    assert tools["home_control"].timeout_s == 2 * 18 + 12 * 8 + 0.7 + m
    assert tools["todo_list"].timeout_s == 8 + 2 * 10 + m
    lists = A.home.MAX_LISTS_READ
    assert tools["todo_done"].timeout_s == 8 + (lists + 2) * 10 + m


def test_todo_done_reads_at_most_the_bounded_number_of_lists(ha, monkeypatch):
    A = ha()
    home = A.module._service(A.ctx).home
    many = {f"todo.l{i}": f"List {i}" for i in range(A.home.MAX_LISTS_READ + 5)}

    async def lists(http):
        return many

    read = []

    async def items(http, entity):
        read.append(entity)
        return []

    monkeypatch.setattr(home, "todo_lists", lists)
    monkeypatch.setattr(home, "open_items", items)
    run(home.todo_done(None, "anything"))
    assert read == list(many)[: A.home.MAX_LISTS_READ]


# ---- settings that cannot work are named at load


def test_an_area_floor_without_an_equals_sign_is_named_at_load(ha, consts):
    with pytest.raises(PluginError) as raised:
        load_plugin(
            consts.FOLDER,
            config={"url": consts.URL, "area_floors": ["Garage=ground", "Attic upstairs"]},
            secrets=consts.SECRETS,
        )
    assert "area_floors" in str(raised.value) and "Attic upstairs" in str(raised.value)
    assert "Garage" not in str(raised.value)


def test_good_area_floors_still_load(ha):
    assert ha(config={"area_floors": ["Garage=ground floor"]}).plugin


# ---- more unreadable entries, and one that raises while firing


@pytest.mark.parametrize("tries", ["3", 1.5, None, True, [1]])
def test_an_entry_whose_tries_is_not_a_count_is_set_aside(ha, tries):
    A = ha()
    bad = {**GOOD, "id": "t", "tries": tries}
    store = stored(A, [GOOD, bad])
    assert [i["id"] for i in store.pending()] == ["g1"]
    assert json.loads((A.data / "reminders.json.bad").read_text()) == [bad]


def test_an_entry_without_tries_or_with_a_count_is_kept(ha):
    A = ha()
    store = stored(A, [GOOD, {**GOOD, "id": "g2", "tries": 2}])
    assert [i["id"] for i in store.pending()] == ["g1", "g2"]


def test_one_reminder_that_raises_while_firing_is_logged_by_type_and_skipped(ha, caplog):
    A = ha()
    store = stored(
        A,
        [
            {"id": "a", "text": "private words one", "due": in_minutes(-2).isoformat()},
            {"id": "b", "text": "second", "due": in_minutes(-1).isoformat()},
        ],
    )
    fired = []

    async def notify(http, text):
        if "private" in text:
            raise RuntimeError("boom private words one")
        fired.append(text)
        return True

    async def say(kind, result):
        return 1

    async def go():
        task = asyncio.ensure_future(store.run(notify, say))
        for _ in range(300):
            if fired:
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        alive = not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return alive

    assert run(go()) is True  # the loop was still running after the failure
    assert fired == ["second"]
    assert [i["id"] for i in json.loads((A.data / "reminders.json").read_text())] == ["a"]
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "RuntimeError" in messages and "private" not in messages and "boom" not in messages
    assert messages.count("RuntimeError") == 1  # skipped, not retried every turn of the loop


def test_unreadable_entries_stay_in_the_file_when_the_bad_file_cannot_be_written(ha, monkeypatch):
    A = ha()
    bad = {"id": "x", "text": "t", "due": "not a time"}
    store = stored(A, [GOOD, bad])
    monkeypatch.setattr(store, "_bad_path", lambda: str(A.data / "nowhere" / "r.bad"))
    assert [i["id"] for i in store.pending()] == ["g1"]
    store.add("new one", in_minutes(5))
    in_file = json.loads((A.data / "reminders.json").read_text())
    assert [i.get("id") for i in in_file if i.get("text") != "new one"] == ["g1", "x"]
    assert any(i["text"] == "new one" for i in in_file)
    store.cancel_id("g1")
    assert "x" in [i.get("id") for i in json.loads((A.data / "reminders.json").read_text())]


# ---- todo_done does not say an item does not exist when it did not look everywhere


def many_lists(A, n):
    home = A.module._service(A.ctx).home
    lists = {f"todo.l{i}": f"Place {'abcdefghijklmnop'[i]}" for i in range(n)}

    async def todo_lists(http):
        return lists

    return home, lists, todo_lists


def test_todo_done_says_it_looked_in_some_lists_when_there_are_more(ha, monkeypatch):
    A = ha()
    home, lists, todo_lists = many_lists(A, A.home.MAX_LISTS_READ + 2)
    read = []

    async def items(http, entity):
        read.append(entity)
        return [{"summary": "on the last list", "uid": "u"}] if entity == list(lists)[-1] else []

    monkeypatch.setattr(home, "todo_lists", todo_lists)
    monkeypatch.setattr(home, "open_items", items)
    out = run(home.todo_done(None, "on the last list"))
    n, total = A.home.MAX_LISTS_READ, A.home.MAX_LISTS_READ + 2
    assert out == {
        "error": f"no open item like 'on the last list' in the first {n} of {total} lists; "
        "say which list it is on"
    }
    assert read == list(lists)[:n]


def test_todo_done_with_every_list_read_keeps_the_plain_answer(ha, monkeypatch):
    A = ha()
    home, lists, todo_lists = many_lists(A, 3)

    async def items(http, entity):
        return []

    monkeypatch.setattr(home, "todo_lists", todo_lists)
    monkeypatch.setattr(home, "open_items", items)
    assert run(home.todo_done(None, "nothing")) == {"error": "no open item like 'nothing'"}


def test_a_named_list_is_read_whatever_its_position(ha, monkeypatch):
    A = ha()
    home, lists, todo_lists = many_lists(A, A.home.MAX_LISTS_READ + 3)
    last = list(lists)[-1]
    state = {"open": [{"summary": "far away", "uid": "u"}]}
    sent = []

    async def items(http, entity):
        return state["open"] if entity == last else []

    async def svc(http, domain, service, data, response=False):
        sent.append(data)
        state["open"] = []

    monkeypatch.setattr(home, "todo_lists", todo_lists)
    monkeypatch.setattr(home, "open_items", items)
    monkeypatch.setattr(home, "_svc", svc)
    out = run(home.todo_done(None, "far away", "place " + lists[last][-1]))
    assert out == {"done": "far away", "list": lists[last]}
    assert sent[0]["entity_id"] == last


def test_entries_whose_main_save_keeps_failing_are_set_aside_only_once(ha, monkeypatch):
    A = ha()
    bad = {"id": "x", "text": "t", "due": "not a time"}
    stored(A, [GOOD, bad])
    for _ in range(3):  # three starts, the save after the .bad write failing each time
        store = A.module.Reminders(A.data / "reminders.json", None, A.ctx.log)
        monkeypatch.setattr(store, "_save", lambda: (_ for _ in ()).throw(OSError("disk")))
        assert [i["id"] for i in store.pending()] == ["g1"]
    assert sorted(p.name for p in A.data.glob("reminders.json.bad*")) == ["reminders.json.bad"]
    assert json.loads((A.data / "reminders.json.bad").read_text()) == [bad]


def test_different_unreadable_entries_get_their_own_bad_file(ha):
    A = ha()
    first, second = {"id": "x", "text": "t", "due": "?"}, {"id": "y", "text": "u", "due": "?"}
    stored(A, [GOOD, first])
    store = A.module.Reminders(A.data / "reminders.json", None, A.ctx.log)
    store.pending()
    stored(A, [GOOD, second])
    A.module.Reminders(A.data / "reminders.json", None, A.ctx.log).pending()
    contents = [json.loads(p.read_text()) for p in sorted(A.data.glob("reminders.json.bad*"))]
    assert sorted(map(str, contents)) == sorted(map(str, [[first], [second]]))

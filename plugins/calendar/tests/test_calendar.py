"""calendar: which calendar? Only allowlisted AND account-readable calendars are offered; the pick
sticks for the conversation.
Offline: the CalDAV account listing is faked."""

import asyncio
import sys
from pathlib import Path

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import FakeContext, call_tool, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
SECRETS = {"ICLOUD_APP_PASSWORD": "pw"}


def run(coro):
    return asyncio.run(coro)


class Box:
    """One conversation with the plugin: the tool and the state core keeps for it."""

    def __init__(self, plugin, ctx):
        self.plugin, self.ctx = plugin, ctx

    async def call(self, name, args):
        return await call_tool(
            self.plugin, name, self.ctx, **{k.rstrip("?"): v for k, v in args.items()}
        )

    def reset_conversation(self):
        self.ctx.state.clear()  # what core does when the conversation ends

    @property
    def calendar_pick(self):
        return self.ctx.state.get("pick")


@pytest.fixture
def C():
    """the plugin module, loaded the way core loads it"""
    load_plugin(FOLDER, config={"user": "u", "calendars": ["A"]}, secrets=SECRETS)
    return sys.modules["nova_plugins.calendar"]


@pytest.fixture
def box(monkeypatch):
    def make(allow="Sam Calendar,Home", account=("Sam Calendar", "Home", "Work Stuff")):
        config = {"user": "u", "calendars": [n.strip() for n in allow.split(",")]}
        plugin = load_plugin(FOLDER, config=config, secrets=SECRETS)
        C = sys.modules["nova_plugins.calendar"]
        asked = {"events": [], "listing": 0}

        async def listing(self, http):
            asked["listing"] += 1
            return {n.lower(): (n, "https://x/" + n) for n in account}

        async def report(self, http, url, start, end):
            asked["events"].append(url)
            return [{"title": "Dentist", "start": start, "end": end, "all_day": True}]

        monkeypatch.setattr(C.Calendar, "_list_account", listing)
        monkeypatch.setattr(C.Calendar, "_report", report)
        ctx = FakeContext.for_plugin(FOLDER, config=config, secrets=SECRETS, http=object())
        return Box(plugin, ctx), asked

    return make


def test_two_readable_asks(box):
    tb, asked = box()
    r = run(tb.call("get_calendar", {"days?": 7}))
    assert r["ask"] == "Which calendar should I check: Sam Calendar or Home?"
    assert (
        sorted(r["options"]) == ["Home", "Sam Calendar"]
        and "events" not in r
        and asked["events"] == []
    )
    assert set(r["options"]) <= {"Sam Calendar", "Home"}  # the allowlist, nothing else


def test_one_readable_no_question(box):
    tb, asked = box(account=("Home", "Work Stuff"))
    r = run(tb.call("get_calendar", {}))
    assert "ask" not in r and r["events"][0]["calendar"] == "Home"


def test_named_calendar_no_question(box):
    tb, asked = box()
    for name in ("home", "the home one"):
        tb2, asked = box()
        r = run(tb2.call("get_calendar", {"calendar?": name}))
        assert "ask" not in r and {e["calendar"] for e in r["events"]} == {"Home"}
        assert len(asked["events"]) == 1


def test_pick_sticks_then_resets(box):
    tb, asked = box()
    assert "events" in run(tb.call("get_calendar", {"calendar": "Sam Calendar"}))
    r = run(tb.call("get_calendar", {"date": "tomorrow"}))
    assert "ask" not in r and {e["calendar"] for e in r["events"]} == {"Sam Calendar"}
    tb.reset_conversation()
    assert "ask" in run(tb.call("get_calendar", {}))


def test_unreadable_allowlisted_not_offered(box):
    tb, asked = box(allow="Sam Calendar,Home,Garage", account=("Home", "Garage2", "Sam Calendar"))
    r = run(tb.call("get_calendar", {}))
    assert sorted(r["options"]) == ["Home", "Sam Calendar"] and "Garage" not in r["ask"]
    r = run(
        tb.call("get_calendar", {"calendar": "work stuff"})
    )  # on the account but not allowlisted: never read
    assert "events" not in r and asked["events"] == []


def test_readable_is_cached_ten_minutes(box, monkeypatch):
    tb, asked = box()
    C = sys.modules["nova_plugins.calendar"]
    t = [1000.0]
    monkeypatch.setattr(C.time, "monotonic", lambda: t[0])
    run(tb.call("get_calendar", {}))
    run(tb.call("get_calendar", {}))
    assert asked["listing"] == 1
    t[0] += 601
    run(tb.call("get_calendar", {}))
    assert asked["listing"] == 2


@pytest.mark.parametrize("said", ["both", "all of them", "either", "every one", "all"])
def test_both_means_all_calendars_and_sticks(box, said):
    tb, asked = box()
    r = run(tb.call("get_calendar", {"calendar": said}))
    assert "ask" not in r and {e["calendar"] for e in r["events"]} == {"Sam Calendar", "Home"}
    r = run(tb.call("get_calendar", {"date": "tomorrow"}))
    assert "ask" not in r and {e["calendar"] for e in r["events"]} == {"Sam Calendar", "Home"}


def test_search_covers_all_calendars_without_asking(box):
    tb, asked = box()
    r = run(tb.call("get_calendar", {"search": "dentist"}))
    assert "ask" not in r and {e["calendar"] for e in r["events"]} == {"Sam Calendar", "Home"}
    assert tb.calendar_pick is None
    assert "ask" in run(tb.call("get_calendar", {"days": 7}))  # a schedule request still asks


def test_search_ignores_a_stored_pick(box, monkeypatch):
    tb, asked = box()
    C = sys.modules["nova_plugins.calendar"]
    run(tb.call("get_calendar", {"calendar": "home"}))
    assert tb.calendar_pick == "Home"

    async def report(self, http, url, start, end):
        asked["events"].append(url)
        return (
            [{"title": "Dentist", "start": start, "end": end, "all_day": True}]
            if url.endswith("Sam Calendar")
            else []
        )

    monkeypatch.setattr(C.Calendar, "_report", report)
    r = run(tb.call("get_calendar", {"search": "dentist"}))
    assert [e["calendar"] for e in r["events"]] == ["Sam Calendar"] and tb.calendar_pick == "Home"


def test_all_token_needs_a_short_phrase(box):
    tb, asked = box()
    r = run(
        tb.call(
            "get_calendar",
            {"calendar": "I want to see everything on every calendar this whole week"},
        )
    )
    assert "ask" in r and tb.calendar_pick is None
    r = run(tb.call("get_calendar", {"calendar": "both of them please"}))
    assert "ask" not in r and tb.calendar_pick == "*"


# ---- misheard names: ordinals, fuzzy match, then read everything
@pytest.mark.parametrize("said", ["Some", "Sum", "Sim calendar", "the Some one", "Sem"])
def test_asr_variants_of_sam_pick_sam_calendar(C, said):
    assert C.Calendar.match(said, ["Sam Calendar", "Home"]) == "Sam Calendar"


def test_ordinals_and_fuzzy_stay_safe(C):
    names = ["Sam Calendar", "Home"]
    assert (
        C.Calendar.match("the first one", names) == "Sam Calendar"
        and C.Calendar.match("second", names) == "Home"
    )
    assert (
        C.Calendar.match("the last one", names) == "Home"
        and C.Calendar.match("third", names) is None
    )
    assert (
        C.Calendar.match("both", names) == C.ALL
        and C.Calendar.match("purple banana", names) is None
    )
    assert C.Calendar.match("hello", names) is None


def test_second_miss_reads_all_calendars(box):
    tb, asked = box()
    assert "ask" in run(tb.call("get_calendar", {"calendar": "purple banana"}))
    r = run(tb.call("get_calendar", {"calendar": "zzz qqq"}))
    assert "ask" not in r and len(asked["events"]) == 2
    tb.reset_conversation()
    assert "ask" in run(
        tb.call("get_calendar", {"calendar": "zzz qqq"})
    )  # a new conversation asks again


def test_misheard_name_picks_sam_calendar_through_the_tool(box):
    tb, asked = box()
    r = run(tb.call("get_calendar", {"calendar": "Sum"}))
    assert {e["calendar"] for e in r["events"]} == {"Sam Calendar"}


# ---- the plugin's own wiring
@pytest.mark.parametrize(
    ("config", "secrets", "reason"),
    [
        ({"user": "", "calendars": ["Home"]}, SECRETS, "user"),
        ({"user": "u", "calendars": []}, SECRETS, "calendars"),
        ({"user": "u", "calendars": ["Home"]}, {}, "ICLOUD_APP_PASSWORD"),
    ],
)
def test_the_plugin_is_skipped_until_user_calendars_and_password_are_set(config, secrets, reason):
    with pytest.raises(PluginError, match=reason):
        load_plugin(FOLDER, config=config, secrets=secrets)


def test_the_client_is_kept_per_configuration(box):
    one, asked = box()
    two = Box(
        one.plugin,
        one.ctx.__class__.for_plugin(FOLDER, config=one.ctx.config, secrets=SECRETS, http=object()),
    )
    run(one.call("get_calendar", {"calendar": "home"}))
    run(two.call("get_calendar", {"calendar": "home"}))
    assert asked["listing"] == 1  # a second conversation reuses the listing
    # Same loaded module, so the client cache is shared: only the key can tell the two apart.
    other = Box(
        one.plugin,
        FakeContext.for_plugin(
            FOLDER, config={"user": "u", "calendars": ["Home"]}, secrets=SECRETS, http=object()
        ),
    )
    r = run(other.call("get_calendar", {}))
    assert asked["listing"] == 2  # another allowlist is another client
    assert {e["calendar"] for e in r["events"]} == {"Home"} and "ask" not in r


class FakeHttp:
    """Answers every request with one status, so the plugin's own status handling is what runs."""

    def __init__(self, status):
        self.status = status

    def request(self, method, url, **kwargs):
        status = self.status

        class Response:
            def __init__(self):
                self.status, self.url = status, url

            async def read(self):
                return b"<d:multistatus xmlns:d='DAV:'/>"

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

        return Response()


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, "calendar login refused (app-specific password revoked?)"),
        (403, "calendar login refused (app-specific password revoked?)"),
        (500, "calendar server error 500"),
    ],
)
def test_an_error_status_from_the_server_is_reported_in_the_tools_fixed_words(status, error):
    config = {"user": "u", "calendars": ["Home"]}
    plugin = load_plugin(FOLDER, config=config, secrets=SECRETS)
    ctx = FakeContext.for_plugin(FOLDER, config=config, secrets=SECRETS, http=FakeHttp(status))
    assert run(call_tool(plugin, "get_calendar", ctx)) == {"error": error}


def test_the_tool_has_its_own_time_limit_above_one_request(box):
    tb, _ = box()
    C = sys.modules["nova_plugins.calendar"]
    assert tb.plugin.tools["get_calendar"].timeout_s == C.CALL_TIMEOUT_S
    assert C.REQUEST_TIMEOUT_S < C.CALL_TIMEOUT_S


@pytest.mark.parametrize("days", ["three", float("inf"), float("-inf"), float("nan")])
def test_days_that_is_not_a_number_tells_the_model_what_was_wrong(box, days):
    tb, asked = box(account=("Home",))
    r = run(tb.call("get_calendar", {"days": days}))
    assert r["error"] == "days must be a whole number" and asked["listing"] == 0


def test_days_given_as_text_digits_still_work(box):
    tb, _ = box(account=("Home",))
    assert "events" in run(tb.call("get_calendar", {"days": "3"}))

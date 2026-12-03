"""The paid backends' monthly cap (plan 3c-b Task 6): `paid_monthly_max` paid requests a calendar
month, all paid backends together, counted in paid-quota.json in the plugin's data folder. Past
the cap, with the key missing, or with a counter that cannot be read, the search uses the free
ring (then SearXNG). Fake clients only: Serper and Keenable answer from memory, nothing leaves the
machine."""

import asyncio
import datetime
import importlib
import json
import logging
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import FakeContext, FakeTasks, call_tool

S = K = None  # the plugin's search.py and keyless.py (set by conftest.py)

FOLDER = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures" / "keyless"
SEARX = "http://127.0.0.1:8888/search"
SERPER = "https://google.serper.dev/search"
KEY = "zq-invented-serper-key-zq"  # never a real key; no text the plugin logs may hold it
CAP_SAID = "paid search cap reached; using the free ring"
SECRETS = {"serper": "SERPER_API_KEY", "brave": "BRAVE_API_KEY"}
NOV = datetime.datetime(2026, 11, 28, 12, 0, tzinfo=datetime.UTC)
DEC = datetime.datetime(2026, 12, 1, 0, 30, tzinfo=datetime.UTC)
QUERIES = ["tides in Lisbon today", "price of copper per tonne", "Mars rover latest photos",
           "how tall is Mont Blanc", "best way to descale a kettle"]  # fmt: skip


class Resp:
    def __init__(self, status=200, body=None, text=None):
        self.status, self.body, self._text = status, body, text
        self._reader = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self, content_type=None):
        return self.body if self._text is None else json.loads(self._text)

    @property
    def content(self):  # like aiohttp's StreamReader, one per response
        if self._reader is None:
            data = (self._text if self._text is not None else json.dumps(self.body)).encode()

            class Reader:
                pos = 0

                async def read(self, n=-1):
                    chunk = data[self.pos : self.pos + (n if n >= 0 else len(data))]
                    self.pos += len(chunk)
                    return chunk

            self._reader = Reader()
        return self._reader


class Http:
    """Serper and Keenable (the free ring here) answer; SearXNG answers nothing. `asked` is the
    order they were asked in."""

    def __init__(self):
        self.asked = []

    def get(self, url, params=None, timeout=None, headers=None):
        assert url == SEARX, url
        self.asked.append("searxng")
        return Resp(200, {"results": []})

    def post(self, url, json=None, timeout=None, headers=None):
        if url == SERPER:
            self.asked.append("serper")
            hit = {"title": "From Serper", "snippet": "s" * 80, "link": "https://example.org/p"}
            return Resp(200, {"organic": [hit]})
        assert url == K.KEENABLE_URL, url
        self.asked.append("keenable")
        return Resp(200, text=(FIX / "keenable.json").read_text())


@pytest.fixture
def Q():
    """the plugin's quota.py"""
    return importlib.import_module("nova_plugins.web_search.quota")


@pytest.fixture
def clock(monkeypatch):
    """clock(t): the time the plugin's search reads from now on"""

    def at(when):
        monkeypatch.setattr(S, "now", lambda: when)

    at(NOV)
    return at


def context(tmp_path, limit, key=KEY, **config):
    return FakeContext.for_plugin(
        FOLDER,
        config={"backend": "serper", "keyless_vendors": "keenable", "firecrawl_url": "",
                "paid_monthly_max": limit} | config,
        http=Http(),
        state={},
        turn=7,
        tasks=FakeTasks(handoff=None),
        # the key of the backend asked for (Serper's when it is not a paid one)
        secrets={SECRETS.get(config.get("backend"), "SERPER_API_KEY"): key} if key else {},
        data_dir=tmp_path,
    )  # fmt: skip


def search(plugin, ctx, query):
    """one search, in a turn of its own (a turn's searches add up their results)"""
    ctx.turn += 1
    return asyncio.run(call_tool(plugin, "web_search", ctx, query=query))


def free_titles():
    return [r["title"] for r in K.parse_keenable(json.loads((FIX / "keenable.json").read_text()))]


def test_the_cap_is_1000_paid_requests_a_month_by_default(web_search_plugin):
    assert FakeContext.for_plugin(FOLDER).config["paid_monthly_max"] == 1000


def test_no_paid_request_past_the_cap(web_search_plugin, tmp_path, clock, Q):
    ctx = context(tmp_path, 2)
    outs = [search(web_search_plugin, ctx, q) for q in QUERIES[:3]]
    assert ctx.http.asked == ["serper", "serper", "keenable"]
    assert [r["title"] for r in outs[0]["results"]] == ["From Serper"]
    assert outs[2]["results"][0]["title"] == free_titles()[0]
    saved = json.loads((tmp_path / Q.FILE).read_text())
    assert saved == {"month": "2026-11", "count": 2}


def test_a_cached_search_takes_nothing_from_the_cap(web_search_plugin, tmp_path, clock, Q):
    """only a request actually sent is counted: the same question again is answered from the
    cache and leaves the count as it was (3c-b Task 6 review m1)"""
    ctx = context(tmp_path, 1000)
    outs = [search(web_search_plugin, ctx, QUERIES[0]) for _ in range(3)]
    assert ctx.http.asked == ["serper"]
    assert [o["results"][0]["title"] for o in outs] == ["From Serper"] * 3
    assert json.loads((tmp_path / Q.FILE).read_text()) == {"month": "2026-11", "count": 1}


@pytest.mark.parametrize(
    "text",
    ["not json", "[]", '{"count": 1}', '{"month": "2026-11", "count": "1"}',
     '{"month": "2026-11", "count": -1}', "", '{"month": "x", "count": 99999999}',
     '{"month": "2026-13", "count": 0}', '{"month": "2026-1", "count": 0}',
     '{"month": "2026-12", "count": 0}'],
    ids=["not-json", "a-list", "no-month", "count-text", "count-negative", "empty",
         "month-text", "month-13", "month-one-digit", "month-later-than-now"],
)  # fmt: skip
def test_corrupt_quota_file_counts_as_cap_reached(web_search_plugin, tmp_path, clock, Q, text):
    (tmp_path / Q.FILE).write_text(text)
    ctx = context(tmp_path, 1000)
    search(web_search_plugin, ctx, QUERIES[0])
    search(web_search_plugin, ctx, QUERIES[1])
    assert ctx.http.asked == ["keenable", "keenable"]  # never the paid backend
    assert (tmp_path / Q.FILE).read_text() == text  # left as it is for the owner to look at
    assert Q.take(tmp_path / Q.FILE, NOV, 1000) is False


def test_a_counter_that_cannot_be_written_counts_as_cap_reached(tmp_path, Q):
    folder = tmp_path / "not-a-folder"
    folder.write_text("a file where the data folder should be")
    assert Q.take(folder / Q.FILE, NOV, 1000) is False


def test_month_rollover_resets(web_search_plugin, tmp_path, clock, Q):
    ctx = context(tmp_path, 1)
    search(web_search_plugin, ctx, QUERIES[0])
    search(web_search_plugin, ctx, QUERIES[1])
    clock(DEC)
    search(web_search_plugin, ctx, QUERIES[2])
    search(web_search_plugin, ctx, QUERIES[3])
    assert ctx.http.asked == ["serper", "keenable", "serper", "keenable"]
    assert json.loads((tmp_path / Q.FILE).read_text()) == {"month": "2026-12", "count": 1}


def test_a_clock_stepped_back_a_month_counts_as_cap_reached(tmp_path, Q):
    """a counter from a later month than now (the clock stepped back) is not a fresh month: the
    cap counts as reached and the file is left as it is (3c-b Task 6 review m3)"""
    path = tmp_path / Q.FILE
    assert Q.take(path, DEC, 1) is True
    assert [Q.take(path, when, 1) for when in (NOV, DEC, NOV, DEC)] == [False] * 4
    assert json.loads(path.read_text()) == {"month": "2026-12", "count": 1}


def test_zero_means_never_paid(web_search_plugin, tmp_path, clock, Q):
    ctx = context(tmp_path, 0)
    search(web_search_plugin, ctx, QUERIES[0])
    assert ctx.http.asked == ["keenable"]
    assert not (tmp_path / Q.FILE).exists()
    assert (
        Q.take(tmp_path / Q.FILE, NOV, 0) is False and Q.take(tmp_path / Q.FILE, NOV, -1) is False
    )


@pytest.mark.parametrize(
    "backend,secret", [("serper", "SERPER_API_KEY"), ("brave", "BRAVE_API_KEY")]
)
def test_missing_key_check_names_secret_not_value(
    web_search_plugin, tmp_path, clock, Q, caplog, backend, secret
):
    """the key missing: the check names the secret (and does not turn the plugin off), and the
    search uses the free ring without counting; the key set: the check says nothing. No log
    holds a key's value."""
    without = context(tmp_path, 1000, key=None, backend=backend)
    with caplog.at_level(logging.INFO):
        reasons = [check(without) for check in web_search_plugin.checks]
        search(web_search_plugin, without, QUERIES[0])
    assert reasons == [None] * len(reasons)
    said = [r.getMessage() for r in caplog.records]
    assert [m for m in said if secret in m] == [
        f"backend {backend}: the secret {secret} is not set; searches use the free ring"
    ]
    assert without.http.asked == ["keenable"] and not (tmp_path / Q.FILE).exists()
    caplog.clear()
    with_key = context(tmp_path, 1000, key=KEY, backend=backend)
    with caplog.at_level(logging.INFO):
        reasons = [check(with_key) for check in web_search_plugin.checks]
    assert reasons == [None] * len(reasons) and caplog.records == []
    assert KEY not in caplog.text


def test_cap_log_once_per_month_without_key(web_search_plugin, tmp_path, clock, Q, caplog):
    ctx = context(tmp_path, 1)
    with caplog.at_level(logging.INFO):
        for q in QUERIES[:3]:
            search(web_search_plugin, ctx, q)
        november = [r.getMessage() for r in caplog.records if CAP_SAID in r.getMessage()]
        clock(DEC)
        for q in QUERIES[3:]:
            search(web_search_plugin, ctx, q)
    said = [r.getMessage() for r in caplog.records if CAP_SAID in r.getMessage()]
    assert november == [CAP_SAID] and said == [CAP_SAID, CAP_SAID]
    assert ctx.http.asked == ["serper", "keenable", "keenable", "serper", "keenable"]
    assert KEY not in caplog.text

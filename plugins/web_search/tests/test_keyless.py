"""keyless.py offline: recorded vendor payloads (tests/fixtures/keyless) + fake HTTP, no network."""

import asyncio
import collections
import json
import types
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import FakeContext

K = W = S = None  # the plugin's keyless.py, websearch.py and search.py (set by conftest.py)

FIX = Path(__file__).parent / "fixtures" / "keyless"
SEARX = "http://127.0.0.1:8888/search"


def run(c):
    return asyncio.run(c)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- parsing of recorded payloads
def test_parse_parallel_json_in_text():
    res = K.parse_parallel((FIX / "parallel.txt").read_text())
    assert len(res) == 3 and all(x["url"].startswith("http") and x["title"] for x in res)
    assert all(0 < len(x["content"]) <= K.CONTENT_CHARS + 3 for x in res)
    assert "\n" not in res[0]["content"]


def test_parse_exa_sse_dash_blocks():
    res = K.parse_exa((FIX / "exa.txt").read_text())
    assert len(res) == 3
    assert res[0]["url"] == "https://www.rei.com/learn/expert-advice/change-bike-chain.html"
    assert res[0]["title"].startswith(
        "How to Replace or Repair a Bike Chain"
    )  # URL line comes before Title in this block
    assert res[1]["title"].startswith("How to replace a bicycle chain")
    assert all(
        x["content"]
        and "Highlights:" not in x["content"]
        and len(x["content"]) <= K.CONTENT_CHARS + 3
        for x in res
    )


def test_parse_keenable_rest():
    res = K.parse_keenable(json.loads((FIX / "keenable.json").read_text()))
    assert len(res) == 3 and res[0]["url"].startswith("https://youtube.com")
    assert all(x["content"] and len(x["content"]) <= K.CONTENT_CHARS + 3 for x in res)


def test_mcp_errors_raise():
    for body in [
        '{"jsonrpc":"2.0","id":1,"error":{"code":-32000,"message":"rate limit exceeded"}}',
        'data: {"result":{"isError":true,"content":[{"type":"text","text":"Too many requests"}]}}',
        "<html>nope</html>",
    ]:
        with pytest.raises(K.VendorError):
            K.mcp_text(body)
    with pytest.raises(K.VendorError):
        K.parse_parallel(
            '{"result":{"content":[{"type":"text","text":"Rate limit hit, try later"}]}}'
        )  # plain text, not JSON
    with pytest.raises(K.VendorError):
        K.parse_exa('data: {"result":{"content":[{"type":"text","text":"Rate limit hit"}]}}')
    assert K.parse_exa('data: {"result":{"content":[{"type":"text","text":""}]}}') == []


def test_vendor_list():
    assert K.vendor_list("") == ["parallel", "exa", "keenable"]
    assert K.vendor_list("Exa, nope,exa,keenable") == ["exa", "keenable"]
    assert K.vendor_list("junk") == ["parallel", "exa", "keenable"]


# ---------------------------------------------------------------- fake HTTP serving the fixtures
# (vendor functions end to end)
class Resp:
    def __init__(self, status=200, text="", delay=0.0):
        self.status, self._text, self.delay = status, text, delay

    async def __aenter__(self):
        if self.delay:
            await asyncio.sleep(self.delay)
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return self._text

    @property
    def content(self):
        if getattr(self, "_reader", None):
            return self._reader
        outer = self

        class C:  # like aiohttp's StreamReader: read(n) returns at most one buffered chunk
            data, pos = outer._text.encode(), 0

            async def read(self, n=-1):
                chunk = self.data[self.pos : self.pos + min(n if n >= 0 else 1 << 30, 8192)]
                self.pos += len(chunk)
                return chunk

        self._reader = C()
        return self._reader

    async def json(self, content_type=None):
        return json.loads(self._text)


class VendorHttp:
    """routes the three vendor URLs to the recorded bodies; `bad` = {vendor: Resp | Exception}"""

    def __init__(self, bad=None):
        self.bad, self.calls, self.last = bad or {}, [], {}

    def post(self, url, json=None, headers=None, timeout=None):
        v = {K.PARALLEL_URL: "parallel", K.EXA_URL: "exa", K.KEENABLE_URL: "keenable"}[url]
        self.calls.append(v)
        self.last[v] = (json, headers)
        b = self.bad.get(v)
        if isinstance(b, Exception):
            raise b
        if b is not None:
            return b
        return Resp(200, (FIX / ("keenable.json" if v == "keenable" else v + ".txt")).read_text())


def test_vendor_requests_are_neutral_and_shaped():
    http = VendorHttp()
    for f in (K.parallel, K.exa, K.keenable):
        assert run(f(http, "how do I replace a bike chain"))
    p, ph = http.last["parallel"]
    assert p["params"]["name"] == "web_search" and p["params"]["arguments"]["search_queries"] == [
        "how do I replace a bike chain"
    ]
    assert p["params"]["arguments"]["session_id"] == K.SESSION_ID and len(K.SESSION_ID) == 32
    e, eh = http.last["exa"]
    assert e["params"]["name"] == "web_search_exa" and e["params"]["arguments"]["numResults"] <= 8
    k, kh = http.last["keenable"]
    assert k == {"query": "how do I replace a bike chain", "max_results": 10}
    assert (
        ph["User-Agent"] == eh["User-Agent"] == kh["User-Agent"] == "speakrail-nova"
        and kh["X-Keenable-Title"] == "speakrail-nova"
    )


# ---------------------------------------------------------------- ring: failover / demotion /
# budget
def ring(funcs, clock=None, vendors="parallel,exa,keenable", timeout=2.0):
    clock = clock or Clock()
    return K.KeylessRing(
        vendors, timeout, health=W.EngineHealth(600, clock=clock), clock=clock, funcs=funcs
    ), clock


def item(v):
    return [{"title": v, "url": f"https://{v}.example/x", "content": f"{v} text"}]


def make(behaviour):
    """behaviour: vendor -> 'ok' | 'err' | 'zero' | 'hang' | 'limit'; returns funcs + call log"""
    log = []

    def mk(v):
        async def f(http, q, n=10):
            log.append(v)
            b = behaviour.get(v, "ok")
            if b == "err":
                raise K.VendorError("HTTP 500")
            if b == "limit":
                raise K.VendorError("HTTP 429 Too Many Requests")
            if b == "zero":
                return []
            if b == "hang":
                await asyncio.sleep(30)
            return item(v)

        return f

    return {v: mk(v) for v in K.VENDORS}, log


def test_first_vendor_wins_and_order_is_configurable():
    funcs, log = make({})
    r, _ = ring(funcs)
    out = run(r.search(None, "q"))
    assert (
        out["engine"] == "parallel"
        and out["results"][0]["url"] == "https://parallel.example/x"
        and log == ["parallel"]
    )
    funcs, log = make({})
    r, _ = ring(funcs, vendors="keenable,exa")
    assert run(r.search(None, "q"))["engine"] == "keenable"


@pytest.mark.parametrize("bad", ["err", "zero", "hang", "limit"])
def test_failover_then_demotion(bad):
    funcs, log = make({"parallel": bad})
    r, _ = ring(funcs, timeout=0.2)
    out = run(r.search(None, "q"))
    assert out["engine"] == "exa" and log == ["parallel", "exa"]
    if bad == "hang":  # one timeout is not an outage: the second one in a row demotes
        assert r.health.health()["down"] == []
        run(r.search(None, "q1"))
        log.clear()
    h = r.health.health()
    assert "parallel" in h["down"] and h["engines"]["parallel"]["demoted_for_s"] > 0
    log.clear()
    assert run(r.search(None, "q2"))["engine"] == "exa" and log == [
        "exa"
    ]  # parallel is tried last now
    assert h["engines"]["parallel"]["reason"] in (
        "timeout",
        "returned nothing",
        "rate limit",
        "VendorError: HTTP 500",
    )


def test_demotion_expires_and_order_returns():
    funcs, log = make({"parallel": "err"})
    r, clock = ring(funcs)
    run(r.search(None, "q"))
    clock.t += 601
    funcs.update(make({})[0])  # parallel recovered
    log.clear()
    assert run(r.search(None, "q"))["engine"] == "parallel" and r.health.health()["down"] == []


def test_demoted_vendor_is_still_tried_last_when_the_rest_fail():
    funcs, log = make({"parallel": "err", "exa": "err", "keenable": "err"})
    r, _ = ring(funcs)
    with pytest.raises(K.VendorError):
        run(r.search(None, "q"))
    funcs.update(make({"exa": "err", "keenable": "err"})[0])  # parallel back, others down
    log.clear()
    assert run(r.search(None, "q"))["engine"] == "parallel"


def test_all_fail_raises_and_budget_is_respected():
    funcs, log = make({v: "hang" for v in K.VENDORS})
    r = K.KeylessRing("parallel,exa,keenable", 2.0, health=W.EngineHealth(600), funcs=funcs)
    import time

    t = time.monotonic()
    with pytest.raises(K.VendorError):
        run(r.search(None, "q", budget_s=0.5))
    assert (
        time.monotonic() - t < 0.9 and log[0] == "parallel"
    )  # one hanging vendor ate the budget: no 3 x per-vendor timeout


def test_no_budget_means_no_call():
    funcs, log = make({})
    r, _ = ring(funcs)
    with pytest.raises(K.VendorError):
        run(r.search(None, "q", budget_s=0.1))
    assert log == []


def test_results_without_url_do_not_count():
    funcs, log = make({})

    async def nourl(http, q, n=10):
        return [{"title": "t", "url": "", "content": "c"}]

    funcs["parallel"] = nourl
    r, _ = ring(funcs)
    assert run(r.search(None, "q"))["engine"] == "exa"


def test_http_level_failures_failover_with_real_vendor_functions():
    http = VendorHttp(bad={"parallel": Resp(503, "busy"), "exa": ConnectionError("down")})
    r = K.KeylessRing("parallel,exa,keenable", 1.0, health=W.EngineHealth(600))
    out = run(r.search(http, "how do I replace a bike chain"))
    assert (
        out["engine"] == "keenable"
        and http.calls == ["parallel", "exa", "keenable"]
        and len(out["results"]) == 3
    )


# ---------------------------------------------------------------- through websearch (fallback to
# SearXNG, failed)
class SearxHttp(VendorHttp):
    def __init__(self, searx, **kw):
        super().__init__(**kw)
        self.searx, self.searx_calls = searx, 0

    def get(self, url, params=None, timeout=None):
        assert url == SEARX
        self.searx_calls += 1
        if isinstance(self.searx, Exception):
            raise self.searx
        return Resp(200, json.dumps(self.searx))


def wsearch():
    return W.WebSearch(
        SEARX, "google,brave", firecrawl_url="", health=W.EngineHealth(600), budget_s=4.0
    )


def ring_fetch(http, q, bad, **kw):
    r = K.KeylessRing("parallel,exa,keenable", 1.0, health=W.EngineHealth(600))
    return r.fetch_for(http, q)


def test_websearch_with_keyless_records_vendor_and_skips_searx():
    http = SearxHttp({"results": []})
    R = run(
        wsearch().search(
            http,
            "how do I replace a bike chain",
            ring_fetch(http, "how do I replace a bike chain", {}),
            searx_fallback=True,
        )
    )
    assert (
        not R.failed and R.engines == ["parallel"] and len(R.results) == 3 and http.searx_calls == 0
    )


def test_all_vendors_fail_falls_back_to_searxng():
    bad = {v: Resp(500, "x") for v in K.VENDORS}
    hit = {
        "results": [
            {
                "title": "S",
                "url": "https://s.example/a",
                "content": "searx snippet",
                "engine": "google",
                "engines": ["google"],
            }
        ]
    }
    http = SearxHttp(hit, bad=bad)
    R = run(
        wsearch().search(
            http, "bike chain", ring_fetch(http, "bike chain", bad), searx_fallback=True
        )
    )
    assert (
        not R.failed
        and http.searx_calls >= 1
        and R.results[0]["title"] == "S"
        and "google" in R.engines
    )


def test_all_fail_and_searxng_down_is_failed():
    bad = {v: ConnectionError("x") for v in K.VENDORS}
    http = SearxHttp(ConnectionError("searx down"), bad=bad)
    R = run(
        wsearch().search(
            http, "bike chain", ring_fetch(http, "bike chain", bad), searx_fallback=True
        )
    )
    assert R.failed and not R.results


def test_all_fail_without_fallback_flag_does_not_touch_searxng():
    bad = {v: Resp(500, "x") for v in K.VENDORS}
    http = SearxHttp({"results": []}, bad=bad)
    R = run(wsearch().search(http, "bike chain", ring_fetch(http, "bike chain", bad)))
    assert R.failed and http.searx_calls == 0


def test_vendor_health_shows_in_websearch_health():
    h = W.EngineHealth(600)
    funcs, _ = make({"parallel": "err"})
    run(K.KeylessRing("parallel,exa", 1.0, health=h, funcs=funcs).search(None, "q"))
    ws = W.WebSearch(SEARX, "google", health=h)
    eng = ws.health()["engines"]
    assert (
        eng["parallel"]["fail"] == 1 and eng["exa"]["ok"] == 1 and "parallel" in ws.health()["down"]
    )


# ---------------------------------------------------------------- the plugin's wiring
# (search.web_search)
def fake_session(search, http, vendors="parallel,exa"):
    """the conversation web_search runs in: its context (settings, client, state) and counters"""
    settings = {
        "backend": search,
        "timeout_s": 2.5,
        "results": 5,
        "searxng_url": SEARX,
        "searxng_engines": "google",
        "keyless_vendors": "parallel,exa,keenable",
        "keyless_timeout_s": 1.0,
        "budget_s": 4.0,
    }
    ctx = FakeContext(name="web_search", config=settings, http=http, state={"websearch": wsearch()})
    s = types.SimpleNamespace(ctx=ctx, counters=collections.Counter())
    return s


async def _web_search(s, tr, query):
    """the search, counted as core counts it: from what run() gives ctx.found (R.failed)"""
    out = await S.web_search(s.ctx, tr, query)
    s.counters["search_failed"] += tr.search_info.failed
    return out


def test_cascade_keyless_branch_and_failed_wiring(monkeypatch):
    monkeypatch.setattr(W.SHARED_HEALTH, "until", {})
    monkeypatch.setattr(W.SHARED_HEALTH, "info", {})
    tr = types.SimpleNamespace(search_info=None, search_n=None, search_results=[])
    http = SearxHttp({"results": []})
    out = run(_web_search(fake_session("keyless", http), tr, "how do I replace a bike chain"))
    assert (
        out.splitlines()[0].startswith("1. ")
        and tr.search_n == 3
        and tr.search_info.engines == ["parallel"]
    )
    # everything down -> R.failed -> the "Search failed" note and the counter
    bad = {v: Resp(500, "x") for v in K.VENDORS}
    monkeypatch.setattr(W.SHARED_HEALTH, "until", {})
    s = fake_session("keyless", SearxHttp(ConnectionError("down"), bad=bad))
    tr2 = types.SimpleNamespace(search_info=None, search_n=None, search_results=[])
    out2 = run(_web_search(s, tr2, "a different question about gardening"))
    assert (
        out2.startswith("Search failed") and tr2.search_n == -1 and s.counters["search_failed"] == 1
    )


# ---------------------------------------------------------------- fix round 1: rich vendor text ->
# no page read, nav filter, not thin
FIRE = "http://127.0.0.1:3002"
WEATHER = (
    "Title: Weather for Bristol, England, United Kingdom - Sunday\nURL: "
    "https://wx.example/bristol\nHighlights:\n"
    "# Weather for Bristol, England, United Kingdom - Sunday, November 22\n\n"
    "Moderate drizzle. High 8C, low 5C. 2.3mm precipitation expected, with the weather in "
    "Bristol staying overcast tomorrow all day.\n\n"
    "Tomorrow in Bristol: drizzle in the morning, then cloudy, with light winds from the south and "
    "a low chance of rain overnight.\n\n"
    "Bristol weather outlook: temperatures stay near normal for late November, with showers "
    "returning by the end of the week and snow only on the higher ground."
)


class RichHttp(SearxHttp):
    """vendor via fixture-free fake; Firecrawl calls are counted"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.scrapes = []

    def post(self, url, json=None, headers=None, timeout=None):
        if url == FIRE + "/v2/scrape":
            self.scrapes.append(json["url"])
            return Resp(500, "{}")
        return super().post(url, json=json, headers=headers, timeout=timeout)


def fire_ws():
    return W.WebSearch(
        SEARX, "google", firecrawl_url=FIRE, health=W.EngineHealth(600), budget_s=4.0
    )


def test_rich_vendor_text_skips_the_scrape_and_selects_from_it():
    http = RichHttp({"results": []})
    q = "how do I replace a bike chain"
    R = run(fire_ws().search(http, q, ring_fetch(http, q, {}), searx_fallback=True))
    assert (
        http.scrapes == []
        and R.source == "vendor"
        and R.excerpts
        and R.ms["scrape"] == 0
        and R.pages_tried == 0
    )
    assert (
        sum(len(e["text"]) + len(e["site"]) + 4 for e in R.excerpts) <= W.EXCERPT_CHARS
        and not R.thin
    )


def test_short_searxng_snippets_still_scrape():
    hit = {
        "results": [
            {
                "title": "S",
                "url": "https://s.example/a",
                "content": "short snippet",
                "engine": "google",
                "engines": ["google"],
            }
        ]
    }
    http = RichHttp(hit)
    R = run(fire_ws().search(http, "bike chain", None))
    assert http.scrapes == ["https://s.example/a"] and R.source == "" and R.thin


def test_short_vendor_text_still_scrapes():
    async def fetch():
        return {
            "results": [
                {"title": "t", "url": "https://v.example/a", "content": "tiny", "text": "tiny"}
            ],
            "engine": "exa",
        }

    http = RichHttp({"results": []})
    R = run(fire_ws().search(http, "bike chain", fetch))
    assert http.scrapes == ["https://v.example/a"] and R.source == ""


def test_weather_text_in_vendor_results_is_not_thin():
    exa_body = (
        "event: message\ndata: "
        + json.dumps({"result": {"content": [{"type": "text", "text": WEATHER}]}})
        + "\n"
    )
    http = RichHttp({"results": []}, bad={"parallel": Resp(500, "x"), "exa": Resp(200, exa_body)})
    q = "Bristol weather tomorrow"
    R = run(fire_ws().search(http, q, ring_fetch(http, q, {}), searx_fallback=True))
    assert R.engines == ["exa"] and http.scrapes == [] and not R.thin
    assert any("drizzle" in e["text"] for e in R.excerpts)


def test_no_relevant_vendor_text_falls_back_to_the_page_read():
    long_off_topic = (
        "Completely unrelated text about gardening and compost bins in the backyard, plenty of "
        "words here. " * 6
    )

    async def fetch():
        return {
            "results": [
                {"title": "t", "url": "https://v.example/a", "content": "x", "text": long_off_topic}
            ]
        }

    http = RichHttp({"results": []})
    run(fire_ws().search(http, "bike chain replacement", fetch))
    assert http.scrapes == ["https://v.example/a"]


@pytest.mark.parametrize(
    "junk",
    [
        "1.1Introduction How long is Assassin's Creed Shadows? 1.2 Story Missions 1.3 Side Quests "
        "and Activities",
        "Home | Guides | Builds | Weapons | Armor | Skills | News | Forums | Contact | About us | "
        "Sitemap",
        "Home › Guides › Assassin's Creed Shadows › Best Builds › Naoe › Yasuke › Weapons › Armor "
        "sets",
        "Best Builds Weapons Armor Skills Hideout Upgrades Allies Collectibles Walkthrough "
        "Trophies Achievements Maps",
    ],
)
def test_navigation_paragraphs_are_dropped(junk):
    assert W.is_navigation(junk)
    assert W.split_paragraphs(
        junk
        + "\n\nThe best build for Naoe stacks assassination damage, because every stealth kill "
        "refunds your focus."
    ) == [
        "The best build for Naoe stacks assassination damage, because every stealth kill refunds "
        "your focus."
    ]


def test_prose_and_forecasts_are_not_navigation():
    for ok in [
        "Moderate drizzle. High 8C, low 5C. 2.3mm precipitation expected with the weather in "
        "Bristol staying overcast.",
        "Replace your chain immediately if you find a bent or cracked plate, a seized link that "
        "won't free up after lubing, or rust.",
        "1.5 million people use this route every day, and the city plans to add more buses next "
        "year.",
    ]:
        assert not W.is_navigation(ok)


# ---------------------------------------------------------------- fix round 2
MUST_KEEP = [
    "Bristol weather tomorrow: showers likely, high near 8, wind south 8 to 12 mph, low around 5",
    "Tomorrow: High 46F Low 41F Drizzle Wind 8 mph Humidity 82% Rain 70%",
    "Bristol City 2 Sunderland 1 Final Sunday Nov 16 Ashton Gate attendance 24,000",
    "Step 1 Remove old chain Step 2 Clean cassette Step 3 Fit new chain Step 4 Check the shifting",
    "1.5 Million viewers watched the game on Sunday night, up from last year.",
]
MUST_DROP = [
    "1.1Introduction 1.2 Gameplay 1.3 Builds 1.4 Weapons 1.5 Armor 1.6 Skills",
    "Home | Guides | Builds | Weapons | Armor | Skills | News | Forums | Contact | About us | "
    "Sitemap",
    "Best Builds Weapons Armor Skills Hideout Upgrades Allies Collectibles Walkthrough Trophies "
    "Achievements Maps Codex",
    "Menu › Games › Action › Assassin's Creed › Shadows › Guides › Builds › Naoe",
]


@pytest.mark.parametrize("line", MUST_KEEP)
def test_answer_lines_are_not_navigation(line):
    assert not W.is_navigation(line)
    assert W.split_paragraphs(line) == [line]


@pytest.mark.parametrize("line", MUST_DROP)
def test_nav_examples_still_dropped(line):
    assert W.is_navigation(line) and W.split_paragraphs(line) == []


def test_vendor_blocks_merge_short_lines_and_cut_safely():
    out = W.vendor_blocks(
        "Bristol City 2, Sunderland 1\nFinal\nSunday Nov 16\nAshton Gate\n\nA long enough "
        "sentence about the game that goes past fifty characters easily."
    )
    assert (
        out.split("\n\n")[0] == "Bristol City 2, Sunderland 1 Final Sunday Nov 16 Ashton Gate"
        and len(out.split("\n\n")) == 2
    )
    blob = "x" * 2000  # no space at all: cut at `size`, not one char at a time
    assert len(W.vendor_blocks(blob).split("\n\n")[0]) == W.PARAGRAPH_CHARS


def test_score_only_excerpt_yields_an_excerpt_without_scrape():
    filler = "\n".join(
        f"Unrelated page furniture line number {i} about cookies, newsletters and privacy settings "
        f"for visitors."
        for i in range(6)
    )
    text = "Bristol City 2, Sunderland 1\nFinal\nSunday Nov 16\nAshton Gate\n" + filler

    async def fetch():
        return {
            "results": [
                {"title": "Game", "url": "https://espn.example/g", "content": "Final", "text": text}
            ],
            "engine": "parallel",
        }

    http = RichHttp({"results": []})
    R = run(fire_ws().search(http, "Bristol City score", fetch))
    assert (
        http.scrapes == []
        and R.source == "vendor"
        and not R.thin
        and "Bristol City 2, Sunderland 1" in R.excerpts[0]["text"]
    )


def test_ring_failure_then_clean_empty_searx_is_no_results_not_failed():
    bad = {v: Resp(500, "x") for v in K.VENDORS}
    http = SearxHttp({"results": []}, bad=bad)
    R = run(
        wsearch().search(
            http, "bike chain", ring_fetch(http, "bike chain", bad), searx_fallback=True
        )
    )
    assert not R.failed and R.note == "no results"


def test_exa_crlf_blocks_and_response_cap():
    body = (FIX / "exa.txt").read_text()
    obj = json.loads([line for line in body.splitlines() if line.startswith("data: ")][0][6:])
    obj["result"]["content"][0]["text"] = obj["result"]["content"][0]["text"].replace("\n", "\r\n")
    assert len(K.parse_exa("data: " + json.dumps(obj))) == 3
    big = Resp(200, "x" * (K.READ_BYTES * 2))

    class H:
        def post(self, *a, **k):
            return big

    with pytest.raises(K.VendorError):
        run(K.parallel(H(), "q"))  # capped read, then not valid JSON -> failover, no memory blow-up


def test_ring_budget_is_capped():
    funcs, log = make({v: "hang" for v in K.VENDORS})
    r = K.KeylessRing("parallel,exa,keenable", 2.0, health=W.EngineHealth(600), funcs=funcs)
    import time

    t = time.monotonic()
    with pytest.raises(K.VendorError):
        run(
            r.search(
                None,
                "q",
                budget_s=30.0,
            )
        )
    assert time.monotonic() - t < K.RING_BUDGET_S + 0.5


def test_timeout_strikes_reset_on_demotion_and_clipped_timeouts_are_not_strikes():
    funcs, log = make({"parallel": "hang"})
    r, clock = ring(funcs, timeout=0.1)
    run(r.search(None, "a"))
    assert r.health.health()["down"] == []  # 1st timeout
    run(r.search(None, "b"))
    assert r.health.health()["down"] == ["parallel"]  # 2nd: demoted, streak reset
    clock.t += 601
    log.clear()
    run(r.search(None, "c"))
    assert (
        log[0] == "parallel" and r.health.health()["down"] == []
    )  # expired; one timeout does not re-demote
    # a call clipped by the remaining budget (left < vendor timeout) is not the vendor's fault
    funcs2, _ = make({"parallel": "hang"})
    r2 = K.KeylessRing("parallel", 5.0, health=W.EngineHealth(600), funcs=funcs2)
    for _ in range(3):
        with pytest.raises(K.VendorError):
            run(r2.search(None, "q", budget_s=0.4))
    assert r2.health.health()["down"] == []


def test_vendor_blocks_strip_markdown_images_and_links():
    t = (
        "[FriTmr Tomorrow[image: Partly cloudy][image: Partly cloudy] 48 °F 38 "
        "°F](meteoblue.com/en/weather?day=2)\n"
        "See ![radar map](https://x.example/r.png) and [the forecast](https://wx.example/f) for "
        "Bristol tomorrow."
    )
    out = W.vendor_blocks(t)
    assert "image:" not in out and "](" not in out and "http" not in out and "radar map" not in out
    assert (
        "FriTmr Tomorrow 48 °F 38 °F" in out and "See and the forecast for Bristol tomorrow." in out
    )

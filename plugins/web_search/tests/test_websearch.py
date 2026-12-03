"""websearch.py offline: fake SearXNG + Firecrawl (no network)."""

import asyncio
import types
from collections import Counter

from speakrail.plugin_api.testing import FakeContext, FakeTasks

W = S = None  # the plugin's websearch.py and search.py, loaded for each test by conftest.py
MS = None  # its plugin.py, which holds the tool's spec as core's session.py did

SEARX = "http://127.0.0.1:8888/search"
FIRE = "http://127.0.0.1:3002"

PAGE_A = (
    "# Best builds\n"
    "\n"
    "[Home](/) [Guides](/g) [News](/n) [About](/a) [Contact](/c)\n"
    "\n"
    "The strongest build in Assassin's Creed Shadows pairs Naoe with the kusarigama, stacking "
    "assassination damage and stealth bonuses until a single hit removes most enemies.\n"
    "\n"
    "Cookie settings and privacy policy are shown below for all visitors.\n"
    "\n"
    "For Yasuke, the best strategy is a heavy katana build with the Oni armour set, because the "
    "parry window gets wider and the counter damage scales with armour weight.\n"
)
PAGE_B = (
    "Shadows strategy guide: always scout with the eagle first, mark every guard, then use the "
    "build that matches your target, a quiet assassination build for camps and a katana build for "
    "bosses.\n"
    "\n"
    "Unrelated sidebar text about our newsletter and the weather in a faraway place, subscribe "
    "today for more content every week.\n"
)


class Resp:
    def __init__(self, status=200, body=None, delay=0.0):
        self.status, self.body, self.delay = status, body, delay

    async def __aenter__(self):
        if self.delay:
            await asyncio.sleep(self.delay)
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self.body


class FakeHttp:
    """routes: SearXNG by `engines` param, Firecrawl by url"""

    def __init__(self, searx=None, pages=None, fire_down=False, fire_delay=0.0):
        self.searx = searx or (lambda params: {"results": []})
        self.pages, self.fire_down, self.fire_delay = pages or {}, fire_down, fire_delay
        self.searx_calls, self.scrape_calls = [], []

    def get(self, url, params=None, timeout=None):
        assert url == SEARX
        self.searx_calls.append(dict(params))
        out = self.searx(params)
        if isinstance(out, Exception):
            raise out
        return Resp(200, out)

    def post(self, url, json=None, timeout=None):
        assert url == FIRE + "/v2/scrape"
        self.scrape_calls.append(json["url"])
        if self.fire_down:
            raise ConnectionError("down")
        md = self.pages.get(json["url"])
        if md is None:
            return Resp(500, {})
        return Resp(
            200, {"success": True, "data": {"markdown": md, "metadata": {}}}, delay=self.fire_delay
        )


def hits(n=4, engine="bing", base="https://{}.com/x"):
    sites = ["ign", "gamesradar", "fandom", "polygon", "gamerant"]
    return [
        {
            "title": f"Result {i}",
            "url": base.format(sites[i]),
            "content": "snippet text " * 10,
            "engine": engine,
            "engines": [engine],
        }
        for i in range(n)
    ]


def ws(**kw):
    kw.setdefault("health", W.EngineHealth(600))
    return W.WebSearch(
        SEARX,
        kw.pop("engines", "google,brave,bing"),
        firecrawl_url=kw.pop("firecrawl_url", FIRE),
        **kw,
    )


def run(c):
    return asyncio.run(c)


Q = "Assassin's Creed Shadows best build strategy"


def standard_http(**kw):
    return FakeHttp(
        searx=lambda p: {"results": hits(3)},
        pages={"https://ign.com/x": PAGE_A, "https://gamesradar.com/x": PAGE_B},
        **kw,
    )


# ---------------------------------------------------------------- paragraphs
def test_paragraph_selection_drops_nav_and_picks_relevant_tagged_by_site():
    ex, n = W.select_paragraphs(Q, [("ign.com", PAGE_A), ("gamesradar.com", PAGE_B)])
    texts = " ".join(e["text"] for e in ex)
    assert n >= 3 and {e["site"] for e in ex} == {"ign.com", "gamesradar.com"}
    assert "kusarigama" in texts and "Oni armour" in texts
    assert "Cookie" not in texts and "newsletter" not in texts and "Home" not in texts
    assert sum(len(e["text"]) + len(e["site"]) + 4 for e in ex) <= W.EXCERPT_CHARS


def test_paragraph_budget_and_per_site_cap():
    big = "\n\n".join(
        f"Shadows build number {i} is strong because the damage scaling with the kusarigama stacks "
        f"every time you strike." * 2
        for i in range(20)
    )
    ex, _ = W.select_paragraphs("Shadows kusarigama build", [("a.com", big)])
    assert len(ex) <= 2 and all(len(e["text"]) <= W.PARAGRAPH_CHARS + 3 for e in ex)


# ---------------------------------------------------------------- url rules
def test_url_skip_rules():
    bad = [
        "https://a.com/file.pdf",
        "https://www.youtube.com/watch?v=1",
        "https://youtu.be/x",
        "https://x.com/u/status/1",
        "https://m.facebook.com/p",
        "https://a.com/login",
        "https://a.com/account/settings",
        "ftp://a.com/x",
        "https://a.com/Sign-In?next=1",
    ]
    good = [
        "https://ign.com/wikis/x",
        "https://a.com/guide/best-build",
        "https://a.com/blog/login-screen-tips",
    ]
    assert not any(W.scrapable(u) for u in bad)
    assert all(W.scrapable(u) for u in good)


def test_pick_urls_one_per_site_and_forums_last():
    res = [
        {"url": u}
        for u in [
            "https://reddit.com/r/a",
            "https://ign.com/1",
            "https://ign.com/2",
            "https://a.com/x.pdf",
            "https://gamesradar.com/y",
            "https://polygon.com/z",
        ]
    ]
    assert W.pick_urls(res) == [
        "https://ign.com/1",
        "https://gamesradar.com/y",
        "https://polygon.com/z",
    ]
    assert W.pick_urls(res, 5)[-1] == "https://reddit.com/r/a"


# ---------------------------------------------------------------- freshness
def test_freshness_params():
    assert W.freshness("latest Bristol City score") == "day"
    assert W.freshness("Bristol City news") == "week"
    assert W.freshness("Shadows release date") == "month"
    assert W.freshness("how does a transformer work") is None
    h = standard_http()
    run(ws().search(h, "latest Bristol City score"))
    assert h.searx_calls[0]["time_range"] == "day"
    h = standard_http()
    run(ws().search(h, Q))
    assert "time_range" not in h.searx_calls[0]


def test_freshness_retries_without_window_when_empty():
    h = FakeHttp(searx=lambda p: {"results": [] if "time_range" in p else hits(2)})
    R = run(ws(firecrawl_url="").search(h, "Shadows release date"))
    assert (
        len(R.results) == 2
        and "time_range" in h.searx_calls[0]
        and "time_range" not in h.searx_calls[1]
        and R.time_range is None
    )


# ---------------------------------------------------------------- the full path
def test_search_reads_pages_and_returns_excerpts():
    h = standard_http()
    R = run(ws().search(h, Q))
    assert R.pages_tried == 3 and R.pages_read == 2 and not R.thin and R.research
    assert R.relevant >= 3 and any("kusarigama" in e["text"] for e in R.excerpts)
    assert sorted(h.scrape_calls) == sorted(
        ["https://ign.com/x", "https://gamesradar.com/x", "https://fandom.com/x"]
    )


def test_firecrawl_down_falls_back_to_snippets():
    h = standard_http(fire_down=True)
    R = run(ws().search(h, Q))
    assert R.pages_read == 0 and R.excerpts == [] and len(R.results) == 3 and not R.failed
    assert "snippets only" in R.note


def test_firecrawl_off_means_no_scrape():
    h = standard_http()
    R = run(ws(firecrawl_url="").search(h, Q))
    assert h.scrape_calls == [] and len(R.results) == 3


def test_hard_deadline_returns_snippets_fast():
    import time

    h = standard_http(fire_delay=5.0)
    t = time.monotonic()
    R = run(ws(deadline_s=0.2).search(h, Q))
    assert time.monotonic() - t < 1.5 and R.pages_read == 0 and len(R.results) == 3


def test_partial_pages_inside_deadline_are_kept():
    class Mixed(FakeHttp):
        def post(self, url, json=None, timeout=None):
            r = super().post(url, json=json, timeout=timeout)
            r.delay = 0.0 if "ign" in json["url"] else 5.0
            return r

    h = Mixed(
        searx=lambda p: {"results": hits(3)},
        pages={"https://ign.com/x": PAGE_A, "https://gamesradar.com/x": PAGE_B},
    )
    R = run(ws(deadline_s=0.3).search(h, Q))
    assert R.pages_read == 1 and {e["site"] for e in R.excerpts} == {"ign.com"}


def test_search_never_raises():
    class Boom(FakeHttp):
        def get(self, *a, **k):
            raise RuntimeError("boom")

    R = run(ws().search(Boom(), Q))
    assert R.failed and R.results == [] and R.thin


def test_no_results_is_thin_and_not_cached():
    h = FakeHttp()
    w = ws()
    R = run(w.search(h, Q))
    assert R.thin and not R.failed and R.note == "no results"
    n = len(h.searx_calls)
    run(w.search(h, Q))
    assert len(h.searx_calls) > n  # not cached: tried again


def test_serper_style_fetch_gets_page_reading_too():
    h = FakeHttp(pages={"https://ign.com/x": PAGE_A})

    async def fetch():
        return {
            "infoboxes": [{"content": "A summary."}],
            "results": [{"title": "T", "content": "c" * 90, "url": "https://ign.com/x"}],
        }

    R = run(ws().search(h, Q, fetch))
    assert R.summary == "A summary." and R.pages_read == 1 and h.searx_calls == []


# ---------------------------------------------------------------- cache
def test_cache_same_and_near_same_query_per_session():
    t = [0.0]
    h = standard_http()
    w = ws(clock=lambda: t[0])
    r1 = run(w.search(h, Q))
    n = len(h.searx_calls)
    r2 = run(w.search(h, "assassin's creed shadows best build strategy"))
    r3 = run(w.search(h, "Assassin's Creed Shadows best strategy build?"))
    assert (
        not r1.cached
        and r2.cached
        and r3.cached
        and len(h.searx_calls) == n
        and r2.excerpts == r1.excerpts
    )
    r4 = run(w.search(h, "Assassin's Creed Shadows release date"))
    assert not r4.cached
    t[0] = 601.0
    assert not run(w.search(h, Q)).cached  # expired
    other = ws(clock=lambda: t[0])  # another session: its own cache
    assert not run(other.search(h, Q)).cached


# ---------------------------------------------------------------- engine health
def test_engine_error_demotes_and_orders_last():
    def searx(p):
        e = p["engines"].split(",")
        return {
            "results": hits(2, engine="bing") if "bing" in e else [],
            "unresponsive_engines": [["google", "Suspended: too many requests"]]
            if "google" in e
            else [],
        }

    h = FakeHttp(searx=searx)
    w = ws(firecrawl_url="")
    R = run(w.search(h, "one"))
    assert len(R.results) == 2 and w.health()["down"] == ["google"] and not w.health()["all_down"]
    # second query: google is demoted, so the first call is bing-led and google-free
    run(w.search(h, "different query"))
    assert "google" not in h.searx_calls[-1]["engines"] and "bing" in h.searx_calls[-1]["engines"]


def test_engine_demotion_expires():
    t = [0.0]
    hl = W.EngineHealth(60, clock=lambda: t[0])
    hl.fail("google", "x")
    assert hl.order(["google", "bing"]) == (["bing"], ["google"])
    t[0] = 61
    assert hl.order(["google", "bing"]) == (["google", "bing"], [])


def test_silent_engine_needs_two_misses_and_ok_clears():
    hl = W.EngineHealth(600)
    hl.zero("brave")
    assert not hl.demoted("brave")
    hl.zero("brave")
    assert hl.demoted("brave")
    hl.ok("brave")
    assert not hl.demoted("brave")


def test_all_demoted_still_tries_them():
    h = FakeHttp(searx=lambda p: {"results": hits(1)})
    hl = W.EngineHealth(600)
    for e in ("google", "bing"):
        hl.fail(e)
    w = ws(engines="google", health=hl, firecrawl_url="")
    assert run(w.search(h, "x y z")).results and h.searx_calls[0]["engines"] == "google,bing"


def test_bing_is_appended_as_fallback():
    assert ws(engines="google,brave").engines == ["google", "brave", "bing"]
    assert ws(engines="bing,google").engines == ["bing", "google"]


# ---------------------------------------------------------------- thin / dig
def test_thin_when_pages_have_nothing_relevant():
    h = FakeHttp(
        searx=lambda p: {"results": hits(2)},
        pages={
            "https://ign.com/x": "Totally unrelated words about cooking pasta with tomatoes and "
            "basil for dinner tonight."
        },
    )
    R = run(ws().search(h, Q))
    assert R.pages_read == 1 and R.thin


def test_should_dig_rules():
    w = ws()
    fact = W.SearchResult(query="Shadows release date", results=[{}], thin=False, research=False)
    assert not w.should_dig(fact)
    assert w.should_dig(W.SearchResult(query="q", results=[{}], thin=True))
    assert w.should_dig(W.SearchResult(query="q", results=[{}], research=True))
    assert w.should_dig(
        W.SearchResult(query="q", results=[{}], thin=True, cached=True)
    )  # capped by the session, not here
    assert W.is_research("how to beat the final boss") and not W.is_research("Shadows release date")


class StubTasks(FakeTasks):
    """ctx.tasks, faked: it counts each hand-off it starts in `counters`, as core counts a dig,
    and keeps the turns one was asked for in, as core does (`turn_started`; `turn` is the call's)"""

    def __init__(self, handoff="claude_code"):
        super().__init__(handoff)
        self.counters = Counter()
        self.turn, self.turns = 0, set()

    @property
    def turn_started(self):
        return self.turn in self.turns

    @turn_started.setter
    def turn_started(self, value):  # FakeTasks sets it; the turns say it here
        pass

    async def start_handoff(self, task):
        self.turns.add(self.turn)
        tid = await super().start_handoff(task)
        self.counters["search_digs"] += 1
        return tid


SETTINGS = {"dig": True, "searxng_url": SEARX, "searxng_engines": "bing"}


def _stub(claude, thin=True, research=False):
    """what maybe_dig is given in place of the session: the plugin's state and settings, and the
    hand-off (`claude`, or none)"""
    tasks = claude if claude else StubTasks(handoff=None)
    s = types.SimpleNamespace(state={"websearch": ws()}, tasks=tasks, counters=tasks.counters)
    return s


def _turn(i, R):
    return types.SimpleNamespace(id=i, search_info=R)


def _maybe_dig(s, tr, query, out):
    """maybe_dig in turn `tr.id` of the conversation `s`"""
    s.tasks.turn = tr.id
    ctx = FakeContext(name="web_search", state=s.state, tasks=s.tasks, turn=tr.id)
    return S.maybe_dig(ctx, tr.search_info, query, out, SETTINGS)


def test_dig_once_per_question_and_only_with_handoff(monkeypatch=None):
    R = W.SearchResult(
        query=Q, results=[{"title": "t", "snippet": "s", "url": "u"}], thin=True, research=True
    )
    claude = StubTasks()
    s = _stub(claude)
    out = {"results": []}
    run(_maybe_dig(s, _turn(1, R), Q, out))
    assert (
        out["dig_deeper"]["task_id"] == "c1"
        and len(claude.started) == 1
        and s.counters["search_digs"] == 1
    )
    out2 = {}
    run(_maybe_dig(s, _turn(1, R), "another query entirely about builds", out2))  # same turn
    run(_maybe_dig(s, _turn(2, R), Q.lower(), out2))  # same question again
    assert out2 == {} and len(claude.started) == 1
    run(_maybe_dig(s, _turn(3, R), "how do I farm silver in Shadows", out2))  # a new question
    assert len(claude.started) == 2
    nohand = _stub(None)
    o = {}
    run(_maybe_dig(nohand, _turn(1, R), Q, o))
    assert o == {}


def test_no_dig_for_a_plain_fact():
    R = W.SearchResult(
        query="Shadows release date",
        results=[{"title": "t", "snippet": "s", "url": "u"}],
        thin=False,
    )
    claude = StubTasks()
    o = {}
    run(_maybe_dig(_stub(claude), _turn(1, R), "Shadows release date", o))
    assert o == {} and not claude.started


def test_payload_prefers_excerpts_and_flags_cache():
    R = W.SearchResult(query=Q, excerpts=[{"site": "ign.com", "text": "x"}], cached=True)
    tr = types.SimpleNamespace(
        search_info=R, search_results=[{"title": f"t{i}", "snippet": "s"} for i in range(5)]
    )
    out = S.payload(tr.search_info, tr.search_results)
    assert (
        len(out["results"]) == 3
        and out["excerpts"][0]["site"] == "ign.com"
        and "do not search again" in out["note"]
    )


def test_tool_description_mentions_once_and_dig_hint():
    d = MS.SEARCH_TOOL_SPEC
    assert "once" in d["description"] and "Never repeat" in d["description"]
    assert "arg_descriptions" not in d
    assert MS.SEARCH_DIG_HINT.format(tool="claude_code").endswith(" use claude_code.")


def test_footnote_markers_are_stripped():
    t = W._clean(
        "Ubisoft said it passed a million players[\\[106\\]]( and three "
        "million[\\[107\\]](https://x.org/a) in a week.[12]"
    )
    assert t == "Ubisoft said it passed a million players and three million in a week."


# ---------------------------------------------------------------- research trigger (narrow) / fresh
# never digs
def test_research_trigger_is_narrow():
    for q in (
        "Lakers vs Celtics score tonight",
        "iPhone 17 vs Pixel 10",
        "tips for sleeping",
        "Minecraft build ideas",
        "best restaurants near me recommend",
        "explain the new patch",
        "compare these two",
    ):
        assert not W.is_research(q), q
    for q in (
        "how do I replace a bike chain",
        "how to beat the final boss",
        "step by step sourdough",
        "Shadows guide",
        "pros and cons of solar",
        "difference between ssd and hdd",
        "research heat pumps in depth",
    ):
        assert W.is_research(q), q
    assert not W.is_research("how do I watch the game tonight")  # fresh: never research


def test_fresh_query_never_digs_even_when_thin():
    w = ws()
    for q in ("Lakers score tonight", "weather today", "latest Bristol City news"):
        assert not w.should_dig(W.SearchResult(query=q, results=[{}], thin=True, research=True)), q
    assert w.should_dig(
        W.SearchResult(query="best pasta shape for carbonara", results=[{}], thin=True)
    )


# ---------------------------------------------------------------- one total budget; a hanging
# upstream
def _hang_unless_bing(delay=30.0):
    class H(FakeHttp):
        def get(self, url, params=None, timeout=None):
            self.searx_calls.append(dict(params))
            if params["engines"] != "bing":
                return Resp(200, {"results": hits(3)}, delay=delay)
            return Resp(200, {"results": hits(3)})

    return H(pages={})


def test_hanging_upstream_demotes_and_bing_alone_answers_inside_the_budget():
    import time

    h, w = _hang_unless_bing(), ws(timeout_s=0.5, budget_s=2.0, firecrawl_url="")
    t = time.monotonic()
    R = run(w.search(h, "Shadows release date"))
    dt = time.monotonic() - t
    assert dt < 2.0 and R.results and not R.failed and R.engines == ["bing"]
    assert [c["engines"] for c in h.searx_calls] == ["google,brave,bing", "bing"]
    assert (
        w.health_.demoted("google") and w.health_.demoted("brave") and not w.health_.demoted("bing")
    )
    h2 = _hang_unless_bing()
    R2 = run(w.search(h2, "another thing entirely"))  # next search: demoted ones come last
    assert h2.searx_calls[0]["engines"] == "bing" and R2.results


def test_total_budget_caps_everything_and_a_timeout_is_search_failed_not_no_results():
    import time

    class AllHang(FakeHttp):
        def get(self, url, params=None, timeout=None):
            self.searx_calls.append(dict(params))
            return Resp(200, {"results": []}, delay=30.0)

    h, w = AllHang(), ws(timeout_s=0.6, budget_s=1.0, firecrawl_url="")
    t = time.monotonic()
    R = run(w.search(h, "latest Shadows news"))
    dt = time.monotonic() - t  # window pass + no-window pass
    assert dt < 1.3 and R.failed and R.note == "search failed" and R.results == []


def test_page_read_gets_only_what_is_left_of_the_budget():
    import time

    h = standard_http(fire_delay=5.0)
    w = ws(deadline_s=2.5, budget_s=0.8)
    t = time.monotonic()
    R = run(w.search(h, Q))
    dt = time.monotonic() - t
    assert dt < 1.2 and R.results and R.pages_read == 0


def test_web_search_description_covers_howto_repairs_parts():
    d = MS.SEARCH_TOOL_SPEC["description"]
    assert all(w in d for w in ("how-to", "repairs", "parts"))

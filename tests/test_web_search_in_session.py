"""Web search inside a real session, with the web_search plugin enabled as an owner enables it:
the tests that drove core's own web search (cascade._web_search, session._run_tool) before the
move, their names and assertions kept, and main's payloads for two searches in one turn, pinned.
Core's own session, the plugin as it is in the repository; SearXNG, Firecrawl and Serper are fake
clients, and nothing leaves the machine."""

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

import pytest
from speakrail import config, plugins
from speakrail.harness import cascade, handoffs
from speakrail.harness import protocol as P
from speakrail.harness import session as MS
from speakrail.harness.cascade import Cfg, Turn

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = f"{plugins.NAMESPACE}.web_search"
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
Q = "Assassin's Creed Shadows best build strategy"
# The keyless vendors' endpoints (keyless.py): FakeHttp refuses them, so SearXNG answers, as it
# did when it was a backend of its own (before plan 3c-b made it only the last fallback).
KEYLESS_VENDORS = (
    "https://search.parallel.ai/mcp",
    "https://mcp.exa.ai/mcp",
    "https://api.keenable.ai/v1/search/public",
)

# A hand-off for the session to have (the agent slot); its runs are the test's own record.
AGENT = """
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Agent:
    tool = "claude_code"
    spec = {"description": "Hand a task off.", "args": {"task": "string", "context": "string"}}
    fact = "You can hand tasks off."
    limit_s = 60

    async def run(self, job):
        return {"answer": "done"}

    def forget(self, key):
        pass


@plugin.provides("agent")
def agent(ctx):
    return Agent()
"""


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
        self.searx_calls, self.scrape_calls, self.vendor_calls = [], [], []

    def get(self, url, params=None, timeout=None):
        assert url == SEARX
        self.searx_calls.append(dict(params))
        out = self.searx(params)
        if isinstance(out, Exception):
            raise out
        return Resp(200, out)

    def post(self, url, json=None, timeout=None, headers=None):
        if url in KEYLESS_VENDORS:  # none answers here: the search falls back to SearXNG
            self.vendor_calls.append(url)
            raise ConnectionError("no keyless vendor here")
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


def run(c):
    return asyncio.run(c)


def standard_http(**kw):
    return FakeHttp(
        searx=lambda p: {"results": hits(3)},
        pages={"https://ign.com/x": PAGE_A, "https://gamesradar.com/x": PAGE_B},
        **kw,
    )


class _Hub:
    engine = "breeze"
    worker = types.SimpleNamespace(
        stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}, device="fake"
    )

    def new_utt(self, s):
        return 1

    def idle(self):
        return True


class _Http(FakeHttp):
    """FakeHttp plus the Serper endpoint"""

    def __init__(self, *a, serper=None, **k):
        super().__init__(*a, **k)
        self.serper = serper

    def post(self, url, json=None, timeout=None, headers=None):
        if url == "https://google.serper.dev/search":
            return Resp(200, self.serper)
        return super().post(url, json=json, timeout=timeout)


class StubTasks:
    def __init__(self):
        self.started = []

    def start(self, task, ctx="", conv=""):
        self.started.append(task)
        return f"c{len(self.started)}"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """a temp home, the plugins loaded from a copy of the repository's; afterwards, none"""
    path = tmp_path / "home"
    path.mkdir()
    changed = dataclasses.replace(
        config.CFG, home=str(path), plugin_data_dir=str(path / "plugin_data")
    )
    for module in (config, MS, cascade):
        monkeypatch.setattr(module, "CFG", changed)
    monkeypatch.setattr(handoffs, "_registry", None)
    for key in ("SERPER_API_KEY", "BRAVE_API_KEY"):  # empty is unset; real_session may set one
        monkeypatch.setenv(key, "")
    made, init = [], MS.MicroSession.__init__

    def recorded(self, *a, **k):
        init(self, *a, **k)
        made.append(self)

    monkeypatch.setattr(MS.MicroSession, "__init__", recorded)
    yield path
    for s in made:  # closed, so none leaves its subscription to later tests (review T5 m9)
        s.http = types.SimpleNamespace(close=_closed)
        asyncio.run(s.close())
    plugins.activate(plugins.Registry())
    for name in [n for n in sys.modules if n.split(".")[0] == plugins.NAMESPACE]:
        del sys.modules[name]


async def _closed():
    pass


def enable(backend="keyless", agent=False, agent_tool="claude_code", **settings):
    """the web_search plugin enabled with `backend` and `settings` (and the agent stub, which
    fills the hand-off, when `agent`), as the active registry; engine health starts empty"""
    root = Path(tempfile.mkdtemp(prefix="ws_plugins_"))
    shutil.copytree(
        ROOT / "plugins" / "web_search",
        root / "web_search",
        ignore=shutil.ignore_patterns("tests", "__pycache__"),
    )
    # dig is on here: these tests drive the dig deeper; its default is off
    table = {"enabled": True, "backend": backend, "searxng_url": SEARX, "searxng_engines": "bing"}
    table["dig"] = True
    tables = {"web_search": table | {"timeout_s": 2.0} | settings}
    if agent:
        (root / "agent_stub").mkdir()
        (root / "agent_stub" / "plugin.toml").write_text(
            'name = "agent_stub"\ndescription = "d"\nversion = "1"\ncontacts = []\n'
            "hosted_model = false\nsecrets = []\npython_requires = []\n[config]\n",
            encoding="utf-8",
        )
        code = AGENT.replace('tool = "claude_code"', f"tool = {agent_tool!r}")
        (root / "agent_stub" / "plugin.py").write_text(code, encoding="utf-8")
        tables["agent_stub"] = {"enabled": True}
    registry = plugins.load([root], tables, reserved_tools=set(), context=plugins.app_context)
    assert all(s.state == "on" for s in registry.statuses), registry.statuses
    plugins.activate(registry)
    health = sys.modules[f"{PACKAGE}.websearch"].SHARED_HEALTH
    health.until.clear()
    health.info.clear()
    return registry


def real_session(http, backend="keyless", claude=True):
    if (
        backend == "serper"
    ):  # a paid backend runs only with its key (invented; the fixture unsets it)
        os.environ["SERPER_API_KEY"] = "an-invented-key"
    enable(backend)
    s = MS.MicroSession(
        Cfg(search="on"),
        _Hub(),
        lambda o: None,
        log_dir=tempfile.mkdtemp(prefix="ws_test_"),
        mcfg=MS.MicroCfg(url="http://127.0.0.1:1/v1/completions", bias={}),
    )
    s.http = http
    s.claude = StubTasks() if claude else None
    if claude:
        s._start_handoff = s.claude.start  # the hand-off start, faked
        # the session has the hand-off (s.claude: the test's own record)
        s.handoff_runners["claude_code"] = s.claude
        s.handoff_tool = "claude_code"
    return s


def reply(held, tid=7):
    return MS.Reply("speak", 1, Turn(tid), held=held)


def plugin_module(part):
    return sys.modules[f"{PACKAGE}.{part}"]


def state(s):
    """the web_search plugin's state in the session's conversation"""
    return s.plugin_conversation.state("web_search")


def dug(s):
    """the digs started in the session: the turns (core's, upstream's `_dug["turns"]`) and the
    questions (the plugin's, in the session's conversation)"""
    return {"turns": s._lead_dig_turns, "keys": state(s).get("dug_keys", [])}


def web_search_text(s, tr, query):
    """the plugin's search as core's cascade._web_search was, in the session's conversation:
    it fills `tr` and returns the text summary"""
    loaded = plugins.current().loaded()[0]
    app = plugins.app_context(loaded)  # its data folder (the paid cap's counter) and its log
    ctx = types.SimpleNamespace(
        http=s.http,
        config=loaded.config,
        secret=config.secret,
        state=state(s),
        data_dir=app.data_dir,
        log=app.log,
    )
    return plugin_module("search").web_search(ctx, tr, query)


def test_real_web_search_fills_results_and_returns_payload():
    s = real_session(standard_http())
    R = reply(False)
    out = run(s._run_tool(R, "web_search", {"query": "Shadows Naoe Yasuke kusarigama armour"}))
    tr = R.turn
    assert (
        tr.search_n == 3
        and len(tr.search_results) == 3
        and {"title", "snippet", "url"} <= set(tr.search_results[0])
    )
    assert out["excerpts"] and len(out["results"]) == 3 and s.counters["searches"] == 1
    assert (
        "dig_deeper" not in out and not s.claude.started
    )  # a plain fact question, pages were relevant


def test_real_web_search_failed_path():
    class Down(FakeHttp):
        def get(self, *a, **k):
            raise ConnectionError("down")

    s = real_session(Down())
    R = reply(False)
    out = run(s._run_tool(R, "web_search", {"query": "Shadows release date"}))
    assert (
        R.turn.search_n == -1 and R.turn.search_results == [] and s.counters["search_failed"] == 1
    )
    dig = MAINS_TWO_SEARCHES["outs"][0]["dig_deeper"]  # failed = thin: the hand-off covers it
    assert out == {"results": [], "note": "search failed", "dig_deeper": dig}
    assert asyncio.run(web_search_text(s, Turn(8), "x y")).startswith("Search failed")


def test_real_serper_fetch_branch():
    serper = {
        "answerBox": {"answer": "Released March 20, 2025."},
        "organic": [
            {"title": f"T{i}", "snippet": "s" * 90, "link": f"https://site{i}.com/a"}
            for i in range(3)
        ],
    }
    http = _Http(serper=serper, pages={"https://site0.com/a": PAGE_A})
    s = real_session(http, backend="serper")
    tr = Turn(3)
    text = run(web_search_text(s, tr, Q))
    assert (
        text.startswith("Summary: Released March 20, 2025.")
        and tr.search_n == 3
        and http.searx_calls == []
    )
    assert tr.search_info.pages_read == 1 and tr.search_info.excerpts


def test_discarded_speculative_reply_starts_no_dig_and_blocks_nothing():
    async def go():
        s = real_session(FakeHttp(searx=lambda p: {"results": hits(2)}))  # thin: no pages
        spec = reply(True, tid=-1)
        t = asyncio.ensure_future(s._run_tool(spec, "web_search", {"query": Q}))
        await asyncio.sleep(0.15)
        assert not s.claude.started  # held: waiting for adoption
        t.cancel()  # the speculation is discarded
        with contextlib.suppress(asyncio.CancelledError):
            await t
        assert not s.claude.started and dug(s) == {"turns": set(), "keys": []}
        for _ in range(10):  # the plugin's call, cancelled, unwinds as its own task (bounded.py)
            await asyncio.sleep(0)
        real = reply(False, tid=2)  # the real turn asks the same thing (cached search)
        out = await s._run_tool(real, "web_search", {"query": Q})
        return s, out

    s, out = run(go())
    assert s.claude.started == MAINS_TWO_SEARCHES["started"]  # one dig, for Q
    assert out["dig_deeper"]["task_id"] == "c1" and "do not search again" in out["note"]


def test_adopted_speculative_reply_starts_exactly_one_dig():
    async def go():
        s = real_session(FakeHttp(searx=lambda p: {"results": hits(2)}))
        R = reply(True)
        t = asyncio.ensure_future(s._run_tool(R, "web_search", {"query": Q}))
        await asyncio.sleep(0.15)
        assert not s.claude.started
        R.held = False  # adopted
        out = await t
        out2 = await s._run_tool(
            R, "web_search", {"query": "assassins creed shadows build strategy best"}
        )  # same question, same turn
        return s, out, out2

    s, out, out2 = run(go())
    assert (
        len(s.claude.started) == 1
        and out["dig_deeper"]["task_id"] == "c1"
        and "dig_deeper" not in out2
    )
    assert s.counters["search_digs"] == 1


# Two research questions far enough apart that the per-question rule never stops a dig.
Q3 = "how do I descale a kettle with vinegar"
WAIT_S = 5.0  # how long a test waits for what must happen


async def adopted_while_its_dig_waits(s, R, query, tid):
    """`query` searched by the speculative reply `R` while it is held, which is then adopted into
    turn `tid` (the dig it owes cannot start before); the payload"""
    before = len(s.http.searx_calls)
    call = asyncio.ensure_future(s._run_tool(R, "web_search", {"query": query}))
    deadline = asyncio.get_running_loop().time() + WAIT_S
    while len(s.http.searx_calls) == before:
        assert asyncio.get_running_loop().time() < deadline, "the search never ran"
        await asyncio.sleep(0.01)
    assert R.held and not call.done()  # the dig waits for the adoption
    adopt(R, tid)
    return await call


def test_each_adopted_speculative_reply_digs_in_its_own_turn():
    """the dig is once per real turn: a later speculative reply, adopted into a new turn, digs
    again. Main recorded the scratch turn (-1), so after one speculative dig no later speculative
    reply dug (3c-b Task 6 review I1)"""

    async def go():
        s = real_session(FakeHttp(searx=lambda p: {"results": hits(2)}))  # thin: a dig is owed
        first = MS.Reply("speak", 1, Turn(-1), held=True)
        a = await adopted_while_its_dig_waits(s, first, Q, 5)
        second = MS.Reply("speak", 1, Turn(-1), held=True)
        b = await adopted_while_its_dig_waits(s, second, Q3, 6)
        return s, a, b

    s, a, b = run(go())
    assert (a["dig_deeper"]["task_id"], b["dig_deeper"]["task_id"]) == ("c1", "c2")
    assert len(s.claude.started) == 2 and s.counters["search_digs"] == 2
    assert s._lead_dig_turns == {5, 6}


def test_an_adopted_reply_digs_once_in_its_turn():
    """an adopted speculative reply that searches again in its turn does not dig again. Main
    recorded the scratch turn (-1), so the second search, on the real turn, dug a second time
    (3c-b Task 6 review I1)"""

    async def go():
        s = real_session(FakeHttp(searx=lambda p: {"results": hits(2)}))  # thin: a dig is owed
        R = MS.Reply("speak", 1, Turn(-1), held=True)
        a = await adopted_while_its_dig_waits(s, R, Q, 5)
        b = await s._run_tool(R, "web_search", {"query": Q3})  # the same turn, a new question
        return s, a, b

    s, a, b = run(go())
    assert a["dig_deeper"]["task_id"] == "c1" and "dig_deeper" not in b
    assert len(s.claude.started) == 1 and s.counters["search_digs"] == 1
    assert s._lead_dig_turns == {5}


def test_a_refused_dig_still_uses_up_the_turn():
    """a dig whose start is refused still counts as the turn's, as main's did (it recorded the
    turn before the start): a second research question in the same turn asks for none
    (3c-b Task 6 review m4)"""
    from speakrail.plugins.tasks import RegistryStopped

    s = real_session(FakeHttp(searx=lambda p: {"results": hits(2)}))  # thin: a dig is owed
    asked = []

    def refused(task, ctx="", conv=""):
        asked.append(task)
        raise RegistryStopped

    s._start_handoff = refused
    R = reply(False)
    a = run(s._run_tool(R, "web_search", {"query": Q}))
    b = run(s._run_tool(R, "web_search", {"query": Q3}))
    assert "dig_deeper" not in a and "dig_deeper" not in b
    assert len(asked) == 1 and s._lead_dig_turns == {7} and s.counters["search_digs"] == 0


def test_no_dig_without_the_handoff_in_the_real_session():
    s = real_session(FakeHttp(searx=lambda p: {"results": hits(2)}), claude=False)
    out = run(s._run_tool(reply(False), "web_search", {"query": Q}))
    assert "dig_deeper" not in out and out["results"]


# ---------------------------------------------------------------- the hand-off is the session's
def test_untrusted_session_searches_but_never_digs(blocks):
    """a page without the access key may search, but its search never starts a hand-off: core's
    ctx.tasks says there is none (and the tool's description offers no dig)"""
    enable(agent=True)
    for trusted in (True, False):
        s = MS.MicroSession(
            Cfg(search="on"),
            _Hub(),
            lambda o: None,
            log_dir=tempfile.mkdtemp(prefix="ws_test_"),
            mcfg=MS.MicroCfg(url="http://127.0.0.1:1/v1/completions", bias={}, trusted=trusted),
        )
        s.http = FakeHttp(searx=lambda p: {"results": hits(2)})  # thin: a dig is owed
        s.claude = StubTasks()
        s._start_handoff = s.claude.start  # the hand-off start, faked
        out = run(s._run_tool(reply(False), "web_search", {"query": Q}))
        assert out["results"] and s.counters["searches"] == 1
        assert ("dig_deeper" in out, len(s.claude.started)) == (
            (True, 1) if trusted else (False, 0)
        )
        block = blocks[-1]
        description = next(d for d in block if d["function"]["name"] == "web_search")["function"]
        assert ("use claude_code" in description["description"]) is trusted


# ---------------------------------------------------------------- main's payloads, pinned
# What main's session (14dafb1) returned for these searches, printed there by running each search
# through MicroSession._run_tool with the same fakes and copied to tests/fixtures/: each tool result
# in order, the turn's search fields after both, the hand-offs started and the counters. Key order
# counts (JSON keeps it).
FIXTURES = ROOT / "tests" / "fixtures"


def pinned(name):
    return json.loads((FIXTURES / f"web_search_mains_{name}.json").read_text(encoding="utf-8"))


MAINS_TWO_SEARCHES = pinned("two_searches")
MAINS_SECOND_FAILS = pinned("second_fails")
MAINS_SAME_TWICE = pinned("same_twice")


def two_searches(queries, answers, pages, handoff=True):
    """`queries` searched in one turn of a real session over SearXNG answering `answers` (query
    -> hits, or an exception) and Firecrawl serving `pages`: what main's probe recorded"""

    class Http(FakeHttp):
        def get(self, url, params=None, timeout=None, headers=None):
            out = answers.get(params["q"], [])
            if isinstance(out, Exception):
                raise out
            return Resp(200, {"results": out})

    s = real_session(Http(pages=pages), claude=handoff)
    R = MS.Reply("speak", 1, Turn(7), held=False)
    outs = [run(s._run_tool(R, "web_search", {"query": q})) for q in queries]
    tr = R.turn
    return {
        "outs": outs,
        "turn": {
            "search_query": tr.search_query,
            "search_n": tr.search_n,
            "search_results": tr.search_results,
        },
        "started": s.claude.started if handoff else [],
        "counters": {
            k: s.counters[k] for k in ("searches", "search_failed", "search_cached", "search_digs")
        },
    }


def main_hits(n, tag):
    sites = ["ign", "gamesradar", "fandom", "polygon", "gamerant"]
    return [
        {
            "title": f"{tag} result {i}",
            "url": f"https://{sites[i]}.com/{tag}",
            "content": f"{tag} snippet text " * 8,
            "engine": "bing",
            "engines": ["bing"],
        }
        for i in range(n)
    ]


MAIN_PAGE = (
    "# Best builds\n\nNavigation | Home | Guides\n\n"
    "The best Naoe build for Assassin's Creed Shadows pairs the kusarigama with light armour, "
    "so the strategy is to scout, mark guards and strike from cover before the alarm.\n\n"
    "Yasuke builds favour heavy armour and the long bow; the strategy is open combat."
)
Q2 = "Shadows release date"


@pytest.mark.parametrize(
    "case,second,handoff",
    [
        ("two_searches", Q2, True),
        ("second_fails", Q2, True),
        ("same_twice", Q, False),
    ],
)
def test_two_searches_in_one_turn_give_mains_payloads(case, second, handoff):
    """the second search of a turn answers with the turn's results so far, as main's session did
    (3c-b Task 3 review M2): every payload, byte for byte, with its key order"""
    answers = {Q: main_hits(3, "build"), Q2: main_hits(2, "date")}
    if case == "second_fails":
        answers[Q2] = ConnectionError("down")
    got = two_searches([Q, second], answers, {"https://ign.com/build": MAIN_PAGE}, handoff)
    want = {
        "two_searches": MAINS_TWO_SEARCHES,
        "second_fails": MAINS_SECOND_FAILS,
        "same_twice": MAINS_SAME_TWICE,
    }[case]
    assert repr(got) == repr(want)


@pytest.fixture
def blocks(monkeypatch):
    """every tool block a session started with, in order"""
    seen = []
    start = P.Context.start

    def started(self, system, tools):
        seen.append(tools)
        return start(self, system, tools)

    monkeypatch.setattr(P.Context, "start", started)
    return seen


# ---------------------------------------------------------------- an install from before the move
OLD_VARIABLES = [
    "SEARCH",
    "SEARXNG_URL",
    "SPEAKRAIL_SEARCH_ENGINES",
    "SPEAKRAIL_FIRECRAWL_URL",
    "SPEAKRAIL_FIRECRAWL_DEADLINE_S",
    "SPEAKRAIL_SEARCH_BUDGET_S",
    "SPEAKRAIL_SEARCH_DEMOTE_MIN",
    "SPEAKRAIL_KEYLESS_VENDORS",
    "SPEAKRAIL_KEYLESS_TIMEOUT_S",
    "SPEAKRAIL_SEARCH_DIG",
]


def test_old_search_variables_named_and_search_absent_until_enabled(monkeypatch, blocks, home):
    """all ten old variables set (each to a value no text here holds), the plugin not enabled:
    the start-up notice names each with its replacement and holds no value, and the session
    declares no web search and says nothing of one"""
    sentinels = {name: f"zq-sentinel-{n}-zq" for n, name in enumerate(OLD_VARIABLES)}
    for name, value in sentinels.items():
        monkeypatch.setenv(name, value)
    line = config.moved_variables_notice()
    assert [
        name for name in OLD_VARIABLES if f"{name} (now [plugins.web_search] " not in line
    ] == []
    assert [value for value in sentinels.values() if value in line] == []
    plugins.activate(plugins.Registry())
    s = MS.MicroSession(
        Cfg(search="on"),
        _Hub(),
        lambda o: None,
        log_dir=tempfile.mkdtemp(prefix="ws_test_"),
        mcfg=MS.MicroCfg(url="http://127.0.0.1:1/v1/completions", bias={}),
    )
    assert "web_search" not in [d["function"]["name"] for d in blocks[-1]]
    assert "search the web" not in s.system.lower()
    out = run(s._run_tool(reply(False), "web_search", {"query": Q}))
    assert out == {"status": "unavailable"} and s.counters["searches"] == 0


def test_the_dig_hint_names_the_providers_tool():
    """moved from tests/test_plugins_session.py (3c-b Task 5): the agent provider's tool is the one
    the web_search plugin's dig hint names"""
    enable(agent=True, agent_tool="helper_agent")

    async def look():
        s = MS.MicroSession(
            Cfg(search="on"),
            _Hub(),
            lambda o: None,
            log_dir=tempfile.mkdtemp(prefix="ws_test_"),
            mcfg=MS.MicroCfg(url="http://127.0.0.1:1/v1/completions", bias={}, trusted=True),
        )
        try:
            return next(d for d in s.decls if d["function"]["name"] == "web_search")
        finally:
            await s.close()
            await handoffs.stop_task_registry()

    description = run(look())["function"]["description"]
    assert description.endswith(" To dig deeper on request, use helper_agent.")
    assert "claude_code" not in description


# What the start-up notice says, once, when SearXNG alone was chosen before (plan 3c-b, open
# question 3): it is only the last fallback now, so the keyless vendors are asked first.
SEARXNG_NOW = (
    "web search: SearXNG is now only the last fallback, so searches go to Parallel, Exa and "
    "Keenable first"
)


def searxng_chosen(how, monkeypatch, home):
    """SearXNG alone chosen the old way `how`, with a sentinel URL beside it"""
    monkeypatch.setenv("SEARXNG_URL", "zq-sentinel-url-zq")
    if how == "variable":
        monkeypatch.setenv("SEARCH", "searxng")
    elif how == "config-file":
        path = home / "old.json"
        path.write_text('{"search": "searxng"}', encoding="utf-8")
        monkeypatch.setenv("SPEAKRAIL_CONFIG", str(path))
    elif how == "nova-toml":
        (home / "nova.toml").write_text(
            '[plugins.web_search]\nenabled = true\nbackend = "searxng"\n', encoding="utf-8"
        )


@pytest.mark.parametrize("how", ["variable", "config-file", "nova-toml"])
def test_an_old_searxng_choice_is_named_once_without_values(monkeypatch, home, how):
    searxng_chosen(how, monkeypatch, home)
    line = config.moved_variables_notice()
    assert line.count(SEARXNG_NOW) == 1
    assert "zq-sentinel" not in line and '"searxng"' not in line and "=searxng" not in line


def test_every_old_searxng_choice_at_once_is_still_said_once(monkeypatch, home):
    for how in ("variable", "config-file", "nova-toml"):
        searxng_chosen(how, monkeypatch, home)
    assert config.moved_variables_notice(old_searxng_flag=True).count(SEARXNG_NOW) == 1


@pytest.mark.parametrize("value", ["keyless", "serper", "off"])
def test_no_searxng_sentence_for_another_old_choice(monkeypatch, home, value):
    monkeypatch.setenv("SEARCH", value)
    (home / "nova.toml").write_text('[plugins.web_search]\nbackend = "keyless"\n')
    assert SEARXNG_NOW not in config.moved_variables_notice()


@pytest.mark.parametrize("flag", [["--search", "searxng"], ["--search", "keyless"], []])
def test_the_server_says_it_for_search_searxng_only(monkeypatch, home, flag):
    sys.path.insert(0, str(ROOT / "nova_core" / "tests"))
    from handoff_fakes import server_args
    from speakrail.harness import server

    server_args(monkeypatch, *flag)
    said = "\n".join(server.startup_notices())
    assert said.count(SEARXNG_NOW) == (1 if "searxng" in flag else 0)


# ---------------------------------------------------------------- speculative replies (review T5
# C1)
# What main's session (14dafb1) answered, from the probe in a copy of it: each reply's own turn
# (a fresh scratch while held, the real one once adopted) holds its searches' results.
MAINS_SPECULATIVE = pinned("speculative")

# Main's adoption of a speculation (session.py): the scratch turn's fields go to the real turn.
ADOPTED = (
    "t_llm_sent",
    "t_first_token",
    "t_llm_done",
    "t_tts_in",
    "t_first_pcm",
    "n_tokens",
    "reply",
    "search_query",
    "t_search_sent",
    "t_search_done",
    "search_n",
    "search_results",
)


def adopt(R, tid):
    tr = Turn(tid)
    for k in ADOPTED:
        setattr(tr, k, getattr(R.turn, k))
    R.turn = tr
    R.held = False


def turn_of(R):
    tr = R.turn
    return {
        "search_query": tr.search_query,
        "search_n": tr.search_n,
        "search_results": tr.search_results,
    }


def speculative(case):
    """`case` in a real session over SearXNG: two speculative replies in a row (the second a new
    question, or the retry of a discarded one, with or without pages read: without, the payload
    shows every result), or one reply adopted between its two searches"""

    class Http(FakeHttp):
        def get(self, url, params=None, timeout=None, headers=None):
            found = {Q: main_hits(3, "build"), Q2: main_hits(2, "date")}
            return Resp(200, {"results": found.get(params["q"], [])})

    pages = {} if case.endswith("no_pages") else {"https://ign.com/build": MAIN_PAGE}
    s = real_session(Http(pages=pages), claude=False)
    Ra = MS.Reply("speak", 1, Turn(-1), held=True)
    a = run(s._run_tool(Ra, "web_search", {"query": Q}))
    if case == "after_adoption":
        adopt(Ra, 5)
        Rb = Ra
    else:  # the first is discarded (or answered); the next speculative reply has a new scratch turn
        Rb = MS.Reply("speak", 1, Turn(-1), held=True)
    retry = case.startswith("discard_and_retry")
    b = run(s._run_tool(Rb, "web_search", {"query": Q if retry else Q2}))
    return {"outs": [a, b], "turn": turn_of(Rb)}


@pytest.mark.parametrize("case", list(MAINS_SPECULATIVE))
def test_speculative_replies_give_mains_payloads(case):
    """each reply's payload is built from its own turn's results only, as main's: never an
    earlier speculative reply's, and once adopted, the turn's so far (review T5 C1)"""
    assert repr(speculative(case)) == repr(MAINS_SPECULATIVE[case])


# ---------------------------------------------------------------- what is said (review T5 m3, m4)
SENTINEL_QUERY = "how do I fix the zq sentinel widget zq"


def test_no_key_or_query_in_the_plugins_log_events_or_notice(caplog):
    """one Serper search that digs, with an invented key: the key is in no log line, event or
    start-up notice, and the query in no line of the plugin's own log (review T5 m3)"""
    serper = {"organic": [{"title": "T", "snippet": "s" * 90, "link": "https://site0.com/a"}]}
    s = real_session(_Http(serper=serper), backend="serper")
    key = os.environ["SERPER_API_KEY"]
    sent = []
    s.send = sent.append
    with caplog.at_level(logging.DEBUG):
        out = run(s._run_tool(reply(False), "web_search", {"query": SENTINEL_QUERY}))
        notice = config.moved_variables_notice()
    assert out["dig_deeper"]["task_id"] == "c1"  # the search ran and dug
    assert key not in caplog.text and key not in json.dumps(sent, default=str) and key not in notice
    plugin_lines = [r.getMessage() for r in caplog.records if r.name.startswith(PACKAGE)]
    assert plugin_lines and not [m for m in plugin_lines if "sentinel" in m]


@pytest.mark.parametrize(
    "value,named", [("keyless", 1), ("serper", 1), ("on", 0), ("off", 0), (None, 0)]
)
def test_the_server_names_a_search_backend_flag_once(monkeypatch, home, value, named):
    """--search <a backend name> still starts the server, meaning on: the start-up notice names
    the flag once, without its value; --search on or off is not named (review T5 m4)"""
    sys.path.insert(0, str(ROOT / "nova_core" / "tests"))
    from handoff_fakes import server_args
    from speakrail.config_moves import SEARCH_BACKEND_FLAG
    from speakrail.harness import server

    server_args(monkeypatch, *(["--search", value] if value else []))
    said = "\n".join(server.startup_notices())
    assert said.count(SEARCH_BACKEND_FLAG) == named and "--search off" not in said
    assert server.search_for({}) == ("off" if value == "off" else "on")


@pytest.mark.parametrize("value", ["off", "keyless"])
def test_the_search_row_fits_search_off_too(monkeypatch, home, value):
    """SEARCH=off moves to enabled = false: the notice names where SEARCH went without saying
    enabled = true, and without the value (review T5 m11)"""
    monkeypatch.setenv("SEARCH", value)
    line = config.moved_variables_notice()
    assert "SEARCH (now [plugins.web_search] enabled and backend)" in line
    assert "enabled = true, and backend" not in line and f"={value}" not in line

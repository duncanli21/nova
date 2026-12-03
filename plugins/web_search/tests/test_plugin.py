"""The web_search plugin as core sees it: its tool's results, byte for byte as main's session
gave them, its spec and lead fact, and what it records with ctx.found. Fake clients serve the
recorded vendor answers (tests/fixtures/keyless); nothing leaves the machine."""

import asyncio
import json
from pathlib import Path

import pytest
from speakrail.plugin_api import SpecContext
from speakrail.plugin_api.testing import FakeContext, FakeTasks, call_tool

K = S = None  # the plugin's keyless.py and search.py (set by conftest.py)
MS = None  # its plugin.py

FOLDER = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures" / "keyless"
SEARX = "http://127.0.0.1:8888/search"
FIRE = "http://127.0.0.1:3002"
QUERY = "how do I replace a bike chain"

# What main's session (14dafb1) returned for QUERY with SEARCH=keyless, one vendor at a time
# answering from the recorded fixture and no Firecrawl: printed there by running the search through
# MicroSession._run_tool, copied here. Key order counts. MAINS_KEYLESS_KEPT: the turn's results.
MAINS_KEYLESS = {
    "parallel": {
        "results": [
            {
                "title": "How to replace a bicycle chain in 15 minutes | Cyclist",
                "snippet": "#### How to clean your bike chain and drivetrain in 5 "
                "minutes gwp-winterbikes-0550 #### Rapha Festive 500: "
                "Christmas cycling challenge now live on Strava "
                "bike_chain #### A buyer's guide to bike chains",
            },
            {
                "title": "How to Replace a Bike Chain at Home: Step-by-Step Guide",
                "snippet": "How to fix or replace your bike chain Cutting a new "
                "bike chain to the correct length for installation and "
                "removing a damaged link for an on-trail chain repair "
                "are essentially the same job. Make life e",
            },
            {
                "title": "How to replace a bike chain: a simple guide to fitting a "
                "new bicycle chain",
                "snippet": "You can slow down drivetrain wear by staying on top of "
                "maintenance, such as cleaning your chain regularly and "
                "checking it for wear using a chain-checker. If you "
                "allow the chain to wear out past its li",
            },
        ],
        "excerpts": [
            {
                "site": "cyclist.co.uk",
                "text": "How to replace a bike chain in eight steps 1. Remove the old chain",
            },
            {
                "site": "bikeradar.com",
                "text": "Piece of broken spoke or zip tie (optional) A new chain "
                "Chain lubricant (not essential) ... How to replace a "
                "bicycle chain",
            },
            {
                "site": "bicycling.com",
                "text": "To start, you’ll need to pick up the right size chain for your bike.",
            },
            {
                "site": "bikeradar.com",
                "text": "In this guide, we'll take you through the process of "
                "replacing a chain. The steps below are relevant to road "
                "bike and mountain bike groupsets and any differences in "
                "procedure between the different platforms are highlighted "
                "below.",
            },
            {
                "site": "bicycling.com",
                "text": "Cutting a new bike chain to the correct length for "
                "installation and removing a damaged link for an on-trail "
                "chain repair are essentially the same job. Make life "
                "easier by using a full-size tool at home, and save the "
                "compact tool for midride fixes.",
            },
        ],
    },
    "exa": {
        "results": [
            {
                "title": "How to Replace or Repair a Bike Chain | REI Expert Advice",
                "snippet": "## How to Remove a Bike Chain To remove the chain from the "
                "bike, you need to disconnect the chain, which is also called "
                "breaking the chain. There are a couple methods to do this "
                "depending on whether y",
            },
            {
                "title": "How to replace a bicycle chain in 15 minutes | Cyclist",
                "snippet": "chain tool again and unscrew the handle a few turns. ### ... "
                "end of the pin to be exactly flush with the outside of the "
                "plate. Once it ... correct position, try flexing the chain "
                "horizontally to free ",
            },
            {
                "title": "How to Replace a Chain on a Bike - Sizing & Installation",
                "snippet": "or printed letters should face outward toward the mechanic "
                "on the drive side. The ... the same for both master link and "
                "connecting rivet chains, just remember to lead with the "
                "outer cage plates if ...",
            },
        ],
        "excerpts": [
            {
                "site": "rei.com",
                "text": "To remove the chain from the bike, you need to disconnect the "
                "chain, which is also called breaking the chain. There are a "
                "couple methods to do this depending on whether your chain has "
                "a master link or not.",
            },
            {
                "site": "rei.com",
                "text": "Before you begin, shift your chain to the smallest chainring "
                "and smallest cog. Even better, remove the chain from the front "
                "chainring or take the rear wheel off the bike. Either method "
                "will remove tension from the chain.",
            },
        ],
    },
    "keenable": {
        "results": [
            {
                "title": "How to Replace a Chain on a Bike - Sizing & Installation",
                "snippet": "In this video, we'll walk through how to replace a "
                "bicycle chain. Replacing a chain is good preventative "
                "maintenance, kinda like changing the oil in a car. It "
                "prolongs the service life of other more e",
            },
            {
                "title": "How to replace a bike chain — simple steps to a smooth transmission",
                "snippet": "**Chains wear out over time, and if you’re a strong "
                "rider or frequently tackling dirty miles, it could wear "
                "out faster than you think. When a chain wears, it "
                "stretches, and its pitch – the distance be",
            },
            {
                "title": "How To Replace A Bike Chain | Halfords UK",
                "snippet": "## Your bikes chain is one of many moving components "
                "that should be regularly checked and replaced if worn. "
                "Despite being made from hardened steel, the collection "
                "of links, pins and rollers can suffer",
            },
        ],
        "excerpts": [
            {
                "site": "halfords.com",
                "text": "It is vital that you replace your chain before it becomes "
                "overly worn, as this can cause serious damage to the "
                "expensive chainrings and cassette. To replace your bike "
                "chain, you’ll need the following tools:",
            },
            {
                "site": "youtube.com",
                "text": "In this video, we'll walk through how to replace a "
                "bicycle chain. Replacing a chain is good preventative "
                "maintenance, kinda like changing the oil in a car. It "
                "prolongs the service life of other more expensive parts "
                "of your bike, so replacing your chain is a good way to "
                "save money. We'll take you through it step-by-step and "
                "include all the important details needed to get the job "
                "done right.",
            },
            {
                "site": "youtube.com",
                "text": "Hi, I'm Ben With Park Tool. We've already checked the "
                "wear of our chain, and determined it needs to be "
                "replaced. Learn more about that process in this other "
                "video. As for choosing the right chain for your bike, "
                "it's generally accepted to A: count the cogs on your rear "
                "wheel,",
            },
            {
                "site": "road.cc",
                "text": "Chains have specific wear limits depending on their "
                "speed. For chains that are made for an 11, 12 or 13-speed "
                "cassette, replace the chain when elongation reaches 0.5%. "
                "If it stretches to 0.75% or more, you’ll likely need a "
                "new cassette as well.",
            },
        ],
    },
}
MAINS_KEYLESS_KEPT = {
    "parallel": [
        {
            "title": "How to replace a bicycle chain in 15 minutes | Cyclist",
            "snippet": "#### How to clean your bike chain and drivetrain in 5 minutes "
            "gwp-winterbikes-0550 #### Rapha Festive 500: Christmas cycling "
            "challenge now live on Strava bike_chain #### A buyer's guide to "
            "bike chains",
            "url": "https://www.cyclist.co.uk/tutorials/groupsets-drivetrain-parts-and-brakes/how-to-replace-a-bicycle-chain",
        },
        {
            "title": "How to Replace a Bike Chain at Home: Step-by-Step Guide",
            "snippet": "How to fix or replace your bike chain Cutting a new bike chain to "
            "the correct length for installation and removing a damaged link for "
            "an on-trail chain repair are essentially the same job. Make life e",
            "url": "https://www.bicycling.com/repair/a74159857/how-to-replace-bike-chain_1792166725",
        },
        {
            "title": "How to replace a bike chain: a simple guide to fitting a new bicycle chain",
            "snippet": "You can slow down drivetrain wear by staying on top of maintenance, "
            "such as cleaning your chain regularly and checking it for wear "
            "using a chain-checker. If you allow the chain to wear out past its "
            "li",
            "url": "https://www.bikeradar.com/advice/workshop/how-to-replace-a-bicycle-chain",
        },
    ],
    "exa": [
        {
            "title": "How to Replace or Repair a Bike Chain | REI Expert Advice",
            "snippet": "## How to Remove a Bike Chain To remove the chain from the bike, you "
            "need to disconnect the chain, which is also called breaking the chain. "
            "There are a couple methods to do this depending on whether y",
            "url": "https://www.rei.com/learn/expert-advice/change-bike-chain.html",
        },
        {
            "title": "How to replace a bicycle chain in 15 minutes | Cyclist",
            "snippet": "chain tool again and unscrew the handle a few turns. ### ... end of the "
            "pin to be exactly flush with the outside of the plate. Once it ... "
            "correct position, try flexing the chain horizontally to free ",
            "url": "https://www.cyclist.co.uk/tutorials/groupsets-drivetrain-parts-and-brakes/how-to-replace-a-bicycle-chain",
        },
        {
            "title": "How to Replace a Chain on a Bike - Sizing & Installation",
            "snippet": "or printed letters should face outward toward the mechanic on the drive "
            "side. The ... the same for both master link and connecting rivet chains, "
            "just remember to lead with the outer cage plates if ...",
            "url": "https://www.youtube.com/watch?v=VdUQKVMPF5I",
        },
    ],
    "keenable": [
        {
            "title": "How to Replace a Chain on a Bike - Sizing & Installation",
            "snippet": "In this video, we'll walk through how to replace a bicycle chain. "
            "Replacing a chain is good preventative maintenance, kinda like "
            "changing the oil in a car. It prolongs the service life of other "
            "more e",
            "url": "https://youtube.com/watch?v=VdUQKVMPF5I",
        },
        {
            "title": "How to replace a bike chain — simple steps to a smooth transmission",
            "snippet": "**Chains wear out over time, and if you’re a strong rider or "
            "frequently tackling dirty miles, it could wear out faster than you "
            "think. When a chain wears, it stretches, and its pitch – the "
            "distance be",
            "url": "https://road.cc/content/feature/how-replace-chain-14-easy-steps-166293",
        },
        {
            "title": "How To Replace A Bike Chain | Halfords UK",
            "snippet": "## Your bikes chain is one of many moving components that should be "
            "regularly checked and replaced if worn. Despite being made from "
            "hardened steel, the collection of links, pins and rollers can "
            "suffer",
            "url": "https://halfords.com/bikes/how-to-guides/how-to-replace-a-bike-chain.html",
        },
    ],
}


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

    async def text(self):
        return self._text if self._text is not None else json.dumps(self.body)

    @property
    def content(self):  # like aiohttp's StreamReader, one per response
        if self._reader is None:
            data = (self._text if self._text is not None else json.dumps(self.body)).encode()

            class Reader:
                pos = 0

                async def read(self, n=-1):
                    chunk = data[self.pos : self.pos + min(n if n >= 0 else 1 << 30, 8192)]
                    self.pos += len(chunk)
                    return chunk

            self._reader = Reader()
        return self._reader


class VendorHttp:
    """the three keyless vendors from the recorded fixtures; SearXNG answers nothing"""

    def __init__(self):
        self.posted = []

    def get(self, url, params=None, timeout=None, headers=None):
        assert url == SEARX, url
        return Resp(200, {"results": []})

    def post(self, url, json=None, timeout=None, headers=None):
        vendor = {K.PARALLEL_URL: "parallel", K.EXA_URL: "exa", K.KEENABLE_URL: "keenable"}[url]
        self.posted.append(vendor)
        name = "keenable.json" if vendor == "keenable" else vendor + ".txt"
        return Resp(200, text=(FIX / name).read_text())


def context(**config):
    """a context for the plugin with `config` over its defaults, in a session that may not hand
    off (as main's, whose payloads these are)"""
    return FakeContext.for_plugin(
        FOLDER, config=config, http=VendorHttp(), state={}, turn=7, tasks=FakeTasks(handoff=None)
    )


@pytest.mark.parametrize("vendor", ["parallel", "exa", "keenable"])
def test_payload_key_order_is_mains(web_search_plugin, vendor):
    """the tool's result for each recorded vendor answer is main's, key order included, and
    ctx.found gets the turn's results as main's turn kept them"""
    ctx = context(backend="keyless", keyless_vendors=vendor, firecrawl_url="")
    out = asyncio.run(call_tool(web_search_plugin, "web_search", ctx, query=QUERY))
    assert json.dumps(out) == json.dumps(MAINS_KEYLESS[vendor])
    kept = {"results": MAINS_KEYLESS_KEPT[vendor], "failed": False, "cached": False}
    assert ctx.found_calls == [kept]
    assert ctx.http.posted == [vendor]


def test_found_gets_at_most_the_results_setting(web_search_plugin):
    """ctx.found is given at most `results` results, as core's turn kept at most
    cfg.search_results"""
    ctx = context(backend="keyless", keyless_vendors="parallel", firecrawl_url="", results=2)
    out = asyncio.run(call_tool(web_search_plugin, "web_search", ctx, query=QUERY))
    assert len(MAINS_KEYLESS_KEPT["parallel"]) > 2
    kept = {"results": MAINS_KEYLESS_KEPT["parallel"][:2], "failed": False, "cached": False}
    assert ctx.found_calls == [kept]
    assert [r["title"] for r in out["results"]] == [
        r["title"] for r in MAINS_KEYLESS_KEPT["parallel"][:2]
    ]


@pytest.mark.parametrize("handoff", [None, "claude_code"])
def test_the_spec_is_mains_with_the_dig_hint_only_with_a_handoff(web_search_plugin, handoff):
    spec = web_search_plugin.tools["web_search"].spec(SpecContext(handoff, "Juniper"))
    hint = MS.SEARCH_DIG_HINT.format(tool=handoff) if handoff else ""
    assert spec == {
        **MS.SEARCH_TOOL_SPEC,
        "description": MS.SEARCH_TOOL_SPEC["description"] + hint,
    }
    assert web_search_plugin.tools["web_search"].lead


def test_the_lead_fact_says_it_can_search_the_web(web_search_plugin):
    facts = [fact(context()) for fact in web_search_plugin.lead_facts]
    assert facts == ["You can search the web."] and web_search_plugin.prompt_facts == []


def test_a_paid_backend_without_its_key_never_calls_it(web_search_plugin):
    """backend = "serper" with no SERPER_API_KEY: Serper is never asked; SearXNG answers"""

    class Http(VendorHttp):
        def post(self, url, json=None, timeout=None, headers=None):
            raise AssertionError(f"posted to {url}")

    ctx = FakeContext.for_plugin(
        FOLDER,
        config={"backend": "serper", "firecrawl_url": ""},
        http=Http(),
        state={},
        turn=7,
        tasks=FakeTasks(handoff=None),
    )
    out = asyncio.run(call_tool(web_search_plugin, "web_search", ctx, query=QUERY))
    assert out == {"results": [], "note": "no results"}


def test_an_old_searxng_backend_runs_keyless(web_search_plugin):
    """backend = "searxng" (a choice before SearXNG was only the last fallback) runs the keyless
    ring first, as backend = "keyless" does: the same payload, the vendor asked first"""
    ctx = context(backend="searxng", keyless_vendors="parallel", firecrawl_url="")
    out = asyncio.run(call_tool(web_search_plugin, "web_search", ctx, query=QUERY))
    assert json.dumps(out) == json.dumps(MAINS_KEYLESS["parallel"])
    assert ctx.http.posted == ["parallel"]


@pytest.mark.parametrize("backend", ["keyless", "serper", "brave", "searxng"])
def test_the_backend_check_passes_the_known_backends(web_search_plugin, backend):
    ctx = FakeContext.for_plugin(FOLDER, config={"backend": backend})
    assert [check(ctx) for check in web_search_plugin.checks] == [None] * len(
        web_search_plugin.checks
    )


def test_an_unknown_backend_is_refused_by_the_check_without_its_value(web_search_plugin):
    ctx = FakeContext.for_plugin(FOLDER, config={"backend": "zq-not-a-backend-zq"})
    reasons = [r for r in (check(ctx) for check in web_search_plugin.checks) if r]
    assert reasons == ["backend must be keyless, serper or brave"]


def test_a_paid_failure_falls_back_to_searxng(web_search_plugin, tmp_path):
    """SearXNG is the last fallback of every backend: Serper failing, the SearXNG server answers"""

    class Http(VendorHttp):
        def get(self, url, params=None, timeout=None, headers=None):
            assert url == SEARX, url
            self.posted.append("searxng")
            hit = {"title": "From SearXNG", "content": "c" * 60, "url": "https://example.org/s"}
            return Resp(200, {"results": [hit | {"engine": "bing"}]})

        def post(self, url, json=None, timeout=None, headers=None):
            assert url == "https://google.serper.dev/search", url
            self.posted.append("serper")
            return Resp(503, {})

    ctx = FakeContext.for_plugin(
        FOLDER,
        config={"backend": "serper", "firecrawl_url": ""},
        http=Http(),
        state={},
        turn=7,
        tasks=FakeTasks(handoff=None),
        secrets={"SERPER_API_KEY": "an-invented-key"},
        data_dir=tmp_path,  # the paid cap's counter
    )
    out = asyncio.run(call_tool(web_search_plugin, "web_search", ctx, query=QUERY))
    assert ctx.http.posted[0] == "serper" and "searxng" in ctx.http.posted
    assert [r["title"] for r in out["results"]] == ["From SearXNG"]


def test_the_budget_setting_is_used_as_it_is(web_search_plugin, monkeypatch):
    """budget_s bounds the search as main's SPEAKRAIL_SEARCH_BUDGET_S did, uncapped (review T5
    m1): the SearXNG passes and the keyless ring get it, and the tool's own limit is only a
    backstop above any budget the setting is likely to hold"""
    given = []
    real = K.KeylessRing.fetch_for

    def fetch_for(self, http, query, budget_s=4.0):
        given.append(budget_s)
        return real(self, http, query, budget_s)

    monkeypatch.setattr(K.KeylessRing, "fetch_for", fetch_for)
    ctx = context(budget_s=9.0, keyless_vendors="parallel", firecrawl_url="")
    asyncio.run(call_tool(web_search_plugin, "web_search", ctx, query=QUERY))
    assert given == [9.0] and ctx.state["websearch"].budget_s == 9.0
    assert web_search_plugin.tools["web_search"].timeout_s >= 30.0


def test_no_dig_with_dig_off(web_search_plugin):
    """dig = false: a research question with thin results starts no hand-off and its payload has
    no dig_deeper key; the same search with dig on starts one (review T5 m2)"""

    def search(dig):
        ctx = FakeContext.for_plugin(
            FOLDER,
            config={"dig": dig, "keyless_vendors": "parallel", "firecrawl_url": ""},
            http=VendorHttp(),
            state={},
            turn=7,
            tasks=FakeTasks(),
        )
        out = asyncio.run(call_tool(web_search_plugin, "web_search", ctx, query=QUERY))
        return out, ctx.tasks.started

    off, started_off = search(False)
    on, started_on = search(True)
    assert "dig_deeper" not in off and started_off == []
    assert on["dig_deeper"]["task_id"] == "c1" and len(started_on) == 1


def test_empty_searxng_engines_means_the_default_engines(web_search_plugin):
    """searxng_engines = "": SearXNG is asked with the default engines, as an empty
    SPEAKRAIL_SEARCH_ENGINES meant (core's EMPTY_IS_DEFAULT; review T5 m5)"""

    class Http(VendorHttp):
        def __init__(self):
            super().__init__()
            self.asked = []

        def get(self, url, params=None, timeout=None, headers=None):
            self.asked.append(params["engines"])
            return super().get(url, params, timeout, headers)

        def post(self, url, json=None, timeout=None, headers=None):
            raise ConnectionError("no keyless vendor here")

    ctx = FakeContext.for_plugin(
        FOLDER,
        config={"searxng_engines": "", "firecrawl_url": ""},
        http=Http(),
        state={},
        turn=7,
        tasks=FakeTasks(handoff=None),
    )
    asyncio.run(call_tool(web_search_plugin, "web_search", ctx, query=QUERY))
    assert ctx.http.asked[0].startswith(
        S.DEFAULT_ENGINES + ","
    )  # then bing, the engine of last resort

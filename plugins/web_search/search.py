"""The web_search tool's work, moved from core with the plugin's context in place of the session:
the search itself (Speakrail's `Cascade._websearch` and `_web_search`, harness/cascade.py), the
payload the model gets (`MicroSession._search_payload`) and the dig deeper (`_maybe_dig`, both
harness/session.py), with the session's tool sequence (`MicroSession._run_tool`) in `run`.

A conversation's state (`ctx.state`) keeps its WebSearch (the cache; engine health is shared by
the whole server) and the questions dug; a reset starts a new one. Nothing is kept per turn here:
core gives the turn's results so far (`ctx.turn_results`) and whether it dug (`ctx.tasks`).
"""

from __future__ import annotations

import datetime
import functools
import types

from . import backends, quota
from .keyless import KeylessRing
from .websearch import NEAR_SAME, WebSearch, normalize_query

# What the settings meant when they were empty variables (core's EMPTY_IS_DEFAULT).
DEFAULT_ENGINES = "google,brave,duckduckgo,google cse"
PAID = {"serper": ("SERPER_API_KEY", backends.serper), "brave": ("BRAVE_API_KEY", backends.brave)}
# The backends there are; SearXNG is only the last fallback of each (plan 3c-b).
BACKENDS = ("keyless", *PAID)
# Once a backend of its own (SearXNG alone): it runs keyless now, and core's start-up notice says
# that the keyless vendors are asked first.
OLD_SEARXNG = "searxng"


# Paid search past the cap: said once a month (the months it was said in), never with the key.
CAP_SAID = "paid search cap reached; using the free ring"
_cap_said: set[str] = set()


def now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def paid_fetch(ctx, settings, backend: str, query: str, free):
    """the paid backend's `fetch`, with its key set, which takes this month's request from the cap
    (quota.py) only when it is called, so a search answered from the cache costs nothing; `free`
    (the free ring's) without the key, and in its place past the cap"""
    name, fn = PAID[backend]
    key = ctx.secret(name)
    if not key:
        return free  # the check said so at start-up
    paid = functools.partial(fn, ctx.http, query, key, settings["results"], settings["timeout_s"])

    async def fetch():
        when = now()
        if quota.take(ctx.data_dir / quota.FILE, when, settings["paid_monthly_max"]):
            return await paid()
        if (month := quota.month_key(when)) not in _cap_said:
            _cap_said.add(month)
            ctx.log.warning(CAP_SAID)
        return await free()

    return fetch


def backend_of(settings) -> str:
    """the backend the search runs: the setting, with the old searxng as keyless"""
    return "keyless" if settings["backend"] == OLD_SEARXNG else settings["backend"]


def web_search_for(state: dict, settings) -> WebSearch:
    # amd-port: web search upgrade: one per session (its cache is per session; engine health is
    # shared)
    ws = state.get("websearch")
    if ws is None:
        ws = state["websearch"] = WebSearch(
            settings["searxng_url"],
            settings["searxng_engines"] or DEFAULT_ENGINES,
            firecrawl_url=settings["firecrawl_url"],
            deadline_s=settings["firecrawl_deadline_s"],
            results=settings["results"],
            timeout_s=settings["timeout_s"],
            demote_min=settings["demote_min"],
            budget_s=settings["budget_s"],
        )
    return ws


async def web_search(ctx, tr, query: str) -> str:
    """Search backend -> a numbered list of title: snippet (SearXNG infobox first if there is one).
    Never raises: a timeout or error becomes a short note so the model answers without results
    instead of stalling.
    keyless: the free endpoints (keyless.py) in turn; serper / brave: their APIs (brave written from
    the docs, not yet exercised here); each then websearch.py (the top pages read through
    Firecrawl, cache), with the SearXNG server (engine fallback + health, freshness) as the last
    fallback.
    The caller (`run`) reads only the turn fields it fills (`search_info`, `search_n`,
    `search_results`); the returned text is upstream's, kept by the move."""
    settings = ctx.config  # Nova: core counts the search from ctx.found (run), not here
    # amd-port: keyless search (failover ring, SearXNG if all fail)
    ring = KeylessRing(settings["keyless_vendors"], settings["keyless_timeout_s"])
    fetch = ring.fetch_for(ctx.http, query, settings["budget_s"])
    backend = backend_of(settings)
    if backend in PAID:  # Nova: capped a month; past the cap or without the key, the free ring
        fetch = paid_fetch(ctx, settings, backend, query, fetch)
    R = await web_search_for(ctx.state, settings).search(
        ctx.http, query, fetch, searx_fallback=True
    )  # Nova: SearXNG is the last fallback of every backend
    tr.search_info = R
    if R.failed:
        tr.search_n = -1
        return "Search failed; answer from what you know and say you could not check."
    lines = [f"Summary: {R.summary}"] if R.summary else []
    res = R.results[: settings["results"]]
    tr.search_n = len(res)
    for i, x in enumerate(res, 1):
        lines.append(f"{i}. {x['title']}: {x['snippet'][:300]}")
        tr.search_results.append(
            {"title": x["title"][:120], "snippet": x["snippet"][:200], "url": x["url"]}
        )
    if not lines:
        return "No results; say you could not find anything on that."
    return "\n".join(lines)


def payload(info, results: list[dict]) -> dict:
    # amd-port: web search upgrade: page excerpts (site-tagged) first, then fewer snippets
    R = info
    ex = [{"site": e["site"], "text": e["text"]} for e in (getattr(R, "excerpts", None) or [])]
    res = [{"title": x["title"], "snippet": x["snippet"]} for x in results]
    out = {"results": res[:3] if ex else res}
    if ex:
        out["excerpts"] = ex
    if getattr(R, "cached", False):
        out["note"] = "same search as a moment ago: answer now, do not search again"
    return out


async def maybe_dig(ctx, info, query: str, out: dict, settings) -> None:
    """C. thin results or a research / how-to question: start ONE hand-off for this question and
    tell the model to say a holding line. Only when the hand-off is declared in this session; at
    most one per turn and per query.
    The turn and the question are kept once the hand-off is started or refused: a speculative reply
    that is discarded while it waits to be adopted keeps nothing."""
    if (
        info is None
        or ctx.tasks.handoff is None
        or not settings["dig"]
        or not web_search_for(ctx.state, settings).should_dig(info)
    ):
        return
    key = normalize_query(query)
    dug = ctx.state.setdefault(
        "dug_keys", []
    )  # Nova: the turns that dug are core's (ctx.tasks.turn_started)
    if ctx.tasks.turn_started or any(
        k == key or len(k & key) / max(1, len(k | key)) >= NEAR_SAME for k in dug
    ):
        return
    task = (
        f"Research this on the web and answer it properly: {query}. Use the user's last words in "
        f"the conversation for "
        f"what they actually want. Give the specific, practical answer (names, numbers, steps), "
        f"not a list of sources."
    )
    try:
        tid = await ctx.tasks.start_handoff(task)  # waits until a speculative reply is adopted
    except Exception as e:  # noqa: BLE001 -- the snippets still go back
        dug.append(key)
        ctx.log.info("(dig deeper failed to start: %s)", type(e).__name__)
        return
    dug.append(key)
    out["dig_deeper"] = {
        "task_id": tid,
        "instruction": "Say one short holding line (like 'give me a sec, digging deeper') and give "
        "what you already have in a sentence if it helps; the fuller answer arrives later as the "
        "task result.",
    }
    ctx.log.info(
        "(web_search %s: digging deeper as task %s)",
        "thin" if info.thin else "research question",
        tid,
    )


def turn_record(turn_results: list[dict]) -> types.SimpleNamespace:
    """the search fields of the reply's turn, as core's Turn kept them: the turn's results so far
    (core's, `ctx.turn_results`), to which this search adds its own"""
    return types.SimpleNamespace(search_info=None, search_n=None, search_results=list(turn_results))


async def run(ctx, query: str) -> dict:
    """the tool: one search of the turn, recorded with ctx.found, and the model's payload"""
    tr = turn_record(ctx.turn_results)
    before = len(tr.search_results)
    await web_search(ctx, tr, query)  # fills tr.search_results / search_n
    R = tr.search_info
    ctx.found(tr.search_results[before:], failed=R.failed, cached=R.cached)
    if not tr.search_results:
        out = {"results": [], "note": "no results" if (tr.search_n or 0) >= 0 else "search failed"}
    else:
        out = payload(tr.search_info, tr.search_results)
    await maybe_dig(ctx, tr.search_info, query, out, ctx.config)  # amd-port: web search upgrade (C)
    return out

"""Web search: the web_search tool, which leads the tool block in every session that searches, its
description (with the dig deeper hint when the session may hand off) and the fact that says so.
The search is search.py's: keyless endpoints, SearXNG, or Serper or Brave with a key."""

from __future__ import annotations

from speakrail.plugin_api import Plugin

from . import search

plugin = Plugin()

TOOL = "web_search"
# The tool's time limit, a backstop only: the search keeps to its own budget_s, as core's did
# (which had none), and answers first for any budget below it.
TIMEOUT_S = 30.0

SEARCH_TOOL_SPEC = {
    "domain": "search",
    "mode": "sync",
    "args": {"query": "string"},
    "description": "Search the web (facts, how-to, repairs, parts) once per question with a "
    "precise query (exact names; slang in plain words); returns snippets and page excerpts. Never "
    "repeat a search. Report results as what the source says.",
}
# amd-port: web search upgrade; added to the description only when the hand-off is declared in the
# session
SEARCH_DIG_HINT = (
    " If the result says digging deeper, say one short holding line; the answer follows. To dig "
    "deeper on request, use {tool}."
)
SEARCH_FACT = "You can search the web."


def spec(sc):
    """the session's spec: with the hand-off declared, the description also covers "dig deeper\""""
    if not sc.handoff:
        return SEARCH_TOOL_SPEC
    hint = SEARCH_DIG_HINT.format(tool=sc.handoff)
    return {**SEARCH_TOOL_SPEC, "description": SEARCH_TOOL_SPEC["description"] + hint}


@plugin.tool(TOOL, spec, lead=True, timeout_s=TIMEOUT_S)
async def web_search(ctx, query=""):
    return await search.run(ctx, str(query or ""))


@plugin.check
def backend_known(ctx):
    """a backend there is (the old searxng runs keyless); the reason never holds the value"""
    if ctx.config["backend"] not in (*search.BACKENDS, search.OLD_SEARXNG):
        return "backend must be keyless, serper or brave"
    return None


@plugin.check
def paid_key_set(ctx):
    """a paid backend without its key: said once at start-up, naming the secret only; the plugin
    stays on and searches with the free ring"""
    name = search.PAID.get(ctx.config["backend"], (None,))[0]
    if name and not ctx.secret(name):
        ctx.log.warning(
            "backend %s: the secret %s is not set; searches use the free ring",
            ctx.config["backend"],
            name,
        )
    return None


@plugin.prompt_fact(lead=True)
def search_fact(ctx):
    return SEARCH_FACT

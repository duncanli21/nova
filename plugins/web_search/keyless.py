"""Keyless web search (amd-port): the free anonymous public search endpoints Hermes Agent uses
(Parallel, Exa, Keenable),
called directly with failover in the configured order. No API keys, no user identifiers, neutral
User-Agent.

Each vendor function returns the shape websearch.WebSearch.search() takes from a `fetch` callback:
    {"infoboxes": [], "results": [{"title", "content", "url"}]}
`KeylessRing.search()` tries the vendors in order (never round-robin: the order is the quality
order), demotes a vendor that
errored / timed out / said rate-limit / returned nothing (websearch.EngineHealth, shared, so it
shows in WebSearch.health()),
and stays inside one time budget. If every vendor fails it raises (websearch then falls back to
SearXNG).
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid

from .websearch import SHARED_HEALTH, EngineHealth

UA = "speakrail-nova"
SESSION_ID = uuid.uuid4().hex  # Parallel's session_id: random per process, nothing about the user
CONTENT_CHARS = (
    600  # per result: excerpts / highlights / snippet joined, trimmed (the snippet list)
)
# per result: the full vendor text, kept for paragraph selection (websearch skips the page read)
TEXT_CHARS = 6000
MAX_RESULTS = 10
RING_BUDGET_S = (
    2.5  # the ring never uses more than this, so a SearXNG fallback keeps some of the search budget
)
READ_BYTES = 512_000  # at most this much of a vendor response is read
TIMEOUT_STRIKES = 2  # consecutive timeouts before a vendor is demoted
MIN_CALL_S = 0.3  # less budget than this left: no further vendor call
DEFAULT_VENDORS = "parallel,exa,keenable"

PARALLEL_URL = "https://search.parallel.ai/mcp"
EXA_URL = "https://mcp.exa.ai/mcp"
KEENABLE_URL = "https://api.keenable.ai/v1/search/public"
MCP_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "User-Agent": UA,
}

_LIMITISH = re.compile(
    r"rate.?limit|too many requests|quota|throttl|exceeded|try again later|\b429\b", re.I
)


class VendorError(RuntimeError):
    pass


def _trim(text: str, n: int = CONTENT_CHARS) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "..."


def _result(title, url, content, text=None) -> dict:
    """content = short snippet; text = the full vendor text (paragraphs kept apart by blank
    lines)"""
    text = content if text is None else text
    return {
        "title": _trim(title or "", 200),
        "url": (url or "").strip(),
        "content": _trim(content),
        "text": (text or "").strip()[:TEXT_CHARS],
    }


# ------------------------------------------------------------------ parsing (pure)
def mcp_text(body: str) -> str:
    """the first text content of an MCP tools/call reply, plain JSON or SSE (`data:` lines); raises
    VendorError on an error"""
    body = body or ""
    cands = [body.strip()] if body.strip().startswith("{") else []
    cands += [ln[6:] for ln in re.split(r"\r\n|\r|\n", body) if ln.startswith("data: ")]
    for c in cands:
        try:
            d = json.loads(c)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("error"):
            raise VendorError(str(d["error"])[:120])
        r = d.get("result") or {}
        texts = [x.get("text", "") for x in r.get("content") or [] if isinstance(x, dict)]
        if r.get("isError"):
            raise VendorError(" ".join(texts)[:120])
        return next((t for t in texts if t), "")
    raise VendorError("no MCP payload")


def parse_parallel(body: str) -> list[dict]:
    text = mcp_text(body)
    try:
        d = json.loads(text)
    except ValueError as e:
        raise VendorError(text[:120] or "unparseable") from e  # plain-text error / limit message
    out = []
    for x in d.get("results") or []:
        if not isinstance(x, dict):
            continue
        ex = [e for e in x.get("excerpts") or [] if isinstance(e, str)]
        out.append(_result(x.get("title"), x.get("url"), " ".join(ex), "\n\n".join(ex)))
    return out


def parse_exa(body: str) -> list[dict]:
    text = mcp_text(body).replace("\r\n", "\n").replace("\r", "\n")
    out = []
    for block in re.split(r"\n---\n", text):
        url = re.search(r"^URL:\s*(\S+)", block, re.M)
        if not url:
            continue
        title = re.search(r"^Title:\s*(.*)$", block, re.M)
        hl = re.split(r"^Highlights:\s*$", block, maxsplit=1, flags=re.M)
        body = hl[1] if len(hl) > 1 else ""
        out.append(_result(title.group(1) if title else "", url.group(1), body, body))
    if not out and text.strip():
        raise VendorError(text.strip()[:120])  # a message, not results
    return out


def parse_keenable(d: dict) -> list[dict]:
    out = []
    for x in (d or {}).get("results") or []:
        if not isinstance(x, dict):
            continue
        out.append(
            _result(x.get("title"), x.get("url"), x.get("snippet") or x.get("description") or "")
        )
    return out


# ------------------------------------------------------------------ vendor calls
async def _read_capped(r, cap: int = READ_BYTES) -> bytes:
    """at most `cap` bytes of the body (StreamReader.read(n) returns whatever is buffered, so loop
    until EOF)"""
    buf = bytearray()
    while len(buf) < cap:
        chunk = await r.content.read(min(65536, cap - len(buf)))
        if not chunk:
            break
        buf += chunk
    return bytes(buf)


async def _mcp(http, url: str, tool: str, args: dict) -> str:
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": args},
    }
    async with http.post(url, json=payload, headers=MCP_HEADERS) as r:
        body = (await _read_capped(r)).decode("utf-8", "replace")
        if r.status >= 400:
            raise VendorError(f"HTTP {r.status} {body[:80]}")
    return body


async def parallel(http, query: str, n: int = MAX_RESULTS) -> list[dict]:
    body = await _mcp(
        http,
        PARALLEL_URL,
        "web_search",
        {"objective": query, "search_queries": [query], "session_id": SESSION_ID},
    )
    return parse_parallel(body)[:n]


async def exa(http, query: str, n: int = MAX_RESULTS) -> list[dict]:
    body = await _mcp(http, EXA_URL, "web_search_exa", {"query": query, "numResults": min(n, 8)})
    return parse_exa(body)[:n]


async def keenable(http, query: str, n: int = MAX_RESULTS) -> list[dict]:
    async with http.post(
        KEENABLE_URL,
        json={"query": query, "max_results": min(n, 10)},
        headers={"X-Keenable-Title": UA, "User-Agent": UA},
    ) as r:
        if r.status >= 400:
            raise VendorError(f"HTTP {r.status}")
        raw = await _read_capped(r)
    try:
        d = json.loads(raw)
    except ValueError as e:
        raise VendorError("unparseable response") from e
    return parse_keenable(d)[:n]


VENDORS = {"parallel": parallel, "exa": exa, "keenable": keenable}


def vendor_list(spec: str) -> list[str]:
    """'parallel, exa,nope' -> ['parallel', 'exa'] (unknown names dropped, duplicates dropped);
    empty -> the default"""
    names = [v.strip().lower() for v in (spec or "").split(",")]
    out = [v for i, v in enumerate(names) if v in VENDORS and v not in names[:i]]
    return out or DEFAULT_VENDORS.split(",")


# ------------------------------------------------------------------ the ring
class KeylessRing:
    def __init__(
        self,
        vendors: str = DEFAULT_VENDORS,
        timeout_s: float = 1.5,
        health: EngineHealth | None = None,
        clock=time.monotonic,
        funcs: dict | None = None,
    ):
        self.vendors = vendor_list(vendors)
        self.timeout_s, self.clock = timeout_s, clock
        self.health = health if health is not None else SHARED_HEALTH
        self.funcs = funcs or VENDORS

    async def search(self, http, query: str, budget_s: float = 4.0, n: int = MAX_RESULTS) -> dict:
        """-> {"infoboxes": [], "results": [...], "engine": vendor}. Healthy vendors first
        (configured order), demoted ones last.
        Raises VendorError when nothing answered inside the budget."""
        until = self.clock() + min(budget_s, RING_BUDGET_S)
        healthy, demoted = self.health.order(self.vendors)
        last = ""
        for v in healthy + demoted:
            left = until - self.clock()
            if left < MIN_CALL_S:
                last = last or "no budget left"
                break
            try:
                res = await asyncio.wait_for(
                    self.funcs[v](http, query, n), min(self.timeout_s, left)
                )
            except Exception as e:  # noqa: BLE001 -- failover, whatever it was
                timed = isinstance(e, (asyncio.TimeoutError, TimeoutError))
                last = "timeout" if timed else f"{type(e).__name__}: {e}"[:80]
                clipped = (
                    timed and left < self.timeout_s
                )  # the budget cut the call short: not the vendor's fault
                rec = self.health._rec(v)
                if clipped:
                    pass
                elif timed:  # one slow answer is not an outage: demote on the 2nd in a row
                    rec["timeout_streak"] = rec.get("timeout_streak", 0) + 1
                    if rec["timeout_streak"] >= TIMEOUT_STRIKES:
                        rec["timeout_streak"] = 0
                        self.health.fail(v, "timeout")
                else:
                    rec["timeout_streak"] = 0
                    self.health.fail(v, "rate limit" if _LIMITISH.search(str(e)) else last)
                continue
            res = [x for x in res if x.get("url")]
            if not res:
                last = f"{v}: no results"
                self.health.fail(v, "returned nothing")
                continue
            self.health.ok(v)
            self.health._rec(v)["timeout_streak"] = 0
            return {"infoboxes": [], "results": res, "engine": v}
        raise VendorError(f"keyless search failed ({last})")

    def fetch_for(self, http, query: str, budget_s: float = 4.0):
        """the `fetch` callback websearch.search() wants"""

        async def fetch():
            return await self.search(http, query, budget_s)

        return fetch

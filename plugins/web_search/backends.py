"""The paid search APIs, Serper and Brave: each returns what WebSearch.search() takes from its
`fetch` callback, {"infoboxes": [...], "results": [{"title", "content", "url"}]}, and raises on a
status other than 200 (WebSearch keeps the search going without them).

Copied from Speakrail's src/speakrail/harness/cascade.py, `Session._web_search` (its serper and
brave branches), at e9500d2950011613cdedb531d1bcb1009de03e5a (https://github.com/speakrail/speakrail),
as the Nova port changed it (each branch a `fetch` callback for WebSearch.search, and a `url` in
brave's rows), with the key, the result count and the time limit passed in instead of read from
the session.
Brave was written from its documentation and has not been exercised against the real API.
"""

from __future__ import annotations

import aiohttp

SERPER_URL = "https://google.serper.dev/search"
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"


async def serper(http, query: str, key: str, n: int, timeout_s: float) -> dict:
    # Serper (Google results, SERPER_API_KEY)
    timeout = aiohttp.ClientTimeout(total=timeout_s)
    async with http.post(
        SERPER_URL, json={"q": query, "num": n}, headers={"X-API-KEY": key}, timeout=timeout
    ) as r:
        if r.status != 200:
            raise RuntimeError(f"serper {r.status}")
        j = await r.json()
    box = j.get("answerBox") or {}
    kg = j.get("knowledgeGraph") or {}
    info = box.get("answer") or box.get("snippet") or kg.get("description") or ""
    return {
        "infoboxes": [{"content": info}] if info else [],
        "results": [
            {"title": x.get("title", ""), "content": x.get("snippet", ""), "url": x.get("link", "")}
            for x in j.get("organic") or []
        ],
    }


async def brave(http, query: str, key: str, n: int, timeout_s: float) -> dict:
    timeout = aiohttp.ClientTimeout(total=timeout_s)
    async with http.get(
        BRAVE_URL,
        params={"q": query, "count": n, "text_decorations": "false"},
        headers={"X-Subscription-Token": key, "Accept": "application/json"},
        timeout=timeout,
    ) as r:
        if r.status != 200:
            raise RuntimeError(f"brave {r.status}")
        d = await r.json()
    return {
        "results": [
            {
                "title": x.get("title", ""),
                "content": x.get("description", ""),
                "url": x.get("url", ""),
            }
            for x in (d.get("web") or {}).get("results") or []
        ]
    }

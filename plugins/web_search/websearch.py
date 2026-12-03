"""web_search upgrade (amd-port): SearXNG with engine fallback + health, freshness, the best result
pages read through the self-hosted Firecrawl under a hard deadline, the paragraphs that answer the
question (BM25 overlap, no model call), a per-session cache and a "thin" signal. Nothing here
raises into a turn: any failure degrades to the snippets.

Used by the plugin's search.py (one WebSearch per conversation: the cache is per conversation;
engine health is shared, because a suspended upstream is suspended for everybody on this machine).
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

FALLBACK_ENGINES = (
    "bing",
    # tried after the configured ones (the only upstream that reliably answered when the rest were
    # blocked)
)
CACHE_TTL_S = 600.0
NEAR_SAME = 0.75  # Jaccard of the content words: this close = the same search
EXCERPT_CHARS = 1200  # all paragraphs together, including the site tags
PARAGRAPH_CHARS = 420
MAX_PAGES = 3
RICH_CHARS = (
    400  # results (keyless vendors) carrying this much text across the top 3 skip the page read
)
MIN_CALL_S = 0.3  # less budget than this left: no further SearXNG call
SILENT_ZERO_STRIKES = (
    2  # an engine that returns nothing (no error) is demoted on its second miss in a row
)

_STOP_WORDS = (
    "a an the of to in on for and or is are was were be been it its this that these those what "
    "whats which who how do does "
    "did i you me my we our your with at by from as about can could would should will just please "
    "tell find search "
    "look up get any some there their they them than then"
)
_STOP = set(_STOP_WORDS.split())
_WORD = re.compile(r"[a-z0-9]+(?:'[a-z]+)?")

_FRESH_DAY = re.compile(
    r"\b(today|tonight|tomorrow|yesterday|right now|live|score|scores|scored|standings|"
    r"weather|breaking)\b",
    re.I,
)
_FRESH_WEEK = re.compile(
    r"\b(latest|news|newest|recent|recently|this week|current|currently|update|updates|"
    r"patch notes|headlines)\b",
    re.I,
)
_FRESH_MONTH = re.compile(
    r"\b(release|released|releases|releasing|launch|launched|trailer|announced|announcement)\b",
    re.I,
)
_RESEARCH = re.compile(
    r"\b(how (do|to|can|does) |best (build|way|strategy|setup|loadout)|strategy|strategies|guide|"
    r"walkthrough|tutorial|difference between|pros and cons|why does|research|in depth|"
    r"step by step)\b",
    re.I,
)

_SKIP_EXT = (
    ".pdf",
    ".doc",
    ".docx",
    ".ppt",
    ".pptx",
    ".xls",
    ".xlsx",
    ".zip",
    ".mp4",
    ".mp3",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
)
_SKIP_HOSTS = (
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "tiktok.com",
    "twitch.tv",
    "dailymotion.com",
    "netflix.com",
    "spotify.com",
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "pinterest.com",
    "discord.com",
)
_LOGINISH = re.compile(
    r"/(log-?in|sign-?in|sign-?up|register|account|auth|oauth|subscribe|paywall)(/|\?|$)", re.I
)
_LAST_HOSTS = (
    "reddit.com",
    "quora.com",
)  # scraped only when nothing better is left (anti-bot walls)


def tokens(text: str) -> list[str]:
    return _WORD.findall((text or "").lower())


def content_words(text: str) -> list[str]:
    return [w for w in tokens(text) if w not in _STOP and len(w) > 1]


def normalize_query(q: str) -> frozenset[str]:
    return frozenset(w.removesuffix("'s") for w in content_words(q))


def freshness(query: str) -> str | None:
    """SearXNG time_range for a query that wants recent pages, else None"""
    if _FRESH_DAY.search(query):
        return "day"
    if _FRESH_WEEK.search(query):
        return "week"
    if _FRESH_MONTH.search(query):
        return "month"
    return None


def is_research(query: str) -> bool:
    """a how-to / strategy / research question: snippets rarely answer it. Never for a fresh query
    (score, weather, today...)"""
    q = query or ""
    return bool(_RESEARCH.search(q)) and freshness(q) not in ("day", "week")


def site_name(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower()
    host = host.removeprefix("www.")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "gov", "ac") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def scrapable(url: str) -> bool:
    """not a pdf / video / social / login-ish page"""
    try:
        u = urlparse(url or "")
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    host = u.hostname.lower()
    if any(host == h or host.endswith("." + h) for h in _SKIP_HOSTS):
        return False
    if u.path.lower().endswith(_SKIP_EXT):
        return False
    return not _LOGINISH.search(u.path + ("?" if u.query else ""))


def pick_urls(results: list[dict], n: int = MAX_PAGES) -> list[str]:
    """the best n result URLs to read: result order, one per site, forum walls last"""
    good, last, seen = [], [], set()
    for x in results:
        url = x.get("url") or ""
        if not scrapable(url):
            continue
        site = site_name(url)
        if site in seen:
            continue
        seen.add(site)
        (last if any(site == h for h in _LAST_HOSTS) else good).append(url)
    return (good + last)[:n]


# ------------------------------------------------------------------ paragraphs
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_BARE_URL = re.compile(r"https?://\S+")


_FOOTNOTE = re.compile(r"\[?\\?\[\d+\\?\]\]?(\((?:https?://[^)\s]*)?\)?)?|\[\d+\]")


def _clean(p: str) -> str:
    p = _FOOTNOTE.sub("", p)
    p = _LINK.sub(lambda m: m.group(1), p)
    p = _BARE_URL.sub("", p)
    p = re.sub(r"[*_`>#|]+", " ", p)
    return re.sub(r"\s+", " ", p).strip()


_NUMBERED = re.compile(r"(?:^|\s)\d+(?:\.\d+)+\s?[A-Z][a-z]")  # '1.1Introduction', '1.2 Gameplay'
_SEP = re.compile(r"[|›»·•]")
# answer-like data: temperatures / percentages / speeds, scores ('27-24', 'Seahawks 27 Rams 24'),
# 'Step 1' lists
_DATA = re.compile(
    r"\d\s?(?:%|°|mph|km/h|kph|mm|cm|[FC]\b)|\b\d{1,3}\s*[-–]\s*\d{1,3}\b|"
    r"\b[A-Z][a-z]+\s+\d{1,3}\b[,\s]+(?:\w+\s+){0,2}[A-Z][a-z]+\s+\d{1,3}\b|\bStep \d"
)


def is_navigation(text: str) -> bool:
    """a cleaned paragraph that looks like a menu / table of contents rather than prose.
    Conservative: forecasts, scores and
    step lists (data-like text) are never navigation. Numbered-section runs ('1.1Introduction 1.2
    Gameplay 1.3 Builds'), mostly
    separator characters, or (>= 12 words) a long run of Title Case / stopword-free words with no
    sentence or clause punctuation."""
    words = text.split()
    if _DATA.search(text):
        return False
    if len(_NUMBERED.findall(text)) >= 2 and len(words) < 8 * len(_NUMBERED.findall(text)):
        return True
    if len(_SEP.findall(text)) * 12 > len(text):
        return True
    if len(words) >= 12:
        clauses = len(re.findall(r"[.!?,:;](?:\s|$)", text))
        stop = sum(1 for w in words if w.lower().strip(".,;:!?\"'()") in _STOP) / len(words)
        caps = sum(1 for w in words if w[:1].isupper() or w[:1].isdigit()) / len(words)
        if clauses <= len(words) / 40 and (stop < 0.1 or caps > 0.8):
            return True
    return False


_MD_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)|\[image:[^\]]*\]", re.I)
_MD_LINK = re.compile(r"\[([^\[\]]*)\]\([^)]*\)")


def vendor_blocks(text: str, size: int = PARAGRAPH_CHARS) -> str:
    """vendor text (excerpts / highlights / snippets) -> blank-line separated paragraphs for
    split_paragraphs: every long line is
    its own paragraph (cut at sentence ends into pieces of about `size` chars); consecutive short
    lines (score lines, step
    headings) are merged into one paragraph so they are not dropped as one-liners"""
    text = _MD_IMAGE.sub("", text or "")
    text = _MD_LINK.sub(r"\1", _MD_LINK.sub(r"\1", text))  # twice: a link inside a link's text
    text = re.sub(r"[ \t]{2,}", " ", text)
    out, short = [], []

    def flush():
        if short:
            out.append(" ".join(short))
            short.clear()

    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if len(line) < 50:
            short.append(line)
            if sum(len(x) + 1 for x in short) >= size:
                flush()
            continue
        flush()
        while len(line) > size * 1.3:
            r = line.rfind(" ", 0, size)
            cut = max((m.end() for m in re.finditer(r"[.!?]\s", line[: size + 40])), default=0) or (
                r if r > 0 else size
            )
            out.append(line[:cut].strip())
            line = line[cut:].strip()
        if line:
            out.append(line)
    flush()
    return "\n\n".join(out)


def split_paragraphs(markdown: str) -> list[str]:
    """prose paragraphs of a page: navigation, menus, link lists and one-word lines dropped"""
    out = []
    for raw in re.split(r"\n\s*\n", markdown or ""):
        raw = raw.strip()
        if not raw:
            continue
        links = len(_LINK.findall(raw))
        text = _clean(raw)
        if len(text) < 50 or len(text.split()) < 8:
            continue
        if links and links * 25 > len(text):
            continue  # mostly links: a menu / related list
        if len(re.findall(r"[.!?:;,]", text)) < 1 and len(text) < 120 and not _DATA.search(text):
            continue
        if is_navigation(text):
            continue
        out.append(text)
    return out


def select_paragraphs(
    query: str, pages: list[tuple[str, str]], budget: int = EXCERPT_CHARS
) -> tuple[list[dict], int]:
    """pages = [(site, markdown)] -> ([{site, text}] best first within `budget` chars, number of
    relevant paragraphs).
    BM25 over all paragraphs of all pages; a paragraph is relevant when it holds >= 2 query words
    (>= 1 when the query has 1-2)."""
    q = list(dict.fromkeys(w.removesuffix("'s") for w in content_words(query)))
    if not q:
        return [], 0
    paras = [(site, p) for site, md in pages for p in split_paragraphs(md)]
    if not paras:
        return [], 0
    docs = [[w.removesuffix("'s") for w in tokens(p)] for _, p in paras]
    n = len(docs)
    avg = sum(len(d) for d in docs) / n or 1.0
    df = {w: sum(1 for d in docs if w in d) for w in q}
    need = 1 if len(q) <= 2 else 2
    scored = []
    for (site, text), d in zip(paras, docs, strict=True):
        hit = [w for w in q if w in d]
        if len(hit) < need:
            continue
        score = 0.0
        for w in hit:
            tf = d.count(w)
            idf = math.log(1 + (n - df[w] + 0.5) / (df[w] + 0.5))
            score += idf * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * len(d) / avg))
        scored.append((score, site, text))
    scored.sort(key=lambda x: -x[0])
    out, used, per_site = [], 0, {}
    for _score, site, text in scored:
        if per_site.get(site, 0) >= 2:
            continue
        text = (
            text
            if len(text) <= PARAGRAPH_CHARS
            else text[:PARAGRAPH_CHARS].rsplit(" ", 1)[0] + "..."
        )
        cost = len(text) + len(site) + 4
        if used + cost > budget:
            room = budget - used - len(site) - 4
            if room < 120 or out and len(out) >= 4:
                continue
            text = text[:room].rsplit(" ", 1)[0] + "..."
            cost = len(text) + len(site) + 4
        out.append({"site": site, "text": text})
        used += cost
        per_site[site] = per_site.get(site, 0) + 1
    return out, len(scored)


# ------------------------------------------------------------------ engine health
class EngineHealth:
    """engines that errored / returned nothing are tried last for `demote_s` seconds"""

    def __init__(self, demote_s: float = 600.0, clock=time.monotonic):
        self.demote_s, self.clock = demote_s, clock
        self.until: dict[str, float] = {}
        self.info: dict[str, dict] = {}

    def _rec(self, e):
        return self.info.setdefault(
            e,
            {
                "ok": 0,
                "fail": 0,
                "zero_streak": 0,
                "last_ok": None,
                "last_fail": None,
                "reason": "",
            },
        )

    def ok(self, e):
        r = self._rec(e)
        r["ok"] += 1
        r["zero_streak"] = 0
        r["last_ok"] = time.time()
        self.until.pop(e, None)

    def fail(self, e, reason="error"):
        r = self._rec(e)
        r["fail"] += 1
        r["last_fail"] = time.time()
        r["reason"] = str(reason)[:80]
        self.until[e] = self.clock() + self.demote_s

    def zero(self, e):
        r = self._rec(e)
        r["zero_streak"] += 1
        if r["zero_streak"] >= SILENT_ZERO_STRIKES:
            self.fail(e, "returned nothing")

    def demoted(self, e) -> bool:
        t = self.until.get(e)
        if t is None:
            return False
        if self.clock() >= t:
            self.until.pop(e, None)
            self._rec(e)["zero_streak"] = 0
            return False
        return True

    def order(self, engines: list[str]) -> tuple[list[str], list[str]]:
        """(healthy, demoted), each in the given order"""
        healthy = [e for e in engines if not self.demoted(e)]
        return healthy, [e for e in engines if e not in healthy]

    def health(self) -> dict:
        now = self.clock()
        engines = {
            e: {
                **r,
                "demoted_for_s": round(max(0.0, self.until.get(e, 0) - now))
                if self.demoted(e)
                else 0,
            }
            for e, r in self.info.items()
        }
        down = sorted(e for e, r in engines.items() if r["demoted_for_s"])
        return {
            "engines": engines,
            "down": down,
            "all_down": bool(engines) and len(down) == len(engines),
        }


SHARED_HEALTH = EngineHealth()


# ------------------------------------------------------------------ the search
@dataclass
class SearchResult:
    query: str
    results: list[dict] = field(default_factory=list)  # {title, snippet, url}
    summary: str = ""  # SearXNG infobox, if any
    excerpts: list[dict] = field(default_factory=list)  # {site, text}
    relevant: int = 0  # relevant page paragraphs found
    thin: bool = False
    research: bool = False
    cached: bool = False
    failed: bool = False  # nothing came back and something errored
    pages_read: int = 0
    source: str = ""  # "vendor" = excerpts came from the search results' own text (no page read)
    pages_tried: int = 0
    engines: list[str] = field(default_factory=list)
    time_range: str | None = None
    ms: dict = field(default_factory=dict)
    note: str = ""


_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def _drop_cjk(query: str, raw: list[dict]) -> list[dict]:
    """Bing on a non-US IP mixes Chinese dictionary pages into English queries: drop them (all of
    them dropped: keep the list as it was)"""
    if not query.isascii():
        return raw
    return [
        x for x in raw if not _CJK.search((x.get("title") or "") + (x.get("content") or "")[:80])
    ] or raw


class WebSearch:
    def __init__(
        self,
        searxng_url: str,
        engines: str | list[str],
        firecrawl_url: str = "",
        deadline_s: float = 2.5,
        results: int = 5,
        timeout_s: float = 2.5,
        health: EngineHealth | None = None,
        clock=time.monotonic,
        demote_min: float = 10.0,
        budget_s: float = 4.0,
    ):
        self.url = searxng_url
        eng = [
            e.strip()
            for e in (engines.split(",") if isinstance(engines, str) else engines)
            if e.strip()
        ]
        self.engines = eng + [e for e in FALLBACK_ENGINES if e not in eng]
        self.firecrawl = (firecrawl_url or "").rstrip("/")
        self.deadline_s, self.n_results, self.timeout_s, self.clock = (
            deadline_s,
            results,
            timeout_s,
            clock,
        )
        # one total time budget for the whole web_search (SearXNG passes + retry + page read)
        self.budget_s = budget_s
        self.health_ = health if health is not None else SHARED_HEALTH
        self.health_.demote_s = demote_min * 60
        self._cache: list[tuple[frozenset, float, SearchResult]] = []

    def health(self) -> dict:
        return self.health_.health()

    # ---- cache
    def _cached(self, key):
        now = self.clock()
        self._cache = [c for c in self._cache if now - c[1] < CACHE_TTL_S]
        for k, _, r in self._cache:
            if k == key or (k and key and len(k & key) / len(k | key) >= NEAR_SAME):
                return r
        return None

    # ---- SearXNG
    async def _query(self, http, q, engines, time_range) -> tuple[list[dict], list, list[dict]]:
        """one SearXNG call -> (results, unresponsive [[engine, reason]], infoboxes); raises on
        transport errors"""
        params = {"q": q, "format": "json", "engines": ",".join(engines), "language": "en"}
        if time_range:
            params["time_range"] = time_range
        import aiohttp

        async with http.get(
            self.url, params=params, timeout=aiohttp.ClientTimeout(total=self.timeout_s)
        ) as r:
            if r.status != 200:
                raise RuntimeError(f"searxng {r.status}")
            d = await r.json()
        return d.get("results") or [], d.get("unresponsive_engines") or [], d.get("infoboxes") or []

    def _learn(self, asked, results, unresponsive):
        got = {e for x in results for e in ([x.get("engine")] + list(x.get("engines") or [])) if e}
        bad = {str(u[0]): (u[1] if len(u) > 1 else "") for u in unresponsive if u}
        for e in asked:
            if e in bad:
                self.health_.fail(e, bad[e])
            elif e in got:
                self.health_.ok(e)
            elif results:
                self.health_.zero(e)  # others answered, this one was silent
        # nobody answered and nobody said why: no engine is blamed (could be a query nobody knows)

    async def _searx(
        self, http, q, time_range, until: float
    ) -> tuple[list[dict], list[dict], list[str], bool]:
        """-> (results, infoboxes, engines that were asked, any call errored). Every call is capped
        by what is left of the budget (`until`, on self.clock). A call that times out demotes the
        engines it asked (except the fallback ones) and the next call asks only the fallback engine
        (once): one hanging upstream must not fail every search."""
        healthy, demoted = self.health_.order(self.engines)
        attempts = [a for a in (healthy, demoted) if a]
        errored, asked_all, retried = False, [], False
        while attempts:
            asked = attempts.pop(0)
            left = until - self.clock()
            if left < MIN_CALL_S:
                errored = (
                    errored or not asked_all
                )  # no time to ask at all = a failed search, not "no results"
                break
            try:
                res, unresp, boxes = await asyncio.wait_for(
                    self._query(http, q, asked, time_range), min(self.timeout_s, left)
                )
            except Exception as e:  # noqa: BLE001 -- the reply must go on
                errored = True
                if isinstance(e, (asyncio.TimeoutError, TimeoutError)):
                    blame = [x for x in asked if x not in FALLBACK_ENGINES] or asked
                    for x in blame:
                        self.health_.fail(x, "timeout")
                    only = [x for x in FALLBACK_ENGINES if x in asked]
                    attempts = (
                        [only] if (only and len(asked) > 1 and not retried) else []
                    )  # the healthiest engine alone, once
                    retried = True
                continue
            asked_all += asked
            self._learn(asked, res, unresp)
            if res:
                return res, boxes, asked, errored
        return [], [], asked_all, errored

    # ---- Firecrawl
    async def _scrape_one(self, http, url) -> tuple[str, str] | None:
        import aiohttp

        ms = int(self.deadline_s * 1000)
        try:
            async with http.post(
                self.firecrawl + "/v2/scrape",
                json={"url": url, "formats": ["markdown"], "onlyMainContent": True, "timeout": ms},
                timeout=aiohttp.ClientTimeout(total=self.deadline_s + 0.5),
            ) as r:
                if r.status != 200:
                    return None
                j = await r.json()
            md = ((j.get("data") or {}).get("markdown") or "") if j.get("success") else ""
            return (url, md) if md else None
        except Exception:  # noqa: BLE001
            return None

    async def scrape(
        self, http, urls: list[str], deadline_s: float | None = None
    ) -> list[tuple[str, str]]:
        """read the pages in parallel; whatever finished inside the hard total deadline is returned
        (never raises)"""
        if not self.firecrawl or not urls:
            return []
        tasks = [asyncio.ensure_future(self._scrape_one(http, u)) for u in urls]
        with contextlib.suppress(Exception):
            await asyncio.wait(tasks, timeout=self.deadline_s if deadline_s is None else deadline_s)
        out = []
        for t in tasks:
            if t.done() and not t.cancelled():
                try:
                    r = t.result()
                except Exception:  # noqa: BLE001
                    r = None
                if r:
                    out.append(r)
            else:
                t.cancel()
        return out

    # ---- everything
    async def search(
        self, http, query: str, fetch=None, searx_fallback: bool = False
    ) -> SearchResult:
        """fetch: optional async () -> {"infoboxes": [...], "results": [{title, content, url}]}
        replacing SearXNG (serper / brave); the pages are then read the same way.
        searx_fallback (keyless): when fetch gave nothing, ask SearXNG with whatever budget is
        left. Never raises."""
        try:
            return await self._search(http, query, fetch, searx_fallback)
        except Exception as e:  # noqa: BLE001 -- never into the turn
            return SearchResult(
                query=query, failed=True, note=f"search failed ({type(e).__name__})"
            )

    async def _raw(self, http, query, fetch, searx_fallback, until, R):
        """the raw results, infoboxes and whether a pass errored: the backend's fetch, else (or,
        with searx_fallback, when it gave nothing) SearXNG; sets R.engines and R.time_range"""
        errored = False
        if fetch is not None:
            try:
                d = await fetch()
                raw, boxes = d.get("results") or [], d.get("infoboxes") or []
                if d.get("engine"):
                    R.engines = [d["engine"]]
            except Exception:  # noqa: BLE001
                raw, boxes, errored = [], [], True
            if not raw and searx_fallback:
                # amd-port: keyless search: every vendor failed -> SearXNG (budget permitting);
                # whether it failed is now up to SearXNG ('no results' if it answers cleanly)
                fetch, errored = None, False
        if fetch is None:
            tr_ = freshness(query)
            raw, boxes, R.engines, e1 = await self._searx(http, query, tr_, until)
            errored = errored or e1
            R.time_range = tr_ if raw else None
            if not raw and tr_:  # too narrow a window for this query: ask again without it
                raw, boxes, R.engines, e2 = await self._searx(http, query, None, until)
                errored = errored or e2  # a timed-out pass is "couldn't check", not "found nothing"
        return raw, boxes, errored

    async def _search(self, http, query, fetch, searx_fallback=False) -> SearchResult:
        t0 = self.clock()
        until = t0 + self.budget_s
        key = normalize_query(query)
        hit = self._cached(key)
        if hit is not None:
            return SearchResult(**{**hit.__dict__, "cached": True, "ms": {"total": 0}})
        R = SearchResult(query=query, research=is_research(query))
        raw, boxes, errored = await self._raw(http, query, fetch, searx_fallback, until, R)
        R.ms["search"] = round((self.clock() - t0) * 1000)
        raw = _drop_cjk(query, raw)[: max(self.n_results, MAX_PAGES + 3)]
        for box in boxes:
            if box.get("content"):
                R.summary = re.sub(r"\s+", " ", box["content"]).strip()[:400]
                break
        texts = [
            x.get("text") or "" for x in raw
        ]  # full vendor text (keyless); SearXNG / serper / brave have none
        R.results = [
            {
                "title": (x.get("title") or "").strip(),
                "url": x.get("url") or "",
                "snippet": re.sub(r"\s+", " ", x.get("content") or "").strip(),
            }
            for x in raw
        ]
        R.failed = not R.results and errored
        if not R.results:
            R.thin = True
            R.note = "search failed" if R.failed else "no results"
            return R  # not cached: the next try may work
        if (
            sum(len(t) for t in texts[:3]) >= RICH_CHARS
        ):  # rich results: select from their own text, no page read
            vend = [
                (site_name(x["url"]), vendor_blocks(t))
                for x, t in zip(R.results, texts, strict=True)
                if t
            ]
            R.excerpts, R.relevant = select_paragraphs(query, vend)
            if R.excerpts:
                R.source, R.thin = "vendor", R.relevant < 1
                R.ms["scrape"] = 0
                R.ms["total"] = round((self.clock() - t0) * 1000)
                self._cache.append((key, self.clock(), R))
                return R  # nothing relevant in the vendor text: read the pages as usual
        # read the best pages
        urls = pick_urls(R.results) if self.firecrawl else []
        R.pages_tried = len(urls)
        t1 = self.clock()
        pages = await self.scrape(http, urls, max(0.0, min(self.deadline_s, until - self.clock())))
        R.ms["scrape"] = round((self.clock() - t1) * 1000)
        R.pages_read = len(pages)
        sites = {u: site_name(u) for u in urls}
        R.excerpts, R.relevant = select_paragraphs(query, [(sites[u], md) for u, md in pages])
        if R.pages_read:
            R.thin = R.relevant < 2
        else:  # Firecrawl off / down / slow: judge the snippets
            q = set(content_words(query))
            good = [
                x
                for x in R.results
                if len(x["snippet"]) >= 80
                and len(q & set(content_words(x["title"] + " " + x["snippet"])))
                >= max(1, min(2, len(q)))
            ]
            R.thin = len(good) < 3
            if self.firecrawl and urls:
                R.note = "pages not read (slow or down): snippets only"
        R.ms["total"] = round((self.clock() - t0) * 1000)
        self._cache.append((key, self.clock(), R))
        return R

    def should_dig(self, R: SearchResult) -> bool:
        if freshness(R.query) in ("day", "week"):
            # a score / weather / today answer that arrives 20 s late is worse than a short one
            return False
        return R.thin or R.research  # a cached result still owes its dig: _dug caps it per question

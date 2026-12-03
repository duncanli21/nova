"""Conversation digests, Nova's short-term memory.

When a conversation closes with at least `digest_min_turns` user turns and `auto` is on, the helper
(in the background, never on the reply path) writes a digest: topics, open loops / promises, a
summary of at most 400 characters. It is stored in nova.db with the time. The next session's
prompt gets the newest digests of the last `digest_days` days within `digest_chars` characters
(`block`); recall_conversations(query?, days?) searches all of them (`recall`).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import re

from speakrail.plugin_api import when

from .facts import NO_ANSWER, user_turns
from .store import Store

MAX_SUMMARY = 400
# The helper's time limit for one digest, as the old code gave it.
DIGEST_LIMIT_S = 90

# A backslash at a line's end joins it to the next line: the helper sees each paragraph as one line.
PROMPT = """Write a digest of a just-finished voice conversation between {name} (a voice \
assistant) and someone in the household (nobody is identified). Speech recognition made the \
transcript: names and words may be wrong, be careful.

TRANSCRIPT:
{transcript}

Output ONLY a JSON object {{"topics": ["...", "..."], "open_loops": ["..."], "summary": "..."}}.
- topics: 1-4 short keywords or phrases.
- open_loops: things promised, left undecided or to be followed up (a reminder set, "I'll look \
into it", a question left open). Usually empty.
- summary: 2-4 plain sentences, at most {n} characters, what was talked about and decided. No \
passwords, codes, card or account numbers, addresses or health details."""


def _list(v) -> list[str]:
    return [
        re.sub(r"\s+", " ", str(x)).strip()
        for x in (v if isinstance(v, list) else [])
        if isinstance(x, (str, int, float)) and str(x).strip()
    ]


def parse(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        j = json.loads(m.group(0)) if m else None
    except ValueError:
        return None
    if not isinstance(j, dict) or not str(j.get("summary") or "").strip():
        return None
    summary = re.sub(r"\s+", " ", str(j["summary"])).strip()
    if len(summary) > MAX_SUMMARY:
        summary = summary[: MAX_SUMMARY - 1].rsplit(" ", 1)[0].rstrip(".,; ") + "…"
    return {
        "topics": _list(j.get("topics"))[:4],
        "open_loops": _list(j.get("open_loops"))[:3],
        "summary": summary,
    }


async def create(store: Store, ask, hist, session: str = "", *, name: str, min_turns: int) -> dict:
    """one digest (awaitable; tests call it directly): {id, ...} stored, or {skipped: why} /
    {error: why}. `ask(prompt, limit_s)` is the helper's answer or None."""
    n = user_turns(hist)
    if n < min_turns:
        return {"skipped": "too short"}
    transcript = "\n".join(str(line)[:400] for line in list(hist)[-80:])
    text = await ask(PROMPT.format(name=name, transcript=transcript, n=MAX_SUMMARY), DIGEST_LIMIT_S)
    if text is None:
        return {"error": NO_ANSWER}
    d = parse(text)
    if d is None:
        return {"error": "unreadable answer"}
    did = await asyncio.to_thread(
        store.add_digest,
        session,
        "household",
        "; ".join(d["topics"]),
        "; ".join(d["open_loops"]),
        d["summary"],
        n,
    )
    return {"id": did, **d}


# ------------------------------------------------------------------ reading
def _dt(ts: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(ts, when.home_tz())


def short_when(ts: float, now: datetime.datetime | None = None) -> str:
    d, now = _dt(ts), now or when.now()
    day = (
        "today"
        if d.date() == now.date()
        else "yesterday"
        if (now.date() - d.date()).days == 1
        else d.strftime("%a")
    )
    return f"{day} {d.strftime('%-I%p').lower()}"


def block(store: Store, *, days: float, chars: int, exclude_after: float | None = None) -> str:
    """the prompt block: the newest digests of the last `days` days, newest first, within `chars`;
    '' when none. exclude_after: skip digests newer than this (the raw tail of a just-ended
    conversation is used instead)"""
    if days <= 0 or chars <= 0:
        return ""
    rows = store.digests(days=days, before=exclude_after, limit=12)
    head = "Recent conversations, newest first (from anyone in the house): "
    budget = chars - len(head)
    parts = []
    for r in rows:
        t = f"[{short_when(r['created'])}] {r['summary']}" + (
            f" Open: {r['open_loops']}." if r["open_loops"] else ""
        )
        sep = 1 if parts else 0
        if len(t) + sep > budget:
            if parts or budget < 60:
                break
            t = t[: budget - 1].rsplit(" ", 1)[0] + "…"  # the newest one alone is too long: cut it
        parts.append(t)
        budget -= len(t) + sep
    return head + " ".join(parts) if parts else ""


def recall(store: Store, query: str = "", days=None) -> dict:
    """the recall_conversations tool"""
    try:
        d = float(days) if days not in (None, "", 0) else None
    except (TypeError, ValueError):
        d = None
    rows = store.search_digests(query, d, limit=5)
    out = [
        {
            "when": _dt(r["created"]).strftime("%A %B %-d, %-I:%M %p"),
            "topics": r["topics"],
            "open": r["open_loops"],
            "summary": r["summary"],
        }
        for r in rows
    ]
    return {"conversations": out, "count": len(out)}

"""Nova's long-term memory tools: remember / recall / forget / recall_conversations, and the
extraction of lasting facts after a conversation. Storage is store.py (SQLite facts, FTS recall,
history kept); digests.py writes and searches the conversation digests.

remember(fact, category?, importance?, replaces?)  recall(query?)  forget(fact)
recall_conversations(query?, days?)
Nova does not know who is talking: every fact is a house fact, written as said (a name appears
only when it was spoken) and recalled for anyone.

The extractor asks the helper after a session with at least 3 user turns and gets structured ops
against the CURRENT facts (add / update id / supersede id), so it stops duplicating. Every change
goes to memory.jsonl in the plugin's data folder.
"""

from __future__ import annotations

import asyncio
import json
import re

from .store import Store, _norm, clean, current

REMEMBER_TOOL, RECALL_TOOL, FORGET_TOOL = "remember", "recall", "forget"
RECALL_CONV_TOOL = "recall_conversations"
MAX_ADDS = 5
# A conversation needs this many user turns to be worth an extraction, and the helper this long
# to answer one: both as the old code had them.
EXTRACT_MIN_TURNS = 3
EXTRACT_LIMIT_S = 120
# The error of a job whose helper gave nothing; the helper's own failure is already logged.
NO_ANSWER = "no usable answer from the helper"

REMEMBER_SPEC = {
    "domain": "productivity",
    "mode": "sync",
    "args": {
        "fact": "string",
        "category?": "string",
        "importance?": "integer",
        "replaces?": "string",
    },
    "arg_descriptions": {
        "fact": "one short sentence, as the user said it: a name only if they spoke one, "
        "e.g. 'takes coffee black' or 'Sam is allergic to peanuts'",
        "category": "optional one word: preference, routine, plan, people, home, work",
        "importance": "1-3; 3 only when the user says it matters a lot or asks you to always "
        "keep it in mind",
        "replaces": "when it corrects or updates an earlier fact, that fact as you know it, "
        "e.g. 'lives in Paris'",
    },
    "returns": "{saved: true, fact} or {saved: false, reason}",
    "description": "Keep something about the user in long-term memory for future conversations. "
    "Use it when the user says 'remember that...', 'note that I...', 'keep in mind...' or states "
    "a lasting preference, plan or fact about themselves and asks you to keep it. Not for "
    "one-off to-dos or reminders. Then say briefly that you will remember.",
}
RECALL_SPEC = {
    "domain": "productivity",
    "mode": "sync",
    "args": {"query?": "string"},
    "arg_descriptions": {
        "query": "a few keywords about what to look up, e.g. 'coffee' or 'trip'; empty = the "
        "newest facts"
    },
    "returns": "{facts: [text], count}",
    "description": "Look up what you remember about the user from long-term memory. Use it for "
    "'what do you know about me', 'do you remember that I...', 'what did I tell you about...'. "
    "Answer only from the result.",
}
FORGET_SPEC = {
    "domain": "productivity",
    "mode": "sync",
    "args": {"fact": "string"},
    "arg_descriptions": {
        "fact": "what to forget, as the user said it, e.g. 'my coffee preference'"
    },
    "returns": "{forgot: text} or {forgot: false, reason}",
    "description": "Stop remembering one fact about the user. Use it for 'forget that...', "
    "'stop remembering...', 'that's not true anymore, forget it'. Do not ask for confirmation.",
}
RECALL_CONV_SPEC = {
    "domain": "productivity",
    "mode": "sync",
    "args": {"query?": "string", "days?": "integer"},
    "arg_descriptions": {
        "query": "a few keywords about the conversation, e.g. 'trip' or 'car'; empty = the most "
        "recent ones",
        "days": "only conversations from the last so-many days (default: all that are kept)",
    },
    "returns": "{conversations: [{when, topics, open, summary}], count}",
    "description": "Look up what was talked about in earlier conversations (short summaries). "
    "Use it for 'what did we talk about yesterday', 'what was that thing we discussed "
    "about...', 'did I tell you about...'. Answer only from the result.",
}

PREFIX = "What you remember about the household from earlier conversations: "


# ------------------------------------------------------------------ the store, as plain text
def fact_texts(store: Store) -> list[str]:
    """the current fact texts, oldest first (everyone's)"""
    c = store.connect()
    try:
        return [r["text"] for r in current(c)]
    finally:
        c.close()


def add_fact(
    store: Store, fact, source="tool", session="", *, category="", importance=2, replaces=""
) -> dict:
    src = "auto" if source == "auto" else "user"
    if replaces:
        old = store.best_match(replaces)
        if old is not None:
            r = store.supersede(
                old["id"],
                fact,
                source=src,
                session=session,
                importance=importance if importance != 2 else None,
                category=category or None,
            )
            if r.get("saved"):
                return {"saved": True, "fact": r["fact"], "replaced": r["replaced"], "id": r["id"]}
            if r.get("reason") != "no such current fact":
                return {
                    "saved": False,
                    **{k: v for k, v in r.items() if k in ("reason", "existing")},
                }
    r = store.add(
        fact,
        category=category,
        importance=importance,
        source=src,
        session=session,
        audit_source=source,
    )
    return {k: v for k, v in r.items() if k in ("saved", "fact", "reason", "existing")}


def search(store: Store, query="", limit=8) -> list[str]:
    return [r["text"] for r in store.search(query, limit)]


def remove_best(store: Store, fact, source="tool", session="", exact=False) -> dict:
    q = clean(fact)
    if exact:
        c = store.connect()
        try:
            hit = next((r for r in current(c) if _norm(r["text"]) == _norm(q)), None)
        finally:
            c.close()
    else:
        hit = store.best_match(q)
    if hit is None:
        return {"forgot": False, "reason": "nothing matching"}
    return store.forget(hit["id"], source="auto" if source == "auto" else "user", session=session)


# ------------------------------------------------------------------ the system-prompt block
def prompt_block(store: Store) -> str:
    """'What you remember ...' for the system prompt (facts within max_chars), or ''"""
    fs = store.prompt_facts()
    if not fs:
        return ""
    return PREFIX + "; ".join(fs)


# ------------------------------------------------------------------ automatic extraction
# A backslash at a line's end joins it to the next line: the helper sees each paragraph as one line.
PROMPT = """You maintain the long-term memory of {name}, a voice assistant for a household, \
from conversations in its home.
CURRENT MEMORY (id, fact):
{existing}

TRANSCRIPT of a just-finished voice conversation (speech recognition: names and words may be \
wrong, be careful; "User" lines are whoever spoke; nobody is identified):
{transcript}

Output ONLY a JSON object {{"ops": [...]}}. Each op is one of
  {{"op": "add", "text": "...", "category": "preference|routine|plan|people|home|work", \
"importance": 1-2}}
  {{"op": "update", "id": N, "text": "..."}}      the same fact, now said better or with a new \
detail (the old text is kept as history)
  {{"op": "supersede", "id": N, "text": "..."}}   the fact is now wrong; the new text replaces it \
(no text = just retire it)
Rules: at most {n} adds, each a short sentence of a LASTING fact the user clearly said, written as \
said: use a name only when the user spoke one ("Sam is allergic to peanuts"), otherwise no name \
("is allergic to peanuts", "likes the thermostat at 20"); never guess who was talking. \
Preferences, people in their life, plans, home/setup, routines. Skip small talk, one-off \
questions, passing moods, anything already in the memory (use update instead of a duplicate), \
anything private about other people, and secrets (passwords, codes, card or account numbers, \
addresses, health details). Use update / supersede only with an id from the list. When unsure, \
leave it out. An empty list is the normal, expected answer."""


def user_turns(hist) -> int:
    return sum(1 for line in hist if str(line).startswith("User:"))


def readable(text: str) -> bool:
    """whether the answer holds a JSON object: an empty list of ops is an answer, junk is not"""
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        return isinstance(json.loads(m.group(0)) if m else None, dict)
    except ValueError:
        return False


def parse_ops(text: str) -> list[dict]:
    """the helper's answer -> [{op, ...}]; also reads the old {"add": [...], "remove": [...]}
    shape"""
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        j = json.loads(m.group(0)) if m else {}
    except ValueError:
        return []
    if not isinstance(j, dict):
        return []
    ops = []
    for o in j.get("ops") or []:
        if isinstance(o, dict) and o.get("op") in ("add", "update", "supersede"):
            ops.append(o)
    for r in j.get("remove") or []:  # removals first: a replacement must not read as a duplicate
        if isinstance(r, (str, int, float)):
            ops.append({"op": "remove", "text": str(r)})
    for a in j.get("add") or []:
        if isinstance(a, (str, int, float)):
            ops.append({"op": "add", "text": str(a)})
    return ops


def parse_result(text: str) -> tuple[list[str], list[str]]:
    """(adds, removes) as plain strings: the legacy view of parse_ops"""
    ops = parse_ops(text)
    return (
        [str(o.get("text")) for o in ops if o.get("op") == "add" and o.get("text")],
        [str(o.get("text")) for o in ops if o.get("op") == "remove" and o.get("text")],
    )


def apply_ops(store: Store, ops: list[dict], session="") -> dict:
    """apply the helper's ops against the current facts; never duplicates, never touches pinned
    facts, never removes anything for good"""
    added, updated, removed = [], [], []
    n_add = 0
    for o in ops:
        kind, text = o.get("op"), o.get("text")
        try:
            if kind == "add":
                if n_add >= MAX_ADDS or not text:
                    continue
                n_add += 1
                imp = o.get("importance")
                imp = (
                    imp if isinstance(imp, int) and 1 <= imp <= 2 else 2
                )  # an extractor never pins
                r = store.add(
                    text,
                    category=str(o.get("category") or ""),
                    importance=imp,
                    source="auto",
                    session=session,
                )
                if r.get("saved"):
                    added.append(r["fact"])
            elif kind in ("update", "supersede"):
                r = store.supersede(
                    int(o.get("id")), text, source="auto", session=session, protect_pinned=True
                )
                if r.get("saved"):
                    updated.append(r["fact"])
                elif r.get("replaced"):
                    removed.append(r["replaced"])
            elif kind == "remove" and text:
                r = remove_best(store, text, exact=True, source="auto", session=session)
                if r.get("forgot"):
                    removed.append(r["forgot"])
        except (TypeError, ValueError):
            continue
    return {"add": added, "update": updated, "remove": removed}


async def extract(store: Store, ask, hist, session="", *, name: str) -> dict:
    """one extraction (awaitable; tests call it directly). Applies the helper's ops to the store,
    returns what changed. `ask(prompt, limit_s)` is the helper's answer or None."""
    cur = await asyncio.to_thread(store.current_facts)
    existing = "\n".join(f"[{r['id']}] {r['text']}" for r in cur) or "(empty)"
    transcript = "\n".join(str(line)[:400] for line in list(hist)[-60:])
    text = await ask(
        PROMPT.format(name=name, existing=existing, transcript=transcript, n=MAX_ADDS),
        EXTRACT_LIMIT_S,
    )
    if text is None:
        return {"error": NO_ANSWER}
    ops = parse_ops(text)
    applied = await asyncio.to_thread(apply_ops, store, ops, session)
    # An answer with no JSON object is nothing to apply, as an empty list is; only the job says so.
    return {**applied, "ops": ops, **({} if readable(text) else {"unreadable": True})}

"""Memory: the facts the assistant keeps (remember, recall, forget), short summaries of earlier
conversations (recall_conversations and a prompt block), and the tail of the last conversation for
a reconnect. Settings: max_chars, auto, digest_days, digest_chars, digest_min_turns,
continuity_min. No secrets. With `auto` on, each finished conversation is sent to whatever fills
the helper slot, to write its summary and to pick out lasting facts."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import NamedTuple

from speakrail.plugin_api import Plugin

from . import continuity, digests, facts
from .store import BUSY_TIMEOUT_S, Store

plugin = Plugin()

# Time limits of a whole tool call, from what the old code allowed: the store waits up to
# BUSY_TIMEOUT_S for another writer at every step that writes, and a call opens it up to three
# times (the first open also writes, to make the tables). Added to each: the waits are summed at
# their own limits, so a call cut at exactly that sum would lose the race against the last one.
CALL_MARGIN_S = 2
RECALL_CALL_TIMEOUT_S = BUSY_TIMEOUT_S + CALL_MARGIN_S
FORGET_CALL_TIMEOUT_S = 2 * BUSY_TIMEOUT_S + CALL_MARGIN_S
REMEMBER_CALL_TIMEOUT_S = 3 * BUSY_TIMEOUT_S + CALL_MARGIN_S
# Added to a helper's own limit before giving up on one that ignores it.
HELPER_MARGIN_S = 5
# Where last_session.json is, in the plugin's data folder; an old one elsewhere is not read.
TAIL_FILE = "last_session.json"
# The most characters of the facts block (its sentence and all) that core will put in a prompt:
# core's default for plugin_fact_max_chars, which a plugin cannot read.
FACT_BLOCK_LIMIT = 4000
# The panel's one action, which is the old drawer button's.
FORGET_LABEL, FORGET_CONFIRM = "Forget", "Forget this?"
BAD_ID = {"error": "id must be a number"}

# The one service of this load of the plugin (the module is imported afresh at each load): made on
# first use and never replaced, because a second store on the same files would race the first.
# `app` is the AppContext of server_start, which work that outlives a session is spawned from.
_shared: dict[str, object] = {}
_build = threading.Lock()  # a panel runs in a thread, beside the event loop


class Tail(NamedTuple):
    """What the last conversation adds to a prompt: its tail as a fact, and the time after which
    a digest is left out because the tail shows it instead."""

    text: str | None
    exclude_after: float | None


class Service:
    """What the tools, facts, panel and handlers share: one store, the settings, one lock."""

    def __init__(self, ctx):
        c = ctx.config
        folder = ctx.data_dir
        self.log = ctx.log
        self.name = ctx.assistant_name
        self.auto = c["auto"]
        self.digest_days = c["digest_days"]
        self.digest_chars = c["digest_chars"]
        self.digest_min_turns = c["digest_min_turns"]
        self.continuity_min = c["continuity_min"]
        self.store = Store(folder, self.name, ctx.log, c["max_chars"])
        self.tail_path = str(folder / TAIL_FILE)
        # Not keyed by session: two unlogged sessions have the same id.
        self.extracting = asyncio.Lock()
        self._shared_tail: tuple[tuple[int, bool], Tail] | None = None

    # ------------------------------------------------------------------ the last conversation
    def _tail(self, ctx) -> Tail:
        """One clock read and one file read for a prompt: the digest fact and the continuity fact
        both need to know whether the tail shows."""
        if ctx.resets or ctx.summarised:
            return Tail(None, None)
        now = time.time()
        try:
            text = continuity.fact(self.tail_path, self.continuity_min, self.log, now=now)
        except Exception as e:  # a broken tail never stops a prompt
            self.log.warning("the last conversation could not be shown: %s", type(e).__name__)
            return Tail(None, None)
        return Tail(text, now - self.continuity_min * 60 if text else None)

    def share_tail(self, ctx) -> Tail:
        """Worked out by the digest fact, which comes first, for the continuity fact to take."""
        tail = self._tail(ctx)
        self._shared_tail = ((ctx.resets, ctx.summarised), tail)
        return tail

    def take_tail(self, ctx) -> Tail:
        shared, self._shared_tail = self._shared_tail, None
        if shared is not None and shared[0] == (ctx.resets, ctx.summarised):
            return shared[1]
        return self._tail(ctx)

    # ------------------------------------------------------------------ the helper
    def asker(self, app):
        """`ask(prompt, limit_s)`: the helper's text answer, or None with one line logged when
        nothing holds the slot or the helper raised, hung or answered with something else."""

        async def ask(prompt: str, limit_s: float) -> str | None:
            helper = app.slot("helper")
            if helper is None:
                self.log.warning("no helper is on: the conversation was not summarised")
                return None
            try:
                text = await asyncio.wait_for(
                    helper.ask(prompt, limit_s), limit_s + HELPER_MARGIN_S
                )
            except TimeoutError:
                self.log.warning("the helper did not answer in time")
                return None
            except Exception as e:  # whatever the helper did, the conversation is over
                self.log.warning("the helper failed: %s", type(e).__name__)
                return None
            if not isinstance(text, str):
                self.log.warning("the helper's answer was not text")
                return None
            return text

        return ask

    # ------------------------------------------------------------------ after a conversation
    def session_ended(self, ctx, transcript, app) -> None:
        """Save the tail for a reconnect; with auto on, spawn the digest and the extraction from
        the server's own context, so they outlive this session."""
        session = ctx.session_id
        lines = list(transcript)
        if self.auto:
            wanted = {
                "digest": facts.user_turns(lines) >= self.digest_min_turns,
                "extraction": facts.user_turns(lines) >= facts.EXTRACT_MIN_TURNS,
            }
            if app is None and any(wanted.values()):
                self.log.warning("no server start was seen: nothing was scheduled")
            elif app is not None:
                if wanted["digest"]:
                    app.spawn(self._digest_job(app, lines, session))
                if wanted["extraction"]:
                    app.spawn(self._extraction_job(app, lines, session))
        if self.continuity_min > 0:
            continuity.save(ctx.transcript(continuity.KEEP_LINES), self.tail_path, self.log)

    async def _digest_job(self, app, lines, session) -> None:
        try:
            result = await digests.create(
                self.store,
                self.asker(app),
                lines,
                session,
                name=self.name,
                min_turns=self.digest_min_turns,
            )
        except Exception as e:  # a background job must not end noisily
            self.log.warning("the digest of %s failed: %s", session, type(e).__name__)
            return
        self._report("digest", session, result)

    async def _extraction_job(self, app, lines, session) -> None:
        async with self.extracting:
            try:
                result = await facts.extract(
                    self.store, self.asker(app), lines, session, name=self.name
                )
            except Exception as e:  # the store failed, not the helper
                self.store.audit(
                    "auto-error",
                    remove=["(error)"],
                    session=session,
                    error=f"{type(e).__name__}: {e}"[:200],
                )
                return
        self._report("extraction", session, result)

    def _report(self, job: str, session: str, result: dict) -> None:
        # No answer at all was logged already, by the helper or `asker`.
        problem = result.get("error") or ("unreadable answer" if result.get("unreadable") else None)
        if problem not in (None, facts.NO_ANSWER):
            self.log.warning("the %s of %s: %s", job, session, problem)


def _service(ctx) -> Service:
    with _build:
        if "service" not in _shared:
            _shared["service"] = Service(ctx)
        return _shared["service"]


@plugin.check
def blocks_fit(ctx) -> str | None:
    # The digests block keeps its heading within digest_chars; the facts block adds it to max_chars.
    sizes = {
        "max_chars": ctx.config["max_chars"] + len(facts.PREFIX),
        "digest_chars": ctx.config["digest_chars"],
    }
    for key, size in sizes.items():
        if size > FACT_BLOCK_LIMIT:
            return (
                f"{key} is too large: its block could pass the {FACT_BLOCK_LIMIT} characters a "
                "prompt fact may have, and would then be left out"
            )
    return None


# ---- tools


@plugin.tool(
    facts.REMEMBER_TOOL, facts.REMEMBER_SPEC, stateful=True, timeout_s=REMEMBER_CALL_TIMEOUT_S
)
async def remember(ctx, fact="", category="", importance=2, replaces=""):
    try:
        imp = int(importance)
    except (TypeError, ValueError):
        imp = 2
    return await asyncio.to_thread(
        facts.add_fact,
        _service(ctx).store,
        fact,
        category=str(category or ""),
        importance=imp,
        replaces=str(replaces or ""),
    )


@plugin.tool(facts.RECALL_TOOL, facts.RECALL_SPEC, timeout_s=RECALL_CALL_TIMEOUT_S)
async def recall(ctx, query=""):
    found = await asyncio.to_thread(facts.search, _service(ctx).store, str(query or ""))
    return {"facts": found, "count": len(found)}


@plugin.tool(facts.FORGET_TOOL, facts.FORGET_SPEC, stateful=True, timeout_s=FORGET_CALL_TIMEOUT_S)
async def forget(ctx, fact=""):
    return await asyncio.to_thread(facts.remove_best, _service(ctx).store, fact)


@plugin.tool(facts.RECALL_CONV_TOOL, facts.RECALL_CONV_SPEC, timeout_s=RECALL_CALL_TIMEOUT_S)
async def recall_conversations(ctx, query="", days=None):
    return await asyncio.to_thread(digests.recall, _service(ctx).store, str(query or ""), days)


# ---- prompt facts, in the order the prompt has always had them


@plugin.prompt_fact
def facts_block(ctx) -> str | None:
    return facts.prompt_block(_service(ctx).store) or None


@plugin.prompt_fact
def digests_block(ctx) -> str | None:
    service = _service(ctx)
    tail = service.share_tail(ctx)
    block = digests.block(
        service.store,
        days=service.digest_days,
        chars=service.digest_chars,
        exclude_after=tail.exclude_after,
    )
    return block or None


@plugin.prompt_fact
def continuity_fact(ctx) -> str | None:
    return _service(ctx).take_tail(ctx).text


# ---- events


@plugin.on("server_start")
def keep_app_context(ctx):
    _shared["app"] = ctx


@plugin.on("session_end")
def conversation_over(ctx, transcript):
    _service(ctx).session_ended(ctx, transcript, _shared.get("app"))


# ---- the drawer's facts


@plugin.panel("Memory")
def facts_panel(ctx) -> list[dict]:
    # Newest first, as the drawer always showed them.
    rows = reversed(_service(ctx).store.current_facts())
    return [
        {"id": str(r["id"]), "text": r["text"], "detail": r["category"], "actions": ["forget"]}
        for r in rows
    ]


@plugin.action("forget", label=FORGET_LABEL, confirm=FORGET_CONFIRM)
async def forget_fact(ctx, row_id: str) -> dict:
    """The row's own fact, found by its id and removed by exact text: not the tool's fuzzy match."""
    # The panel's ids are str(int): anything else int() would also read ("+1", " 1 ") is refused.
    if not (row_id.isascii() and row_id.isdigit()):
        return dict(BAD_ID)
    fact_id = int(row_id)
    store = _service(ctx).store
    row = next(
        (r for r in await asyncio.to_thread(store.current_facts) if r["id"] == fact_id), None
    )
    if row is None:
        return {"forgot": False, "reason": "no such fact"}
    return await asyncio.to_thread(
        facts.remove_best, store, row["text"], source="user", session="drawer", exact=True
    )

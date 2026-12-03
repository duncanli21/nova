"""The surface a Nova plugin may import.

Plugins register tools, event handlers, prompt facts, slot providers, load checks, drawer
panels and actions, commands and spoken phrases on one `Plugin` object; core
reads that data and does the calling. Nothing here imports the rest of speakrail, so importing
it stays cheap and a plugin cannot reach core by accident.
"""

from __future__ import annotations

import copy
import inspect
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from ._checks import (  # noqa: F401 re-export
    LEAD_ARGS,
    _check_signature,
    _declared,
    _label,
    _require_arity,
    _require_sync,
    _require_text,
)
from .commands import Command, CommandContext  # noqa: F401 re-export
from .commands import register as _register_command
from .core_view import CoreView  # noqa: F401 re-export
from .delivery import Delivery, Fed, ReplyContext, ReplyFilter  # noqa: F401 re-export
from .errors import PluginError  # noqa: F401 re-export
from .ingress import LISTENER_NAME, Listener, TrustRequest  # noqa: F401 re-export
from .jobs import (  # noqa: F401 re-export
    AGENT_PURPOSES,
    AGENT_TIERS,
    AgentJob,
    AppTasks,
    FrontierJob,
)
from .phrases import (  # noqa: F401 re-export
    PHRASE_MAX_WORDS,
    Phrase,
    made_phrases,
    phrase_key,
    phrase_words,
)

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Coroutine

    import aiohttp

# Positional arguments a handler takes, the context included; events not listed take only it.
HANDLER_ARGS = {"session_end": 2}
EVENTS = ("server_start", "server_stop", "session_start", "session_end", "conversation_reset")
# The name goes into a URL path segment (`/api/plugins/<plugin>/<action>`).
_ACTION_NAME = re.compile(r"[A-Za-z0-9_-]+")
# A notice is one subtitle line on the page; longer ones are cut to this.
NOTICE_MAX_CHARS = 120
# The `session_id` of a session with no log folder, and of a context made without a session.
NO_SESSION_ID = "session"


class SlotUnavailable(Exception):
    """Raised by a slot method that cannot do its job right now (the service is down).

    Core carries on without the slot's answer. The message is logged, so keep it free of
    secrets and of what the user said.
    """


@dataclass(frozen=True)
class Tool:
    name: str
    spec: Mapping
    fn: Callable
    stateful: bool
    timeout_s: float | None
    # Declared first in the block, in core's own web search's place (`Plugin.tool`); `spec` may
    # then be a callable of a SpecContext.
    lead: bool = False
    # Declared only in a session that presented the access key (`Plugin.tool`).
    trusted: bool = False
    # Declared only while this boolean `[config]` key is true; "" for none (`Plugin.tool`).
    setting: str = ""


@dataclass(frozen=True)
class SpecContext:
    """What a lead tool's spec callable is given, once per session as the block is built."""

    # The session's hand-off tool, or None when it may not hand off (as `Tasks.handoff`).
    handoff: str | None
    assistant_name: str


@dataclass(frozen=True)
class Action:
    name: str
    label: str
    confirm: str
    fn: Callable


@dataclass(frozen=True)
class Home:
    city: str
    timezone: str


@dataclass(frozen=True)
class FillIn:
    """What a plugin wants said while a reply is slow to start (`Plugin.fill_in`).

    `delay_s` is how long the user's turn may go without reply audio before one filler is said;
    `texts` are the phrases it may say, and only those already in the current voice's phrase
    cache are spoken (nothing is synthesized on the hot path). `pick()` chooses the next one, or
    None for none, at the moment it is needed: sync, on the event loop, so return at once.
    """

    delay_s: float
    texts: tuple[str, ...]
    pick: Callable[[], str | None]


class AppContext(Protocol):
    name: str
    config: Mapping[str, object]
    data_dir: Path
    home: Home
    log: logging.Logger

    @property
    def tasks(self) -> AppTasks:
        """The agent's code jobs (`AppTasks.start_code_job`); a session's context refuses them."""
        ...

    @property
    def assistant_name(self) -> str:
        """What the assistant is called, from the user's settings: say this, never a literal."""
        ...

    @property
    def core(self) -> CoreView:
        """Core's paths, read-only, as the settings are now."""
        ...

    def secret(self, name: str) -> str:
        """The secret's value, or "" unless the manifest lists the name."""
        ...

    def slot(self, name: str) -> object | None:
        """The provider that fills slot `name`, or None. Never the `agent` or `frontier`
        provider: core runs those behind its own gates, and a tool hands off through
        `ctx.tasks`."""
        ...

    async def say_later(self, kind: str, result: dict, *, notice: str = "") -> int:
        """Speak a result in a live session; returns how many sessions took it.

        A `notice` is also shown on each such session's page, with a ring, before the result is
        spoken: text only, cut to NOTICE_MAX_CHARS.
        """
        ...

    def spawn(self, coro: Coroutine) -> asyncio.Task | None:
        """Run `coro` in the background as work this plugin owns; returns the task.

        From a server handler or a slot provider the task lives until the server stops; from a
        tool or session handler, until that session closes. Then it is cancelled, so clean up in
        `finally`; one that ignores the cancellation is logged and left. A failure is logged with
        the plugin's name and ends the task quietly (awaiting the task then gives None). After the
        owner has ended nothing starts: the coroutine is closed, the refusal is logged and the
        result is None. Raises TypeError at once unless `coro` is a coroutine object (call the
        function, do not pass it).
        """
        ...


class PromptContext(AppContext, Protocol):
    """What a prompt fact receives: the app context and the state of the conversation."""

    resets: int  # how many times this conversation was wiped (0 for a fresh one)
    summarised: bool  # an earlier part of it is carried as a summary
    # The names of the listed personas, built-ins and persona files, as the drawer lists them,
    # read when the prompt is built.
    personas: tuple[str, ...]
    # The ids of the TTS voices the server listed when the session started (as the drawer's voice
    # list), in the server's order; empty before it answered and for an engine with one voice.
    voices: tuple[str, ...]
    # The voice moods switch is on: the user's setting, else the `on` key of the `voice_moods`
    # plugin's config; False when that plugin is not enabled.
    voice_moods: bool


class TaskRefused(Exception):
    """Raised by `ctx.tasks.start_handoff` when no hand-off starts: the session may not hand off,
    the task is empty, or the task registry has stopped; and by `ctx.tasks.start_code_job` when
    no code job starts (`AppTasks`)."""


class Tasks(AppTasks, Protocol):
    """A tool call's view of the session's hand-off: the agent's tool, behind core's gates. Its
    `start_code_job` always refuses: code jobs start only from the server's context."""

    # The session's hand-off tool, or None when it may not hand off (the page gave no access
    # key, or no plugin fills the `agent` slot).
    handoff: str | None
    # For the lead tool: whether a hand-off was already asked for from it in this reply's turn
    # (read when asked; a speculative reply's turn has none until it is adopted). False for
    # any other tool. Core keeps it per turn, so the tool needs no turn-keyed state of its own.
    turn_started: bool

    async def start_handoff(self, task: str) -> str:
        """Start one hand-off of `task` under `handoff`, as the model's own call starts it (no
        context; the last 30 lines of the conversation); returns its task id. Its result reaches
        the model later, as the hand-off's does. A speculative reply waits here until it is
        adopted, and a discarded one is cancelled here, so nothing starts. Raises TaskRefused."""
        ...


class ToolContext(AppContext, Protocol):
    # The session's own client, valid while the session lives: never close it. Background work
    # that outlives the session opens its own.
    http: aiohttp.ClientSession
    utterance: str
    state: dict
    # The session's log folder name, "session" when it has none.
    session_id: str
    # A stable token for the session ("live-<n>"): the same in every context of it, across a reset
    # and every event; "" without a session. Key per-session records by it.
    session_key: str
    # The session presented the access key (the owner's page); False without a session.
    trusted: bool
    # The reply's turn id, 0 outside a session. A speculative reply has no turn until it is
    # adopted: read before then, it is -1 (core holds a stateful tool, and `tasks.start_handoff`
    # waits, until the reply is adopted, so reading it after either gives the real one).
    turn: int

    @property
    def tasks(self) -> Tasks:
        """The session's hand-off (`Tasks`); its code jobs are refused."""
        ...

    # For the lead tool: a copy of the results its earlier calls in this reply's turn kept (as
    # `found` cut them; a speculative reply's own scratch turn, then the real one, which the
    # adoption copied). Empty for any other tool. Its payload is built from these and its own.
    turn_results: list[dict]

    def found(self, results: list[dict], *, failed: bool = False, cached: bool = False) -> None:
        """The lead tool's search record for this turn, as core keeps its own web search's: each
        result a dict of text `title`, `snippet` and `url` (cut to 120 and 200 characters; other
        keys are dropped), `failed` when the search failed (no results are kept), `cached` when
        they came from a cache. The page shows them. The last call of a tool call counts, up to
        `tasks.start_handoff`: core records the search when a hand-off is asked for (before a
        speculative reply waits for its adoption), so a later call changes nothing. From any
        other tool it does nothing (logged once per plugin)."""
        ...

    def transcript(self, n: int) -> list[str]:
        """A copy of the last `n` lines of the conversation as it is now (after a reset, the new,
        empty one; a sleep keeps it), without the summary line; `[]` for `n <= 0` and once the
        session has closed (`session_end` handlers still see it)."""
        ...

    async def say_now(self, kind: str, result: dict, *, notice: str = "") -> int:
        """Speak a result in this context's own session only, as `say_later` speaks it in each:
        1 when the session took it, else 0 (no session, the session is closing or has closed, or
        `kind`, `notice` or `result` fails the checks `say_later` makes; each is logged).

        A context given to a `session_start` handler may be kept and used from server work until
        its session closes; after that it returns 0.
        """
        ...


class PhraseContext(AppContext, Protocol):
    """What a phrase handler receives (`Plugin.phrase`): the app context and the session that
    heard the phrase. What it spawns ends with that session, and its `tasks` refuses code jobs."""

    # The session's stable token, as `ToolContext.session_key`.
    session_key: str

    def sleep_after_reply(self, why: str) -> bool:
        """Put the assistant to sleep once the current reply has played (or a few seconds after,
        when no reply comes), as "bye <name>" does: True. With the wake word off, asleep, or a
        sleep already pending, nothing changes: False. The timeline says
        `(wake gate: <why>, sleeping after the reply)`, `why` cut short."""
        ...

    @property
    def persona(self) -> str:
        """The name of the persona the conversation runs as; read when asked."""
        ...

    @property
    def personas(self) -> tuple[str, ...]:
        """The names of the listed personas, built-ins and persona files, as the drawer lists
        them; read when asked."""
        ...

    def use_persona(self, name: str) -> bool:
        """Switch the session to the listed persona `name` (a built-in or a persona file, as the
        drawer lists them), or with `""` back to the user's own (the `persona` setting): the
        conversation starts over with it, as a chat reset does, and the user's standing
        instructions stay. It takes effect from the next reply; if a reply is playing, when it
        ends. With none playing, a reply already speculated on the old persona is dropped at
        once (the turn's reply is made again, a little later) and the conversation is wiped at
        the decide loop's next pass, so the turn that said the phrase is answered as the new
        persona. True when it switches.
        False, and nothing changes, when the conversation already runs as it or no persona is
        called `name`. The switch lasts for this session only: the user's settings are never
        changed, a sleep keeps it, and a new conversation from the drawer goes back to the
        user's persona.
        """
        ...

    @property
    def voices(self) -> tuple[str, ...]:
        """The ids of the TTS voices the server listed when the session started, in its order;
        read from that list, never from the server. Empty before the server answered and for a
        speech engine with one voice."""
        ...

    def use_voice(self, name: str | None) -> bool:
        """Pick the TTS voice `name` (one of `voices`), or with `None` the default the settings
        give. It is the setting the drawer's voice list saves: it lasts, and the drawer shows it.
        The reply to the phrase speaks in it, with one exception: a reply the session had
        already adopted before the phrase's last word, none of whose audio has played yet, is
        cut and made again in the new voice (not when it ran a tool). If some of its audio has
        played, that reply finishes in the old voice and the switch applies from the next
        reply. A reply speculated in the old voice and not yet adopted is dropped. Picking
        `None` also removes the saved pick when it is the default's own id. The timeline says
        `(voice -> <name>)`. True when the voice in use changes; False for a name that is not in
        `voices`, the voice already in use (a saved pick is still removed for `None`) or an
        engine with one voice."""
        ...


@dataclass(eq=False)
class Plugin:
    """Registration data only: it calls nothing."""

    tools: dict[str, Tool] = field(init=False, default_factory=dict)
    events: dict[str, list[Callable]] = field(init=False, default_factory=dict)
    prompt_facts: list[Callable] = field(init=False, default_factory=list)
    # Facts that lead the numbered list, before core's own (`prompt_fact(lead=True)`).
    lead_facts: list[Callable] = field(init=False, default_factory=list)
    providers: dict[str, Callable] = field(init=False, default_factory=dict)
    # The sockets a local proxy alone reaches: name -> the factory that makes one (`listener`).
    listeners: dict[str, Callable] = field(init=False, default_factory=dict)
    # Who is trusted on them: name -> `fn(req, config) -> bool` (`trust`).
    trusts: dict[str, Callable] = field(init=False, default_factory=dict)
    checks: list[Callable] = field(init=False, default_factory=list)
    panels: dict[str, Callable] = field(init=False, default_factory=dict)
    actions: dict[str, Action] = field(init=False, default_factory=dict)
    commands: dict[str, Command] = field(init=False, default_factory=dict)
    # By the phrase's words (`phrase_words`), in registration order.
    phrases: dict[tuple[str, ...], Phrase] = field(init=False, default_factory=dict)
    # Functions that make more phrases for each session (`phrase_maker`), in registration order.
    phrase_makers: list[Callable] = field(init=False, default_factory=list)
    # Set `plugin.wants_voices = True` when the plugin reads `ctx.voices` (a prompt fact or a
    # phrase maker): core asks the TTS server for its voice list at each session start only while
    # a loaded plugin says so.
    wants_voices: bool = field(init=False, default=False)
    # Functions that make a reply filter for each reply (`reply_filter`), in registration order.
    reply_filters: list[Callable] = field(init=False, default_factory=list)
    # Functions that say what may fill a slow reply's wait (`fill_in`), in registration order.
    fill_ins: list[Callable] = field(init=False, default_factory=list)

    def tool(
        self,
        name: str,
        spec: Mapping | Callable[[SpecContext], Mapping],
        *,
        stateful: bool = False,
        timeout_s: float | None = None,
        lead: bool = False,
        trusted: bool = False,
        setting: str = "",
    ):
        """Register `async def fn(ctx: ToolContext, **arguments) -> dict`.

        The result must be a dict of text keys and plain values (text, finite numbers, booleans,
        lists, dicts), at most 5000 values, 32 levels and 32000 characters. The model gets a plain
        copy, so changing the result afterwards has no effect. The time limit (`timeout_s`, else
        the core default) cannot stop a tool that blocks the event loop with sync code: such a
        tool also freezes the audio of every session, so await instead.

        `lead=True` declares the tool first in the block, in place of core's own web search, in
        sessions that search; the first lead tool in config order leads, any other is declared
        with the other plugin tools. A lead tool declares exactly `args {"query": "string"}`, and
        only a lead tool's spec may be a callable: `spec(SpecContext) -> Mapping`, called once per
        session as the block is built (sync, and quick: it runs on the event loop). `{name}` is
        filled in its result too; if it raises or returns a spec that is not valid, the tool is
        left out of that session.

        `trusted=True` declares the tool only in sessions that presented the access key, and
        `setting="key"` only while the plugin's boolean `[config]` key is true (a key that is
        missing or not a boolean skips the plugin). Elsewhere it is not declared, and a call of
        it by name is refused. A lead tool takes neither.
        """
        if trusted is not True and trusted is not False:
            raise PluginError(f"tool {name!r}: trusted must be True or False")
        if not isinstance(setting, str):
            raise PluginError(f"tool {name!r}: setting must be the name of a [config] key")
        if lead and (trusted or setting):
            raise PluginError(
                f"tool {name!r}: a lead tool is declared in every session that searches, "
                "so it takes neither trusted nor setting"
            )
        gates = (trusted, setting)
        if callable(spec):
            if not lead:
                raise PluginError(f"tool {name!r}: a spec callable needs lead=True")
            return self._register(name, spec, stateful, timeout_s, lead, gates)
        description = spec.get("description")
        if not isinstance(description, str) or not description:
            raise PluginError(f"tool {name!r} needs a non-empty string description in its spec")
        args = spec.get("args")
        if isinstance(args, dict) and not all(isinstance(key, str) for key in args):
            raise PluginError(f"tool {name!r}: every key of args must be a string")
        frozen = MappingProxyType(copy.deepcopy(dict(spec)))
        return self._register(name, frozen, stateful, timeout_s, lead, gates)

    def _register(self, name, spec, stateful, timeout_s, lead, gates):
        def register(fn):
            if name in self.tools:
                raise PluginError(f"tool {name!r} is registered twice")
            if not inspect.iscoroutinefunction(fn):
                raise PluginError(f"tool {name!r} must be an async function")
            _check_signature(name, fn, spec)
            self.tools[name] = Tool(name, spec, fn, stateful, timeout_s, lead, *gates)
            return fn

        return register

    def on(self, event: str):
        """Register a handler, sync or async.

        Only an async handler is time-limited (the event time limit); a sync handler runs to
        completion on the event loop and must return at once.

        Server events (`server_start`, `server_stop`): `fn(ctx: AppContext)`.
        `session_start` and `conversation_reset`: `fn(ctx: ToolContext)`.
        `session_end`: `fn(ctx: ToolContext, transcript: list[str])`.
        """
        if event not in EVENTS:
            raise PluginError(f"unknown event {event!r}; valid events: {', '.join(EVENTS)}")

        def register(fn):
            handlers = self.events.get(event, [])
            if fn in handlers:
                raise PluginError(f"{_label(fn)} is already registered for {event!r}")
            _require_arity(f"handler for {event!r}", fn, HANDLER_ARGS.get(event, 1))
            self.events.setdefault(event, []).append(fn)
            return fn

        return register

    def prompt_fact(self, fn=None, *, lead: bool = False):
        """Register `fn(ctx: PromptContext) -> str | None`: sync, and it reads only what is
        already cached, because it runs whenever a system prompt is built. Used bare
        (`@plugin.prompt_fact`) or called (`@plugin.prompt_fact(lead=True)`).

        One sentence or a block of several; it is stripped at its ends and otherwise left as
        written. One longer than `plugin_fact_max_chars` is left out and logged once.

        A lead fact (`lead=True`) says what the lead tool does: it is the first numbered fact,
        shown only in a session that declares the lead tool. Only the plugin whose lead tool
        leads may have one; any other plugin with one is not loaded.
        """

        def register(fn):
            _require_sync("prompt_fact", fn)
            _require_arity("prompt_fact", fn, 1)
            (self.lead_facts if lead else self.prompt_facts).append(fn)
            return fn

        return register if fn is None else register(fn)

    def provides(self, slot: str):
        def register(fn):
            """`fn(ctx: AppContext)` returns what fills the slot; it is called once."""
            if slot in self.providers:
                raise PluginError(f"slot {slot!r} is provided twice")
            _require_arity(f"provider of slot {slot!r}", fn, 1)
            self.providers[slot] = fn
            return fn

        return register

    def listener(self, name: str):
        """Register sync `fn(ctx: AppContext) -> Listener | None` for the socket of that name.

        Core listens on the returned Unix socket from server start until stop, serving the same
        UI as the main listener, so only a proxy on this computer can reach it. Its trust
        provider (`trust`) is asked about each request that arrives there and about no other.
        None means the plugin cannot offer the socket now: it is not opened, logged, and no
        request is trusted. The path must be in the plugin's own data folder; core makes the
        socket private to the account Nova runs as. A listener without a trust provider of the
        same name is a load error, not a socket nobody uses.
        """
        if not isinstance(name, str) or not LISTENER_NAME.fullmatch(name):
            raise PluginError(
                f"listener name {name!r} must be lower case letters, digits and '_', starting "
                "with a letter"
            )
        if name in self.listeners:
            raise PluginError(f"listener {name!r} is already registered")

        def register(fn):
            _require_sync(f"listener {name!r}", fn)
            _require_arity(f"listener {name!r}", fn, 1)
            self.listeners[name] = fn
            return fn

        return register

    def trust(self, name: str):
        """Register sync `fn(req: TrustRequest, config: Mapping[str, object]) -> bool`.

        Core asks it for every request on the listener `name`, which the plugin registers first,
        and its True trusts that request as one whose page sent the access key. False, a value
        that is not True, or a provider that raises adds nothing: the key is still checked on
        every request and every other listener is trusted only by it. `config` is the plugin's
        own `[config]`, read as it is now. It runs on the event loop, so answer at once, and
        answer False rather than raise for a header that is not as expected.
        """
        if name not in self.listeners:
            raise PluginError(
                f"trust provider {name!r} needs listener {name!r} registered before it"
            )
        if name in self.trusts:
            raise PluginError(f"trust provider {name!r} is already registered")

        def register(fn):
            _require_sync(f"trust provider {name!r}", fn)
            _require_arity(f"trust provider {name!r}", fn, 2)
            self.trusts[name] = fn
            return fn

        return register

    def check(self, fn):
        """Register `fn(ctx: AppContext) -> str | None` (None = ready, else the reason)."""
        _require_sync("check", fn)
        _require_arity("check", fn, 1)
        self.checks.append(fn)
        return fn

    def panel(self, title: str):
        """Register `fn(ctx: AppContext) -> list[dict] | None` (sync or async): a section of
        the settings drawer.

        A row is `{"id": str, "text": str, "detail": str, "actions": [action names]}`; `detail`
        and `actions` are optional, and a row without `actions` has no button. `[]` shows the
        title with "nothing"; None hides the section. The drawer polls every 3 seconds while it
        is open, so a panel must answer quickly. A sync panel runs in a thread, so it must not
        touch state that the plugin's own loop code also writes; an async one runs on the event
        loop and must not block it (do file or database work in `asyncio.to_thread`), and its
        answer is read in a thread afterwards, so return fresh rows, not live state. A panel
        that raises, answers late (`plugin_panel_timeout_s`; a thread that is still running is
        not started again) or returns something that fails the tool-result check is left out of
        that poll. At most 50 rows are shown, `text` and `detail` cut at 200 characters, a row
        whose `id` is longer than 200 characters dropped, and
        `{name}` in the title is replaced by the assistant's name.
        """
        _require_text("panel title", title)

        def register(fn):
            if title in self.panels:
                raise PluginError(f"panel {title!r} is registered twice")
            _require_arity(f"panel {title!r}", fn, 1)
            self.panels[title] = fn
            return fn

        return register

    def action(self, name: str, *, label: str, confirm: str = ""):
        """Register `async fn(ctx: AppContext, row_id: str) -> dict`: a button on the rows that
        list `name` in their `actions`. `name` is letters, digits, `_` and `-` only (a URL part).

        The result is checked like a tool's and goes back to the page, so put the reason in an
        `{"error": ...}` of your own wording when the row is gone. `label` and a non-empty
        `confirm` (asked before the action runs, followed by the row's text) may use `{name}`.
        The time limit is the tool one (`plugin_tool_timeout_s`).
        """
        if not isinstance(name, str) or not _ACTION_NAME.fullmatch(name):
            raise PluginError(f"action name {name!r} must be letters, digits, '_' and '-' only")
        _require_text(f"action {name!r} label", label)
        if not isinstance(confirm, str):
            raise PluginError(f"action {name!r} confirm must be text")

        def register(fn):
            if name in self.actions:
                raise PluginError(f"action {name!r} is registered twice")
            if not inspect.iscoroutinefunction(fn):
                raise PluginError(f"action {name!r} must be an async function")
            _require_arity(f"action {name!r}", fn, 2)
            self.actions[name] = Action(name, label, confirm, fn)
            return fn

        return register

    def command(self, name: str, help: str = ""):
        """Register sync `fn(ctx: CommandContext, args: list[str]) -> int`, run by
        `python -m speakrail plugin run <plugin> <name> [args...]` with the words after the name;
        its return is the exit code.

        `name` matches `slots.AGENT_TOOL_NAME` (lower case, digits and `_`). The plugin must be
        enabled, but its checks are not run, so a command can make ready what a check asks for.
        """
        return _register_command(self.commands, name, help)

    def phrase(self, *phrases: str):
        """Register sync `fn(ctx: PhraseContext, phrase: str) -> None`, called when the user says
        one of `phrases`; `phrase` is the one heard, as written here, so one handler can serve
        several. It runs on the event loop, so it must return at once.

        Core matches the words the session takes as the user's (after the wake gate and the
        echo filter, never her own voice), anywhere in what is said and across short pauses (a
        silence over 2 s between two words breaks a phrase): "I told the dog to go away" says
        "go away" too. Case, punctuation, apostrophes and hyphens do not count; a phrase is 1
        to PHRASE_MAX_WORDS words, each registered once per plugin.
        Handlers run in plugin order, then registration order; one that raises is logged.
        """
        if not phrases:
            raise PluginError("phrase needs at least one phrase")
        keyed: dict[tuple[str, ...], str] = {}
        for text in phrases:
            words = phrase_key(text)
            if words in keyed or words in self.phrases:
                raise PluginError(f"phrase {text!r} is registered twice")
            keyed[words] = text

        def register(fn):
            _require_sync("phrase handler", fn)
            _require_arity("phrase handler", fn, 2)
            if taken := [text for words, text in keyed.items() if words in self.phrases]:
                raise PluginError(f"phrase {taken[0]!r} is registered twice")
            for words, text in keyed.items():
                self.phrases[words] = Phrase(text, words, fn)
            return fn

        return register

    def phrase_maker(self, fn):
        """Register sync `fn(ctx: PhraseContext) -> Mapping[str, handler]`: phrases that depend
        on what is there when a session starts, such as one for each listed persona
        (`ctx.personas`). Each key is a phrase and its value its handler, `handler(ctx, phrase)`
        as for `phrase`; a made phrase is matched as a registered one is, after the plugin's
        registered ones.

        Core calls `fn` once per session, when the session first hears the user, so what is
        added later (a persona file) has its phrases from the next session. It runs on the event
        loop, so it must return at once. A phrase that `phrase` would refuse (not text, no
        words, too long, the plugin has it already) or a handler that is not a sync function of
        two arguments is left out of that session, and logged; `fn` raising or giving no mapping
        gives no phrases, logged too.
        """
        _require_sync("phrase maker", fn)
        _require_arity("phrase maker", fn, 1)
        self.phrase_makers.append(fn)
        return fn

    def reply_filter(self, fn):
        """Register sync `fn(ctx: ReplyContext) -> ReplyFilter | None`, called as each reply's
        first text arrives; the filter it returns (None for none) is given that reply's text
        as it streams, `feed(text, final=False) -> Fed`. What it returns as `Fed.text` is what
        the page shows and the speech engine speaks; it may hold text back until it can decide
        (the reply's first audio waits for it, so hold only a few characters), and a call with
        `final=True`, at the end of each stretch of text (a reply with tool calls has several),
        must release everything. `Fed.delivery` sets how the whole
        reply is spoken (engines that take no instruction ignore it), and `Fed.kept` is text it
        removed that stays in the model's own context. Filters of several plugins run in
        config order, each on the previous one's output. One that raises is dropped for the
        rest of that reply, logged with the plugin's name; the text it held is lost.

        `fn` runs on the event loop, so it must return at once.
        """
        _require_sync("reply filter", fn)
        _require_arity("reply filter", fn, 1)
        self.reply_filters.append(fn)
        return fn

    def fill_in(self, fn):
        """Register sync `fn(ctx: AppContext) -> FillIn | None`, called once as each session starts.

        It says what may be said while the reply to a user's turn is slow to begin: a `FillIn`
        with the wait, the phrases and how to choose one. Core starts the wait when the user's
        turn ends, cancels it and stops any filler when reply audio starts, and offers one when a
        tool call or hand-off starts with no audio playing; at most one filler is said per wait.
        A filler is never in the context, the transcript or the page, and barge-in stops it as it
        stops a reply. Only a phrase already in the current voice's phrase cache is spoken (a
        plugin's phrases are rendered with the voice's other phrases while idle). Several plugins
        may register one; the first in config order is used. `fn` runs on the event loop, so
        return at once.
        """
        _require_sync("fill_in", fn)
        _require_arity("fill_in", fn, 1)
        self.fill_ins.append(fn)
        return fn


def filter_args(spec: Mapping, args: Mapping) -> dict:
    """Keep the arguments the spec declares and drop the rest: the brain keeps emitting old ones.

    Specs declare arguments either as `args` shorthand (a trailing '?' marks optional) or as a
    JSON Schema under `parameters`, which wins when both are present.
    """
    declared = _declared(spec)
    return {k: v for k, v in args.items() if k in declared}


def child_env(*, drop_prefixes=(), drop_keys=(), **set_vars) -> dict[str, str]:
    """The environment for a child process you start.

    The current one without any `NOVA_PLUGIN_*` variable, any secret core or a plugin manifest names
    or any variable that moved into a plugin, then without your own `drop_prefixes` (names starting
    so) and `drop_keys`, plus `set_vars`, which win: pass your own secret to your child there.
    """
    # Imported here: the environment is read by core's config, and this module imports no core.
    from speakrail import config

    return config.child_env(drop_prefixes=drop_prefixes, drop_keys=drop_keys, **set_vars)

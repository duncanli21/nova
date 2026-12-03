"""Runs what the enabled plugins registered: tools, events, prompt facts and their contexts."""

from __future__ import annotations

import asyncio
import inspect
import re
from collections.abc import Callable, Coroutine, Mapping, Sequence
from pathlib import Path

import aiohttp

from .. import config
from ..plugin_api import (
    NO_SESSION_ID,
    NOTICE_MAX_CHARS,
    AppContext,
    AppTasks,
    CoreView,
    Home,
    TaskRefused,
    Tasks,
    ToolContext,
    filter_args,
    slots,
    wordings,
)
from ..plugin_api._checks import _label
from .bounded import BUSY, EXPIRED, FAILED, abandoned, bounded, report_abandoned
from .code_jobs import CodeJobs, SessionTasks
from .core_view import core_view
from .lead import not_the_lead
from .registry import Loaded, Work, _plugin_log, current, log
from .result import vet_result
from .slot_calls import call_slot  # noqa: F401 re-export

UNAVAILABLE = {"status": "unavailable"}
# What the model is told when a tool fails. Exception text can hold paths or keys, so it never
# reaches the model; the plugin's logger gets it.
TIMED_OUT = {"error": wordings.TIMEOUT}
# A call refused because an earlier one of the same tool is still running after its time limit.
STILL_BUSY = {"error": "still busy with an earlier call; try again later"}
BAD_ARGUMENTS = {"error": "bad arguments"}
UNREACHABLE = {"error": wordings.UNAVAILABLE}
TOOL_FAILED = {"error": wordings.FAILED}
BAD_RESULT = {"error": "returned a result that is not a dict or cannot be sent as JSON"}
ERROR_PHRASES = (((aiohttp.ClientError, OSError), UNREACHABLE),)
# The answers of a call that timed out, raised, returned something unusable or was refused (its
# arguments did not fit, or an earlier call still runs): the tool never finished its work, so a
# lead tool's call is a failed search whatever its ctx.found said, as the model gets an error.
RUN_FAILURES = (TIMED_OUT, UNREACHABLE, TOOL_FAILED, BAD_RESULT, BAD_ARGUMENTS, STILL_BUSY)


def run_failed(result) -> bool:
    """Whether `result` is the runtime's answer for a call that timed out, raised, returned
    something unusable or was refused (RUN_FAILURES)."""
    return any(result == failure for failure in RUN_FAILURES)


# What a plugin may call a result it asks to say later; the session routes on it.
KIND_PATTERN = re.compile(r"\w+")
NO_TURN = 0  # the turn of a context made without a session


def _no_transcript(n: int) -> list[str]:
    """The history of a context made without a session."""
    return []


class _NoHandoff(SessionTasks):
    """The hand-off view of a context made without a session: it may not hand off."""

    handoff = None
    turn_started = False

    async def start_handoff(self, task: str) -> str:
        raise TaskRefused("no session to hand off from")


NO_HANDOFF: Tasks = _NoHandoff()


class Conversation:
    """One session's view for the plugins: the state dict each plugin keeps for the conversation."""

    def __init__(
        self,
        http: Callable[[], aiohttp.ClientSession | None],
        work: Work,
        *,
        session_id: str = NO_SESSION_ID,
        transcript: Callable[[int], list[str]] = _no_transcript,
        push: Callable[..., bool] | None = None,
        key: str = "",
        trusted: bool = False,
    ):
        self.http = http
        # The session presented the access key; its `trusted` tools are declared only then.
        self.trusted = trusted is True
        self.session_id = session_id
        # Reads the session's history when called: a reset replaces the list, and the one a
        # handler of the ended conversation sees is the session's current one.
        self.transcript = transcript
        # What plugins spawn from this session's contexts. It belongs to the session, not to one
        # conversation, so a reset does not end it: the session passes the same `Work` each time.
        self.work = work
        # `push(kind, result, notice=...)` speaks to this session only; False once it is gone.
        self.push = push
        # The session's own key, the same for each of its conversations ("" without a session).
        self.key = key
        self._states: dict[str, dict] = {}

    def state(self, name: str) -> dict:
        return self._states.setdefault(name, {})


class _Context:
    """The AppContext of one loaded plugin; `_ToolContext` adds what only a tool call has."""

    def __init__(self, loaded: Loaded, work: Work | None = None):
        self._work = loaded.work if work is None else work
        self._session_owned = work is not None
        self.name = loaded.manifest.name
        self.config = loaded.config
        self.home = Home(city=config.CFG.home_city, timezone=config.CFG.home_timezone)
        self.log = _plugin_log(loaded)
        self._secrets = loaded.manifest.secrets
        # A server-lifetime context's; `_ToolContext` puts the session's view, which refuses
        # code jobs (a job outlives its session), in its place.
        self.tasks: AppTasks = CodeJobs(loaded, self.log)

    @property
    def assistant_name(self) -> str:
        return config.CFG.assistant_name

    @property
    def core(self) -> CoreView:
        return core_view()

    @property
    def data_dir(self) -> Path:
        path = Path(config.CFG.plugin_data_dir).expanduser() / self.name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def secret(self, name: str) -> str:
        return config.secret(name) if name in self._secrets else ""

    def slot(self, name: str) -> object | None:
        if name in slots.GATED_SLOTS:
            return None
        # Providers are built once by the loader, which skips a plugin whose provider fails.
        return current().built_slots.get(name)

    def spawn(self, coro: Coroutine) -> asyncio.Task | None:
        if not inspect.iscoroutine(coro):
            raise TypeError(f"spawn needs a coroutine object, got {type(coro).__name__}")
        return self._work.spawn(coro, self.name, self.log)

    async def say_later(self, kind: str, result: dict, *, notice: str = "") -> int:
        # A call given up on can outlive its session; it must not speak to every other session.
        if self._session_owned and self._work.ended:
            self.log.debug("say_later: its session has closed; nothing was said")
            return 0
        # Imported here: core imports this module, and async_results lives under harness.
        from ..harness import async_results

        vetted = self._vetted("say_later", kind, result, notice)
        if vetted is None:
            return 0
        return await async_results.publish(kind, vetted, notice=notice[:NOTICE_MAX_CHARS])

    def _vetted(self, what: str, kind: object, result: object, notice: object) -> dict | None:
        """The result to say, or None (logged) when the kind, the notice or the result is bad."""
        if not isinstance(kind, str) or not KIND_PATTERN.fullmatch(kind):
            self.log.error("%s: kind must be a non-empty string of word characters", what)
            return None
        if not isinstance(notice, str):
            self.log.error("%s: notice must be text", what)
            return None
        # One result a session cannot encode would fail every live session's later batches too.
        vetted = vet_result(result)
        if isinstance(vetted, str):
            self.log.error("%s: the result is %s", what, vetted)
            return None
        return vetted


class _ToolContext(_Context):
    def __init__(
        self,
        loaded: Loaded,
        http: aiohttp.ClientSession | None,
        utterance: str,
        state: dict,
        work: Work | None,
        session_id: str,
        history: Callable[[int], list[str]],
        turn: int | Callable[[], int],
        tasks: Tasks,
        found: Callable[..., None],
        turn_results: list[dict],
        conversation: Conversation | None,
    ):
        super().__init__(loaded, work)
        # Not the conversation itself: it holds the session, which a kept context must not.
        self.session_key = "" if conversation is None else conversation.key
        self._push = None if conversation is None else conversation.push
        self.trusted = conversation is not None and conversation.trusted
        self.turn_results = turn_results
        self.http = http
        self.utterance = utterance
        self.state = state
        self.session_id = session_id
        self._history = history
        self._turn = turn
        self.tasks = tasks
        self._found = found

    @property
    def turn(self) -> int:
        # read when asked: a speculative reply's turn is real only once it is adopted
        return self._turn() if callable(self._turn) else self._turn

    def found(self, results: list[dict], *, failed: bool = False, cached: bool = False) -> None:
        self._found(results, failed=failed, cached=cached)

    def transcript(self, n: int) -> list[str]:
        # `ended` is set after the session_end handlers have run, so they still read it.
        if n <= 0 or self._work.ended:
            return []
        return list(self._history(n))

    async def say_now(self, kind: str, result: dict, *, notice: str = "") -> int:
        push = self._push
        if push is None:
            self.log.debug("say_now: no session; nothing was said")
            return 0
        vetted = self._vetted("say_now", kind, result, notice)
        if vetted is None:
            return 0
        if not push(kind, vetted, notice=notice[:NOTICE_MAX_CHARS]):
            self.log.debug("say_now: its session has closed; nothing was said")
            return 0
        return 1


class _PromptContext(_Context):
    def __init__(
        self,
        loaded: Loaded,
        resets: int,
        summarised: bool,
        personas: Sequence[str],
        voices: Sequence[str],
        voice_moods: bool,
    ):
        super().__init__(loaded)
        self.resets = resets
        self.summarised = summarised
        self.personas = tuple(personas)
        self.voices = tuple(voices)
        self.voice_moods = voice_moods


def app_context(loaded: Loaded) -> AppContext:
    return _Context(loaded)


def tool_context(
    loaded: Loaded,
    *,
    http,
    utterance: str,
    state: dict,
    work: Work | None = None,
    session_id: str = NO_SESSION_ID,
    transcript: Callable[[int], list[str]] = _no_transcript,
    turn: int | Callable[[], int] = NO_TURN,
    tasks: Tasks = NO_HANDOFF,
    found: Callable[..., None] | None = None,
    tool: str = "",
    turn_results: list[dict] | None = None,
    conversation: Conversation | None = None,
) -> ToolContext:
    """`work` is the session's: what the plugin spawns ends with it. Without one (a caller that
    has no session) the plugin's server-lifetime work is used, and nothing is handed off. `turn`
    may be a callable, read when the tool asks; `found` is the lead tool's record (lead.py), and
    without it a call of `ctx.found` from `tool` is ignored; `turn_results` is what the lead tool's
    earlier calls in the turn kept (a copy of each item is given: they are core's turn record),
    empty for any other tool. `conversation` is the session's, for `say_now` and `session_key`;
    without it the context has no session to speak to."""
    found = found or not_the_lead(current(), loaded, tool)
    given = [dict(item) for item in turn_results or ()]
    return _ToolContext(
        loaded,
        http,
        utterance,
        state,
        work,
        session_id,
        transcript,
        turn,
        tasks,
        found,
        given,
        conversation,
    )


async def run_tool(
    name: str,
    args: Mapping,
    *,
    http,
    utterance: str,
    state: dict,
    default_timeout_s: float,
    work: Work | None = None,
    session_id: str = NO_SESSION_ID,
    transcript: Callable[[int], list[str]] = _no_transcript,
    turn: int | Callable[[], int] = NO_TURN,
    tasks: Tasks = NO_HANDOFF,
    found: Callable[..., None] | None = None,
    turn_results: list[dict] | None = None,
    conversation: Conversation | None = None,
) -> dict:
    """Run a registry tool; whatever it does, the answer is a dict the session can encode."""
    entry = current().tool(name)
    if entry is None:
        return dict(UNAVAILABLE)
    loaded, tool = entry
    timeout = default_timeout_s if tool.timeout_s is None else tool.timeout_s
    ctx = tool_context(
        loaded,
        http=http,
        utterance=utterance,
        state=state,
        work=work,
        session_id=session_id,
        transcript=transcript,
        turn=turn,
        tasks=tasks,
        found=found,
        tool=name,
        turn_results=turn_results,
        conversation=conversation,
    )
    kwargs = filter_args(tool.spec, args)
    try:
        inspect.signature(tool.fn).bind(ctx, **kwargs)
    except TypeError as error:
        ctx.log.warning("tool %s: the arguments do not fit its function: %s", name, error)
        return dict(BAD_ARGUMENTS)
    outcome, result = await bounded(
        lambda: tool.fn(ctx, **kwargs), timeout, ctx.log, f"tool {name}", ctx.name, ("tool", name)
    )
    if outcome is BUSY:
        return dict(STILL_BUSY)
    if outcome is EXPIRED:
        ctx.log.warning("tool %s did not finish in %s s", name, timeout)
        return dict(TIMED_OUT)
    if outcome is FAILED:
        return _failed(ctx, f"tool {name}", result)
    vetted = vet_result(result)
    if isinstance(vetted, str):
        ctx.log.error("tool %s returned %s", name, vetted)
        return dict(BAD_RESULT)
    return vetted


def _failed(ctx: AppContext, what: str, error: BaseException) -> dict:
    ctx.log.error("%s failed", what, exc_info=error)
    phrase = next((p for kinds, p in ERROR_PHRASES if isinstance(error, kinds)), TOOL_FAILED)
    return dict(phrase)


async def _call(
    loaded: Loaded, event: str, fn: Callable, ctx: AppContext, *args, timeout: float
) -> None:
    """One handler, given `timeout` seconds; a failure or a timeout is logged and ends there."""
    plugin_log = _plugin_log(loaded)
    label = _label(fn)
    outcome, error = await bounded(
        lambda: fn(ctx, *args),
        timeout,
        plugin_log,
        f"{event} handler {label}",
        loaded.manifest.name,
        None,
    )
    if outcome is EXPIRED:
        # What this handler was given, not the whole limit: earlier handlers used some of it.
        plugin_log.warning(
            "%s handler %s did not finish in the %.3g s left of the %.3g s event limit",
            event,
            label,
            timeout,
            config.CFG.plugin_event_timeout_s,
        )
    elif isinstance(error, asyncio.CancelledError):
        # Nobody cancelled it: the handler raised it, which is its own failure.
        plugin_log.error(
            "plugin %s: %s handler %s ended in a cancellation it was not given; counted as a "
            "failure",
            loaded.manifest.name,
            event,
            label,
            exc_info=error,
        )
    elif outcome is FAILED:
        plugin_log.error("%s handler %s failed", event, label, exc_info=error)


async def _run_handlers(
    loaded: Loaded,
    event: str,
    fns: Sequence[Callable],
    context: Callable[[Loaded], AppContext],
    args: tuple,
    deadline: float,
) -> None:
    """One plugin's handlers for an event, in registration order, until the deadline."""
    loop = asyncio.get_running_loop()
    for i, fn in enumerate(fns):
        remaining = deadline - loop.time()
        if remaining <= 0:
            left = ", ".join(_label(f) for f in fns[i:])
            _plugin_log(loaded).warning(
                "%s handlers skipped, the time limit passed: %s", event, left
            )
            return
        await _call(loaded, event, fn, context(loaded), *args, timeout=remaining)


async def _emit(
    event: str, context: Callable[[Loaded], AppContext], args: tuple, deadline: float | None = None
) -> None:
    """Plugins run side by side under one event time limit (`deadline`, else one from now), so a
    plugin that hangs costs the others nothing; a plugin's own handlers keep their order."""
    if deadline is None:
        deadline = asyncio.get_running_loop().time() + config.CFG.plugin_event_timeout_s
    by_plugin: dict[str, tuple[Loaded, list[Callable]]] = {}
    for loaded, fn in current().handlers(event):
        by_plugin.setdefault(loaded.manifest.name, (loaded, []))[1].append(fn)
    # return_exceptions: a plugin that ends in CancelledError must not leave the others running
    # after the caller has gone. Cancelling the caller still cancels every one of them.
    outcomes = await asyncio.gather(
        *(_run_handlers(p, event, fns, context, args, deadline) for p, fns in by_plugin.values()),
        return_exceptions=True,
    )
    for (loaded, _), outcome in zip(by_plugin.values(), outcomes, strict=True):
        if isinstance(outcome, BaseException):
            log.error("plugin %s: %s handlers ended with %r", loaded.manifest.name, event, outcome)


async def emit(event: str, *args) -> None:
    """Call every handler of a server event with the AppContext.

    One that raises or outlives the event time limit does not stop the other plugins. After
    `server_stop` the handlers have run, so what the plugins spawned from the server is
    cancelled; the handlers and that wait share the one event time limit, and a task that
    ignores the cancellation is logged and left. Tool and slot calls given up on earlier and still
    running are named too.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + config.CFG.plugin_event_timeout_s
    await _emit(event, app_context, args, deadline)
    if event == "server_stop":
        works = [loaded.work for loaded in current().loaded()]
        stopped = {task for work in works for task in work.stop()}
        # Calls given up on may only be finishing their cleanup: they share the wait.
        waiting = stopped | {task for task in abandoned if not task.done()}
        if waiting:
            _, late = await asyncio.wait(waiting, timeout=max(0.0, deadline - loop.time()))
            for work in works:
                work.report_stuck(late)
            report_abandoned(late)


async def emit_session(event: str, conversation: Conversation, *args) -> None:
    """The same for a session event: handlers get a ToolContext on the conversation's state.

    A session that closes waits for the plugins no longer than the one event time limit.
    """

    def context(loaded: Loaded) -> ToolContext:
        return tool_context(
            loaded,
            http=conversation.http(),
            utterance="",
            state=conversation.state(loaded.manifest.name),
            work=conversation.work,
            session_id=conversation.session_id,
            transcript=conversation.transcript,
            conversation=conversation,
        )

    await _emit(event, context, args)

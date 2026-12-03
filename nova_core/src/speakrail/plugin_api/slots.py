"""The slots a plugin may fill: jobs one plugin does for core or for other abilities.

A plugin fills a slot with `@plugin.provides("<slot>")` on a function that takes the context and
returns an object with the methods below. Core loads the plugin only if the slot name is one of
`SLOTS` and the object has every method of that slot (checked by name, when Nova starts).

Methods may be `async def` (the usual case) or plain `def`. `http` is the caller's HTTP client:
use it, never close it. A method that cannot do its job right now (a service is down) raises
`SlotUnavailable`; core then carries on without it. Any other exception is logged and treated the
same way, and a call that takes longer than `plugin_slot_timeout_s` is given up on, so never
block the event loop inside a method.

A provider function may return None to decline its slot this time (a setting is off): the plugin
stays loaded, the slot stays free for another plugin, and core goes without it.

The function you register with `@plugin.provides` runs once when Nova starts, and again each time
`plugin list` is run. Keep it cheap and do no I/O in it: create the object, and connect inside
its methods. `ctx.spawn` in it is refused when no event loop runs (as in `plugin list`) and the
task would end at server stop anyway: start background work in a `server_start` handler instead.
"""

from __future__ import annotations

import inspect
import json
import math
import re
import string
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol

from .jobs import AGENT_PURPOSES

if TYPE_CHECKING:
    from . import AgentJob, FrontierJob

# The hand-off's trained name: the one core tool name an agent provider may take.
HANDOFF_TOOL = "claude_code"
# A tool name the chat template and the model's training accept.
AGENT_TOOL_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
# The declaration goes into every prompt of a session that has the hand-off.
AGENT_SPEC_MAX_CHARS = 4000
# The bounds of an agent's or a frontier's `limit_s`. An hour: longer than any hand-off the owner
# waits for; the registry adds its own margin.
TASK_LIMIT_MAX_S = 3600
# A second: no agent starts faster, so a shorter limit could only time out.
TASK_LIMIT_MIN_S = 1
# What core reads of an agent provider, once, in this order.
AGENT_ATTRIBUTES = ("tool", "spec", "fact", "limit_s", "run", "forget")
# The same of a frontier provider. Its limit_s has the agent's bounds: both run on the registry.
FRONTIER_ATTRIBUTES = ("limit_s", "ask")
# Read too, from either, when the provider has it; None when it has not.
OPEN_ATTRIBUTE = "open_command"
# Read too, from an agent, when it has it; AGENT_DEFAULT_PURPOSES when it has not.
PURPOSES_ATTRIBUTE = "purposes"
# What every agent provider serves: the hand-off was its one job before purposes existed.
AGENT_DEFAULT_PURPOSES = ("answer",)
# A session id as it may be shown and put in a command: nothing a shell or a page would read.
SESSION_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
# Core runs these behind its own gates (the access key, a held reply); a tool hands off through
# `ctx.tasks`, so `ctx.slot` never gives them out.
GATED_SLOTS = frozenset({"agent", "frontier"})


class Lists(Protocol):
    """Where the shopping list and the to-do list live."""

    async def list_add(self, http, list_name: str, item: str) -> dict:
        """Add `item` to the list called `list_name`; return the result for the model."""
        ...

    async def todo_add(self, http, text: str, due: str, list_name: str) -> dict:
        """Add a to-do, with a due date or time if `due` is not empty; return the result."""
        ...


class Notify(Protocol):
    """How the assistant reaches the user's phone."""

    async def notify(self, http, text: str, *, title: str = "") -> bool:
        """Send a notification; True if it was sent."""
        ...


class HomePosition(Protocol):
    """Where home is, when the user has told some other service."""

    async def home_position(self, http) -> tuple[float, float] | None:
        """Return (latitude, longitude), or None if the position is not known."""
        ...


class Helper(Protocol):
    """Small background text jobs (a summary, fact extraction), never on the reply path."""

    async def ask(self, prompt: str, limit_s: float) -> str | None:
        """Answer `prompt` in at most `limit_s` seconds; None when there is no usable answer.

        Named `limit_s` because `call_slot` keeps `timeout_s` for its own, outer limit.
        """
        ...


class Agent(Protocol):
    """Who answers the hand-off: the tool the model gives a task to, which runs in the background.

    Core reads `tool`, `spec`, `fact` and `limit_s` once, when the provider is built, and fills
    `{name}` in the spec and the fact with the assistant's name. The tool is declared only in a
    session that presented the access key.

    - `tool`: the tool's name, `[a-z][a-z0-9_]{0,63}`; no core tool's name except "claude_code",
      the name the model was trained on.
    - `spec`: its declaration (a text `description`, `args` with `task`, the one argument core
      reads besides `context`, though a `question` the model gives in its place is read as the
      task; at most 4000 characters as JSON).
    - `fact`: the line the system prompt gets about it (at most `plugin_fact_max_chars`).
    - `limit_s`: how long a run may take, 1 to 3600 seconds as a plain `int` or `float` (not a
      subclass); core adds a margin and then gives the model "timed out".
    - `open_command` (optional): the command that opens a job's own session, with `{session}` as
      its one field, for an agent that keeps sessions the owner can open and names one through
      `job.found_session`. The drawer shows it filled, to a page with the access key, once the
      id is a SESSION_REF. Without it, nothing shows where a job runs.
    - `purposes` (optional): the `AGENT_PURPOSES` it serves, as a tuple of distinct values that
      includes "answer"; `("answer",)` without it. A job's `purpose` is one of them; a "code"
      job runs in `job.workdir` with the model of `job.tier` for at most `job.limit_s` (its own
      `limit_s` when that is 0).
    """

    tool: str
    spec: Mapping
    fact: str
    limit_s: float

    async def run(self, job: AgentJob) -> dict:
        """Do `job`; return `{"answer": text}` or `{"error": text}`. Anything else, an exception
        or a run past the limit reaches the model as a fixed error. When cancelled, stop what
        the run started (its processes too)."""
        ...

    def forget(self, key: str) -> None:
        """Drop the resume state kept under `key` or under `key` + "#...": core calls it with the
        conversation's key when the chat is reset and with the session's key when it ends.
        It is a plain function that returns at once: core does not await it."""
        ...


class Frontier(Protocol):
    """Who answers ask_frontier: a bigger model the model can put a hard question to, answered
    in the background.

    Core declares ask_frontier with its own text and fact; the plugin gives neither. Core keeps
    `limit_s` and `ask` as they are when the provider is built.

    - `limit_s`: how long one question may take, as the Agent's; core adds a margin and then
      gives the model "timed out".
    - `open_command` (optional): as the Agent's.
    """

    limit_s: float

    async def ask(self, job: FrontierJob) -> dict:
        """Answer `job`; return `{"answer": text}`, with `"confidence": text` after it when the
        answer named one, or `{"error": text}`. Anything else, an exception or a question past
        the limit reaches the model as a fixed error. When cancelled, send nothing more."""
        ...


SLOTS: Mapping[str, type] = MappingProxyType(
    {
        "lists": Lists,
        "notify": Notify,
        "home_position": HomePosition,
        "helper": Helper,
        "agent": Agent,
        "frontier": Frontier,
    }
)


@dataclass(frozen=True)
class ReadAgent:
    """An agent provider as core keeps it: what it read of the provider at load."""

    tool: str
    spec: Mapping
    fact: str
    limit_s: float
    run: Callable[[AgentJob], object]
    forget: Callable[[str], None]
    open_command: str | None = None
    purposes: tuple[str, ...] = AGENT_DEFAULT_PURPOSES


@dataclass(frozen=True)
class ReadFrontier:
    """A frontier provider as core keeps it: what it read of the provider at load."""

    limit_s: float
    ask: Callable[[FrontierJob], object]
    open_command: str | None = None

    def run(self, job: FrontierJob) -> object:
        # core's question path runs every question runner's `run`
        return self.ask(job)


# slot -> what core keeps of its provider, the attributes read into it, and those it may leave out
_READ = {
    "agent": (ReadAgent, AGENT_ATTRIBUTES, (OPEN_ATTRIBUTE, PURPOSES_ATTRIBUTE)),
    "frontier": (ReadFrontier, FRONTIER_ATTRIBUTES, (OPEN_ATTRIBUTE,)),
}
# what core keeps of an attribute a provider left out
_LEFT_OUT = {OPEN_ATTRIBUTE: None, PURPOSES_ATTRIBUTE: AGENT_DEFAULT_PURPOSES}


def read(slot: str, provider: object) -> tuple[object, str]:
    """What core keeps of a built provider, and why it cannot (or ""): an agent's and a frontier
    model's attributes are read here once, so a property cannot answer differently later. (The
    loader looked each method up already, to name a missing one: the value kept is this read's.)"""
    if slot not in _READ:
        return provider, ""
    kept, attributes, optional = _READ[slot]
    values = {}
    for key in (*attributes, *optional):
        default = (_LEFT_OUT[key],) if key in optional else ()
        try:
            values[key] = getattr(provider, key, *default)
        except (Exception, SystemExit) as error:  # its text may hold a value: the type only
            return None, f"reading its {key} raised {type(error).__name__}"
    if reason := _open_problem(values[OPEN_ATTRIBUTE]):
        return None, reason
    if PURPOSES_ATTRIBUTE in values and (reason := _purposes_problem(values[PURPOSES_ATTRIBUTE])):
        return None, reason
    return kept(**values), ""


_PURPOSES_REASON = (
    'its purposes must be a tuple of distinct values of AGENT_PURPOSES, "answer" among them'
)


def _purposes_problem(purposes: object) -> str | None:
    # The exact types, as in _limit_problem: a subclass's comparisons are the plugin's code.
    if (
        type(purposes) is not tuple
        or not all(type(p) is str and p in AGENT_PURPOSES for p in purposes)
        or len(set(purposes)) != len(purposes)
        or "answer" not in purposes
    ):
        return _PURPOSES_REASON
    return None


def _open_problem(open_command) -> str | None:
    if open_command is None:
        return None
    try:
        parsed = string.Formatter().parse(open_command)
        # no conversion and no format spec: `{session:>99999999}` would pad without end
        fields = [(f, spec, conv) for _, f, spec, conv in parsed if f is not None]
    except (TypeError, ValueError):  # not text, or a brace left open
        fields = []
    if type(open_command) is not str or fields != [("session", "", None)]:
        return "its open_command must be text whose one field is {session}"
    return None


def _spec_problem(spec: Mapping) -> str | None:
    description = spec.get("description") if isinstance(spec, Mapping) else None
    if not isinstance(description, str) or not description.strip():
        return "its spec needs a text description"
    if len(json.dumps(dict(spec))) > AGENT_SPEC_MAX_CHARS:
        return f"its spec is over {AGENT_SPEC_MAX_CHARS} characters as JSON"
    args = spec.get("args")
    # core reads the hand-off's text from `task` alone (`?` marks an argument optional)
    if not isinstance(args, Mapping) or not {"task", "task?"} & set(args):
        return "its spec must take a task"
    return None


def _limit_problem(limit_s: float) -> str | None:
    # The exact types: a subclass's comparisons are the plugin's code, and they would run here,
    # where nothing catches what they raise. bool is not int here either.
    number = type(limit_s) in (int, float)
    if not (number and math.isfinite(limit_s)) or not (
        TASK_LIMIT_MIN_S <= limit_s <= TASK_LIMIT_MAX_S
    ):
        return f"its limit_s must be a number from {TASK_LIMIT_MIN_S} to {TASK_LIMIT_MAX_S}"
    return None


def problem(slot: str, provider: object, *, reserved: Collection[str], fact_max: int) -> str | None:
    """Why a provider `read` kept cannot serve `slot`, or None. A reason never holds a value
    the plugin gave: it may be a secret, and reasons are logged and listed. An agent's spec
    comes as a copy of plain JSON data with the name filled in, as core will declare it; its
    tool and fact must be plain `str`, whose methods a plugin cannot override."""
    if isinstance(provider, ReadFrontier):
        if reason := _limit_problem(provider.limit_s):
            return reason
        return None if inspect.iscoroutinefunction(provider.ask) else "its ask must be async"
    if not isinstance(provider, ReadAgent):
        return None
    tool, spec, fact, limit_s = provider.tool, provider.spec, provider.fact, provider.limit_s
    if type(tool) is not str or not AGENT_TOOL_NAME.fullmatch(tool):
        return f"its tool name must match {AGENT_TOOL_NAME.pattern}"
    if tool in reserved and tool != HANDOFF_TOOL:
        return "its tool name is a core tool's"
    if reason := _spec_problem(spec):
        return reason
    if type(fact) is not str:
        return "its fact must be text"
    if len(fact) > fact_max:
        return f"its fact is over {fact_max} characters"
    if reason := _limit_problem(limit_s):
        return reason
    if not inspect.iscoroutinefunction(provider.run):
        return "its run must be async"
    if inspect.iscoroutinefunction(provider.forget):  # core calls it without awaiting
        return "its forget must not be async"
    return None


def methods(slot: str) -> tuple[str, ...]:
    """The method names a provider of `slot` must have."""
    return tuple(
        name
        for name, value in vars(SLOTS[slot]).items()
        if inspect.isfunction(value) and not name.startswith("_")
    )

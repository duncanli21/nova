"""Test helpers for plugin authors: stand-in contexts (a tool's, a phrase handler's, a command's),
callers of a tool, an action and a phrase handler,
and (from testing_runs.py) the hand-off fakes: a fake command-line program, a fake HTTP client,
an asyncio spy, a socket guard."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import logging
import sys
import tempfile
from collections.abc import Collection, Coroutine, Iterator, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from speakrail.plugin_api import (
    NO_SESSION_ID,
    NOTICE_MAX_CHARS,
    AgentJob,
    AppContext,
    AppTasks,
    CoreView,
    Home,
    PhraseContext,
    Plugin,
    PluginError,
    TaskRefused,
    Tasks,
    ToolContext,
    filter_args,
    made_phrases,
    phrase_words,
    slots,
)
from speakrail.plugin_api.jobs import SERVER_ONLY

# The hand-off fakes live in their own module (testing_runs.py); they are named here too.
from speakrail.plugin_api.testing_runs import (  # noqa: F401 (named here for plugin tests)
    HOLD_LIMIT_S,
    POLL_S,
    AsyncioSpy,
    FakeCLI,
    FakeHttp,
    FakeResponse,
    alive,
    client_sessions,
    eventually,
    gone,
    group_members,
    no_sockets,
    run,
)

if TYPE_CHECKING:
    import aiohttp


# Not the real default: a test that checks a message should pass the name it expects.
DEFAULT_ASSISTANT_NAME = "Assistant"


def fake_core(root: Path | None = None) -> CoreView:
    """A `CoreView` with every path under `root`, and `parse_persona` the identity. Nothing is
    created; without a `root` the paths are under the system temp folder."""
    root = root or Path(tempfile.gettempdir()) / "nova-fake-core"
    return CoreView(
        persona_dir=root / "personas",
        sessions_dir=root / "sessions",
        tokenizer_dir=root / "tokenizer",
        server_log=root / "logs" / "harness.log",
        python=sys.executable,
        repo_root=root / "repo",
        parse_persona=lambda text: text,
        service_unit="",
    )


class FakeTasks:
    """Satisfies `Tasks`: each hand-off a tool starts is added to `started` and gets the id c1,
    c2, ...; with `handoff=None` (a session that may not hand off) every start is refused."""

    def __init__(self, handoff: str | None = "claude_code", turn_started: bool = False):
        self.handoff = handoff
        self.turn_started = turn_started
        self.started: list[str] = []

    async def start_handoff(self, task: str) -> str:
        if self.handoff is None or not isinstance(task, str) or not task.strip():
            raise TaskRefused("no hand-off starts")
        self.started.append(task)
        return f"c{len(self.started)}"

    async def start_code_job(self, job: AgentJob) -> dict:
        """As a real session's view: code jobs start only from the server's context."""
        raise TaskRefused(SERVER_ONLY)


class FakeAppTasks:
    """Satisfies `AppTasks` (a server context's `ctx.tasks`; `FakeContext(tasks=...)` takes it):
    each job `start_code_job` is given is added to `started`; it then raises `TaskRefused(refuse)`
    when `refuse` is set, else returns `result`, `{"answer": "done"}` when none is given."""

    def __init__(self, *, result: dict | None = None, refuse: str = ""):
        self.result = result
        self.refuse = refuse
        self.started: list[AgentJob] = []

    async def start_code_job(self, job: AgentJob) -> dict:
        self.started.append(job)
        if self.refuse:
            raise TaskRefused(self.refuse)
        return self.result or {"answer": "done"}


class FakeAgent:
    """Satisfies the `agent` slot (`slots.Agent`): each job `run` is given is added to `jobs`,
    and every run returns `result`, `{"answer": "done"}` when none is given."""

    tool = "fake_agent"
    fact = "{name} can hand tasks to a fake agent."

    def __init__(
        self,
        *,
        purposes: tuple[str, ...] = ("answer",),
        result: dict | None = None,
        limit_s: float = 60.0,
    ):
        self.purposes = purposes
        self.result = result
        self.limit_s = limit_s
        self.spec = {"description": "Hand {name} a task.", "args": {"task": "string"}}
        self.jobs: list[AgentJob] = []

    async def run(self, job: AgentJob) -> dict:
        self.jobs.append(job)
        return self.result or {"answer": "done"}

    def forget(self, key: str) -> None:
        """It keeps no resume state."""


class FakeContext:
    """Satisfies `ToolContext`; every field can be set by keyword.

    `spawn` starts the task on the running loop and records it in `spawned`; `cancel_spawned()`
    stops them, as server stop or session close would.
    """

    def __init__(
        self,
        *,
        name: str = "fake",
        config: Mapping[str, object] | None = None,
        data_dir: Path | None = None,
        home: Home | None = None,
        log: logging.Logger | None = None,
        http: aiohttp.ClientSession | None = None,
        utterance: str = "",
        state: dict | None = None,
        secrets: dict[str, str] | None = None,
        slots: dict[str, object] | None = None,
        assistant_name: str = DEFAULT_ASSISTANT_NAME,
        resets: int = 0,
        summarised: bool = False,
        personas: Sequence[str] = (),
        voices: Sequence[str] = (),
        voice_moods: bool = False,
        session_id: str = NO_SESSION_ID,
        transcript_lines: Sequence[str] = (),
        turn: int = 0,
        tasks: Tasks | AppTasks | None = None,
        turn_results: Sequence[dict] = (),
        core: CoreView | None = None,
        session_key: str = "s1",
        say_now_result: int = 1,
        trusted: bool = False,
    ):
        self.core = core or fake_core()
        self.trusted = trusted
        self.session_key = session_key
        # What `say_now` answers; each call is recorded in `said_now` as (kind, result, notice).
        self.say_now_result = say_now_result
        self.said_now: list[tuple[str, dict, str]] = []
        self.turn = turn
        self.turn_results = list(turn_results)
        self.tasks = FakeTasks() if tasks is None else tasks
        self.resets = resets
        self.summarised = summarised
        self.personas = tuple(personas)
        self.voices = tuple(voices)
        self.voice_moods = voice_moods
        self.session_id = session_id
        self._transcript_lines = list(transcript_lines)
        self.name = name
        self.assistant_name = assistant_name
        self.config: Mapping[str, object] = MappingProxyType(dict(config or {}))
        self._data_dir = data_dir
        self.home = home or Home(city="", timezone="UTC")
        self.log = log or logging.getLogger(f"nova_plugins.{name}")
        self.http = http
        self.utterance = utterance
        self.state = {} if state is None else state
        self.secrets = secrets or {}
        self.slots = slots or {}
        self.said: list[tuple[str, dict]] = []
        # What the agent jobs from `agent_jobs` showed, in order.
        self.shown: list[str] = []
        self.sessions: list[str] = []  # what agent_jobs' jobs gave found_session
        # Each non-empty notice, cut as the page would get it.
        self.notices: list[str] = []
        self.say_later_result = 0
        self.spawned: list[asyncio.Task] = []
        # Each `found` call, in order: {"results", "failed", "cached"} (core keeps only the lead
        # tool's, cut; this keeps what the tool gave).
        self.found_calls: list[dict] = []
        self._work = None

    def found(self, results: list[dict], *, failed: bool = False, cached: bool = False) -> None:
        self.found_calls.append({"results": results, "failed": failed, "cached": cached})

    @classmethod
    def for_plugin(
        cls, folder: Path, *, config: Mapping[str, object] | None = None, **fields
    ) -> FakeContext:
        """A context for the plugin in `folder`: its name, its `[config]` defaults overridden by
        `config`, and only the secrets its manifest lists; other fields pass through. A config key
        or value type the loader would skip the plugin for raises `PluginError`."""
        # Imported here: the manifest parser is core; this module must import without it.
        from speakrail import plugins

        try:
            manifest = plugins.read_manifest(folder)
            merged = plugins.merged_config(manifest, config or {}, "for_plugin")
        except ValueError as error:
            raise PluginError(str(error)) from None
        allowed = {
            k: v for k, v in (fields.pop("secrets", None) or {}).items() if k in manifest.secrets
        }
        fields.setdefault("log", logging.getLogger(f"{plugins.NAMESPACE}.{manifest.name}"))
        return cls(
            name=manifest.name,
            config=merged,
            secrets=allowed,
            **fields,
        )

    @property
    def data_dir(self) -> Path:
        # A default under the working directory would let a test write into the repo.
        if self._data_dir is None:
            raise RuntimeError(
                "this test reads data_dir: pass data_dir=tmp_path to FakeContext or load_plugin"
            )
        return self._data_dir

    def transcript(self, n: int) -> list[str]:
        return self._transcript_lines[-n:] if n > 0 else []

    def agent_jobs(
        self, *tasks: str, context: str = "", asker_private: bool = False
    ) -> list[AgentJob]:
        """One `AgentJob` per task, as core builds it for an agent provider's `run`: asked in
        this context's session (its `session_id`, `resets`, last 30 transcript lines), with ids
        c1, c2, ... What a job shows is added to `shown`, the sessions it finds to `sessions`.
        A page with the access key asks, unless `asker_private`: then the job finds nothing."""
        # Imported here: the job builder is core, and this module must import without it.
        from speakrail.harness.handoff_jobs import agent_job

        conversation = "\n".join(self.transcript(30))
        ids = {"session_id": self.session_id, "session_key": self.name}
        ids["conversation_key"] = f"{self.name}#{self.resets}"
        hooks = {"show": self.shown.append, "found_session": self.sessions.append}
        return [
            agent_job(
                task,
                context,
                conversation,
                **ids,
                task_id=f"c{n}",
                **hooks,
                asker_private=asker_private,
            )
            for n, task in enumerate(tasks, 1)
        ]

    def secret(self, name: str) -> str:
        return self.secrets.get(name, "")

    def slot(self, name: str) -> object | None:
        # As the real context: a tool hands off through `tasks`, never through these slots.
        return None if name in slots.GATED_SLOTS else self.slots.get(name)

    async def say_later(self, kind: str, result: dict, *, notice: str = "") -> int:
        self.said.append((kind, result))
        if notice:
            self.notices.append(notice[:NOTICE_MAX_CHARS])
        return self.say_later_result

    async def say_now(self, kind: str, result: dict, *, notice: str = "") -> int:
        self.said_now.append((kind, result, notice))
        return self.say_now_result

    def spawn(self, coro: Coroutine) -> asyncio.Task | None:
        """Like the real context: the same `Work` class, so a task that raises is logged and
        awaiting it gives None, and after `cancel_spawned()` (or with no running loop) the
        coroutine is closed and the answer is None."""
        if not inspect.iscoroutine(coro):
            raise TypeError(f"spawn needs a coroutine object, got {type(coro).__name__}")
        task = self._owner().spawn(coro, self.name, self.log)
        if task is not None:
            self.spawned.append(task)
        return task

    def cancel_spawned(self) -> asyncio.Future:
        """End the context's background work: cancel every spawned task now and refuse any
        later spawn. Await the result to let the tasks finish unwinding."""
        return asyncio.gather(*self._owner().stop(), return_exceptions=True)

    def _owner(self):
        # Imported here: the real implementation is core, and this module must import without it.
        from speakrail import plugins

        if self._work is None:
            self._work = plugins.Work()
        return self._work


class FakePhraseContext(FakeContext):
    """Satisfies `PhraseContext`: `sleep_after_reply(why)` adds `why` to `sleeps` and answers
    `sleep_result`. `use_persona(name)` switches `persona` as core does: to `name` when it is
    one of `personas` (the listed ones), with `""` to `user_persona`; each switch is added to
    `personas_used`, and it answers False for any other name or when `persona` is that one
    already. `use_voice(name)` does the same with `voice`, `voices` and `default_voice` (what
    `None` picks), each pick in `voices_used`. Every other field as `FakeContext`."""

    def __init__(
        self,
        *,
        sleep_result: bool = True,
        persona: str = "nova",
        personas: Collection[str] = (),
        user_persona: str = "nova",
        voice: str = "",
        default_voice: str = "",
        **fields,
    ):
        super().__init__(**fields)
        self.voice = voice
        self.default_voice = default_voice or voice
        self.voices_used: list[str | None] = []
        self.sleep_result = sleep_result
        self.sleeps: list[str] = []
        self.persona = persona
        self.personas = tuple(personas)
        self.user_persona = user_persona
        self.personas_used: list[str] = []

    def sleep_after_reply(self, why: str) -> bool:
        self.sleeps.append(why)
        return self.sleep_result

    def use_persona(self, name: str) -> bool:
        if not isinstance(name, str) or (name and name not in self.personas):
            return False
        target = name or self.user_persona
        if self.persona == target:
            return False
        self.persona = target
        self.personas_used.append(name)
        return True

    def use_voice(self, name: str | None) -> bool:
        if name is not None and name not in self.voices:
            return False
        target = self.default_voice if name is None else name
        if self.voice == target:
            return False
        self.voice = target
        self.voices_used.append(name)
        return True


class FakeCommandContext:
    """Satisfies `CommandContext`: what a plugin's command is given, every field by keyword.
    `slot()` gives `slots[name]`, and never the `agent` or `frontier` one, as the real one."""

    def __init__(
        self,
        *,
        name: str = "test",
        config: Mapping[str, object] | None = None,
        data_dir: Path | None = None,
        home: Home | None = None,
        assistant_name: str = DEFAULT_ASSISTANT_NAME,
        secrets: dict[str, str] | None = None,
        slots: dict[str, object] | None = None,
        core: CoreView | None = None,
    ):
        self.core = core or fake_core()
        self.name = name
        self.config: Mapping[str, object] = MappingProxyType(dict(config or {}))
        self._data_dir = data_dir
        self.home = home or Home(city="", timezone="UTC")
        self.log = logging.getLogger(f"nova_plugins.{name}")
        self.assistant_name = assistant_name
        self.secrets = secrets or {}
        self.slots = slots or {}

    @property
    def data_dir(self) -> Path:
        # A default under the working directory would let a test write into the repo.
        if self._data_dir is None:
            raise RuntimeError("this test reads data_dir: pass data_dir=tmp_path")
        return self._data_dir

    def secret(self, name: str) -> str:
        return self.secrets.get(name, "")

    def slot(self, name: str) -> object | None:
        return None if name in slots.GATED_SLOTS else self.slots.get(name)


async def call_tool(plugin: Plugin, name: str, ctx: ToolContext, /, **args):
    """Run a registered tool the way core does, dropping arguments its spec does not declare.

    The first three parameters are positional-only so a tool may have an argument called
    `name`, `ctx` or `plugin`.
    """
    if name not in plugin.tools:
        raise LookupError(f"no tool {name!r}; registered: {', '.join(plugin.tools) or 'none'}")
    tool = plugin.tools[name]
    return await tool.fn(ctx, **filter_args(tool.spec, args))


@contextlib.contextmanager
def home_timezone(name: str) -> Iterator[None]:
    """Inside the block the home time zone is `name` (an IANA name) for every `plugin_api.when`
    helper: for a test whose times are written in one zone."""
    # Imported here: the helpers wrap core's date code; this module must import without it.
    from speakrail.harness import when

    kept = when.CFG
    when.CFG = dataclasses.replace(kept, home_timezone=name)
    try:
        yield
    finally:
        when.CFG = kept


def core_secret_names() -> tuple[str, ...]:
    """The names of the secrets core reads itself: `child_env` keeps each of them from every
    child, so a test of a child's environment sets them and checks that none arrives."""
    # Imported here: the list is core's, and this module must import without it.
    from speakrail import config

    return tuple(config.CORE_SECRETS)


def given_to_model(result: object) -> dict | None:
    """What the model is given of an agent's or a frontier's result, without its `task_id`: the
    task registry's one cut, or None for a shape the registry refuses (the model then hears that
    the task returned no usable answer)."""
    # Imported here: the cut is core's, and this module must import without it.
    from speakrail.plugins.result import usable_answer

    return usable_answer(result)


async def call_action(plugin: Plugin, name: str, ctx: AppContext, row_id: str) -> dict:
    """Run a registered drawer action as core does, with the id of the row it was pressed on."""
    if name not in plugin.actions:
        raise LookupError(f"no action {name!r}; registered: {', '.join(plugin.actions) or 'none'}")
    return await plugin.actions[name].fn(ctx, row_id)


def call_phrase(plugin: Plugin, phrase: str, ctx: PhraseContext) -> None:
    """Run the handler registered or made for `phrase` as core does when the user says it: with
    the phrase as registered or made (`phrase` is compared by its words, as core compares what
    is said). The plugin's phrase makers are called with `ctx` and kept as core keeps them."""
    every = list(plugin.phrases.values())
    for maker in plugin.phrase_makers:
        every += made_phrases(maker(ctx), {p.words for p in every})[0]
    found = next((p for p in every if p.words == phrase_words(phrase)), None)
    if found is None:
        listed = ", ".join(p.text for p in every) or "none"
        raise LookupError(f"no phrase {phrase!r}; registered: {listed}")
    found.fn(ctx, found.text)


def load_plugin(
    folder: Path,
    *,
    config: Mapping[str, object] | None = None,
    data_dir: Path | None = None,
    secrets: dict[str, str] | None = None,
) -> Plugin:
    """Load one plugin folder through the real validation and import path and return its `Plugin`.

    `config` overrides the manifest defaults; `data_dir` and `secrets` (only names the manifest
    lists are returned, as in the real context) are what the plugin's checks see. Raises
    `PluginError` with the reason when the loader would skip the plugin. Nothing becomes the active
    registry and the environment's NOVA_PLUGIN_* variables are not read, so a test sees only what
    it passes.
    """
    # Imported here: the loader is core, and this module must stay importable without it.
    from speakrail import plugins

    name = folder.name
    with plugins.quiet_skips():  # the reason is raised below
        registry = plugins.load(
            [folder.parent],
            {name: {"enabled": True, **(config or {})}},
            overrides={},
            reserved_tools=(),
            context=lambda loaded: FakeContext(
                name=name,
                config=loaded.config,
                data_dir=data_dir,
                secrets={k: v for k, v in (secrets or {}).items() if k in loaded.manifest.secrets},
            ),
            source="load_plugin",
        )
    status = next(s for s in registry.statuses if s.name == name)
    if status.state != "on":
        raise PluginError(status.reason or f"plugin {name!r} was not loaded ({status.state})")
    return sys.modules[f"{plugins.NAMESPACE}.{name}"].plugin

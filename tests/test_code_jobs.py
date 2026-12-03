"""`ctx.tasks.start_code_job` (plan 3c-c M5): a plugin whose manifest lists
`agent_purposes = ["code"]` starts a code job on the agent from a server-lifetime context. Core
calls the provider directly, not through the task registry; refusals raise `TaskRefused` with
fixed texts in a fixed order, and what comes back is one of a few fixed shapes."""

import asyncio
import logging
from pathlib import Path

import pytest
from speakrail import plugins
from speakrail.harness import handoffs
from speakrail.plugin_api import AgentJob, Plugin, TaskRefused, slots
from speakrail.plugin_api.testing import FakeAgent, FakeAppTasks, FakeContext, FakeTasks
from speakrail.plugins import bounded, code_jobs, runtime
from speakrail.plugins import registry as plugin_registry

SESSION_OWNED = "code jobs start only from the server's context"
NOT_DECLARED = 'the manifest does not list agent_purposes = ["code"]'
WAIT_S = 5.0  # how long a test waits for what must happen


def code_job(folder: Path, **fields) -> AgentJob:
    given = {
        "task": "fix the bug",
        "context": "",
        "conversation": "",
        "prompt": "Fix the bug in the parser.",
        "instructions": "",
        "session_id": "session",
        "session_key": "",
        "conversation_key": "",
        "label": "fix the bug",
        "task_id": "i1",
        "show": lambda _: None,
        "asker_private": False,
        "purpose": "code",
        "tier": "default",
        "workdir": str(folder),
        "limit_s": 60.0,
    }
    return AgentJob(**{**given, **fields})


@pytest.fixture
def server(monkeypatch, cfg, tmp_path):
    """server(agent, purposes=("code",), plugin=None): the app context of plugin `coder`, whose
    manifest lists `purposes`, in an active registry whose `agent` slot `agent` fills (None:
    nothing does)."""
    cfg(plugin_data_dir=str(tmp_path / "data"))

    def build(agent, purposes=("code",), plugin=None):
        manifest = plugins.Manifest(
            "coder", "d", "1", (), False, (), (), {}, tmp_path / "coder", purposes
        )
        loaded = plugins.Loaded(manifest, plugin or Plugin(), {})
        registry = plugins.Registry()
        registry.add(loaded)
        registry.statuses.append(plugins.Status("coder", "on", "", manifest))
        if agent is not None:
            kept, reason = slots.read("agent", agent)
            assert reason == ""
            registry.built_slots["agent"] = kept
        monkeypatch.setattr(plugin_registry, "_active", registry)
        return plugins.app_context(loaded)

    return build


def coder() -> FakeAgent:
    return FakeAgent(purposes=("answer", "code"), result={"answer": "Fixed."})


def refused(ctx_tasks, job) -> str:
    with pytest.raises(TaskRefused) as raised:
        asyncio.run(ctx_tasks.start_code_job(job))
    return str(raised.value)


def test_a_server_context_runs_the_job_on_the_agent(server, tmp_path):
    agent = coder()
    job = code_job(tmp_path)
    assert asyncio.run(server(agent).tasks.start_code_job(job)) == {"answer": "Fixed."}
    assert agent.jobs == [job]


def test_a_server_start_handler_may_start_a_code_job(server, tmp_path):
    agent, plugin, got = coder(), Plugin(), []

    @plugin.on("server_start")
    async def start(ctx):
        got.append(await ctx.tasks.start_code_job(code_job(tmp_path)))

    server(agent, plugin=plugin)
    asyncio.run(runtime.emit("server_start"))
    assert got == [{"answer": "Fixed."}]
    assert len(agent.jobs) == 1


class _Session:
    handoff_tool = "claude_code"
    closed = False


def test_refused_from_a_session_owned_context(server, tmp_path):
    agent = coder()
    app = server(agent)
    (loaded,) = plugins.current().loaded()
    reply = type("Reply", (), {"held": False})()
    session = _Session()
    views = {
        "no session": plugins.tool_context(loaded, http=None, utterance="", state={}).tasks,
        "session work": plugins.tool_context(
            loaded, http=None, utterance="", state={}, work=plugins.Work()
        ).tasks,
        "_NoHandoff": runtime.NO_HANDOFF,
        "plugin_view": handoffs.plugin_view(session, reply),
        "counted_view": handoffs.counted_view(session, reply, lambda: None, set(), lambda: None),
        "FakeTasks": FakeTasks(),
    }
    for name, view in views.items():
        assert refused(view, code_job(tmp_path)) == SESSION_OWNED, name
    assert agent.jobs == []
    assert app.tasks is not runtime.NO_HANDOFF


def test_refused_from_a_session_event_handler(server, tmp_path):
    agent, plugin, got = coder(), Plugin(), []

    @plugin.on("session_start")
    async def start(ctx):
        try:
            await ctx.tasks.start_code_job(code_job(tmp_path))
        except TaskRefused as refusal:
            got.append(str(refusal))

    server(agent, plugin=plugin)
    conversation = plugins.Conversation(lambda: None, plugins.Work(), key="live-1")
    asyncio.run(plugins.emit_session("session_start", conversation))
    assert got == [SESSION_OWNED]
    assert agent.jobs == []


def test_refused_without_agent_purposes_in_the_manifest(server, tmp_path):
    agent = coder()
    assert refused(server(agent, purposes=()).tasks, code_job(tmp_path)) == NOT_DECLARED
    assert agent.jobs == []


@pytest.mark.parametrize("job", ["answer", "", None, "not a job"], ids=repr)
def test_refused_unless_a_code_job(server, tmp_path, job):
    agent = coder()
    given = job if job == "not a job" else code_job(tmp_path, purpose=job)
    assert refused(server(agent).tasks, given) == "not a code job"
    assert agent.jobs == []


@pytest.mark.parametrize("tier", ["", "Strong", "zz-tier", None, 1], ids=repr)
def test_refused_with_a_bad_tier(server, tmp_path, tier):
    agent = coder()
    assert refused(server(agent).tasks, code_job(tmp_path, tier=tier)) == "bad job: tier"
    assert agent.jobs == []


@pytest.mark.parametrize(
    "limit_s",
    [float("nan"), float("inf"), float("-inf"), -1.0, -0.001, 3600.5, True, False, "60", None],
    ids=repr,
)
def test_refused_with_a_bad_limit_s(server, tmp_path, limit_s):
    agent = coder()
    assert refused(server(agent).tasks, code_job(tmp_path, limit_s=limit_s)) == "bad job: limit_s"
    assert agent.jobs == []


def test_a_limit_s_from_0_to_the_task_limit_is_taken(server, tmp_path):
    agent = coder()
    tasks = server(agent).tasks
    for limit_s in (0, 0.0, 0.5, 1, slots.TASK_LIMIT_MAX_S):
        asyncio.run(tasks.start_code_job(code_job(tmp_path, limit_s=limit_s)))
    # passed through as given: 0 tells the provider to use its own limit
    assert [job.limit_s for job in agent.jobs] == [0, 0.0, 0.5, 1, slots.TASK_LIMIT_MAX_S]


def test_a_limit_s_of_0_is_bounded_by_the_providers_limit(server, tmp_path, monkeypatch):
    class Slow(FakeAgent):
        async def run(self, job):
            await asyncio.sleep(0.3)
            return {"answer": "slow"}

    # the margin made 0 for the test: a job limit of 0 would then time out at once
    monkeypatch.setattr(plugins.tasks, "TASK_MARGIN_S", 0)
    tasks = server(Slow(purposes=("answer", "code"), limit_s=1)).tasks
    assert asyncio.run(tasks.start_code_job(code_job(tmp_path, limit_s=0))) == {"answer": "slow"}


@pytest.mark.parametrize(
    "workdir", ["", "relative/folder", "sub", ".", "missing", "a-file", None], ids=repr
)
def test_refused_with_a_bad_workdir(server, tmp_path, monkeypatch, workdir):
    (tmp_path / "a-file").write_text("x")
    # "sub" and "." exist from the working folder: a relative path is refused all the same
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path)
    given = str(tmp_path / workdir) if workdir in ("missing", "a-file") else workdir
    agent = coder()
    assert refused(server(agent).tasks, code_job(tmp_path, workdir=given)) == "bad job: workdir"
    assert agent.jobs == []


def test_refused_without_an_agent(server, tmp_path):
    assert refused(server(None).tasks, code_job(tmp_path)) == "no agent"


def test_refusals_are_checked_in_the_order_of_the_table(server, tmp_path):
    bad = {"purpose": "answer", "tier": "x", "limit_s": -1.0, "workdir": ""}
    assert refused(server(None, purposes=()).tasks, code_job(tmp_path, **bad)) == NOT_DECLARED
    tasks = server(None).tasks
    expected = ["not a code job", "bad job: tier", "bad job: limit_s", "bad job: workdir"]
    for field, reason in zip(list(bad), expected, strict=True):
        assert refused(tasks, code_job(tmp_path, **bad)) == reason
        del bad[field]
    assert refused(tasks, code_job(tmp_path)) == "no agent"


def test_unsupported_provider_returns_fixed_error(server, tmp_path):
    agent = FakeAgent(purposes=("answer",))
    got = asyncio.run(server(agent).tasks.start_code_job(code_job(tmp_path)))
    assert got == {"error": "unsupported"}
    assert agent.jobs == []


@pytest.mark.parametrize(
    "result",
    [
        {"answer": "x" * 6000},
        {"answer": "y" * 40_000},
        {"error": "e" * 5000},
        {"confidence": "c" * 50, "answer": "a" * 2000},
    ],
    ids=["6000", "40000", "error", "confidence"],
)
def test_answer_comes_back_uncut(server, tmp_path, result):
    agent = FakeAgent(purposes=("answer", "code"), result=result)
    got = asyncio.run(server(agent).tasks.start_code_job(code_job(tmp_path)))
    assert got == result
    # one shape per outcome: an answer's keys in the fixed order, whatever the provider's
    assert list(got) == [key for key in ("answer", "error", "confidence") if key in result]
    assert got is not result


class _Raises(FakeAgent):
    async def run(self, job):
        raise RuntimeError("a-secret-path")


class _Hangs(FakeAgent):
    async def run(self, job):
        await asyncio.sleep(3600)


class _Returns(FakeAgent):
    def __init__(self, value):
        super().__init__(purposes=("answer", "code"))
        self.value = value

    async def run(self, job):
        return self.value


def test_an_exception_is_failed_and_logged_by_type(server, tmp_path, caplog):
    with caplog.at_level(logging.DEBUG):
        raised = _Raises(purposes=("answer", "code"))
        got = asyncio.run(server(raised).tasks.start_code_job(code_job(tmp_path)))
    assert got == {"error": "failed"}
    assert "RuntimeError" in caplog.text and "a-secret-path" not in caplog.text


@pytest.mark.parametrize(
    "value",
    [{"answer": ""}, {"answer": 3}, {"answer": "a", "extra": 1}, {}, "text", None],
    ids=repr,
)
def test_shape_bounds(server, tmp_path, value):
    got = asyncio.run(server(_Returns(value)).tasks.start_code_job(code_job(tmp_path)))
    assert got == {"error": "returned no usable answer"}


PROVIDER_LIMIT_S = 7.0  # the provider's own limit in the rows below, unlike any job's


@pytest.mark.parametrize(
    ("limit_s", "bound_s"),
    [(0.2, 0.2), (1, 1), (0, PROVIDER_LIMIT_S), (slots.TASK_LIMIT_MAX_S, slots.TASK_LIMIT_MAX_S)],
    ids=repr,
)
def test_the_run_is_bounded_by_its_limit_plus_the_margin(
    server, tmp_path, monkeypatch, limit_s, bound_s
):
    given = []

    async def recording(call, limit, *rest):
        given.append(limit)
        return await bounded.bounded(call, limit, *rest)

    monkeypatch.setattr(code_jobs, "bounded", recording)
    agent = FakeAgent(purposes=("answer", "code"), limit_s=PROVIDER_LIMIT_S, result={"answer": "x"})
    asyncio.run(server(agent).tasks.start_code_job(code_job(tmp_path, limit_s=limit_s)))
    # 0 is the provider's own limit; core's margin goes on top either way
    assert given == [bound_s + plugins.tasks.TASK_MARGIN_S]


def test_a_run_past_its_bound_times_out(server, tmp_path, monkeypatch):
    # the margin made 0 for the test, so the bound is the job's own 0.2 s
    monkeypatch.setattr(plugins.tasks, "TASK_MARGIN_S", 0)
    hangs = server(_Hangs(purposes=("answer", "code"))).tasks
    assert asyncio.run(hangs.start_code_job(code_job(tmp_path, limit_s=0.2))) == {
        "error": "timed out"
    }


def test_a_code_job_runs_while_a_timed_out_one_still_unwinds(server, tmp_path, monkeypatch):
    release = asyncio.Event()

    class Stubborn(FakeAgent):
        async def run(self, job):
            if job.task_id == "late":
                while not release.is_set():  # ignores its cancellation until released
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        continue
            return {"answer": job.task_id}

    monkeypatch.setattr(plugins.tasks, "TASK_MARGIN_S", 0)
    tasks = server(Stubborn(purposes=("answer", "code"))).tasks

    async def scenario():
        late = code_job(tmp_path, task_id="late", limit_s=0.1)
        try:
            got = [await tasks.start_code_job(late)]
            # several code jobs may run at once: the abandoned one does not hold the next
            got.append(await tasks.start_code_job(code_job(tmp_path, task_id="next")))
        finally:
            release.set()  # else the stubborn run would keep the loop from closing
        for _ in range(int(WAIT_S / 0.01)):
            if not bounded.abandoned:
                break
            await asyncio.sleep(0.01)
        return got

    assert asyncio.run(scenario()) == [{"error": "timed out"}, {"answer": "next"}]
    assert not bounded.abandoned


def test_code_job_invisible_to_task_status(server, tmp_path):
    seen = []

    class Looks(FakeAgent):
        async def run(self, job):
            registry = handoffs.task_registry()
            seen.append((registry.status("live-1"), registry.status(None), dict(registry._tasks)))
            return {"answer": "done"}

    tasks = server(Looks(purposes=("answer", "code"))).tasks
    assert asyncio.run(tasks.start_code_job(code_job(tmp_path))) == {"answer": "done"}
    assert seen == [({"tasks": []}, {"tasks": []}, {})]
    assert handoffs.task_registry()._tasks == {}


def test_cancel_reaches_the_provider(server, tmp_path):
    events = []

    class Waits(FakeAgent):
        async def run(self, job):
            events.append("started")
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                events.append("cancelled")
                raise

    tasks = server(Waits(purposes=("answer", "code"))).tasks

    async def scenario():
        waiting = asyncio.ensure_future(tasks.start_code_job(code_job(tmp_path)))
        for _ in range(int(WAIT_S / 0.01)):
            if events:
                break
            await asyncio.sleep(0.01)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        for _ in range(int(WAIT_S / 0.01)):
            if "cancelled" in events:
                break
            await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert events == ["started", "cancelled"]


def test_fake_app_tasks_records_and_refuses(tmp_path):
    job = code_job(tmp_path)
    plain = FakeAppTasks()
    assert asyncio.run(plain.start_code_job(job)) == {"answer": "done"}
    assert plain.started == [job]
    given = FakeAppTasks(result={"error": "timed out"})
    assert asyncio.run(given.start_code_job(job)) == {"error": "timed out"}
    refusing = FakeAppTasks(refuse="no agent")
    with pytest.raises(TaskRefused, match="^no agent$"):
        asyncio.run(refusing.start_code_job(job))
    assert refusing.started == [job]
    assert FakeContext(tasks=refusing).tasks is refusing

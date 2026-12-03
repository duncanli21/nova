"""ask_frontier as it is today (Nova: plugins/fireworks/ask.py, moved from harness/frontier_tool.py, and plugins/hermes/
frontier.py, moved from harness/hermes_frontier.py, with their wiring in harness/session.py), pinned across the moves into plugins, for both backends: FrontierTasks posts to the hosted model through aiohttp, which handoff_fakes.client_sessions
replaces with a FakeHttp that records each request and answers from a queue; HermesFrontier runs `hermes chat`, which a
fake `hermes` first on PATH answers (the plugin finds it with shutil.which when it is loaded; every test checks the
fake's own record). No socket may connect (no_sockets), and the hosted-model key is a marker set only here that
may appear in the Authorization header and nowhere else. The runner module's asyncio is an AsyncioSpy: the retry back-off
and the per-depth time limits are recorded instead of waited for. The Hermes runner's own pins (its argv, settings,
limits, kill and output reading) moved to plugins/hermes/tests/test_frontier.py; what core does around either runner
stays here."""
import asyncio
import json
import logging
import os
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from handoff_fakes import (AsyncioSpy, FakeCLI, FakeHttp, FakeResponse, Live, client_sessions, eventually, gone,   # noqa: E402
                           drop_markers, hermes_stream, leaked, no_sockets, run, server_args)
from speakrail import plugins   # noqa: E402
from speakrail.harness import async_results, drawer   # noqa: E402
from speakrail.harness import handoff_jobs, handoffs   # noqa: E402
from speakrail.harness.core_tools import CORE_TOOL_NAMES   # noqa: E402
from speakrail.plugins import TaskRegistry   # noqa: E402

# Nova: the hosted model is the shipped fireworks plugin (its frontier provider) since Task 11A; the Hermes frontier is
# the shipped hermes plugin's (`frontier = true`) since Task 11B
SHIPPED = Path(__file__).resolve().parents[2] / "plugins"
HOSTED = "the fireworks plugin's provider"

KEY = "fw-test-marker-5c1e"                     # stands in for FIREWORKS_API_KEY; set only by this file's fixture
ENDPOINT = "https://api.fireworks.ai/inference/v1/chat/completions"
MODEL = "accounts/fireworks/models/glm-5p3-flash"
HAIKU = "claude-haiku-5-5"
ANSWER = "Yes, for most people a pension is worth it, mainly for the employer match."
NICE = min(19, os.nice(0) + 19)
DEPTHS = [("quick", 90, 4000, "low"), ("standard", 240, 8000, "medium"), ("deep", 600, 16000, "high"),
          ("bogus", 240, 8000, "medium")]                     # an unknown depth is standard
# plugin_api.prompts.SYS as it is today, copied here so a changed word fails (it moved verbatim)
FRONTIER_SYS = ("You are the expert behind a voice assistant. It hands you hard questions from a live spoken conversation (speech "
                "recognition, so words can be wrong) and reads a short summary of your answer aloud. Think the question through, "
                "then answer in plain prose for the ear: the conclusion first, then the key reasons or numbers, no markdown, no "
                "lists, at most 150 words. Say what the answer depends on when it matters. End with one line: "
                "'Confidence: high', 'Confidence: medium' or 'Confidence: low'.")
CALL = SimpleNamespace(held=False, turn=SimpleNamespace(id=7))     # the reply a tool call came from (adopted)
HTTP_RECORD = ["task_id", "asked_in", "question_chars", "depth", "model", "t_start", "prompt_tokens", "completion_tokens", "usd", "finish",
               "result", "elapsed_s"]


def glm(content, finish="stop", usage=(900, 300)):
    """a chat-completions body as the hosted model answers"""
    body = {"choices": [{"message": {"content": content}, "finish_reason": finish}]}
    if usage: body["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1]}
    return body


@pytest.fixture
def env(tmp_path, monkeypatch, cfg, caplog):
    cfg(home=str(tmp_path / "home"), plugin_data_dir=str(tmp_path / "data"), **drop_markers(tmp_path, monkeypatch))
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(handoffs, "_registry", None)   # a server's life of its own: ids from 1
    home = tmp_path / "user"; home.mkdir()
    monkeypatch.setenv("HOME", str(home))                       # HermesFrontier runs its child in ~
    monkeypatch.setenv("FIREWORKS_API_KEY", KEY)
    monkeypatch.setenv("NOVA_TEST_VISIBLE", "yes")
    spy = AsyncioSpy()
    caplog.set_level(logging.DEBUG)
    sockets = no_sockets(monkeypatch)
    yield SimpleNamespace(tmp=tmp_path, spy=spy, http=client_sessions(monkeypatch, FakeHttp({})), mp=monkeypatch)
    plugins.activate(plugins.Registry())
    assert sockets == []


def fireworks(env):
    """the shipped fireworks plugin enabled (the key is set) as the active registry, as the server loads it; its runner
    module's asyncio is the spy; its provider"""
    registry = plugins.load([SHIPPED], {"fireworks": {"enabled": True}}, reserved_tools=CORE_TOOL_NAMES,
                            context=plugins.app_context)
    plugins.activate(registry)
    env.mp.setattr(sys.modules["nova_plugins.fireworks.ask"], "asyncio", env.spy)
    return registry.built_slots["frontier"]


def use(env, backend):
    """the backend a session's ask_frontier goes to: "" the fireworks plugin, "hermes" the hermes plugin with
    `frontier = true` (the fake `hermes` must be on PATH first), as the active registry; its runner module's asyncio is
    the spy"""
    if not backend:
        fireworks(env)
        return
    registry = plugins.load([SHIPPED], {"hermes": {"enabled": True, "frontier": True}}, reserved_tools=CORE_TOOL_NAMES,
                            context=plugins.app_context)
    plugins.activate(registry)
    env.mp.setattr(sys.modules["nova_plugins.hermes.frontier"], "asyncio", env.spy)


def question_log(env):
    """the questions' log: in the data folder of the plugin that answers ask_frontier"""
    owner = plugins.current().owner_of_slot("frontier") or "fireworks"
    return env.tmp / "data" / owner / "frontier_tasks.jsonl"


@pytest.fixture
def hermes(env, monkeypatch):
    made = []

    def make(*runs):
        made.append(FakeCLI(env.tmp, "hermes", *runs, show_env=("NOVA_TEST_VISIBLE",)).on_path(monkeypatch))
        return made[-1]
    yield make
    for fake in made: fake.kill_leftovers()


def answers(env, *responses):
    """the hosted model answers the next POSTs with these, in order"""
    env.http.routes["/chat/completions"] = list(responses)


class Runner:
    """the fireworks plugin's provider, its questions started on a task registry as the session starts them (so the
    runner is driven only through ask(job)), and the results the registry delivered"""

    def __init__(self, env, cls, fake=None):
        self.results = {}
        assert cls is HOSTED and fake is None              # the Hermes runner's pins are the hermes plugin's tests
        self.r, self.log = fireworks(env), question_log(env)
        self.registry = TaskRegistry()
        self.registry.attach("test", lambda tool, tid, result, elapsed_s: self.results.__setitem__(tid, result))

    def start(self, question, context="", depth="standard", conversation=""):
        return handoff_jobs.start_question(self.registry, self.r, question, context, depth, conversation,
                                           session_id="session", owner="test", asker_private=True)

    def task(self, tid):
        """what the old table said of a question: its status, from the registry"""
        return self.registry.status("test", tid)["tasks"][0]

    async def ask(self, question="is a pension worth it", context="", depth="standard", conversation="", timeout=5.0):
        tid = self.start(question, context, depth, conversation)
        assert await eventually(lambda: tid in self.results, timeout)
        return self.results[tid]

    def records(self):
        return [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []


def tasks_of(lv):
    """the session's tasks as the task registry lists them, by id"""
    return {t["task_id"]: t for t in lv.s.task_registry.status(lv.s.session_key)["tasks"]}


def entry(lv, tid):
    """the registry's own entry of the session's task tid (its start time t0 lives there now)"""
    return lv.s.task_registry._tasks[tid]


class Logged:
    """after close(), which makes the registry forget the session's questions: question tid as its log record tells it,
    read afresh each time, in the old table's terms: ["status"], and ["aio"] with done() (the run has ended: it logs its
    record last) and cancelled()"""

    def __init__(self, env, tid): self.log, self.tid = question_log(env), tid

    def record(self):
        recs = [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []
        return next((r for r in recs if r["task_id"] == self.tid), None)

    def __getitem__(self, key):
        if key == "aio": return self
        rec = self.record()
        return ("running" if rec is None else "cancelled" if rec.get("cancelled") else
                "failed" if "error" in rec["result"] else "done")

    def done(self): return self.record() is not None

    def cancelled(self): return bool((self.record() or {}).get("cancelled"))


def logged_questions(env):
    """after close(): how each logged question ended, by id"""
    log = question_log(env)
    tids = [json.loads(x)["task_id"] for x in log.read_text().splitlines()] if log.exists() else []
    return {tid: {"status": Logged(env, tid)["status"]} for tid in tids}


def ask_once(env, cls=HOSTED, fake=None, **question):
    async def go():
        rn = Runner(env, cls, fake)
        return rn, await rn.ask(**question)
    return asyncio.run(go())


def leaks(*places):
    """the names of the places (name, text) the key appears in; never the key itself, so a failure does not print it"""
    return [name for name, text in places if KEY in text]


def items(d):
    return list(d.items())


# ------------------------------------------------------------------ the scenario (was test_session.py's scenario_frontier)
def test_scenario_frontier(env, caplog):
    """ask_frontier on the hosted model: task_id at once and the reply goes on, the answer later as the trained
    async-result shape {answer, confidence, task_id}, then the report; tokens and cost go to frontier_tasks.jsonl; the
    Facts line names the session's tools; the key reaches only the Authorization header"""
    fireworks(env)

    async def go():
        gate = asyncio.Event()

        async def hosted(req):
            await gate.wait()
            return FakeResponse(body=glm(ANSWER + "\nConfidence: high"))
        env.http.routes["/chat/completions"] = hosted
        lv = Live(env.tmp / "session", frontier=True); lv.start()
        await lv.turn("Ask", "the", "bigger", "model.")
        assert await lv.until(lambda: "Asking the bigger model." in lv.s.ctx.render() and lv.s.R is None)
        entry(lv, "f1").t0 -= 5                                      # the question took 5 s more: its event shows it in ms
        gate.set()
        assert await lv.until(lambda: "The bigger model says yes." in lv.s.ctx.render())
        ctx = lv.s.ctx.render()
        elapsed = tasks_of(lv)["f1"]["elapsed_s"]                    # read before close(), which forgets the session's tasks
        await lv.s.close()
        return lv, ctx, elapsed

    lv, ctx, elapsed = asyncio.run(go())
    (req,) = env.http.requests
    assert req["json"]["model"] == MODEL
    # the question, after the conversation so far (session.hist: what the user said)
    assert req["json"]["messages"][1] == {"role": "user", "content": "The conversation so far:\nUser: Ask the bigger model."
                                                                       "\n\nQuestion: is a pension worth it"}
    assert req["json"]["reasoning_effort"] == "low"                  # the call asked for depth quick
    authorized = req["headers"] == {"Authorization": "Bearer " + KEY}
    assert authorized, "the request does not carry Bearer <the key> as its only header"
    # the task_id response, then the reply
    assert 'response:ask_frontier{task_id:<|"|>f1<|"|>}' in ctx and "Asking the bigger model." in ctx
    # the trained async-result shape
    assert ('response:ask_frontier{answer:<|"|>' + ANSWER + '<|"|>,confidence:<|"|>high<|"|>,task_id:<|"|>f1<|"|>}'
            in ctx)
    # the report
    assert "The bigger model says yes." in ctx
    # tokens and cost
    (rec,) = [json.loads(x) for x in question_log(env).read_text().splitlines()]
    assert rec["usd"] == round((900 * 0.15 + 300 * 0.50) / 1e6, 5) == 0.00028
    assert (rec["prompt_tokens"], rec["completion_tokens"]) == (900, 300)
    # the Facts line and the task tools
    assert ". For hard questions you can ask a bigger, smarter model." in lv.s.system and "declaration:task_status" in ctx
    done = [e for e in lv.types("tool") if e["turn"] is None]
    assert [items(e["result"]) for e in done] == [[("task_id", "f1"), ("answer", ANSWER), ("confidence", "high")]]
    assert elapsed >= 5 and list(done[0]) == ["type", "turn", "name", "args", "result", "t", "ms", "store"]
    assert (done[0]["name"], done[0]["args"], done[0]["ms"], done[0]["store"]) == (
        "ask_frontier", {"task_id": "f1"}, round(elapsed * 1000), {})
    assert leaks(("the request body", json.dumps(req["json"])), ("the context", ctx), ("the page events", json.dumps(lv.events)),
                 ("the log record", json.dumps(rec)), ("the timeline", "\n".join(lv.s.tl)), ("the logs", caplog.text)) == []


@pytest.mark.parametrize("backend", ["", "hermes"], ids=["hosted", "hermes"])
def test_the_session_sends_the_last_30_lines_of_the_conversation(env, cfg, hermes, backend):
    """_task_tool passes "\\n".join(hist[-30:]) (session.py:1510) to either backend; the 31st-oldest line is not sent"""
    fake = hermes(run(stdout=hermes_stream("Yes.")))
    use(env, backend)
    answers(env, FakeResponse(body=glm("Yes.")))
    lines = [f"User: line {i}" for i in range(35)]

    async def go():
        lv = Live(env.tmp / "session", frontier=True)
        lv.s.hist = list(lines)
        await lv.s._run_tool(CALL, "ask_frontier", {"question": "is a pension worth it", "context": "they are 40"})
        assert await eventually(lambda: tasks_of(lv)["f1"]["status"] != "running")
        await lv.s.close()

    asyncio.run(go())
    user = ("The conversation so far:\n" + "\n".join(lines[5:]) + "\n\nQuestion: is a pension worth it"
            "\n\nContext: they are 40")
    if backend:
        (r,) = fake.ran(1)
        assert r["stdin"] == FRONTIER_SYS + "\n\n" + user and env.http.requests == []
        assert env.spy.waits == [240]                                # the call named no depth: standard
        assert leaked(r) == [] and "FIREWORKS_API_KEY" not in r["env"]   # every kind a Hermes child loses
    else:
        (req,) = env.http.requests
        assert req["json"]["messages"] == [{"role": "system", "content": FRONTIER_SYS}, {"role": "user", "content": user}]
        assert (req["json"]["max_tokens"], req["json"]["reasoning_effort"]) == (8000, "medium")   # no depth: standard
        assert fake.runs() == []


@pytest.mark.parametrize("backend", ["", "hermes"], ids=["hosted", "hermes"])
def test_an_empty_question_is_an_error_without_a_task_id(env, cfg, hermes, backend):
    fake = hermes(run(stdout=hermes_stream("Yes.")))
    use(env, backend)

    async def go():
        lv = Live(env.tmp / "session", frontier=True)
        res = [await lv.s._run_tool(CALL, "ask_frontier", args) for args in ({"question": "  "}, {})]
        await lv.s.close()
        return lv, res

    lv, res = asyncio.run(go())
    assert [items(r) for r in res] == [[("error", "empty question")]] * 2
    assert logged_questions(env) == {} and env.http.requests == [] and fake.runs() == []


@pytest.mark.parametrize("backend", ["", "hermes"], ids=["hosted", "hermes"])
def test_a_question_after_the_server_stopped_its_tasks_is_unavailable(env, cfg, hermes, backend):
    """the server's clean-up stopped the registry while a session was still open: the tool answers as one nobody
    serves, rather than raising out of the session's tool call"""
    fake = hermes(run(stdout=hermes_stream("Yes.")))
    use(env, backend)

    async def go():
        lv = Live(env.tmp / "session", frontier=True)
        try:
            await handoffs.stop_task_registry()
            return await lv.s._run_tool(CALL, "ask_frontier", {"question": "is a pension worth it"})
        finally:
            await lv.s.close()

    assert items(asyncio.run(go())) == [("status", "unavailable")]
    assert logged_questions(env) == {} and env.http.requests == [] and fake.runs() == []


# ------------------------------------------------------------------ the gates: which sessions get ask_frontier
@pytest.mark.parametrize("old,backend,offered", [("", "hermes", True), ("", "", True), ("", None, False),
                                                 ("hermes", None, False), ("Hermes", None, False)],
                         ids=["hermes-table", "fireworks-table", "key-only", "old-hermes", "old-Hermes"])
def test_ask_frontier_is_offered_with_a_table_that_fills_the_slot(env, hermes, monkeypatch, old, backend, offered):
    """Nova: server.frontier_offered: a provider in the frontier slot (the fireworks table, or the hermes table with
    `frontier = true`); the key alone (set here) and the old SPEAKRAIL_FRONTIER=hermes in any case offer nothing, and
    --frontier is accepted and ignored"""
    hermes(run(stdout=hermes_stream("unused")))
    if old: monkeypatch.setenv("SPEAKRAIL_FRONTIER", old)
    if backend is not None: use(env, backend)
    from speakrail.harness import server
    server_args(monkeypatch)
    assert server.frontier_offered() is offered
    assert server_args(monkeypatch, "--frontier").frontier is True and server.frontier_offered() is offered


@pytest.mark.parametrize("flag", [True, False])
def test_an_api_session_gets_ask_frontier_only_with_our_tools_and_never_the_handoff(env, monkeypatch, flag):
    """server.make_live_session: frontier = default_tools and a provider (Nova: the fireworks plugin when `flag`);
    claude_code never, whatever the key says"""
    from speakrail.harness import server
    from speakrail.harness import session as MS
    if flag: fireworks(env)
    monkeypatch.delenv("FIREWORKS_API_KEY")                          # so the plugin alone decides
    args = server_args(monkeypatch, "--claude")
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "right-key")
    built = []
    monkeypatch.setattr(MS, "MicroSession", lambda cfg, hub, send, log_dir=None, mcfg=None: built.append(mcfg))
    for default_tools in (True, False):
        server.make_live_session(lambda *_: None, default_tools=default_tools)
    assert args.claude is True                                          # accepted, no longer read
    assert [(m.frontier, m.trusted) for m in built] == [(flag, False), (False, False)]
    page = server.micro_cfg({"ck": "right-key"}, SimpleNamespace(silence_ms=1000))
    assert (page.frontier, page.trusted) == (flag, True)                # a page session with the key, for contrast


# ------------------------------------------------------------------ the hosted model: the request
def test_the_request_is_one_post_with_the_key_only_in_its_authorization_header(env, caplog):
    answers(env, FakeResponse(body=glm(ANSWER + "\nConfidence: high")))
    rn, res = ask_once(env, question="  is a pension worth it ", context=" they are 40 ", depth="deep",
                       conversation="user: is a pension worth it")
    (req,) = env.http.requests
    user = "The conversation so far:\nuser: is a pension worth it\n\nQuestion: is a pension worth it\n\nContext: they are 40"
    assert (req["method"], req["url"]) == ("POST", ENDPOINT)
    assert list(req["json"].items()) == [
        ("model", MODEL), ("messages", [{"role": "system", "content": FRONTIER_SYS}, {"role": "user", "content": user}]),
        ("max_tokens", 16000), ("temperature", 0.6), ("top_p", 0.95), ("reasoning_effort", "high")]
    authorized = req["headers"] == {"Authorization": "Bearer " + KEY}
    assert authorized, "the request does not carry Bearer <the key> as its only header"
    assert items(res) == [("task_id", "f1"), ("answer", ANSWER), ("confidence", "high")]
    assert [o["timeout"].total for o in env.http.opened] == [600] and env.http.closed
    (rec,) = rn.records()
    assert list(rec) == HTTP_RECORD
    assert (rec["question_chars"], rec["depth"], rec["model"], rec["finish"], rec["result"]) == (
        len("  is a pension worth it "), "deep", MODEL, "stop", res)
    assert leaks(("the request body", json.dumps(req["json"])), ("the result", json.dumps(res)),
                 ("the log file", rn.log.read_text()), ("the logs", caplog.text)) == []


@pytest.mark.parametrize("depth,limit,max_tokens,effort", DEPTHS, ids=[d[0] for d in DEPTHS])
def test_each_depth_has_its_time_limit_token_budget_and_effort(env, depth, limit, max_tokens, effort):
    answers(env, FakeResponse(body=glm("Yes.")))
    rn, _ = ask_once(env, depth=depth)
    (req,) = env.http.requests
    assert [o["timeout"].total for o in env.http.opened] == [limit]
    assert (req["json"]["max_tokens"], req["json"]["reasoning_effort"]) == (max_tokens, effort)
    assert rn.records()[0]["depth"] == ("standard" if depth == "bogus" else depth)


# ------------------------------------------------------------------ the hosted model: retries
@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_a_busy_status_is_retried_at_most_three_posts_per_question(env, status):
    answers(env, *[FakeResponse(status, body="busy")] * 3)
    rn, res = ask_once(env)
    assert len(env.http.requests) == 3
    assert env.spy.sleeps == [3, 6]                                  # the back-off between the posts
    assert items(res) == [("task_id", "f1"), ("error", "could not reach the service")]
    (rec,) = rn.records()
    assert list(rec) == ["task_id", "asked_in", "question_chars", "depth", "model", "t_start", "error_detail", "result",
                         "elapsed_s"]
    assert rec["error_detail"] == f"RuntimeError: fireworks {status}: busy"
    assert rn.task("f1")["status"] == "failed"


@pytest.mark.parametrize("status", [429, 503])
def test_a_busy_status_then_an_answer_is_the_answer(env, status):
    answers(env, FakeResponse(status, body="busy"), FakeResponse(body=glm("Yes.")))
    _, res = ask_once(env)
    assert len(env.http.requests) == 2 and env.spy.sleeps == [3]
    assert items(res) == [("task_id", "f1"), ("answer", "Yes.")]


def test_a_400_about_reasoning_retries_once_without_reasoning_effort_at_once(env):
    answers(env, FakeResponse(400, body='{"error": "Reasoning effort is not supported"}'), FakeResponse(body=glm("Yes.")))
    _, res = ask_once(env)
    first, second = env.http.requests
    assert first["json"]["reasoning_effort"] == "medium" and "reasoning_effort" not in second["json"]
    assert {k: v for k, v in first["json"].items() if k != "reasoning_effort"} == second["json"]
    assert env.spy.sleeps == []
    assert items(res) == [("task_id", "f1"), ("answer", "Yes.")]


def test_the_reasoning_retry_counts_as_an_attempt(env):
    answers(env, FakeResponse(400, body="reasoning_effort: unknown field"), *[FakeResponse(503, body="busy")] * 3)
    _, res = ask_once(env)
    assert len(env.http.requests) == 3 and env.spy.sleeps == [6]
    assert items(res) == [("task_id", "f1"), ("error", "could not reach the service")]


def test_a_second_400_about_reasoning_is_an_error(env):
    answers(env, *[FakeResponse(400, body="reasoning_effort: unknown field")] * 2)
    rn, res = ask_once(env)
    assert len(env.http.requests) == 2
    assert items(res) == [("task_id", "f1"), ("error", "refused by the service")]
    assert rn.records()[0]["error_detail"] == "RuntimeError: fireworks 400: reasoning_effort: unknown field"


def test_a_400_about_reasoning_on_the_last_post_is_a_refusal(env):
    """no post is left for the retry without reasoning_effort: the 400 is the service's answer, not a reply to read"""
    answers(env, *[FakeResponse(503, body="busy")] * 2, FakeResponse(400, body="reasoning_effort: unknown field"))
    rn, res = ask_once(env)
    assert len(env.http.requests) == 3 and env.spy.sleeps == [3, 6]
    assert items(res) == [("task_id", "f1"), ("error", "refused by the service")]
    assert rn.records()[0]["error_detail"] == "RuntimeError: fireworks 400: reasoning_effort: unknown field"


@pytest.mark.parametrize("status,body,detail", [
    (401, '{"error": "unauthorized"}', 'RuntimeError: fireworks 401: {"error": "unauthorized"}'),
    (400, "bad request", "RuntimeError: fireworks 400: bad request"),
    (404, "no such model", "RuntimeError: fireworks 404: no such model"),
    (403, "x" * 300, "RuntimeError: fireworks 403: " + "x" * 185),        # the message is cut at 200 characters
])
def test_any_other_status_is_one_request(env, caplog, status, body, detail):
    answers(env, FakeResponse(status, body=body), FakeResponse(body=glm("Yes.")))
    rn, res = ask_once(env)
    assert len(env.http.requests) == 1 and env.spy.sleeps == []
    assert items(res) == [("task_id", "f1"), ("error", "refused by the service")]
    assert rn.records()[0]["error_detail"] == detail
    assert leaks(("the result", json.dumps(res)), ("the log file", rn.log.read_text()), ("the logs", caplog.text)) == []


@pytest.mark.parametrize("failure,error,detail", [
    (asyncio.TimeoutError(), "timed out", "timeout"),
    (aiohttp.ClientConnectionError("down"), "could not reach the service", "ClientConnectionError: down"),
    (OSError("unreachable"), "could not reach the service", "OSError: unreachable"),   # no program here to start
    (FakeResponse(body="<html>gateway</html>"), "returned no usable answer",                        # a 200
     "JSONDecodeError: Expecting value: line 1 column 1 (char 0)"),
    (FakeResponse(body={"error": "odd"}), "returned no usable answer", "KeyError: 'choices'"),
], ids=["timeout", "connection", "oserror", "not-json", "no-choices"])
def test_a_request_that_fails_comes_back_as_an_error(env, failure, error, detail):
    answers(env, failure)
    rn, res = ask_once(env)
    assert items(res) == [("task_id", "f1"), ("error", error)]
    assert rn.records()[0]["error_detail"] == detail


# ------------------------------------------------------------------ the hosted model: the answer
@pytest.mark.parametrize("content,finish,result", [
    (ANSWER + "\nConfidence: high", "stop", [("answer", ANSWER), ("confidence", "high")]),
    ("Yes. confidence: Medium.", "stop", [("answer", "Yes."), ("confidence", "medium")]),
    ("Yes.", "stop", [("answer", "Yes.")]),                                       # no line: no confidence key
    ("Confidence: high. It depends.", "stop", [("answer", "Confidence: high. It depends.")]),   # only at the end
    ("x" * 1600 + "\nConfidence: low", "stop", [("answer", "x" * 1500), ("confidence", "low")]),
    ("", "length", [("error", "returned no usable answer")]),                    # the tokens ran out first
    (None, None, [("error", "returned no usable answer")]),
    ("Confidence: low", "stop", [("error", "returned no usable answer")]),        # nothing but the line
], ids=["confidence", "inline-medium", "none", "not-at-end", "capped", "empty", "null", "only-the-line"])
def test_the_answer_with_its_confidence_line_split_off(env, content, finish, result):
    answers(env, FakeResponse(body=glm(content, finish)))
    rn, res = ask_once(env)
    assert items(res) == [("task_id", "f1"), *result]
    assert rn.records()[0]["finish"] == finish
    if "error" in res:                                                           # the old wording, in the log only
        assert rn.records()[0]["error_detail"] == f"no answer ({finish})"


@pytest.mark.parametrize("usage,tokens,usd", [((900, 300), (900, 300), 0.00028),
                                              ((1_000_000, 1_000_000), (1_000_000, 1_000_000), 0.65),
                                              ((12345, 0), (12345, 0), 0.00185),
                                              (None, (None, None), 0.0)])
def test_the_cost_is_the_tokens_at_the_listed_prices(env, usage, tokens, usd):
    answers(env, FakeResponse(body=glm("Yes.", usage=usage)))
    rn, _ = ask_once(env)
    (rec,) = rn.records()
    assert (rec["prompt_tokens"], rec["completion_tokens"]) == tokens
    assert rec["usd"] == usd == round(((tokens[0] or 0) * 0.15 + (tokens[1] or 0) * 0.50) / 1e6, 5)


# ------------------------------------------------------------------ cancel, close and task_status, on both backends
async def held_question(env, fake, backend):
    """a live session (attached to the drawer) asking a question whose answer waits; returns (lv, release)"""
    gate = asyncio.Event()

    async def hosted(req):
        await gate.wait()
        return FakeResponse(body=glm("Yes.\nConfidence: high"))
    env.http.routes["/chat/completions"] = hosted
    lv = Live(env.tmp / "session", frontier=True)
    drawer.attach(lv.s)
    assert list((await lv.s._run_tool(CALL, "ask_frontier", {"question": "is a pension worth it"})).items()) == [
        ("task_id", "f1")]
    assert await eventually(lambda: fake.runs() if backend else env.http.requests, 20)
    return lv, (fake.release if backend else gate.set)


def finished(lv):
    return [e for e in lv.types("tool") if e["turn"] is None]


@pytest.mark.parametrize("backend", ["", "hermes"], ids=["hosted", "hermes"])
def test_a_running_question_in_task_status_the_drawer_and_live_status_then_cancelled(env, cfg, hermes, backend):
    """task_status lists it; the drawer row names the model; cancel_task stops it (the Hermes group gets SIGTERM), a
    second cancel is already done, and no answer comes even when the held answer is let go"""
    fake = hermes(run(stdout=hermes_stream("Yes.\nConfidence: high"), hold=True))
    use(env, backend)

    async def go():
        lv, release = await held_question(env, fake, backend)
        tool = lv.s._run_tool
        seen = (await tool(CALL, "task_status", {}), await tool(CALL, "task_status", {"task_id": "f1"}),
                await tool(CALL, "task_status", {"task_id": "f9"}), drawer._handoffs(), lv.s.live_status()["tasks_running"])
        cancels = [await tool(CALL, "cancel_task", {"task_id": t}) for t in ("f1", "f1", "f9", "x1")]
        release()
        task = Logged(env, "f1")
        assert await eventually(lambda: task["aio"].done(), 20)       # it ran to its end: an answer would be in now
        killed = await gone(*(p for r in fake.runs() for p in (r["pid"], r["kid"])), timeout=20)
        after = (await tool(CALL, "task_status", {}), drawer._handoffs(), list(lv.s.async_pending))
        await lv.s.close()
        return lv, seen, cancels, killed, after

    lv, (status, one, other, rows, running), cancels, killed, after = asyncio.run(go())
    (row,) = status["tasks"]
    assert list(row) == ["task_id", "kind", "status", "elapsed_s", "session"] and type(row["elapsed_s"]) is int
    assert (row["task_id"], row["kind"], row["status"], row["session"]) == ("f1", "ask_frontier", "running", "")
    assert one == status and other == {"error": "not found"}
    (drawer_row,) = rows
    assert list(drawer_row) == ["task_id", "kind", "model", "age_s", "status"] and type(drawer_row["age_s"]) is int
    assert (drawer_row["task_id"], drawer_row["kind"], drawer_row["model"]) == (
        "f1", "ask_frontier", "hermes" if backend else MODEL)
    assert len(running) == 1 and re.fullmatch(r"ask_frontier:f1 \d+s", running[0])
    assert cancels == [{"ok": True}, {"error": "already done"}, {"error": "not found"}, {"error": "not found"}]
    assert killed and finished(lv) == []
    status_after, rows_after, pending = after
    assert [(t["task_id"], t["status"]) for t in status_after["tasks"]] == [("f1", "cancelled")]
    assert rows_after == [] and pending == []
    (rec,) = [json.loads(x) for x in question_log(env).read_text().splitlines()]
    assert list(rec) == ["task_id", "asked_in", "question_chars", "depth", "model", "t_start", "cancelled"]
    assert rec["cancelled"] is True and rec["asked_in"] == "session"
    if backend:
        (r,) = fake.ran(1)
        assert fake.terminated(r["pid"])                             # SIGTERM to the group, not SIGKILL
    else:
        assert len(env.http.requests) == 1


@pytest.mark.parametrize("backend", ["", "hermes"], ids=["hosted", "hermes"])
def test_closing_the_session_leaves_a_running_question_until_the_server_stops(env, cfg, hermes, backend):
    fake = hermes(run(stdout=hermes_stream("Yes."), hold=True))
    use(env, backend)

    async def go():
        lv, release = await held_question(env, fake, backend)
        registry = lv.s.task_registry
        await lv.s.close()
        task = Logged(env, "f1")
        after_close = (task["status"], [(r["owner"], r["task_id"]) for r in registry.running()])
        await handoffs.stop_task_registry()
        release()
        assert await eventually(lambda: task["aio"].done(), 20)
        killed = await gone(*(p for r in fake.runs() for p in (r["pid"], r["kid"])), timeout=20)
        return lv, task, killed, after_close

    lv, task, killed, after_close = asyncio.run(go())
    assert after_close == ("running", [(None, "f1")])
    assert killed and task["status"] == "cancelled" and task["aio"].cancelled() and finished(lv) == []
    (rec,) = [json.loads(x) for x in question_log(env).read_text().splitlines()]
    assert rec["cancelled"] is True and "result" not in rec

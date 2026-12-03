"""The fireworks plugin: its manifest, its check and its frontier provider, and the money and key
rules of the hosted runner in ask.py. The service is plugin_api.testing.FakeHttp, put in place of
every aiohttp.ClientSession; no socket may connect. The key is a marker that may appear in the
request's Authorization header and nowhere else. The runner's own pins (depths, retries, wordings,
cost) are in nova_core/tests/test_handoff_frontier.py, which drives this plugin through a live
session."""

import asyncio
import json
import logging
import sys
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from speakrail.plugin_api import FrontierJob, PluginError
from speakrail.plugin_api.testing import (
    AsyncioSpy,
    FakeContext,
    FakeHttp,
    FakeResponse,
    client_sessions,
    eventually,
    given_to_model,
    load_plugin,
    no_sockets,
)

FOLDER = Path(__file__).resolve().parent.parent

KEY = "fw-test-marker-7d41"  # stands in for FIREWORKS_API_KEY; not shaped like a real key
MODEL = "accounts/fireworks/models/glm-5p3-flash"
RECORD = [
    "task_id",
    "asked_in",
    "question",
    "depth",
    "model",
    "t_start",
    "prompt_tokens",
    "completion_tokens",
    "usd",
    "finish",
    "result",
    "elapsed_s",
]


def glm(content, usage=(900, 300)):
    """a chat-completions body as the hosted model answers"""
    body = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    body["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1]}
    return body


def job(n=1, depth="standard", question="is a pension worth it", asker_private=False):
    shown = []
    return FrontierJob(
        question=question,
        context="",
        depth=depth,
        conversation="",
        prompt=f"Question: {question}",
        session_id="session-7",
        label=question,
        task_id=f"f{n}",
        show=shown.append,
        asker_private=asker_private,
    )


@pytest.fixture
def fw(tmp_path, monkeypatch, caplog):
    """the plugin loaded with the key, its provider, the fake service and the runner's module"""
    caplog.set_level(logging.DEBUG)
    sockets = no_sockets(monkeypatch)
    http = client_sessions(monkeypatch, FakeHttp({}))
    plugin = load_plugin(FOLDER, data_dir=tmp_path, secrets={"FIREWORKS_API_KEY": KEY})
    ctx = FakeContext.for_plugin(FOLDER, data_dir=tmp_path, secrets={"FIREWORKS_API_KEY": KEY})
    module = sys.modules["nova_plugins.fireworks.ask"]
    spy = AsyncioSpy()
    monkeypatch.setattr(module, "asyncio", spy)
    provider = plugin.providers["frontier"](ctx)
    yield type("Fw", (), dict(ctx=ctx, http=http, provider=provider, module=module, spy=spy))
    assert sockets == []


def records(tmp_path):
    f = tmp_path / "frontier_tasks.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def leaks(*places):
    """the names of the places (name, text) holding the key; never the key, so a failure hides it"""
    return [name for name, text in places if KEY in text]


# ------------------------------------------------------------------ manifest, check, provider
def test_the_manifest_names_the_key_the_paid_host_and_the_model():
    manifest = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))
    module = (FOLDER / "ask.py").read_text(encoding="utf-8")
    endpoint = next(line for line in module.splitlines() if line.startswith("ENDPOINT = "))
    host = urlsplit(endpoint.split('"')[1]).hostname
    assert manifest["name"] == "fireworks"
    assert manifest["secrets"] == ["FIREWORKS_API_KEY"]
    assert manifest["hosted_model"] is True
    assert manifest["python_requires"] == ["aiohttp"]
    assert any(host in c and "(paid)" in c for c in manifest["contacts"]), manifest["contacts"]
    assert manifest["config"] == {"model": MODEL}


def test_without_the_key_the_check_skips_the_plugin_naming_the_key_only(tmp_path):
    with pytest.raises(PluginError) as refused:
        load_plugin(FOLDER, data_dir=tmp_path, secrets={"FIREWORKS_API_KEY": ""})
    assert str(refused.value).endswith("the secret FIREWORKS_API_KEY is not set")
    assert load_plugin(FOLDER, data_dir=tmp_path, secrets={"FIREWORKS_API_KEY": KEY}) is not None


def test_the_provider_answers_ask_frontier_within_three_posts_at_the_deepest_limit(fw):
    assert fw.provider.limit_s == 3 * 600 + (3 + 6) == 1809
    assert fw.provider.model == MODEL
    assert asyncio.iscoroutinefunction(fw.provider.ask)


def test_the_model_setting_is_the_model_asked(tmp_path, monkeypatch):
    answer = [FakeResponse(body=glm("Yes."))]
    http = client_sessions(monkeypatch, FakeHttp({"/chat/completions": answer}))
    plugin = load_plugin(FOLDER, data_dir=tmp_path, secrets={"FIREWORKS_API_KEY": KEY})
    ctx = FakeContext.for_plugin(
        FOLDER,
        config={"model": "accounts/fireworks/models/other"},
        data_dir=tmp_path,
        secrets={"FIREWORKS_API_KEY": KEY},
    )
    asyncio.run(plugin.providers["frontier"](ctx).ask(job()))
    assert http.requests[0]["json"]["model"] == "accounts/fireworks/models/other"


def test_another_model_is_recorded_without_a_cost_the_prices_are_not_its(tmp_path, monkeypatch):
    client_sessions(monkeypatch, FakeHttp({"/chat/completions": [FakeResponse(body=glm("Yes."))]}))
    plugin = load_plugin(FOLDER, data_dir=tmp_path, secrets={"FIREWORKS_API_KEY": KEY})
    other = {"model": "accounts/fireworks/models/other"}
    ctx = FakeContext.for_plugin(
        FOLDER, config=other, data_dir=tmp_path, secrets={"FIREWORKS_API_KEY": KEY}
    )
    asyncio.run(plugin.providers["frontier"](ctx).ask(job()))
    (rec,) = records(tmp_path)
    assert list(rec) == [key for key in RECORD if key != "usd"]
    assert (rec["prompt_tokens"], rec["completion_tokens"]) == (900, 300)


# ------------------------------------------------------------------ the request, the record
def test_a_question_is_one_post_with_the_key_only_in_its_header_and_a_record_with_its_cost(
    fw, tmp_path, caplog
):
    fw.http.routes["/chat/completions"] = [FakeResponse(body=glm("Yes, mostly.\nConfidence: high"))]
    asked = job()
    result = asyncio.run(fw.provider.ask(asked))
    assert list(result.items()) == [("answer", "Yes, mostly."), ("confidence", "high")]
    (req,) = fw.http.requests
    assert req["url"] == "https://api.fireworks.ai/inference/v1/chat/completions"
    assert list(req["headers"]) == ["Authorization"]
    assert req["headers"]["Authorization"] == "Bearer " + KEY, "not Bearer <the key>"
    assert list(req["json"]) == [
        "model",
        "messages",
        "max_tokens",
        "temperature",
        "top_p",
        "reasoning_effort",
    ]
    (rec,) = records(tmp_path)
    assert list(rec) == RECORD
    assert (rec["task_id"], rec["asked_in"], rec["usd"]) == ("f1", "session-7", 0.00028)
    assert not leaks(
        ("the result", json.dumps(result)),
        ("the request body", json.dumps(req["json"])),
        ("the log file", (tmp_path / "frontier_tasks.jsonl").read_text()),
        ("the logs", caplog.text),
    )


# A question only the asker may see: none of its words may reach the plugin's log.
ASKERS_OWN = "m7-sentinel the asker's own words 9b3f"


def test_private_asker_logs_only_the_length(fw, tmp_path):
    """a private asker's question: the record has its length where the question was, and the
    log holds none of it"""
    fw.http.routes["/chat/completions"] = [FakeResponse(body=glm("Yes."))]
    asyncio.run(fw.provider.ask(job(question=ASKERS_OWN, asker_private=True)))
    (rec,) = records(tmp_path)
    assert rec["question_chars"] == len(ASKERS_OWN)
    assert list(rec) == ["question_chars" if k == "question" else k for k in RECORD]
    assert ASKERS_OWN not in (tmp_path / "frontier_tasks.jsonl").read_text()


def test_owner_asker_logs_the_text_as_before(fw, tmp_path):
    fw.http.routes["/chat/completions"] = [FakeResponse(body=glm("Yes."))]
    asyncio.run(fw.provider.ask(job(question=ASKERS_OWN)))
    (rec,) = records(tmp_path)
    assert list(rec.items()) == [
        ("task_id", "f1"),
        ("asked_in", "session-7"),
        ("question", ASKERS_OWN),
        ("depth", "standard"),
        ("model", MODEL),
        ("t_start", rec["t_start"]),
        ("prompt_tokens", 900),
        ("completion_tokens", 300),
        ("usd", 0.00028),
        ("finish", "stop"),
        ("result", {"task_id": "f1", "answer": "Yes."}),
        ("elapsed_s", rec["elapsed_s"]),
    ]


def test_the_key_is_read_for_each_request(fw):
    fw.http.routes["/chat/completions"] = [FakeResponse(body=glm("Yes."))] * 2
    asyncio.run(fw.provider.ask(job(1)))
    fw.ctx.secrets["FIREWORKS_API_KEY"] = "fw-test-marker-second"
    asyncio.run(fw.provider.ask(job(2)))
    assert [r["headers"]["Authorization"] for r in fw.http.requests] == [
        "Bearer " + KEY,
        "Bearer fw-test-marker-second",
    ]


def test_a_key_removed_after_load_sends_nothing_and_says_the_service_was_not_reached(fw, tmp_path):
    """a post with an empty bearer could only be refused: none goes out"""
    fw.http.routes["/chat/completions"] = [FakeResponse(body=glm("Yes."))]
    fw.ctx.secrets["FIREWORKS_API_KEY"] = ""
    result = asyncio.run(fw.provider.ask(job()))
    assert (result, fw.http.requests) == ({"error": "could not reach the service"}, [])
    (rec,) = records(tmp_path)
    assert (rec["error_detail"], rec["result"]) == (
        "no key",
        {"task_id": "f1", "error": "could not reach the service"},
    )


REASONING_400 = FakeResponse(400, body="reasoning_effort: unknown field")


@pytest.mark.parametrize(
    "first", [FakeResponse(503, body="busy"), REASONING_400], ids=["busy", "reasoning"]
)
def test_a_key_removed_between_two_posts_sends_no_further_post(fw, tmp_path, first):
    """the retry reads the key again and stops at an empty one, with the no-key result"""

    def post(req):
        fw.ctx.secrets["FIREWORKS_API_KEY"] = ""
        return first

    fw.http.routes["/chat/completions"] = post
    result = asyncio.run(fw.provider.ask(job()))
    assert [r["headers"]["Authorization"] for r in fw.http.requests] == ["Bearer " + KEY]
    assert result == {"error": "could not reach the service"}
    (rec,) = records(tmp_path)
    assert (rec["error_detail"], rec["result"]) == (
        "no key",
        {"task_id": "f1", "error": "could not reach the service"},
    )


@pytest.mark.parametrize(
    "answers",
    [
        [FakeResponse(503, body="busy")] * 5,
        [REASONING_400] + [FakeResponse(429, body="busy")] * 4,
        [FakeResponse(500, body="busy")] * 2 + [REASONING_400] * 3,
    ],
    ids=["busy", "reasoning-then-busy", "reasoning-on-the-last"],
)
def test_never_more_than_three_posts_per_question(fw, answers):
    fw.http.routes["/chat/completions"] = list(answers)
    result = asyncio.run(fw.provider.ask(job()))
    assert len(fw.http.requests) == 3
    assert list(result) == ["error"]


def test_a_timeout_sends_nothing_further(fw):
    fw.http.routes["/chat/completions"] = [TimeoutError(), FakeResponse(body=glm("Yes."))]
    result = asyncio.run(fw.provider.ask(job()))
    assert (result, len(fw.http.requests)) == ({"error": "timed out"}, 1)


@pytest.mark.parametrize("where", ["during a post", "during a back-off"])
def test_a_cancelled_question_sends_nothing_further(fw, tmp_path, where):
    class Held(AsyncioSpy):
        """the back-off pause never ends by itself"""

        async def sleep(self, delay, result=None):
            self.sleeps.append(delay)
            await asyncio.Event().wait()

    held = Held()
    fw.module.asyncio = held

    async def go():
        gate = asyncio.Event()

        async def post(req):
            if where == "during a post":
                await gate.wait()
            return FakeResponse(503, body="busy")

        fw.http.routes["/chat/completions"] = post
        task = asyncio.ensure_future(fw.provider.ask(job()))
        assert await eventually(
            lambda: fw.http.requests and (where == "during a post" or held.sleeps), 5
        )
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        gate.set()
        for _ in range(20):
            await asyncio.sleep(0)
        return task

    task = asyncio.run(go())
    assert task.cancelled() and len(fw.http.requests) == 1
    (rec,) = records(tmp_path)
    assert rec["cancelled"] is True and rec["asked_in"] == "session-7"


def test_a_service_that_echoes_the_key_does_not_put_it_in_the_record_or_the_result(
    fw, tmp_path, caplog
):
    fw.http.routes["/chat/completions"] = [FakeResponse(401, body="bad token " + KEY)]
    result = asyncio.run(fw.provider.ask(job()))
    assert result == {"error": "refused by the service"}
    (rec,) = records(tmp_path)
    assert rec["error_detail"].startswith("RuntimeError: fireworks 401: bad token ")
    assert not leaks(
        ("the result", json.dumps(result)),
        ("the log file", (tmp_path / "frontier_tasks.jsonl").read_text()),
        ("the logs", caplog.text),
    )


def no_part_of_the_key(tmp_path) -> bool:
    """no prefix of the key (3 characters on) in the record; a bool, so a failure hides it"""
    return KEY[:3] not in (tmp_path / "frontier_tasks.jsonl").read_text()


@pytest.mark.parametrize("at", [0, 180, 182])
def test_a_key_the_service_echoes_across_the_cut_leaves_no_part_of_it_in_the_record(
    fw, tmp_path, at
):
    """the record keeps 185 characters of the body: the key is replaced before either cut"""
    fw.http.routes["/chat/completions"] = [FakeResponse(401, body="x" * at + KEY + " tail")]
    result = asyncio.run(fw.provider.ask(job()))
    assert result == {"error": "refused by the service"}
    (rec,) = records(tmp_path)
    assert rec["error_detail"].startswith("RuntimeError: fireworks 401: " + "x" * min(at, 185))
    hidden = no_part_of_the_key(tmp_path)
    assert hidden, "a part of the key is in the record"


def finishing(content, finish):
    """a chat-completions body whose finish_reason is the service's own value"""
    body = glm(content)
    body["choices"][0]["finish_reason"] = finish
    return body


@pytest.mark.parametrize("content", ["Yes.", ""], ids=["answer", "no-answer"])
@pytest.mark.parametrize(
    "finish",
    [KEY, "x" * 180 + KEY + " tail", "x" * 198 + KEY, "x" * 1499 + KEY, {"echo": [KEY]}, {KEY: 1}],
    ids=["at-0", "at-180", "at-198", "at-1499", "nested", "as-a-name"],
)
def test_a_key_the_service_echoes_in_its_finish_reason_leaves_no_part_of_it_in_the_record(
    fw, tmp_path, content, finish
):
    fw.http.routes["/chat/completions"] = [FakeResponse(body=finishing(content, finish))]
    result = asyncio.run(fw.provider.ask(job()))
    told = {"answer": "Yes."} if content else {"error": "returned no usable answer"}
    assert result == told
    (rec,) = records(tmp_path)
    assert "finish" in rec
    hidden = no_part_of_the_key(tmp_path)
    assert hidden, "a part of the key is in the record"


def test_runner_returns_the_whole_answer_and_the_registry_cuts_once(fw):
    """the runner keeps no cut of its own: the registry's is the one the model gets"""
    fw.http.routes["/chat/completions"] = [FakeResponse(body=glm("d" * 2000))]
    result = asyncio.run(fw.provider.ask(job()))
    assert result == {"answer": "d" * 2000}
    assert given_to_model(result) == {"answer": "d" * 1500}


@pytest.mark.parametrize("at", [0, 1000, 1490, 1496, 1499])
def test_a_key_the_service_echoes_in_the_answer_across_its_cut_leaves_no_part_of_it_in_the_record(
    fw, tmp_path, at
):
    """the model is given the answer's first 1500 characters with the key replaced by one fixed
    text before the registry's cut; the record holds the whole answer, the key replaced too"""
    text = "x" * at + KEY + " tail"
    fw.http.routes["/chat/completions"] = [FakeResponse(body=glm(text))]
    result = asyncio.run(fw.provider.ask(job()))
    given = given_to_model(result) == {"answer": ("x" * at + "[key removed] tail")[:1500]}
    assert given, "the model is not given the answer's first 1500 characters, the key removed"
    (rec,) = records(tmp_path)
    assert rec["result"]["answer"] == "x" * at + "[key removed] tail"
    hidden = no_part_of_the_key(tmp_path)
    assert hidden, "a part of the key is in the record"


def test_a_key_in_an_errors_own_text_across_the_cut_leaves_no_part_of_it_in_the_record(
    fw, tmp_path
):
    import aiohttp

    fw.http.routes["/chat/completions"] = [aiohttp.ClientConnectionError("x" * 190 + KEY)]
    result = asyncio.run(fw.provider.ask(job()))
    assert result == {"error": "could not reach the service"}
    (rec,) = records(tmp_path)
    assert rec["error_detail"].startswith("ClientConnectionError: " + "x" * 190)
    hidden = no_part_of_the_key(tmp_path)
    assert hidden, "a part of the key is in the record"


LATER = "fw-test-marker-later"  # the key the owner puts in place of KEY during a question


def echoing(status, content="", finish="stop"):
    """a service that echoes the key each post carried, in the body of an error (status) or in
    the answer and its finish reason (200)"""

    def post(req):
        key = req["headers"]["Authorization"].removeprefix("Bearer ")
        if status != 200:
            return FakeResponse(status, body="bad token " + key)
        return FakeResponse(body=finishing(content and content + key, finish and finish + key))

    return post


@pytest.mark.parametrize("change", ["removed", "rotated"])
@pytest.mark.parametrize(
    "status,content,finish",
    [(200, "", "stop "), (200, "Yes, ", "stop"), (200, "Yes.", ""), (401, "", ""), (503, "", "")],
    ids=["no-answer-finish", "answer", "answer-finish-only", "refused", "busy"],
)
def test_a_key_changed_while_the_question_runs_is_kept_out_of_the_record_with_every_key_it_posted(
    fw, tmp_path, change, status, content, finish
):
    """the record is written after the posts, when the secret may hold another key or none; a
    busy service is posted to again, each time with the key of that moment"""
    service = echoing(status, content, finish)

    def post(req):
        answered = service(req)
        rotated = f"{LATER}-{len(fw.http.requests)}"
        fw.ctx.secrets["FIREWORKS_API_KEY"] = "" if change == "removed" else rotated
        return answered

    fw.http.routes["/chat/completions"] = post
    asyncio.run(fw.provider.ask(job()))
    posted = {r["headers"]["Authorization"] for r in fw.http.requests}
    assert len(posted) == (3 if (change, status) == ("rotated", 503) else 1)
    hidden = no_part_of_the_key(tmp_path)  # "fw-" starts every key here
    assert hidden, "a part of a key the question posted with is in the record"


def test_every_key_a_busy_question_posted_with_is_kept_out_of_the_answer_and_the_record(
    fw, tmp_path
):
    """the key changes after each busy post; the answer echoes every key the service was given"""
    given = []

    def post(req):
        given.append(req["headers"]["Authorization"].removeprefix("Bearer "))
        fw.ctx.secrets["FIREWORKS_API_KEY"] = f"{LATER}-{len(given)}"
        if len(given) < 3:
            return FakeResponse(503, body="busy")
        return FakeResponse(body=finishing("seen " + " ".join(given), "stop"))

    fw.http.routes["/chat/completions"] = post
    result = asyncio.run(fw.provider.ask(job()))
    assert len(set(given)) == 3
    assert result == {"answer": "seen [key removed] [key removed] [key removed]"}
    hidden = no_part_of_the_key(tmp_path)
    assert hidden, "a part of a key the question posted with is in the record"


@pytest.mark.parametrize("change", ["removed", "rotated"])
def test_a_key_changed_while_the_question_runs_is_kept_out_of_the_models_answer(fw, change):
    def post(req):
        answered = echoing(200, "Your key is ")(req)
        fw.ctx.secrets["FIREWORKS_API_KEY"] = "" if change == "removed" else LATER
        return answered

    fw.http.routes["/chat/completions"] = post
    result = asyncio.run(fw.provider.ask(job()))
    assert result == {"answer": "Your key is [key removed]"}

"""ask_frontier answered by Hermes Agent: the hermes plugin's `frontier` (frontier.py, moved from
core's harness/hermes_frontier.py). The Hermes runner's own pins moved here from
nova_core/tests/test_handoff_frontier.py; the pins of what core does around it (the prompt it
builds, task_id first, cancel and close through the task registry, the drawer row) stay there and
drive this provider through a live session. Every child is a plugin_api.testing.FakeCLI named by the
`command` setting, so the refusing stand-in on PATH and the real `hermes` are never run. The
module's asyncio is an AsyncioSpy: the per-depth time limits are recorded, not waited for."""

import asyncio
import json
import logging
import os
import re
import sys
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from speakrail.plugin_api import FrontierJob
from speakrail.plugin_api.testing import (
    AsyncioSpy,
    FakeCLI,
    FakeContext,
    gone,
    group_members,
    load_plugin,
    run,
)

from .conftest import hermes_child_drops, hermes_stream

# GNU nice ends with the OS text; uutils nice (newer runners) adds " (os error 2)"
NOT_FOUND = re.compile(r"No such file or directory( \(os error 2\))?$")

FOLDER = Path(__file__).resolve().parent.parent

MODULE = "nova_plugins.hermes.frontier"
KEY = "fw-test-marker-0b7e"  # stands in for FIREWORKS_API_KEY; not shaped like a real key
HAIKU = "claude-haiku-5-5"
ANSWER = "Yes, for most people a pension is worth it, mainly for the employer match."
NICE = min(19, os.nice(0) + 19)
# How long a cancel may take to come back while the child is still starting: what it started must
# be ended by then, so this is a loaded machine's margin, not a race against the child.
PROMPT_S = 5.0
# prompts.SYS as it is today, copied here so a changed word fails (it moves verbatim)
FRONTIER_SYS = (
    "You are the expert behind a voice assistant. It hands you hard questions from a live spoken "
    "conversation (speech recognition, so words can be wrong) and reads a short summary of your "
    "answer aloud. Think the question through, then answer in plain prose for the ear: the "
    "conclusion first, then the key reasons or numbers, no markdown, no lists, at most 150 words. "
    "Say what the answer depends on when it matters. End with one line: 'Confidence: high', "
    "'Confidence: medium' or 'Confidence: low'."
)
# core makes any other depth "standard" before the provider sees it
DEPTHS = [("quick", 90), ("standard", 240), ("deep", 600)]
# one variable of each kind a Hermes child loses. The manifest secret is one a shipped manifest
# names: a plugin test cannot add a folder to core's plugin_dirs.
DROPS = {
    **{kind: name for kind, name in hermes_child_drops().items() if kind != "manifest secret"},
    "manifest secret": "HA_TOKEN",
    "hosted model key": "FIREWORKS_API_KEY",
}
RECORD = ["task_id", "asked_in", "question", "depth", "model", "t_start"]


def job(question="is a pension worth it", depth="standard", prompt=None, n=1, asker_private=False):
    shown = []
    return FrontierJob(
        question=question,
        context="",
        depth=depth,
        conversation="",
        prompt=prompt if prompt is not None else f"Question: {question}",
        session_id="session-7",
        label=question[:40],
        task_id=f"f{n}",
        show=shown.append,
        asker_private=asker_private,
    ), shown


@pytest.fixture
def hermes(tmp_path, monkeypatch):
    """make(*runs, **settings): the plugin loaded with `frontier = true` and `command` naming a
    FakeCLI, its provider, the fake, the spy and the records of the plugin's log"""
    for name in DROPS.values():
        monkeypatch.setenv(name, "marker")
    monkeypatch.setenv("NOVA_TEST_VISIBLE", "yes")
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))  # the runner starts its child in ~
    made = []

    def make(*runs, **settings):
        fake = FakeCLI(tmp_path, "hermes", *runs, show_env=("NOVA_TEST_VISIBLE",))
        made.append(fake)
        # hidden: the argv these tests pin (a tracked session's: test_sessions.py)
        config = {"command": str(fake.bin), "frontier": True, "session_frontier": "hidden"}
        config.update(settings)
        data = tmp_path / "data"
        plugin = load_plugin(FOLDER, config=config, data_dir=data)
        ctx = FakeContext.for_plugin(FOLDER, config=config, data_dir=data)
        spy = AsyncioSpy()
        monkeypatch.setattr(sys.modules[MODULE], "asyncio", spy)
        log = data / "frontier_tasks.jsonl"
        return SimpleNamespace(
            fake=fake,
            provider=plugin.providers["frontier"](ctx),
            spy=spy,
            log=log,
            records=lambda: (
                [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
            ),
        )

    yield make
    for fake in made:
        fake.kill_leftovers()


def items(d):
    return list(d.items())


def ask(h, *args, **kwargs):
    j, shown = job(*args, **kwargs)
    return asyncio.run(h.provider.ask(j)), shown


# ------------------------------------------------------------------ the settings
def test_the_manifest_has_frontier_off_and_the_web_toolset():
    config = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    assert (config["frontier"], config["frontier_toolsets"]) == (False, "web")


def test_with_frontier_off_the_plugin_declines_the_slot(tmp_path):
    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "hermes").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (folder / "hermes").chmod(0o755)
    config = {"command": str(folder / "hermes")}
    plugin = load_plugin(FOLDER, config=config, data_dir=tmp_path)
    ctx = FakeContext.for_plugin(FOLDER, config=config, data_dir=tmp_path)
    assert plugin.providers["frontier"](ctx) is None
    ctx = FakeContext.for_plugin(FOLDER, config={**config, "frontier": True}, data_dir=tmp_path)
    assert plugin.providers["frontier"](ctx) is not None


def test_one_run_at_the_deepest_depths_limit(hermes):
    h = hermes(run(stdout=hermes_stream("Yes.")))
    assert h.provider.limit_s == 600
    assert asyncio.iscoroutinefunction(h.provider.ask)


# ------------------------------------------------------------------ one run
def test_hermes_frontier_runs_a_fresh_hermes_with_the_frontier_toolsets_and_8_turns(
    hermes, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("FIREWORKS_API_KEY", KEY)
    h = hermes(
        run(stdout=hermes_stream(ANSWER + "\nConfidence: medium", session_id="h-1")),
        run(stdout=hermes_stream("No.", session_id="h-2")),
        frontier_toolsets="web,news",
    )
    user = (
        "The conversation so far:\nuser: hi\n\n"
        "Question: is a pension worth it\n\nContext: they are 40"
    )
    res, shown = ask(h, " is a pension worth it ", "quick", prompt=user)
    again, _ = ask(h, "and now", n=2)
    first, second = h.fake.ran(2)
    head = [
        str(h.fake.bin),
        "chat",
        "--query-file",
        "-",
        "--format",
        "stream-json",
        "--source",
        "tool",
        "--max-turns",
        "8",
        "-t",
        "web,news",
        "--provider",
        "anthropic",
        "-m",
        HAIKU,
    ]
    assert first["argv"] == second["argv"] == head  # a fresh session each time: no --resume
    assert first["stdin"] == FRONTIER_SYS + "\n\n" + user
    assert first["cwd"] == os.path.expanduser("~")
    assert first["nice"] == NICE and first["pgid"] == first["pid"] != os.getpgid(0)
    leaked = [kind for kind, name in DROPS.items() if name in first["env"] + second["env"]]
    assert leaked == []
    assert first["values"] == {"NOVA_TEST_VISIBLE": "yes"}
    assert shown == ["hermes"]
    assert items(res) == [("answer", ANSWER), ("confidence", "medium")]
    assert items(again) == [("answer", "No.")]
    rec = h.records()[0]
    assert list(rec) == [*RECORD, "rc", "tokens", "ms", "result", "elapsed_s"]
    assert (rec["question"], rec["depth"], rec["model"], rec["rc"], rec["ms"]) == (
        " is a pension worth it ",
        "quick",
        "hermes",
        0,
        1234,
    )
    assert (rec["task_id"], rec["asked_in"]) == ("f1", "session-7")
    assert rec["result"] == {"task_id": "f1", **res}
    places = {
        "the stdin": first["stdin"],
        "the argv": json.dumps(first["argv"]),
        "the result": json.dumps(res),
        "the log file": h.log.read_text(),
        "the logs": caplog.text,
    }
    assert [name for name, text in places.items() if KEY in text] == []


@pytest.mark.parametrize(
    "model,provider,tail",
    [
        ("claude-sonnet-5-5", "anthropic", ["--provider", "anthropic", "-m", "claude-sonnet-5-5"]),
        ("", "openrouter", ["--provider", "openrouter", "-m", HAIKU]),
        ("", "", ["-m", HAIKU]),  # "" = Hermes' own default provider
    ],
    ids=["model", "provider", "no-provider"],
)
def test_hermes_frontier_uses_the_frontier_model_and_provider_settings(
    hermes, model, provider, tail
):
    h = hermes(run(stdout=hermes_stream("Yes.")), frontier_model=model, provider=provider)
    ask(h)
    (r,) = h.fake.ran(1)
    assert r["argv"][r["argv"].index("-t") + 2 :] == tail


@pytest.mark.parametrize("frontier_model", ["", "claude-opus-5-5"], ids=["haiku", "named"])
def test_the_agent_model_setting_does_not_change_the_frontiers_model(hermes, frontier_model):
    """the hand-off's model and ask_frontier's are two settings: naming the hand-off's model leaves
    the question on frontier_model, or on Haiku when that is empty"""
    h = hermes(
        run(stdout=hermes_stream("Yes.")), frontier_model=frontier_model, agent_model="a-model"
    )
    ask(h)
    (r,) = h.fake.ran(1)
    assert r["argv"][-2:] == ["-m", frontier_model or HAIKU]


def test_the_manifest_has_an_empty_frontier_model():
    config = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    assert config["frontier_model"] == ""


@pytest.mark.parametrize("depth,limit", DEPTHS, ids=[d[0] for d in DEPTHS])
def test_hermes_frontier_waits_the_time_limit_of_the_depth(hermes, depth, limit):
    h = hermes(run(stdout=hermes_stream("Yes.")))
    ask(h, depth=depth)
    h.fake.ran(1)
    assert h.spy.waits == [limit]


def test_hermes_frontier_over_its_time_limit_kills_the_group(hermes):
    """the 90 s limit runs out (by the spy) once the held run has recorded itself; its group gets
    SIGTERM: the child and the program it started are both gone"""
    h = hermes(run(stdout=hermes_stream("late"), hold=True))
    h.spy.expire = lambda: len(h.fake.runs()) >= 1

    async def go():
        j, _ = job(depth="quick")
        res = await h.provider.ask(j)
        (r,) = h.fake.ran(1)
        return res, r, await gone(r["pid"], r["kid"], timeout=20)

    res, r, killed = asyncio.run(go())
    assert h.spy.waits == [90] and killed and h.fake.terminated(r["pid"])
    assert items(res) == [("error", "timed out")]
    (rec,) = h.records()
    assert list(rec) == [*RECORD, "error_detail", "result", "elapsed_s"]
    assert rec["error_detail"] == "timeout"


def test_cancelling_a_question_kills_the_child_and_what_it_started(hermes):
    h = hermes(run(stdout=hermes_stream("late"), hold=True))

    async def go():
        j, _ = job()
        task = asyncio.ensure_future(h.provider.ask(j))
        t0 = asyncio.get_running_loop().time()
        while not h.fake.runs() and asyncio.get_running_loop().time() - t0 < 20:
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        (r,) = h.fake.ran(1)
        return r, await gone(r["pid"], r["kid"], timeout=20)

    r, killed = asyncio.run(go())
    assert killed and r["kid"] and h.fake.terminated(r["pid"])  # SIGTERM to the group
    (rec,) = h.records()
    assert list(rec) == [*RECORD, "cancelled"] and rec["cancelled"] is True


def test_a_cancel_while_hermes_is_still_starting_ends_the_questions_whole_group(
    hermes, monkeypatch
):
    """The window is held open where the child's pipes are connected: the child is up and has
    started a `sleep` in its group (it has not been fed the question), and the cancel lands there"""
    h = hermes(run(stdout=hermes_stream("late"), hold=True))

    async def go():
        loop = asyncio.get_running_loop()
        up = asyncio.Event()

        async def held(protocol_factory, pipe):
            up.set()  # the child is up, with the `sleep` it started in its group
            await asyncio.Event().wait()  # no pipe is connected: the cancel lands here

        monkeypatch.setattr(loop, "connect_read_pipe", held)
        j, _ = job()
        task = asyncio.ensure_future(h.provider.ask(j))
        assert await asyncio.wait_for(up.wait(), 10)
        # its note before it reads its prompt, then the `sleep` it starts at once
        t0 = time.monotonic()
        while not h.fake.early() and time.monotonic() - t0 < 10:
            await asyncio.sleep(0.02)
        (started,) = h.fake.early()
        pid = started["pid"]
        while len(group_members(pid)) < 2 and time.monotonic() - t0 < 10:
            await asyncio.sleep(0.02)
        t0 = time.monotonic()
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=PROMPT_S)
        took = time.monotonic() - t0
        if not done:  # say so, but leave nothing running behind the report
            task.cancel()
            await asyncio.wait({task}, timeout=10)
        return done, took, pid, await gone(pid, timeout=3), group_members(pid)

    done, took, pid, ended, left = asyncio.run(go())
    assert done, f"the cancel came back only after {took:.1f} s"
    assert ended, "the child outlived the cancel"
    assert left == [], "what the child started outlived it"


MIB = 1_048_576


def test_a_question_that_answered_ends_what_its_group_left_running(hermes):
    """the run answered and exited, leaving a `sleep` in its group: the answer does not wait for
    what it left, and however a run ends, an answer included, the whole group goes"""
    h = hermes(run(stdout=hermes_stream(ANSWER), kid=True))

    async def go():
        j, _ = job()
        t0 = time.monotonic()
        res = await h.provider.ask(j)
        took = time.monotonic() - t0
        (r,) = h.fake.ran(1)
        return res, r, took, await gone(r["pid"], r["kid"], timeout=5), group_members(r["pgid"])

    res, r, took, ended, left = asyncio.run(go())
    assert items(res) == [("answer", ANSWER)]
    assert took < 5, f"the answer waited {took:.1f} s for what the run left behind"
    assert r["kid"] and ended, "the child or the sleep it left outlived the question"
    assert left == []


def test_a_question_that_floods_its_output_gives_no_usable_answer(hermes):
    """17 MiB of stdout on one line: the launcher's line cap (a line past 1 MiB) ends the run
    rather than Nova's memory filling, and the model is told there is no usable answer; the
    16 MiB cap on all output is test_run_job's"""
    h = hermes(run(stdout="x" * (16 * MIB + MIB)))

    res, _ = ask(h)
    assert items(res) == [("error", "returned no usable answer")]
    (rec,) = h.records()
    assert rec["error_detail"] == "output too large"


@pytest.mark.parametrize(
    "stray",
    [
        json.dumps({"type": "result", "session_id": "h-9", "exit_code": 1, "text": "stray"}),
        "leftover says hi\n{not json",
    ],
    ids=["a-result", "not-json"],
)
def test_stray_output_after_the_result_line_leaves_the_questions_answer(hermes, stray):
    """something the question's run started prints after Hermes' result line: the answer and
    the record's fields are the result line's"""
    h = hermes(run(stdout=hermes_stream(ANSWER + "\nConfidence: high") + stray + "\n"))
    res, _ = ask(h)
    assert items(res) == [("answer", ANSWER), ("confidence", "high")]
    (rec,) = h.records()
    assert (rec["rc"], rec["ms"]) == (0, 1234)


@pytest.mark.parametrize(
    "stray",
    ["", json.dumps({"type": "text", "text": "stray"}) + "\n", hermes_stream("stray", "h-9")],
    ids=["nothing", "a-text", "a-result"],
)
def test_a_first_result_with_no_text_is_an_empty_answer_whatever_follows_it(hermes, stray):
    h = hermes(run(stdout=hermes_stream("") + stray))
    res, _ = ask(h)
    assert items(res) == [("answer", "")]
    (rec,) = h.records()
    assert (rec["rc"], rec["ms"], rec["result"]) == (0, 1234, {"task_id": "f1", "answer": ""})


def test_hermes_frontier_without_the_program_says_could_not_start(hermes, monkeypatch):
    """the program found at load is gone when the question comes: `nice` starts and fails (exit
    127); what nice said goes to the log record"""
    h = hermes(run(stdout=hermes_stream("Yes.")))
    missing = str(h.fake.bin)
    os.unlink(missing)
    monkeypatch.setenv("LC_ALL", "C")
    res, _ = ask(h)
    assert not Path(missing).exists()
    assert items(res) == [("error", "could not start")]
    (rec,) = h.records()
    assert rec["rc"] == 127
    # the detail is the last 200 characters of what nice said, so a long TMPDIR loses the
    # path's start: its last 100 characters always fit before the fixed ending
    detail = rec["error_detail"]
    assert len(detail) <= 200 and missing[-100:] in detail
    assert NOT_FOUND.search(detail)


STREAMED_ONLY = hermes_stream("", texts=["Thinking.", "Yes."])
# An empty result line without an `exit_code` key.
NO_EXIT_CODE = "".join(
    json.dumps({k: v for k, v in json.loads(x).items() if k != "exit_code"}) + "\n"
    for x in hermes_stream("").splitlines()
)


@pytest.mark.parametrize(
    "behaviour,result,detail",
    [
        (run(stdout=STREAMED_ONLY), [("answer", "")], None),  # the texts are not read
        (
            run(stdout=hermes_stream("", exit_code=1), stderr="  boom\n", exit=1),
            [("error", "failed")],
            "boom",
        ),
        # the result line says it went well: the exit status does not make it a failure, as
        # for a hand-off (launch.went_well)
        (run(stdout=hermes_stream(""), stderr="  boom\n", exit=1), [("answer", "")], None),
        # a result line without an exit code: the exit status decides
        (run(stdout=NO_EXIT_CODE), [("answer", "")], None),
        (run(stdout=NO_EXIT_CODE, exit=1), [("error", "failed")], "exit code 1"),
        (
            run(stdout=hermes_stream("Yes.\nConfidence: low", exit_code=1), exit=2),
            [("answer", "Yes."), ("confidence", "low")],
            None,
        ),
        (
            run(stderr="a" * 700 + "b" * 200 + "\n", exit=1),
            [("error", "failed")],
            "b" * 200,
        ),  # stderr's last 200
        (
            run(stdout=hermes_stream("d" * 2000 + "\nConfidence: high")),
            [("answer", "d" * 2000), ("confidence", "high")],  # whole: the registry cuts it
            None,
        ),
        (
            run(stdout="this is not json"),
            [("error", "returned no usable answer")],
            "this is not json",
        ),
    ],
    ids=[
        "streamed-only",
        "stderr",
        "empty-went-well-rc-1",
        "empty-no-exit-code-rc-0",
        "empty-no-exit-code-rc-1",
        "exit-code-ignored",
        "long-stderr",
        "long",
        "unreadable",
    ],
)
def test_hermes_frontier_reads_only_the_result_text(hermes, behaviour, result, detail):
    h = hermes(behaviour)
    res, _ = ask(h)
    h.fake.ran(1)
    assert items(res) == result
    assert h.records()[0].get("error_detail") == detail


# ------------------------------------------------------------------ who asked
# A question only the asker may see: none of its words may reach the plugin's log.
ASKERS_OWN = "m7-sentinel the asker's own words 5e2a"
TOKENS = {"input": 120, "output": 30, "total": 150, "cache_read": 0, "cache_write": 0}


def test_private_asker_logs_only_the_length(hermes):
    """a private asker's question: the record has its length where the question was, and the
    log holds none of it"""
    h = hermes(run(stdout=hermes_stream("Yes.")))
    ask(h, ASKERS_OWN, asker_private=True)
    (rec,) = h.records()
    assert rec["question_chars"] == len(ASKERS_OWN)
    chars = ["question_chars" if k == "question" else k for k in RECORD]
    assert list(rec) == [*chars, "rc", "tokens", "ms", "result", "elapsed_s"]
    assert ASKERS_OWN not in h.log.read_text()


def test_owner_asker_logs_the_text_as_before(hermes):
    h = hermes(run(stdout=hermes_stream("Yes.")))
    ask(h, ASKERS_OWN)
    (rec,) = h.records()
    assert items(rec) == [
        ("task_id", "f1"),
        ("asked_in", "session-7"),
        ("question", ASKERS_OWN),
        ("depth", "standard"),
        ("model", "hermes"),
        ("t_start", rec["t_start"]),
        ("rc", 0),
        ("tokens", TOKENS),
        ("ms", 1234),
        ("result", {"task_id": "f1", "answer": "Yes."}),
        ("elapsed_s", rec["elapsed_s"]),
    ]

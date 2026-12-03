"""`launch.run_job`: one Hermes run read line by line as it comes, within a size cap, giving the
answer text, the fixed wording of its failure with the detail for the log, and the log fields."""

import asyncio
import json
import logging
import os
import re
import sys
import time

import pytest

# GNU nice ends with the OS text; uutils nice (newer runners) adds " (os error 2)"
NOT_FOUND = re.compile(r"No such file or directory( \(os error 2\))?$")

# The limit every run here is given: far beyond what a run that is killed or answers needs, so a
# run that is not stopped by its cap ends as "timed out" well inside the test's own time.
LIMIT_S = 8.0
# How long a killed process may take to be gone; each fake lives 60 s unless it is killed.
GONE_S = 3.0
# How long a cancel may take to come back while the child is still starting: what it started must
# be ended by then, so this is a loaded machine's margin, not a race against the child.
PROMPT_S = 5.0
TOKENS = {"input": 120, "output": 30, "total": 150, "cache_read": 0, "cache_write": 0}


def one_turn(launch) -> dict:
    """the rest of launch.argv's arguments here: one turn in a hidden session"""
    hidden = sys.modules["nova_plugins.hermes.sessions"].HIDDEN
    return {"session": hidden, "toolsets": "todo", "max_turns": 1}


def stream(text, session_id="h-1", exit_code=0, texts=None):
    """the stdout of `hermes chat --format stream-json`: init, the streamed texts, the result"""
    events = [{"type": "system", "subtype": "init", "model": "", "session_id": session_id}]
    streamed = [text] if texts is None and text else texts or []
    events += [{"type": "text", "text": x} for x in streamed]
    events.append(
        {
            "type": "result",
            "session_id": session_id,
            "exit_code": exit_code,
            "text": text,
            "tokens": TOKENS,
            "duration_ms": 1234,
        }
    )
    return "".join(json.dumps(e) + "\n" for e in events)


def unsaid(out):
    """`out` with no `exit_code` key in its events"""
    events = [json.loads(x) for x in out.splitlines()]
    kept = [{k: v for k, v in e.items() if k != "exit_code"} for e in events]
    return "".join(json.dumps(e) + "\n" for e in kept)


def says(stdout="", stderr="", code=0):
    return f"sys.stdout.write({stdout!r}); sys.stderr.write({stderr!r}); sys.exit({code})"


def floods(*parts):
    """a body that starts a grandchild in its group, then writes each (stream, line_bytes, lines)
    part in turn and holds: only a kill of the whole group ends it early"""
    body = (
        "import subprocess, time\n"
        "record['grandchild'] = subprocess.Popen(['sleep', '60']).pid\n"
        "(here / 'record.json').write_text(json.dumps(record))\n"
    )
    for name, line_bytes, lines in parts:
        body += (
            f"line = b'x' * {line_bytes} + b'\\n'\n"
            f"for _ in range({lines}):\n"
            f"    sys.{name}.buffer.write(line)\n"
            f"sys.{name}.buffer.flush()\n"
        )
    return body + "time.sleep(60)\n"


def alive(pid) -> bool:
    """the process exists and is not a zombie"""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError, IndexError):
        # reaped between open and read: the read raises ESRCH
        return False


def gone(*pids) -> bool:
    t0 = time.monotonic()
    while any(alive(p) for p in pids):
        if time.monotonic() - t0 > GONE_S:
            return False
        time.sleep(0.02)
    return True


@pytest.fixture
def launch(helper, body):
    helper(body.answers("x"))  # loading the plugin imports its files as nova_plugins.hermes.*
    return sys.modules["nova_plugins.hermes.launch"]


@pytest.fixture
def job(launch, fake_hermes, tmp_path):
    """job(body, prompt="p", limit_s=LIMIT_S, on_line=None) -> (JobResult, seconds it took)"""

    def run(script_body, prompt="p", limit_s=LIMIT_S, on_line=None):
        args = launch.argv(str(fake_hermes(script_body)), **one_turn(launch))
        t0 = time.monotonic()
        env, cwd = dict(os.environ), str(tmp_path)
        result = asyncio.run(
            launch.run_job(args, prompt, limit_s, env=env, cwd=cwd, on_line=on_line)
        )
        return result, time.monotonic() - t0

    return run


def test_run_job_gives_the_answer_and_the_log_fields_in_this_order(job):
    (text, error, info), _ = job(says(stream("The disk is 41% full.")))
    assert (text, error) == ("The disk is 41% full.", None)
    assert list(info.items()) == [
        ("rc", 0),
        ("session_id", "h-1"),
        ("tokens", TOKENS),
        ("ms", 1234),
        ("stderr", ""),
    ]


def test_run_job_takes_the_last_streamed_text_when_the_result_has_none(job):
    (text, error, _), _ = job(says(stream("", texts=["Looking.", "The disk is fine."])))
    assert (text, error) == ("The disk is fine.", None)


@pytest.mark.parametrize(
    "behaviour,error,session_id",
    [
        (says(stderr="boom\n", code=1), ("failed", "boom"), None),
        (says(stream("half done", exit_code=1)), ("failed", "half done"), "h-1"),
        (says(code=3), ("failed", "exit code 3"), None),
        (says("not json\n"), ("returned no usable answer", "not json"), None),
        (says(stderr="a" * 700 + "b" * 300 + "\n", code=1), ("failed", "b" * 300), None),
        (says(stream("c" * 1000, exit_code=1)), ("failed", "c" * 400), "h-1"),
        # a result line without an exit_code: the process's exit status decides
        (says(unsaid(stream("half done")), code=1), ("failed", "half done"), "h-1"),
        (says(unsaid(stream("")), code=1), ("failed", "exit code 1"), "h-1"),
    ],
    ids=[
        "stderr",
        "result-exit-code",
        "silent-exit",
        "no-result",
        "long-stderr",
        "long-error",
        "no-exit-code-rc-1",
        "empty-no-exit-code-rc-1",
    ],
)
def test_run_job_failures_give_the_fixed_wording_and_the_detail(job, behaviour, error, session_id):
    (text, got, info), _ = job(behaviour)
    assert (text, got, info["session_id"]) == (None, error, session_id)


def test_run_job_takes_an_empty_result_that_went_well_as_the_answer_whatever_the_exit(job):
    """the frontier's rule too (launch.went_well): the result line's exit_code decides"""
    (text, error, info), _ = job(says(stream("", exit_code=0), stderr="boom\n", code=1))
    assert (text, error, info["rc"]) == ("", None, 1)


@pytest.mark.parametrize(
    "result,rc,expected",
    [
        ({"exit_code": 0}, 1, True),
        ({"exit_code": 1}, 0, False),
        ({"type": "result"}, 0, True),
        ({"type": "result"}, 1, False),
        ({}, 0, False),
    ],
    ids=["said-well-rc-1", "said-failed-rc-0", "unsaid-rc-0", "unsaid-rc-1", "no-result"],
)
def test_went_well_is_the_result_lines_exit_code_else_the_exit_status(launch, result, rc, expected):
    assert launch.went_well(result, rc) is expected


def test_run_job_keeps_the_last_500_characters_of_stderr_for_the_log(job):
    (_, _, info), _ = job(says(stream("ok"), stderr="e" * 300 + "f" * 500))
    assert info["stderr"] == "f" * 500


def test_run_job_says_could_not_start_when_nice_cannot_run_the_program(launch, tmp_path):
    missing = str(tmp_path / "no-such-hermes")
    args = launch.argv(missing, **one_turn(launch))
    env = {**os.environ, "LC_ALL": "C"}
    text, error, info = asyncio.run(launch.run_job(args, "p", LIMIT_S, env=env, cwd=str(tmp_path)))
    assert (text, error[0], info["rc"]) == (None, "could not start", 127)
    assert missing in error[1] and NOT_FOUND.search(error[1])


def test_run_job_raises_when_the_child_cannot_be_started(launch, fake_hermes, tmp_path):
    args = launch.argv(str(fake_hermes(says("x"))), **one_turn(launch))
    with pytest.raises(FileNotFoundError):
        asyncio.run(launch.run_job(args, "p", LIMIT_S, env={}, cwd=str(tmp_path / "gone")))


def test_run_job_sends_the_prompt_on_stdin_in_cwd_with_env_in_a_group_of_its_own(
    launch, fake_hermes, tmp_path
):
    notes_cwd = (
        "record['cwd'] = os.getcwd(); (here / 'record.json').write_text(json.dumps(record))\n"
    )
    args = launch.argv(str(fake_hermes(notes_cwd + says(stream("ok")))), **one_turn(launch))
    env = {"PATH": os.environ["PATH"], "NOVA_TEST_VISIBLE": "yes"}
    prompt = "the prompt\nin two lines"
    asyncio.run(launch.run_job(args, prompt, LIMIT_S, env=env, cwd=str(tmp_path)))
    record = fake_hermes.record()
    assert record["argv"] == args[1:] and record["stdin"] == prompt
    assert record["cwd"] == str(tmp_path)
    assert record["pgid"] == record["pid"] != os.getpgid(0)
    assert {k for k in record["env"] if k not in ("PWD", "LC_CTYPE")} == set(env)


def test_run_job_kills_the_group_and_says_timed_out_past_its_limit(job, fake_hermes, body):
    (text, error, info), took = job(body.hangs, limit_s=1.0)
    record = fake_hermes.record()
    assert (text, error, info) == (None, ("timed out", "timed out"), {})
    assert gone(record["pid"], record["grandchild"]) and took < LIMIT_S


def written(folder) -> dict:
    """the fake's record.json, or {} while the fake is rewriting it: write_text empties the file
    before it writes, so a poll can read it half done"""
    try:
        return json.loads((folder / "record.json").read_text())
    except ValueError:
        return {}


def test_a_cancelled_run_job_kills_the_group(launch, fake_hermes, body, tmp_path):
    args = launch.argv(str(fake_hermes(body.hangs)), **one_turn(launch))

    async def go():
        task = asyncio.ensure_future(
            launch.run_job(args, "p", LIMIT_S, env=dict(os.environ), cwd=str(tmp_path))
        )
        t0 = time.monotonic()
        while "grandchild" not in written(fake_hermes.folder):
            assert time.monotonic() - t0 < GONE_S
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    (fake_hermes.folder / "record.json").write_text("{}")
    asyncio.run(go())
    record = fake_hermes.record()
    assert gone(record["pid"], record["grandchild"])


def test_a_cancel_while_hermes_is_still_starting_ends_its_whole_group(
    launch, fake_hermes, body, tmp_path, monkeypatch
):
    """The window is held open where the child's pipes are connected, before `run_job` holds the
    process: the child is up and has started a `sleep` in its group (it has not been fed its
    prompt), and the cancel lands there"""
    args = launch.argv(str(fake_hermes(body.hangs, eager=True)), **one_turn(launch))

    async def go():
        loop = asyncio.get_running_loop()
        up = asyncio.Event()

        async def held(protocol_factory, pipe):
            up.set()  # the child is up, with the `sleep` it started in its group
            await asyncio.Event().wait()  # no pipe is connected: the cancel lands here

        monkeypatch.setattr(loop, "connect_read_pipe", held)
        task = asyncio.ensure_future(
            launch.run_job(args, "p", LIMIT_S, env=dict(os.environ), cwd=str(tmp_path))
        )
        assert await asyncio.wait_for(up.wait(), 10)
        t0 = time.monotonic()
        while "grandchild" not in written(fake_hermes.folder):
            assert time.monotonic() - t0 < GONE_S
            await asyncio.sleep(0.02)
        t0 = time.monotonic()
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=PROMPT_S)
        took = time.monotonic() - t0
        if not done:  # say so, but leave nothing running behind the report
            task.cancel()
            await asyncio.wait({task}, timeout=10)
        record = fake_hermes.record()
        return done, took, record, gone(record["pid"], record["grandchild"])

    (fake_hermes.folder / "record.json").write_text("{}")
    done, took, record, ended = asyncio.run(go())
    assert done, f"the cancel came back only after {took:.1f} s"
    assert ended, "the child or the sleep it started outlived it"


LEFT_BEHIND = ["holds-stdout", "holds-stderr", "ignores-sigterm", "nothing"]


@pytest.mark.parametrize("kid", LEFT_BEHIND)
def test_a_run_that_answered_and_exited_ends_promptly_with_its_whole_group_gone(
    job, fake_hermes, body, kid
):
    """the answer counts once Hermes has exited, whatever it left behind in its group: the run
    does not wait for the pipes a leftover holds, and the leftover is killed, SIGTERM or not"""
    (text, error, info), took = job(body.leaves(kid, stream("The disk is fine.")))
    record = fake_hermes.record()
    assert (text, error, info["rc"]) == ("The disk is fine.", None, 0)
    assert took < LIMIT_S - 2
    assert gone(*(record[key] for key in ("pid", "kid") if key in record))


MIB = 1_048_576


@pytest.mark.parametrize(
    "parts",
    [
        [("stdout", 2 * MIB, 1)],
        [("stderr", 2 * MIB, 1)],
        [("stdout", 1000, 20_000)],
        [("stderr", 1000, 20_000)],
        [("stdout", 1000, 9_000), ("stderr", 1000, 9_000)],
    ],
    ids=["stdout-line", "stderr-line", "stdout-total", "stderr-total", "both-streams-together"],
)
def test_output_past_a_cap_kills_the_group_and_says_output_too_large(job, fake_hermes, parts):
    (text, error, info), took = job(floods(*parts))
    record = fake_hermes.record()
    assert (text, error, info) == (None, ("returned no usable answer", "output too large"), {})
    assert gone(record["pid"], record["grandchild"])
    assert took < LIMIT_S - 2  # the cap stopped it, not the limit


STRAY_RESULT = {"type": "result", "session_id": "h-9", "exit_code": 1, "text": "stray"}


@pytest.mark.parametrize(
    "stray",
    [
        json.dumps(STRAY_RESULT) + "\n",
        json.dumps({"type": "text", "text": "stray"}) + "\n",
        "leftover says hi\n{not json\n",
    ],
    ids=["a-result", "a-text", "not-json"],
)
@pytest.mark.parametrize(
    "said",
    [stream("The disk is fine."), stream("", texts=["Thinking.", "The disk is fine."])],
    ids=["result-text", "streamed-text"],
)
def test_stray_output_after_the_result_line_leaves_the_answer(job, said, stray):
    """something the run started prints after Hermes' result line while the pipes are still
    read: the answer and the log fields are the result line's"""
    (text, error, info), _ = job(says(said + stray))
    assert (text, error) == ("The disk is fine.", None)
    assert (info["rc"], info["session_id"], info["ms"]) == (0, "h-1", 1234)


@pytest.mark.parametrize(
    "stray",
    ["", json.dumps({"type": "text", "text": "stray"}) + "\n", json.dumps(STRAY_RESULT) + "\n"],
    ids=["nothing", "a-text", "a-result"],
)
def test_a_first_result_with_no_text_is_an_empty_answer_whatever_follows_it(job, stray):
    """the first result line is the whole answer, an empty one too: nothing after it counts"""
    (text, error, info), _ = job(says(stream("") + stray))
    assert (text, error) == ("", None)
    assert (info["rc"], info["session_id"], info["ms"]) == (0, "h-1", 1234)


def test_a_flood_after_the_result_line_is_still_past_the_cap(job, fake_hermes):
    """the cap counts all of a run's output, as the Claude runner's does"""
    said = f"sys.stdout.write({stream('The disk is fine.')!r}); sys.stdout.flush()\n"
    (text, error, info), _ = job(said + floods(("stdout", 1000, 20_000)))
    assert (text, error, info) == (None, ("returned no usable answer", "output too large"), {})
    assert gone(fake_hermes.record()["grandchild"])


def test_the_caps_are_one_mebibyte_a_line_and_sixteen_in_all(launch):
    assert (launch.LINE_MAX_BYTES, launch.OUTPUT_MAX_BYTES) == (1_048_576, 16_777_216)


def test_a_line_of_exactly_the_line_cap_is_read(job):
    (text, error, _), _ = job(f"sys.stdout.write('x' * {MIB} + '\\n')\n" + says(stream("ok")))
    assert (text, error) == ("ok", None)


def test_every_line_goes_to_on_line_with_its_stream_as_it_comes(job):
    seen = []
    script = (
        "sys.stdout.write('one\\ntwo\\n'); sys.stdout.flush()\n"
        "sys.stderr.write('warn\\n'); sys.stderr.flush()\n" + says(stream("ok"), stderr="tail")
    )
    (text, _, _), _ = job(script, on_line=lambda name, line: seen.append((name, line)))
    out = [line for name, line in seen if name == "stdout"]
    err = [line for name, line in seen if name == "stderr"]
    assert text == "ok"
    assert out == ["one", "two", *stream("ok").splitlines()]
    assert err == ["warn", "tail"]


def test_an_on_line_that_raises_is_logged_by_type_and_reading_goes_on(job, caplog):
    seen = []

    def on_line(name, line):
        seen.append(line)
        raise ValueError("secret-text")

    with caplog.at_level(logging.WARNING):
        (text, error, _), _ = job(says(stream("ok")), on_line=on_line)
    assert (text, error) == ("ok", None) and len(seen) == len(stream("ok").splitlines())
    logged = [r.getMessage() for r in caplog.records]
    assert logged and all("ValueError" in m and "secret-text" not in m for m in logged)

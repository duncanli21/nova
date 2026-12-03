"""The Claude Code runner as its child sees it: the argv, the standard input, the environment, the
process group, the working folder and the resumed session. Moved from core's hand-off pins
(nova_core/tests/test_handoff_claude.py); they now drive the provider with the jobs core builds.
Every child is the fake `claude` of conftest.py; the real one is never run."""

import asyncio
import contextlib
import json
import os
import sys
import time
import tomllib
from functools import partial
from pathlib import Path

import pytest
from speakrail.plugin_api import runs
from speakrail.plugin_api.testing import core_secret_names, given_to_model

HERE = Path(__file__).resolve().parents[1]
# The limit runs here are given: far beyond what a run that answers needs.
LIMIT_S = 8.0
# How long a cancel may take to come back while the child is still starting: what it started must
# be ended by then, so this is a loaded machine's margin, not a race against the child.
PROMPT_S = 5.0
# The secrets the other shipped plugins' manifests name: every child loses them, enabled or not.
OTHER_PLUGIN_SECRETS = {
    f"manifest secret of {folder.name}": name
    for folder in sorted(HERE.parent.iterdir())
    if folder != HERE and folder.name[0] not in "_." and (folder / "plugin.toml").is_file()
    for name in tomllib.loads((folder / "plugin.toml").read_text(encoding="utf-8"))["secrets"]
}
# the hand-off instructions core sends (handoff_jobs.HANDOFF_INSTRUCTIONS), copied so a changed word
# fails
VOICE_SYS = (
    "You were called by a voice assistant on behalf of its user, who is talking to it out loud; "
    "the user will hear a short summary of your final message. Do the task. Make your FINAL "
    "message 1-4 short plain sentences with the outcome: what you did, what you found, anything "
    "the user must decide. No markdown, no code blocks, no lists, no long paths or ids unless they "
    "are the answer. Don't ask questions back unless you cannot go on; if you need a decision, say "
    "so in the final message. Never delete or overwrite the user's data, push code, spend money, "
    "rent machines or stop running services unless the task explicitly asks for it. You may use "
    "the terminal to inspect this computer; read and diagnose freely, but change things only when "
    "the task asks for it. Commands flagged as dangerous are blocked here: if one is needed, say "
    "what you would run and why."
)
# One variable of each kind the child's environment loses, by kind (names only in a failure).
DROPPED = {
    "runner key": "ANTHROPIC_API_KEY",
    "runner key 2": "AI_AGENT",
    "CLAUDE prefix": "CLAUDECODE",
    "CLAUDE prefix 2": "CLAUDE_CODE_ENTRYPOINT",
    "NOVA_PLUGIN_ prefix": "NOVA_PLUGIN_DEMO_TOKEN",
    "moved variable": "HA_URL",
    **OTHER_PLUGIN_SECRETS,
    **{f"core secret {name}": name for name in core_secret_names()},
}


def test_the_child_gets_this_argv_no_stdin_a_scrubbed_env_and_its_own_process_group(
    agent, fake_claude, cli, monkeypatch, tmp_path
):
    assert OTHER_PLUGIN_SECRETS  # another plugin's secret is among the markers
    for name in DROPPED.values():
        monkeypatch.setenv(name, "marker")
    monkeypatch.setenv("NOVA_TEST_VISIBLE", "yes")
    fake = fake_claude(
        cli.run(stdout=cli.answer("The disk is 41% full.")), show=["NOVA_TEST_VISIBLE"]
    )
    a = agent(cwd=str(tmp_path))
    (job,) = a.jobs("check the disk", context="the big one")
    # our own standard input is a pipe here, so a child that inherited it would show it
    read_end, write_end = os.pipe()
    os.close(write_end)
    saved = os.dup(0)
    os.dup2(read_end, 0)
    os.close(read_end)
    try:
        result = asyncio.run(a.provider.run(job))
    finally:
        os.dup2(saved, 0)
        os.close(saved)
    (r,) = fake.ran(1)
    assert list(result.items()) == [("answer", "The disk is 41% full.")]
    assert r["argv"] == [
        str(fake.bin),
        "-p",
        "check the disk\n\nContext: the big one",
        "--output-format",
        "json",
        "--permission-mode",
        "auto",
        "--append-system-prompt",
        VOICE_SYS,
    ]
    assert r["stdin"] == "" and r["fd0"] == "/dev/null"
    assert [kind for kind, name in DROPPED.items() if name in r["env"]] == []
    assert r["values"] == {"NOVA_TEST_VISIBLE": "yes"}
    assert r["pgid"] == r["pid"] != os.getpgid(0)
    assert r["cwd"] == str(tmp_path)


def test_the_model_and_permission_mode_settings_reach_the_argv(agent, fake_claude, cli):
    fake = fake_claude(cli.run(stdout=cli.answer("Done.")))
    a = agent(model="opus", permission_mode="plan")
    first_job, second_job = a.jobs("check the disk", "and the memory?")

    async def go():
        return [await a.provider.run(job) for job in (first_job, second_job)]

    asyncio.run(go())
    first, second = fake.ran(2)
    head = ["--output-format", "json", "--permission-mode", "plan", "--append-system-prompt"]
    assert first["argv"] == [
        str(fake.bin),
        "-p",
        "check the disk",
        *head,
        VOICE_SYS,
        "--model",
        "opus",
    ]
    assert second["argv"] == [
        str(fake.bin),
        "-p",
        "and the memory?",
        *head,
        VOICE_SYS,
        "--model",
        "opus",
        "--resume",
        "s-test",
    ]


@pytest.mark.parametrize("kid", ["holds-stdout", "holds-stderr", "ignores-sigterm", None])
def test_a_run_that_answered_and_exited_ends_promptly_with_its_whole_group_gone(
    agent, fake_claude, cli, kid
):
    """the answer counts once Claude Code has exited, whatever it left behind in its group: the
    run does not wait for the pipes a leftover holds, and the leftover is killed, SIGTERM or not"""
    fake = fake_claude(cli.run(stdout=cli.answer("The disk is fine."), leave=kid))
    a = agent(limit_s=LIMIT_S)
    (job,) = a.jobs("check the disk")

    async def go():
        started = time.monotonic()
        result = await a.provider.run(job)
        took = time.monotonic() - started
        (r,) = fake.ran(1)
        return result, took, await cli.gone(r["pid"], r["kid"])

    result, took, ended = asyncio.run(go())
    assert list(result.items()) == [("answer", "The disk is fine.")]
    assert took < LIMIT_S - 2
    assert ended


def test_a_cancel_while_the_child_is_still_starting_ends_its_whole_group(
    agent, fake_claude, cli, monkeypatch
):
    """The window is held open where the child's pipes are connected, before the runner holds the
    process: the child is up and has started a `sleep` in its group, and the cancel lands there."""
    fake = fake_claude(cli.run(stdout=cli.answer("late"), hold=True))
    a = agent(limit_s=LIMIT_S)
    (job,) = a.jobs("check the disk")

    async def go():
        loop = asyncio.get_running_loop()
        up = asyncio.Event()

        async def held(protocol_factory, pipe):
            up.set()  # the child is up, with the `sleep` it started in its group
            await asyncio.Event().wait()  # no pipe is connected: the cancel lands here

        monkeypatch.setattr(loop, "connect_read_pipe", held)
        task = asyncio.ensure_future(a.provider.run(job))
        assert await asyncio.wait_for(up.wait(), 10)
        t0 = time.monotonic()
        while not fake.runs() and time.monotonic() - t0 < 10:  # its note that it is up
            await asyncio.sleep(0.02)
        t0 = time.monotonic()
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=PROMPT_S)
        took = time.monotonic() - t0
        if not done:  # say so, but leave nothing running behind the report
            task.cancel()
            await asyncio.wait({task}, timeout=10)
        (r,) = fake.ran(1)
        return done, took, r, await cli.gone(r["pid"], r["kid"])

    done, took, r, ended = asyncio.run(go())
    assert done, f"the cancel came back only after {took:.1f} s"
    assert isinstance(r["kid"], int) and ended, "the child or the sleep it started outlived it"
    assert fake.terminated(r["pid"])  # SIGTERM to the group, as kill_group ends a run


def open_pipes():
    """pipe descriptors only: a file another thread opens or closes meanwhile does not count"""
    count = 0
    for entry in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):  # the listing's own descriptor, or one closed since
            count += os.readlink(f"/proc/self/fd/{entry}").startswith("pipe:")
    return count


def test_a_run_whose_leftover_outside_its_group_holds_the_pipes_lets_them_go(
    agent, fake_claude, cli, monkeypatch
):
    """the run answered and exited, leaving a program in a session of its own that holds both
    pipes: no group kill ends it, so only the runner's own close lets our ends go"""
    fake_claude(cli.run(stdout=cli.answer("The disk is fine."), leave="escapes"))
    a = agent(limit_s=LIMIT_S)
    (job,) = a.jobs("check the disk")
    runner, children = sys.modules["nova_plugins.claude_code.runner"], []

    async def start(*args, **kwargs):  # kept here, so only a close (not the collector) ends them
        children.append(await runs.start_child(*args, **kwargs))
        return children[-1]

    monkeypatch.setattr(runner, "start_child", start)

    async def go():
        before = open_pipes()
        return await a.provider.run(job), open_pipes() - before

    result, left_open = asyncio.run(go())
    assert list(result.items()) == [("answer", "The disk is fine.")]
    assert len(children) == 1 and left_open == 0, "the run's pipes were not let go"


# The group's time to end after SIGTERM here: the leftover ignores SIGTERM, so the kill waits this
# long, far past when the cancel lands.
KILL_WAIT_S = 5.0


def test_a_cancel_in_the_kill_after_the_answer_still_leaves_the_runs_record(
    agent, fake_claude, cli, monkeypatch
):
    """The run answered and left a `sleep` that ignores SIGTERM, so the wait for its group to end
    is long; the cancel lands in that wait. The run's record is written all the same."""
    fake = fake_claude(cli.run(stdout=cli.answer("The disk is fine."), leave="ignores-sigterm"))
    a = agent(limit_s=LIMIT_S)
    (job,) = a.jobs("check the disk")

    async def go():
        # the wait the cancel lands in: the group is given KILL_WAIT_S to end
        runner = sys.modules["nova_plugins.claude_code.runner"]
        monkeypatch.setattr(runner, "kill_group", partial(runs.kill_group, wait_s=KILL_WAIT_S))
        task = asyncio.ensure_future(a.provider.run(job))
        t0 = time.monotonic()
        while not fake.runs() and time.monotonic() - t0 < 10:  # its note that it is up
            await asyncio.sleep(0.02)
        (r,) = fake.ran(1)
        await asyncio.sleep(1.0)  # the answer is read; the wait for the group has begun
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return r, await cli.gone(r["pid"], r["kid"])

    r, ended = asyncio.run(go())
    (line,) = (a.data / "claude_tasks.jsonl").read_text().splitlines()
    rec = json.loads(line)
    assert rec["task_id"] == "c1"
    assert rec["result"]["answer"] == "The disk is fine."  # the run's own record, not a second one
    assert ended


# Past the runner's cap on all its output (16 MiB, as the Hermes launcher's): an answer this long
# is read no further.
FLOOD_BYTES = 17 * 1024 * 1024
HALF_FLOOD_BYTES = 9 * 1024 * 1024


@pytest.mark.parametrize(
    "padding,stderr",
    [(FLOOD_BYTES, 0), (0, FLOOD_BYTES), (HALF_FLOOD_BYTES, HALF_FLOOD_BYTES)],
    ids=["stdout", "stderr", "both-streams-together"],
)
def test_output_past_the_cap_is_no_usable_answer_and_its_record_says_too_large(
    agent, fake_claude, cli, padding, stderr
):
    """a run whose JSON answer comes with 17 MiB, on either stream or split between them: the
    runner stops reading at the cap rather than filling Nova's memory, and the model hears the
    fixed wording"""
    said = cli.answer("The disk is fine." + " " * padding)
    fake_claude(cli.run(stdout=said, stderr="e" * stderr))
    a = agent(limit_s=LIMIT_S)
    (job,) = a.jobs("check the disk")
    result = asyncio.run(a.provider.run(job))
    assert list(result.items()) == [("error", "returned no usable answer")]
    (line,) = (a.data / "claude_tasks.jsonl").read_text().splitlines()
    assert json.loads(line)["error_detail"] == "output too large"


def test_stray_output_after_the_json_answer_leaves_the_answer(agent, fake_claude, cli):
    """something the run started prints after the answer while the pipes are still read: the
    answer is the JSON it printed first"""
    stray = cli.answer("The disk is fine.") + "\nleftover says hi\n{not json"
    fake_claude(cli.run(stdout=stray))
    a = agent(limit_s=LIMIT_S)
    (job,) = a.jobs("check the disk")
    result = asyncio.run(a.provider.run(job))
    assert list(result.items()) == [("answer", "The disk is fine.")]


def test_runner_returns_the_whole_answer_and_the_registry_cuts_once(agent, fake_claude, cli):
    """the runner keeps no cut of its own: the registry's is the one the model gets"""
    fake_claude(cli.run(stdout=cli.answer("d" * 2000)))
    a = agent(limit_s=LIMIT_S)
    (job,) = a.jobs("check the disk")
    result = asyncio.run(a.provider.run(job))
    assert result == {"answer": "d" * 2000}
    assert given_to_model(result) == {"answer": "d" * 1500}


def test_an_is_error_run_still_sets_the_session_it_resumes_next(agent, fake_claude, cli):
    said = cli.answer("Credit balance is too low", session_id="s-err", is_error=True)
    fake = fake_claude(cli.run(stdout=said), cli.run(stdout=cli.answer("Done.")))
    a = agent()

    async def go():
        return [await a.provider.run(job) for job in a.jobs("check the disk", "again")]

    first, _ = asyncio.run(go())
    assert first == {"error": "failed"}
    assert fake.ran(2)[1]["argv"][-2:] == ["--resume", "s-err"]


# A task only the asker may see: none of its words may reach the plugin's log.
ASKERS_OWN = "m7-sentinel the asker's own words 7a1e"


def handed_off(agent, fake_claude, asker_private):
    """one hand-off of ASKERS_OWN, answered: the record and the log's text"""
    fake_claude()
    a = agent()
    (job,) = a.jobs(ASKERS_OWN, asker_private=asker_private)
    assert asyncio.run(a.provider.run(job)) == {"answer": "Done."}
    text = (a.data / "claude_tasks.jsonl").read_text()
    (line,) = text.splitlines()
    return json.loads(line), text


def test_private_asker_logs_only_the_length(agent, fake_claude):
    """a private asker's hand-off: the record has the task's length where the task was, and the
    log holds none of it"""
    rec, text = handed_off(agent, fake_claude, True)
    assert rec["task_chars"] == len(ASKERS_OWN)
    assert list(rec) == [
        "task_id",
        "asked_in",
        "task_chars",
        "resume",
        "t_start",
        "rc",
        "cost_usd",
        "turns",
        "session_id",
        "stderr",
        "result",
        "elapsed_s",
    ]
    assert ASKERS_OWN not in text


def test_owner_asker_logs_the_text_as_before(agent, fake_claude):
    rec, _ = handed_off(agent, fake_claude, False)
    assert list(rec.items()) == [
        ("task_id", "c1"),
        ("asked_in", "session-7"),
        ("task", ASKERS_OWN),
        ("resume", None),
        ("t_start", rec["t_start"]),
        ("rc", 0),
        ("cost_usd", None),
        ("turns", 2),
        ("session_id", "s-test"),
        ("stderr", ""),
        ("result", {"task_id": "c1", "answer": "Done."}),
        ("elapsed_s", rec["elapsed_s"]),
    ]

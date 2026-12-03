"""A cancel that lands while a Hermes run's group is being killed after the run answered: the
hand-off agent and the frontier each still write the run's record, the group is gone, and our
ends of the child's pipes are let go. The child is conftest's fake, which leaves behind a program
that ignores SIGTERM, so the kill waits for it: that wait is where the cancel lands. It also
starts a program outside its group that holds its output open, so only our own close lets the
pipes go."""

import asyncio
import contextlib
import json
import os
import sys
import time
from functools import partial
from pathlib import Path

import pytest
from speakrail.plugin_api import FrontierJob, runs
from speakrail.plugin_api.testing import FakeContext, gone, load_plugin

from .conftest import hermes_stream

FOLDER = Path(__file__).resolve().parent.parent

# The group's time to end after SIGTERM here: the leftover ignores SIGTERM, so the kill waits
# this long unless something cuts it short; far past when the cancel lands.
KILL_WAIT_S = 10.0
# When the cancel lands, after the kill began: well inside KILL_WAIT_S.
CANCEL_AFTER_S = 0.3
# How long the program outside the group lives (conftest's teardown ends it before then).
ESCAPER_LIFE_S = 20


def open_pipes():
    """pipe descriptors only: a file another thread opens or closes meanwhile does not count"""
    count = 0
    for entry in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):  # the listing's own descriptor, or one closed since
            count += os.readlink(f"/proc/self/fd/{entry}").startswith("pipe:")
    return count


@pytest.fixture
def plugin(tmp_path, monkeypatch, fake_hermes, body):
    """the plugin with its agent and frontier on, `command` naming a fake that answers and leaves
    a SIGTERM-ignoring program in its group and one outside it holding its pipes; its kill wait
    made KILL_WAIT_S, with `killing` set when a kill begins; every child it starts kept in
    `children`"""
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))  # the frontier starts its child in ~
    escapes = (
        "import subprocess\n"
        f"record['escaper'] = subprocess.Popen(['sleep', '{ESCAPER_LIFE_S}'], "
        "start_new_session=True).pid\n"
    )
    answers = body.leaves("ignores-sigterm", hermes_stream("The disk is fine."))
    script = fake_hermes(escapes + answers)
    config = {
        "command": str(script),
        "agent": True,
        "frontier": True,
        "session_handoff": "hidden",
        "session_frontier": "hidden",
    }
    data = tmp_path / "data"
    loaded = load_plugin(FOLDER, config=config, data_dir=data)
    ctx = FakeContext.for_plugin(FOLDER, config=config, data_dir=data)
    launch = sys.modules["nova_plugins.hermes.launch"]
    frontier = sys.modules["nova_plugins.hermes.frontier"]
    killing, children = asyncio.Event(), []

    async def kill_group(proc):
        killing.set()
        await partial(runs.kill_group, wait_s=KILL_WAIT_S)(proc)

    async def spawn(*args, **kwargs):
        children.append(await original_spawn(*args, **kwargs))
        return children[-1]

    original_spawn = launch.spawn
    monkeypatch.setattr(launch, "kill_group", kill_group)  # run_job's, the agent's run
    monkeypatch.setattr(frontier, "kill_group", kill_group)
    monkeypatch.setattr(launch, "spawn", spawn)
    return loaded, ctx, data, killing, children


def cancelled_in_the_kill(start, killing, fake_hermes):
    """start() the run, cancel it CANCEL_AFTER_S into its kill; whether its group went, and how
    many pipes the run left open"""

    async def go():
        before = open_pipes()
        task = asyncio.ensure_future(start())
        await asyncio.wait_for(killing.wait(), 20)  # the answer is read; the kill has begun
        await asyncio.sleep(CANCEL_AFTER_S)
        t0 = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert time.monotonic() - t0 < KILL_WAIT_S - 2  # the cancel cut the wait short
        record = fake_hermes.record()
        return await gone(record["pid"], record["kid"]), open_pipes() - before

    return asyncio.run(go())


def records(data, name):
    return [json.loads(x) for x in (data / name).read_text().splitlines()]


def test_a_cancel_in_the_hand_offs_kill_after_the_answer_still_leaves_its_record(
    plugin, fake_hermes
):
    loaded, ctx, data, killing, children = plugin
    (job,) = ctx.agent_jobs("check the disk")
    agent = loaded.providers["agent"](ctx)
    ended, left_open = cancelled_in_the_kill(lambda: agent.run(job), killing, fake_hermes)
    (rec,) = records(data, "claude_tasks.jsonl")
    assert (rec["task_id"], rec["cancelled"]) == ("c1", True)
    assert ended, "the run or what it left outlived the cancel"
    assert len(children) == 1 and left_open == 0, "the run's pipes were not let go"


def test_a_cancel_in_the_questions_kill_after_the_answer_still_leaves_its_record(
    plugin, fake_hermes
):
    loaded, ctx, data, killing, children = plugin
    question = FrontierJob(
        question="is a pension worth it",
        context="",
        depth="quick",
        conversation="",
        prompt="Question: is a pension worth it",
        session_id="session-7",
        label="is a pension worth it",
        task_id="f1",
        show=ctx.shown.append,
    )
    frontier = loaded.providers["frontier"](ctx)
    ended, left_open = cancelled_in_the_kill(lambda: frontier.ask(question), killing, fake_hermes)
    (rec,) = records(data, "frontier_tasks.jsonl")
    assert (rec["task_id"], rec["cancelled"]) == ("f1", True)
    assert ended, "the run or what it left outlived the cancel"
    assert len(children) == 1 and left_open == 0, "the run's pipes were not let go"

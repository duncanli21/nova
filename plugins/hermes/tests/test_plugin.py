"""The hermes plugin as core uses it: loading, the helper slot, what the child is given.
Every child is a fake `hermes` script; the real one is never run."""

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest
from speakrail.plugin_api import FrontierJob, PluginError, SlotUnavailable, slots
from speakrail.plugin_api.testing import FakeContext, given_to_model, load_plugin

ODD_NAME = "no-such-executable-7"


def run(coro):
    return asyncio.run(coro)


# `ask` and a cancel finish this much after their limit when the group kill works: it is a signal.
# 2 s, not a signal's few milliseconds: the check may run on a loaded machine, and a margin under
# 2 s between "done" and "not done yet" makes this a load test rather than a behaviour test.
KILL_SLACK_S = 2.0
# ... and this much when a descendant outside the group holds the pipes (the launcher's bounded
# wait for them, plus margin).
ESCAPE_SLACK_S = 2.5
# How long the kernel may take to end a killed process (a signal is delivered at once).
DEATH_S = 0.3


def alive(pid):
    """whether the process runs: a zombie waiting to be reaped is not alive"""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def gone(pid, within_s=DEATH_S):
    deadline = time.monotonic() + within_s
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    return not alive(pid)


def end(pid):
    """stop a descendant the test made on purpose to outlive the child"""
    with contextlib.suppress(OSError):
        os.kill(pid, signal.SIGKILL)


def test_it_loads_when_hermes_is_on_the_path(fake_hermes, body, consts, monkeypatch):
    fake_hermes(body.answers("x"))
    monkeypatch.setenv("PATH", str(fake_hermes.folder))
    plugin = load_plugin(consts.FOLDER)
    assert "helper" in plugin.providers


def test_it_is_skipped_without_the_executable_and_the_reason_names_the_setting(
    tmp_path, consts, monkeypatch
):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(PluginError) as error:
        load_plugin(consts.FOLDER, config={"command": ODD_NAME})
    reason = str(error.value)
    assert "command" in reason and ODD_NAME not in reason


def test_the_default_command_is_hermes(tmp_path, consts, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(PluginError, match="command"):
        load_plugin(consts.FOLDER)


def test_a_full_path_in_command_loads(fake_hermes, body, consts, monkeypatch):
    script = fake_hermes(body.answers("x"), name="elsewhere")
    monkeypatch.setenv("PATH", "")
    assert load_plugin(consts.FOLDER, config={"command": str(script)})


def test_a_relative_command_is_the_program_found_at_load_for_the_helper_and_the_agent(
    fake_hermes, body, consts, monkeypatch, tmp_path
):
    """`command` is resolved against the server's working folder once; the helper runs in the
    temporary folder and the agent in `agent_cwd`, where the same relative path names nothing"""
    script = fake_hermes(body.answers("found at load"))
    elsewhere = tmp_path / "agent-folder"
    elsewhere.mkdir()
    monkeypatch.chdir(tmp_path)
    config = {"command": f"{script.parent.name}/{script.name}", "agent": True}
    config["agent_cwd"] = str(elsewhere)
    plugin = load_plugin(consts.FOLDER, config=config, data_dir=tmp_path / "data")
    ctx = FakeContext.for_plugin(consts.FOLDER, config=config, data_dir=tmp_path / "data")
    helper, agent = (plugin.providers[slot](ctx) for slot in ("helper", "agent"))
    monkeypatch.chdir(elsewhere)
    assert agent.bin == str(script)
    assert run(helper.ask(consts.PROMPT, 10)) == "found at load"
    (job,) = ctx.agent_jobs("ask opus to check the disk")
    assert run(agent.run(job)) == {"answer": "found at load"}


@pytest.mark.parametrize(
    "provider, phrase",
    [("", "a hosted model in the cloud"), ("examplecloud", "a hosted model from examplecloud")],
)
def test_the_hand_off_fact_names_the_provider_setting(
    fake_hermes, body, consts, tmp_path, provider, phrase
):
    """no golden covers this plugin's fact, so it is pinned here: the provider is the setting's,
    never a name in the code"""
    config = {"command": str(fake_hermes(body.answers("x"))), "agent": True, "provider": provider}
    plugin = load_plugin(consts.FOLDER, config=config, data_dir=tmp_path)
    ctx = FakeContext.for_plugin(consts.FOLDER, config=config, data_dir=tmp_path)
    agent = plugin.providers["agent"](ctx)
    assert agent.fact == (
        "You can ask Claude, an AI agent that works on the user's computer but thinks with "
        f"{phrase}, questions or hand it tasks. "
        "The user may also call it Hermes, Hermes Agent or the agent."
    )


def test_helper_false_leaves_the_slot_free_and_the_plugin_on(fake_hermes, body, consts):
    config = {"command": str(fake_hermes(body.answers("x"))), "helper": False}
    plugin = load_plugin(consts.FOLDER, config=config)  # loaded: the plugin is on
    ctx = FakeContext.for_plugin(consts.FOLDER, config=config)
    assert plugin.providers["helper"](ctx) is None


def test_the_helper_has_every_method_of_the_slot(helper, body):
    made = helper(body.answers("x"))
    for method in slots.methods("helper"):
        assert callable(getattr(made.provided, method))


def test_ask_returns_the_childs_text(helper, body, consts):
    made = helper(body.answers("A short summary."))
    assert run(made.ask(consts.PROMPT, 10)) == "A short summary."


def test_ask_reads_the_last_text_event_when_the_result_has_no_text(helper, consts):
    script = (
        "print(json.dumps({'type': 'text', 'text': 'first'}))\n"
        "print('not json')\n"
        "print(json.dumps({'type': 'text', 'text': 'second'}))\n"
        "print(json.dumps({'type': 'result', 'exit_code': 0}))"
    )
    assert run(helper(script).ask(consts.PROMPT, 10)) == "second"


def test_ask_gives_none_when_the_child_exits_with_one(helper, body, consts):
    assert run(helper(body.exit_one).ask(consts.PROMPT, 10)) is None


def test_ask_gives_none_when_the_result_says_it_failed(helper, consts):
    script = "print(json.dumps({'type': 'result', 'exit_code': 2, 'text': 'partial'}))"
    assert run(helper(script).ask(consts.PROMPT, 10)) is None


def test_ask_gives_none_for_empty_output(helper, body, consts):
    assert run(helper(body.empty).ask(consts.PROMPT, 10)) is None
    assert run(helper(body.nothing).ask(consts.PROMPT, 10)) is None


def test_a_child_that_sleeps_past_the_limit_gives_none_in_time_and_its_group_is_gone(
    helper, body, consts
):
    made = helper(body.hangs)
    started = time.monotonic()
    assert run(made.ask(consts.PROMPT, 1.5)) is None
    assert time.monotonic() - started < 1.5 + KILL_SLACK_S
    # The grandchild shares the group and holds stdout: a plain kill spares it.
    record = made.record()
    assert gone(record["grandchild"]) and gone(record["pid"])


def test_cancelling_the_ask_ends_it_at_once_and_removes_the_childs_group(helper, body, consts):
    made = helper(body.hangs)
    took = []

    async def go():
        task = asyncio.ensure_future(made.ask(consts.PROMPT, 30))
        await asyncio.sleep(1.5)
        started = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        took.append(time.monotonic() - started)

    run(go())
    assert took[0] < KILL_SLACK_S
    record = made.record()
    assert gone(record["grandchild"]) and gone(record["pid"])


@pytest.mark.parametrize("kid", ["holds-stdout", "holds-stderr", "ignores-sigterm", "nothing"])
def test_an_ask_that_was_answered_ends_promptly_with_the_childs_whole_group_gone(
    helper, body, consts, kid
):
    """the helper's run ends as the hand-off's does (launch.run_job)"""
    answered = json.dumps({"type": "result", "exit_code": 0, "text": "A summary."}) + "\n"
    made = helper(body.leaves(kid, answered))
    limit_s = 8.0
    started = time.monotonic()
    assert run(made.ask(consts.PROMPT, limit_s)) == "A summary."
    assert time.monotonic() - started < limit_s - 2
    record = made.record()
    assert all(gone(record[key], within_s=3.0) for key in ("pid", "kid") if key in record)


def test_a_descendant_outside_the_group_that_holds_the_pipes_cannot_hold_ask_past_its_bound(
    helper, body, consts
):
    made = helper(body.escapes)
    started = time.monotonic()
    try:
        assert run(made.ask(consts.PROMPT, 1.0)) is None
        assert time.monotonic() - started < 1.0 + ESCAPE_SLACK_S
    finally:
        end(made.record()["escaper"])


def open_pipes():
    """pipe descriptors only: a file another thread opens or closes meanwhile does not count"""
    count = 0
    for entry in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):  # the listing's own descriptor, or one closed since
            count += os.readlink(f"/proc/self/fd/{entry}").startswith("pipe:")
    return count


def test_the_pipe_count_counts_pipes_and_nothing_else(tmp_path):
    before = open_pipes()
    with open(tmp_path / "f", "w"):
        assert open_pipes() == before
    read, write = os.pipe()
    try:
        assert open_pipes() == before + 2
    finally:
        os.close(read)
        os.close(write)
    assert open_pipes() == before


def test_a_child_that_ended_while_a_descendant_holds_its_pipes_leaves_no_pipe_open(
    helper, body, consts
):
    made = helper(body.escapes_and_ends)
    before = open_pipes()
    try:
        assert run(made.ask(consts.PROMPT, 1.0)) is None
        assert open_pipes() == before
    finally:
        end(made.record()["escaper"])


def test_a_descendant_outside_the_group_cannot_hold_a_cancel(helper, body, consts):
    made = helper(body.escapes)
    took = []

    async def go():
        task = asyncio.ensure_future(made.ask(consts.PROMPT, 30))
        await asyncio.sleep(1.5)
        started = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        took.append(time.monotonic() - started)

    try:
        run(go())
        assert took[0] < ESCAPE_SLACK_S
    finally:
        end(made.record()["escaper"])


def test_the_prompt_reaches_stdin_and_never_the_argv(helper, body, consts):
    made = helper(body.answers("ok"))
    run(made.ask(consts.PROMPT, 10))
    record = made.record()
    assert record["stdin"] == consts.PROMPT
    assert not any("tea" in argument or "Summarise" in argument for argument in record["argv"])


def test_the_argument_list_is_one_headless_turn_with_the_settings(helper, body, consts):
    made = helper(body.answers("ok"), helper_model="model-a", provider="provider-b")
    run(made.ask(consts.PROMPT, 10))
    argv = made.record()["argv"]
    assert argv[0] == "chat"

    def after(flag):
        return argv[argv.index(flag) + 1]

    assert after("--query-file") == "-"
    assert after("--max-turns") == "1"
    assert after("--format") == "stream-json"
    assert after("-m") == "model-a" and after("--provider") == "provider-b"
    assert "--ignore-rules" in argv


def test_an_empty_provider_leaves_the_flag_out(helper, body, consts):
    made = helper(body.answers("ok"), provider="")
    run(made.ask(consts.PROMPT, 10))
    assert "--provider" not in made.record()["argv"]


def test_the_child_runs_at_the_lowest_priority(helper, consts):
    # `nice -n 19` adds 19 to the parent's value (a parent at -4 gives 15) and stops at 19, so
    # the expected value comes from this process; without the call the child would keep ours.
    if os.nice(0) >= 19:
        pytest.skip("this process already runs at the lowest priority: nothing to tell apart")
    script = "print(json.dumps({'type': 'result', 'exit_code': 0, 'text': str(os.nice(0))}))"
    assert run(helper(script).ask(consts.PROMPT, 10)) == str(min(19, os.nice(0) + 19))


def test_the_child_has_no_plugin_setting_and_no_manifest_secret(helper, body, consts, monkeypatch):
    # HA_TOKEN is named by the Home Assistant manifest that ships in this repository.
    for name, value in {
        "HA_TOKEN": "invented",
        "NOVA_PLUGIN_HERMES_PROVIDER": "elsewhere",
        "HERMES_SESSION_ID": "parent",
        "AI_AGENT": "1",
        "HOME_ADDRESS": "an address",
        "KEEP_ME": "yes",
    }.items():
        monkeypatch.setenv(name, value)
    made = helper(body.answers("ok"))
    run(made.ask(consts.PROMPT, 10))
    env = made.record()["env"]
    assert env["KEEP_ME"] == "yes" and "PATH" in env
    for gone in (
        "HA_TOKEN",
        "NOVA_PLUGIN_HERMES_PROVIDER",
        "HERMES_SESSION_ID",
        "AI_AGENT",
        "HOME_ADDRESS",
    ):
        assert gone not in env


def test_a_command_that_is_not_found_raises_slot_unavailable_without_naming_it(
    helper, body, consts
):
    made = helper(body.answers("ok"))
    ctx = FakeContext.for_plugin(consts.FOLDER, config={"command": ODD_NAME})
    absent = made.plugin.providers["helper"](ctx)
    with pytest.raises(SlotUnavailable) as error:
        run(absent.ask(consts.PROMPT, 5))
    assert ODD_NAME not in str(error.value)


def test_a_process_that_cannot_start_raises_slot_unavailable(helper, body, consts, monkeypatch):
    made = helper(body.answers("ok"))

    def cannot_start(*args, **kwargs):
        raise PermissionError(13, "denied for /private/place")

    # the program is started by runs.start_child, which raises what Popen raises
    monkeypatch.setattr(subprocess.Popen, "__init__", cannot_start)
    with pytest.raises(SlotUnavailable) as error:
        run(made.ask(consts.PROMPT, 5))
    assert "/private/place" not in str(error.value)


@pytest.mark.parametrize("slot", ["agent", "frontier"])
def test_runner_returns_the_whole_answer_and_the_registry_cuts_once(
    fake_hermes, body, consts, tmp_path, monkeypatch, slot
):
    """neither runner keeps a cut of its own: the registry's is the one the model gets"""
    monkeypatch.setenv("HOME", str(tmp_path))  # the frontier starts its child in ~
    config = {"command": str(fake_hermes(body.answers("d" * 2000))), slot: True}
    plugin = load_plugin(consts.FOLDER, config=config, data_dir=tmp_path / "data")
    ctx = FakeContext.for_plugin(consts.FOLDER, config=config, data_dir=tmp_path / "data")
    provided = plugin.providers[slot](ctx)
    if slot == "agent":
        (job,) = ctx.agent_jobs("check the disk")
        result = run(provided.run(job))
    else:
        asked = {"question": "is a pension worth it", "context": "", "depth": "standard"}
        asked |= {"conversation": "", "prompt": "Question: is a pension worth it"}
        asked |= {"session_id": "session-7", "label": "is a pension worth it", "task_id": "f1"}
        result = run(provided.ask(FrontierJob(**asked, show=lambda _: None)))
    assert result == {"answer": "d" * 2000}
    assert given_to_model(result) == {"answer": "d" * 1500}


# A task only the asker may see: none of its words may reach the plugin's log.
ASKERS_OWN = "m7-sentinel the asker's own words 2d6c"


def handed_off(fake_hermes, body, consts, tmp_path, monkeypatch, asker_private):
    """one hand-off of ASKERS_OWN, answered: the record and the log's text"""
    monkeypatch.setenv("HOME", str(tmp_path))
    config = {"command": str(fake_hermes(body.answers("Done."))), "agent": True}
    data = tmp_path / "data"
    plugin = load_plugin(consts.FOLDER, config=config, data_dir=data)
    ctx = FakeContext.for_plugin(consts.FOLDER, config=config, data_dir=data)
    (job,) = ctx.agent_jobs(ASKERS_OWN, asker_private=asker_private)
    assert run(plugin.providers["agent"](ctx).run(job)) == {"answer": "Done."}
    text = (data / "claude_tasks.jsonl").read_text()
    (rec,) = [json.loads(x) for x in text.splitlines()]
    return rec, text


def test_private_asker_logs_only_the_length(fake_hermes, body, consts, tmp_path, monkeypatch):
    """a private asker's hand-off: the record has the task's length where the task was, and the
    log holds none of it"""
    rec, text = handed_off(fake_hermes, body, consts, tmp_path, monkeypatch, True)
    assert rec["task_chars"] == len(ASKERS_OWN)
    assert list(rec) == [
        "task_id",
        "asked_in",
        "task_chars",
        "resume",
        "t_start",
        "runner",
        "model",
        "rc",
        "session_id",
        "tokens",
        "ms",
        "stderr",
        "result",
        "elapsed_s",
    ]
    assert ASKERS_OWN not in text


def test_owner_asker_logs_the_text_as_before(fake_hermes, body, consts, tmp_path, monkeypatch):
    rec, _ = handed_off(fake_hermes, body, consts, tmp_path, monkeypatch, False)
    assert list(rec.items()) == [
        ("task_id", "c1"),
        ("asked_in", "session"),
        ("task", ASKERS_OWN),
        ("resume", None),
        ("t_start", rec["t_start"]),
        ("runner", "hermes"),
        ("model", "claude-haiku-5-5"),
        ("rc", 0),
        ("session_id", None),
        ("tokens", None),
        ("ms", None),
        ("stderr", ""),
        ("result", {"task_id": "c1", "answer": "Done."}),
        ("elapsed_s", rec["elapsed_s"]),
    ]


def test_an_empty_agent_cwd_is_a_folder_of_its_own_under_the_data_folder(
    fake_hermes, body, consts, tmp_path
):
    """empty: `<data>/work`, made when the agent is built and never the home folder; a path set
    is used as written"""
    command = str(fake_hermes(body.answers("x")))
    cwds = {}
    for name, extra in (("empty", {}), ("set", {"agent_cwd": str(tmp_path / "mine")})):
        config = {"command": command, "agent": True, **extra}
        plugin = load_plugin(consts.FOLDER, config=config, data_dir=tmp_path / "data")
        ctx = FakeContext.for_plugin(consts.FOLDER, config=config, data_dir=tmp_path / "data")
        cwds[name] = plugin.providers["agent"](ctx).cwd
    assert cwds["empty"] == str(tmp_path / "data" / "work") != os.path.expanduser("~")
    assert os.path.isdir(cwds["empty"])
    assert cwds["set"] == str(tmp_path / "mine")

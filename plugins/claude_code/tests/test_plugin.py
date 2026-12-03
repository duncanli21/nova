"""The claude_code plugin as core uses it: the agent it provides, what its child is given, how a
cancel ends the child, and the resume state `forget` drops. Every child is the fake `claude` of
conftest.py; the real one is never run."""

import asyncio
import dataclasses
import json
import os

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import core_secret_names, load_plugin

FACT = (
    "You can ask Claude, an AI agent that works on the user's computer but thinks with a hosted "
    "model in the cloud, questions or hand it tasks."
)


def golden_declaration(cli):
    """the claude_code declaration the model was trained on, as tools_full.json pins it"""
    golden = cli.FOLDER.parents[1] / "tests" / "golden" / "tools_full.json"
    declared = json.loads(golden.read_text(encoding="utf-8"))
    return next(d["function"] for d in declared if d["function"]["name"] == "claude_code")


def rendered(tool, spec):
    """the declaration core renders from this spec's shorthand (text arguments, `?` optional)"""
    names = {name: name.rstrip("?") for name in spec["args"]}
    properties = {
        bare: {"description": spec["arg_descriptions"][bare], "type": spec["args"][name]}
        for name, bare in names.items()
    }
    required = [bare for name, bare in names.items() if not name.endswith("?")]
    parameters = {"type": "object", "properties": properties, "required": required}
    return {"name": tool, "description": spec["description"], "parameters": parameters}


def test_the_agent_is_the_trained_claude_code_hand_off(agent, fake_claude, cli):
    fake_claude()
    provider = agent().provider
    assert provider.tool == "claude_code"
    assert rendered(provider.tool, provider.spec) == golden_declaration(cli)
    assert provider.fact == FACT


def test_it_loads_with_the_command_found_and_runs_that_one(agent, fake_claude, cli):
    fake = fake_claude()
    a = agent()
    asyncio.run(a.provider.run(a.jobs("check the disk")[0]))
    assert fake.ran(1)[0]["argv"][0] == str(fake.bin)


def test_it_is_skipped_without_the_command_and_the_reason_names_the_setting(
    tmp_path, home, cli, monkeypatch
):
    odd = "claude-" + "x" * 12
    monkeypatch.setenv("PATH", str(tmp_path))
    # the old fallback's place exists: the check must not look there
    (home / ".local" / "bin").mkdir(parents=True)
    fallback = home / ".local" / "bin" / "claude"
    fallback.write_text("#!/bin/sh\nexit 0\n")
    fallback.chmod(0o755)
    for config in ({}, {"command": odd}):
        with pytest.raises(PluginError) as error:
            load_plugin(cli.FOLDER, config=config, data_dir=tmp_path / "data")
        reason = str(error.value)
        assert "the executable named by the `command` setting was not found" in reason
        assert odd not in reason and str(tmp_path) not in reason


def test_a_full_path_in_command_is_the_program_run(agent, fake_claude, cli, monkeypatch):
    fake = fake_claude()
    monkeypatch.setenv("PATH", "")
    a = agent(command=str(fake.bin))
    asyncio.run(a.provider.run(a.jobs("check the disk")[0]))
    assert fake.ran(1)[0]["argv"][0] == str(fake.bin)


def test_a_relative_command_runs_the_program_the_check_found_not_one_in_the_cwd_setting(
    agent, fake_claude, cli, monkeypatch, tmp_path
):
    """the check resolves `command` against the server's working folder; the child starts in the
    `cwd` setting, where the same relative path names another program"""
    found = fake_claude()
    elsewhere = tmp_path / "agent"
    elsewhere.mkdir()
    other = cli.Fake(elsewhere / found.folder.name, [], ())
    monkeypatch.chdir(tmp_path)
    a = agent(command=f"{found.folder.name}/claude", cwd=str(elsewhere))
    asyncio.run(a.provider.run(a.jobs("check the disk")[0]))
    assert other.runs() == []
    assert found.ran(1)[0]["argv"][0] == str(found.bin)


def test_the_limit_is_the_limit_s_setting(agent, fake_claude):
    fake_claude()
    assert agent().provider.limit_s == 900.0
    assert agent(limit_s=120.0).provider.limit_s == 120.0


def test_no_core_secret_claude_variable_or_api_key_reaches_the_child(
    agent, fake_claude, cli, monkeypatch
):
    kept_out = [*core_secret_names(), "CLAUDECODE", "ANTHROPIC_API_KEY", "AI_AGENT"]
    for name in kept_out:
        monkeypatch.setenv(name, "marker")
    monkeypatch.setenv("NOVA_TEST_HARMLESS", "yes")
    fake = fake_claude()
    a = agent()
    asyncio.run(a.provider.run(a.jobs("check the disk")[0]))
    (r,) = fake.ran(1)
    assert "NOVA_TEST_HARMLESS" in r["env"]
    assert [name for name in kept_out if name in r["env"]] == []  # names only, never a value


# Every ANTHROPIC_* name Claude Code reads or might: one set in Nova's environment would point
# the child at another endpoint or account. A made-up name stands for the ones to come.
ANTHROPIC_NAMES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "ANTHROPIC_BEDROCK_BASE_URL",
    "ANTHROPIC_VERTEX_PROJECT_ID",
    "ANTHROPIC_NOVA_TEST_UNKNOWN",
)


def test_no_anthropic_variable_reaches_the_child(agent, fake_claude, cli, monkeypatch):
    for name in ANTHROPIC_NAMES:
        monkeypatch.setenv(name, "marker")
    fake = fake_claude()
    a = agent()
    asyncio.run(a.provider.run(a.jobs("check the disk")[0]))
    (r,) = fake.ran(1)
    assert [name for name in ANTHROPIC_NAMES if name in r["env"]] == []  # names only


def test_the_log_record_says_which_session_asked_and_holds_no_key(
    agent, fake_claude, cli, monkeypatch
):
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "access-key-marker")
    fake = fake_claude()
    a = agent()
    asyncio.run(a.provider.run(a.jobs("check the disk")[0]))
    fakes_own = {fake.folder / "runs.jsonl"}
    (written,) = [p for p in a.data.parent.rglob("*.jsonl") if p not in fakes_own]
    assert written == a.data / "claude_tasks.jsonl"  # in the plugin's data folder, nowhere else
    text = written.read_text()
    (rec,) = [json.loads(line) for line in text.splitlines()]
    assert list(rec)[:3] == ["task_id", "asked_in", "task"]
    assert rec["asked_in"] == "session-7"
    assert "access-key-marker" not in text


def test_the_cwd_setting_is_where_the_agent_works(agent, fake_claude, tmp_path):
    fake = fake_claude()
    work = tmp_path / "work"
    work.mkdir()
    for config in ({"cwd": str(work)}, {}):
        a = agent(**config)
        asyncio.run(a.provider.run(a.jobs("check the disk")[0]))
    there, own = fake.ran(2)
    assert there["cwd"] == str(work)
    # empty: a folder of its own under the plugin's data folder, never the home folder
    assert own["cwd"] == str(a.data / "work") != os.path.expanduser("~")
    assert os.path.isdir(own["cwd"])


def test_a_cancel_kills_the_childs_process_group(agent, fake_claude, cli):
    fake = fake_claude(cli.run(stdout=cli.answer("late"), hold=True))
    a = agent()

    async def go():
        task = asyncio.ensure_future(a.provider.run(a.jobs("check the disk")[0]))
        deadline = asyncio.get_running_loop().time() + 10
        while not fake.runs() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        (r,) = fake.ran(1)
        return r, await cli.gone(r["pid"], r["kid"])

    r, killed = asyncio.run(go())
    assert killed
    assert fake.terminated(r["pid"])  # SIGTERM to the group, not SIGKILL


def test_forget_drops_the_resume_state_of_the_key_and_its_conversations_only(
    agent, fake_claude, cli
):
    fake = fake_claude(cli.run(stdout=cli.answer("Done.", session_id="s-1")))
    a = agent()
    (job,) = a.jobs("check the disk")
    keys = ("live-1#0", "live-1#1", "live-11#0", "live-2#0")

    def asked(key):
        return dataclasses.replace(job, session_key=key.split("#")[0], conversation_key=key)

    def resumed(forgotten):
        """which conversations resume after forget(forgotten), each having had one run"""
        for key in keys:
            asyncio.run(a.provider.run(asked(key)))
        a.provider.forget(forgotten)
        before = len(fake.runs())
        for key in keys:
            asyncio.run(a.provider.run(asked(key)))
        return [
            key
            for key, r in zip(keys, fake.runs()[before:], strict=True)
            if "--resume" in r["argv"]
        ]

    assert resumed("live-1#0") == ["live-1#1", "live-11#0", "live-2#0"]  # reset_chat
    assert resumed("live-1") == ["live-11#0", "live-2#0"]  # the session closed


def test_the_resume_state_keeps_the_newest_64_conversations(agent, fake_claude, cli):
    fake = fake_claude(cli.run(stdout=cli.answer("Done.", session_id="s-1")))
    a = agent()
    (job,) = a.jobs("check the disk")

    def ask(n):
        key = f"live-{n}#0"
        asyncio.run(a.provider.run(dataclasses.replace(job, conversation_key=key)))
        return "--resume" in fake.runs()[-1]["argv"]

    assert [ask(n) for n in range(65)] == [False] * 65
    # the 65th pushed out the oldest: the second still resumes, the first starts afresh
    assert [ask(1), ask(0)] == [True, False]

"""The launcher the helper uses, and that the `agent` slot will reuse: its pieces stay general."""

import asyncio
import sys

import pytest


@pytest.fixture
def launch(helper, body):
    helper(body.answers("x"))  # loading the plugin imports its files as nova_plugins.hermes.*
    return sys.modules["nova_plugins.hermes.launch"]


def hidden():
    """a hidden session's profile (sessions.py), once the plugin is loaded"""
    return sys.modules["nova_plugins.hermes.sessions"].HIDDEN


def test_argv_takes_every_part_of_the_command_as_a_parameter(launch):
    argv = launch.argv(
        "/opt/bin/hermes",
        session=hidden(),
        toolsets="web,todo",
        max_turns=7,
        model="m",
        provider="p",
        query_file="/tmp/q.txt",
        extra=["--ignore-rules", "--x"],
    )
    assert argv[:2] == ["/opt/bin/hermes", "chat"]
    assert argv[argv.index("--query-file") + 1] == "/tmp/q.txt"
    assert argv[argv.index("-t") + 1] == "web,todo"
    assert argv[argv.index("--max-turns") + 1] == "7"
    assert argv[argv.index("-m") + 1] == "m" and argv[argv.index("--provider") + 1] == "p"
    assert argv[-2:] == ["--ignore-rules", "--x"]


def test_argv_leaves_out_what_is_not_given(launch):
    argv = launch.argv("hermes", session=hidden(), toolsets="todo", max_turns=1)
    assert "-m" not in argv and "--provider" not in argv
    assert argv[argv.index("--query-file") + 1] == "-"


def test_the_launch_defaults_name_no_helper_shape(launch):
    # one turn, the todo toolset and --ignore-rules are the helper's choice, not the launcher's
    argv = launch.argv("hermes", session=hidden(), toolsets="web", max_turns=30)
    assert "--ignore-rules" not in argv and "todo" not in argv


def test_parse_stream_takes_the_first_result_and_every_text_before_it(launch):
    out = "\n".join(
        [
            "banner",
            '{"type": "text", "text": "a"}',
            "{broken",
            '{"type": "result", "exit_code": 0, "text": "r1"}',
            "[1, 2]",
            '{"type": "text", "text": "b"}',
            '{"type": "result", "exit_code": 3}',
        ]
    )
    result, texts = launch.parse_stream(out)
    assert result == {"type": "result", "exit_code": 0, "text": "r1"} and texts == ["a"]


def test_the_drop_lists_are_hermes_own_variables(launch):
    assert "HERMES_SESSION_" in launch.ENV_DROP and "AI_AGENT" in launch.ENV_DROP_KEYS


def test_a_session_run_returns_the_text_and_none_on_failure(launch, fake_hermes, body):
    def turn(script):
        def args(session):
            return launch.argv(script, session=session, toolsets="todo", max_turns=1)

        places = {"env": {}, "cwd": None, "found": [].append}
        run = launch.run_session("helper", hidden(), args, "p", 10, **places)
        return asyncio.run(run).text

    assert turn(str(fake_hermes(body.answers("hi")))) == "hi"
    assert turn(str(fake_hermes(body.exit_one))) is None

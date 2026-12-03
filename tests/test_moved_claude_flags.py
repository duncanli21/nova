"""The server's old Claude Code flags and the old --claude switch since the hand-off became a
plugin (claude_code, or hermes with agent = true): each is still accepted, does nothing, and the
start-up notice names the plugin setting that replaced it."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
from handoff_fakes import server_args  # noqa: E402
from speakrail import plugins  # noqa: E402
from speakrail.harness import server  # noqa: E402

FLAGS = {
    "--claude-model": "[plugins.claude_code] model",
    "--claude-mode": "[plugins.claude_code] permission_mode",
    # the flag set the folder of either runner, Claude Code's and the old path's Hermes
    "--claude-cwd": "[plugins.claude_code] cwd, or [plugins.hermes] agent_cwd",
}
SWITCH_NOW = "[plugins.claude_code] enabled = true, or [plugins.hermes] agent = true"
VALUE = "flag-value-marker"


def flag_lines(lines):
    return [line for line in lines if "--claude" in line]


@pytest.mark.parametrize("flag", list(FLAGS))
def test_each_old_flag_alone_is_accepted_ignored_and_named_with_its_setting(flag, monkeypatch):
    server_args(monkeypatch, flag, VALUE)
    (line,) = flag_lines(server.startup_notices())
    assert f"{flag} (now {FLAGS[flag]})" in line
    assert [other for other in FLAGS if other != flag and f"{other} (now" in line] == []
    assert VALUE not in line
    micro = server.micro_cfg({}, SimpleNamespace(silence_ms=1000))
    assert VALUE not in repr(micro)  # it reaches no session


def test_the_old_flags_together_are_named_in_one_line(monkeypatch):
    server_args(monkeypatch, *[part for flag in FLAGS for part in (flag, VALUE)])
    (line,) = flag_lines(server.startup_notices())
    assert all(f"{flag} (now {setting})" in line for flag, setting in FLAGS.items())
    assert VALUE not in line


def test_no_old_flag_no_notice_of_one(monkeypatch):
    server_args(monkeypatch)
    assert flag_lines(server.startup_notices()) == []


def test_the_old_claude_switch_is_accepted_ignored_and_named_with_the_settings_that_replace_it(
    monkeypatch,
):
    """before Task 10 --claude offered core's own hand-off; now it gives a session nothing"""
    server_args(monkeypatch, "--claude")
    (line,) = flag_lines(server.startup_notices())
    assert f"--claude (now {SWITCH_NOW})" in line
    micro = server.micro_cfg({}, SimpleNamespace(silence_ms=1000))
    assert not hasattr(micro, "claude")


def test_the_old_claude_switch_is_not_named_once_a_plugin_fills_the_agent_slot(monkeypatch):
    """the owner has done what the notice would ask; the other old flags are still named"""
    server_args(monkeypatch, "--claude", "--claude-model", VALUE)
    registry = plugins.Registry()
    registry.built_slots["agent"] = object()
    plugins.activate(registry)
    try:
        (line,) = flag_lines(server.startup_notices())
    finally:
        plugins.activate(plugins.Registry())
    assert "--claude (now" not in line
    assert f"--claude-model (now {FLAGS['--claude-model']})" in line


def test_the_old_claude_switch_is_named_while_the_agent_slot_is_empty(monkeypatch):
    server_args(monkeypatch, "--claude")
    registry = plugins.Registry()
    registry.built_slots["helper"] = object()  # another slot filled changes nothing
    plugins.activate(registry)
    try:
        (line,) = flag_lines(server.startup_notices())
    finally:
        plugins.activate(plugins.Registry())
    assert f"--claude (now {SWITCH_NOW})" in line

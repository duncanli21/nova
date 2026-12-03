"""The system_check plugin as core sees it: its one tool, its settings, the Linux-only check, the
name in its description, its time limit, and a `nova` check that never shows a path."""

import asyncio
import sys
import tomllib
from pathlib import Path

import pytest
from speakrail.plugin_api import PluginError
from speakrail.plugin_api.testing import (
    DEFAULT_ASSISTANT_NAME,
    FakeContext,
    call_tool,
    load_plugin,
)

FOLDER = Path(__file__).resolve().parent.parent
SECRET_PATH = "/home/someone/private/srctl.sh"


def checks():
    return sys.modules["nova_plugins.system_check.checks"]


def test_one_tool_with_a_limit_over_the_update_checks_own():
    plugin = load_plugin(FOLDER)
    (tool,) = plugin.tools.values()
    module = sys.modules["nova_plugins.system_check"]
    assert tool.name == "system_check" and not tool.stateful
    assert checks().UPDATES_TIMEOUT_S == 20
    assert tool.timeout_s == checks().UPDATES_TIMEOUT_S + module.CALL_MARGIN_S > 20


def test_the_contacts_name_every_outside_host_the_checks_reach():
    contacts = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["contacts"]
    assert "1.1.1.1" in contacts  # the network check's ping
    assert "your pacman mirrors (checkupdates)" in contacts  # what the update check runs


def test_the_description_names_the_assistant_where_the_old_code_did():
    plugin = load_plugin(FOLDER)
    description = plugin.tools["system_check"].spec["description"]
    assert f"nova: {DEFAULT_ASSISTANT_NAME}'s own health (speech engines" in description
    assert "{name}" in checks().CHECK_SPEC["description"]


def test_settings_default_to_no_sessions_dir_and_no_status_command():
    ctx = FakeContext.for_plugin(FOLDER)
    assert dict(ctx.config) == {"sessions_dir": "", "status_command": []}


def test_off_linux_the_plugin_is_skipped_with_a_reason(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(PluginError, match="Linux only"):
        load_plugin(FOLDER)


@pytest.mark.parametrize("command", [[SECRET_PATH, ""], [SECRET_PATH, 5]])
def test_a_status_command_that_is_not_words_is_refused_without_its_value(command):
    with pytest.raises(PluginError) as caught:
        load_plugin(FOLDER, config={"status_command": command})
    assert "status_command" in str(caught.value)
    assert SECRET_PATH not in str(caught.value)


def _nova(monkeypatch, run, **config):
    plugin = load_plugin(FOLDER, config=config)
    monkeypatch.setattr(checks(), "_run", run)
    ctx = FakeContext.for_plugin(FOLDER, config=config)
    return asyncio.run(call_tool(plugin, "system_check", ctx, check="nova"))


def test_without_a_status_command_the_engines_part_is_left_out(monkeypatch):
    ran = []

    async def run(*argv, **kw):
        ran.append(argv)
        return 0, "running"

    r = _nova(monkeypatch, run)
    assert ran == [] and not any(k.startswith("engine") for k in r)


def test_the_status_command_is_run_as_given(monkeypatch):
    ran = []

    async def run(*argv, **kw):
        ran.append(argv)
        return 0, "running  all\nidle   tts"

    r = _nova(monkeypatch, run, status_command=["status-tool", "status"])
    assert ran == [("status-tool", "status")]
    assert r["engines_up"] is True and r["engine_status"] == ["running all", "idle tts"]


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(2, "No such file or directory", SECRET_PATH),
        TimeoutError(f"{SECRET_PATH} timed out after 8s"),
    ],
)
def test_the_nova_check_never_returns_a_path(monkeypatch, tmp_path, error):
    async def run(*argv, **kw):
        raise error

    r = _nova(monkeypatch, run, status_command=[SECRET_PATH, "status"], sessions_dir=str(tmp_path))
    assert r["engines_error"] == type(error).__name__
    assert SECRET_PATH not in repr(r) and str(tmp_path) not in repr(r)


async def _fails(*argv, **kw):
    raise OSError(f"cannot start {SECRET_PATH}")


def _check(monkeypatch, check):
    """`check` run with every command and the disk check failing, the error naming a private path"""
    plugin = load_plugin(FOLDER)
    monkeypatch.setattr(checks(), "_run", _fails)
    monkeypatch.setitem(checks()._CHECK_FN, "disk", _fails)
    ctx = FakeContext.for_plugin(FOLDER)
    return asyncio.run(call_tool(plugin, "system_check", ctx, check=check))


def test_a_ping_that_cannot_run_gives_the_error_type_only(monkeypatch):
    r = _check(monkeypatch, "network")
    assert r == {"check": "network", "internet_up": False, "ping_error": "OSError"}


def test_a_check_that_fails_gives_the_error_type_only(monkeypatch):
    assert _check(monkeypatch, "disk") == {"check": "disk", "error": "OSError"}


def test_a_real_missing_status_command_shows_no_path(tmp_path):
    missing = str(tmp_path / "no-such-srctl")
    plugin = load_plugin(FOLDER)
    ctx = FakeContext.for_plugin(FOLDER, config={"status_command": [missing, "status"]})
    r = asyncio.run(call_tool(plugin, "system_check", ctx, check="nova"))
    assert r["engines_error"] == "FileNotFoundError" and missing not in repr(r)

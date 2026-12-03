"""`@plugin.command` and `python -m speakrail plugin run <plugin> <command>`."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from speakrail import cli, config, plugins
from speakrail.harness.core_tools import CORE_TOOL_NAMES
from speakrail.plugin_api import Command, CommandContext, Home, Plugin, PluginError
from speakrail.plugin_api.testing import FakeCommandContext

SRC = Path(__file__).resolve().parent.parent / "nova_core" / "src"
# A setting's value: no message may contain it.
MARK = "zq-private-value-77"

# What a command is given of the app context: only what makes sense outside a server.
COMMAND_CONTEXT_MEMBERS = {
    "name",
    "config",
    "data_dir",
    "home",
    "log",
    "assistant_name",
    "core",
    "secret",
    "slot",
}


def protocol_members(protocol) -> set[str]:
    declared = {n for n in vars(protocol) if not n.startswith("_")}
    return declared | set(protocol.__annotations__)


def test_command_registers_a_sync_function_with_its_help():
    plugin = Plugin()

    @plugin.command("needs_restart", help="say whether a restart is due")
    def needs_restart(ctx, args):
        return 0

    assert plugin.commands == {
        "needs_restart": Command("needs_restart", "say whether a restart is due", needs_restart)
    }


@pytest.mark.parametrize("name", ["needs-restart", "Needs", "1st", "", "a" * 65, 3])
def test_command_name_must_match_the_tool_pattern(name):
    plugin = Plugin()
    with pytest.raises(PluginError, match="command"):
        plugin.command(name)


def test_async_command_refused():
    plugin = Plugin()
    with pytest.raises(PluginError, match="must be a sync function"):

        @plugin.command("idle")
        async def idle(ctx, args):
            return 0

    assert plugin.commands == {}


def test_command_registered_twice_refused():
    plugin = Plugin()
    plugin.command("idle")(lambda ctx, args: 0)
    with pytest.raises(PluginError, match="registered twice"):
        plugin.command("idle")(lambda ctx, args: 1)


def test_command_must_take_the_context_and_the_args():
    plugin = Plugin()
    with pytest.raises(PluginError, match="2 positional"):
        plugin.command("idle")(lambda ctx: 0)


def test_fake_command_context_satisfies_the_protocol(tmp_path):
    assert protocol_members(CommandContext) == COMMAND_CONTEXT_MEMBERS
    ctx = FakeCommandContext(
        config={"limit": 3},
        data_dir=tmp_path,
        secrets={"API_KEY": "k"},
        slots={"notify": "the notifier", "agent": "never"},
    )
    for member in COMMAND_CONTEXT_MEMBERS:
        assert hasattr(ctx, member), member
    assert (ctx.name, dict(ctx.config), ctx.data_dir) == ("test", {"limit": 3}, tmp_path)
    assert ctx.assistant_name == "Assistant"
    assert isinstance(ctx.home, Home)
    assert ctx.log.name == "nova_plugins.test"
    assert (ctx.secret("API_KEY"), ctx.secret("OTHER")) == ("k", "")
    assert (ctx.slot("notify"), ctx.slot("lists")) == ("the notifier", None)
    assert ctx.slot("agent") is None
    for absent in ("spawn", "say_later", "tasks", "session_id"):
        assert not hasattr(ctx, absent), absent


def test_fake_command_context_without_a_data_dir_says_so():
    with pytest.raises(RuntimeError, match="data_dir"):
        _ = FakeCommandContext().data_dir


TASKY_TOML = """\
name = "tasky"
description = "Has commands."
version = "0.1.0"
contacts = []
hosted_model = false
secrets = ["TASKY_KEY"]
python_requires = []

[config]
code = 0
token = ""
"""

TASKY_CODE = """\
from pathlib import Path

from speakrail.plugin_api import Plugin

plugin = Plugin()
SEEN = []
# One mark per run of this module's code.
with open(Path(__file__).with_name("imports.log"), "a") as marks:
    marks.write("x")


@plugin.check
def never_ready(ctx):
    return "not set up yet"


@plugin.command("echo", help="print the words it is given")
def echo(ctx, args):
    SEEN.append(ctx)
    print(f"{ctx.name} got {args}")
    return ctx.config["code"]


@plugin.command("boom")
def boom(ctx, args):
    raise ValueError(ctx.config["token"])


@plugin.command("odd")
def odd(ctx, args):
    return {"none": None, "true": True, "text": "zq-private-value-77", "big": 256, "neg": -1}[
        args[0]
    ]


@plugin.command("late")
def late(ctx, args):
    found = ctx.slot("notify")
    from . import helper

    print(type(found).__name__, helper.WORD)
    return 0


@plugin.command("peek")
def peek(ctx, args):
    print(type(ctx.slot("notify")).__name__, ctx.slot("agent"), ctx.slot("frontier"))
    return 0
"""

PUSHER_TOML = TASKY_TOML.replace('"tasky"', '"pusher"').split("[config]")[0]

PUSHER_CODE = """\
from speakrail.plugin_api import Plugin

plugin = Plugin()


class Pusher:
    async def notify(self, http, text, *, title=""):
        return True


class Agent:
    tool = "helper_agent"
    spec = {"description": "Hand {name} a task.", "args": {"task": "string"}}
    fact = "{name} can hand tasks to an agent."
    limit_s = 900

    async def run(self, job):
        return {"answer": "done"}

    def forget(self, key):
        pass


@plugin.provides("notify")
def pusher(ctx):
    return Pusher()


@plugin.provides("agent")
def agent(ctx):
    return Agent()
"""


@pytest.fixture(autouse=True)
def clean_modules():
    yield
    for name in [n for n in sys.modules if n.split(".")[0] == plugins.NAMESPACE]:
        del sys.modules[name]


def make(root: Path, name: str, manifest: str, code: str) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "plugin.toml").write_text(manifest)
    (root / name / "plugin.py").write_text(code)


@pytest.fixture
def folders(tmp_path, monkeypatch, cfg):
    """`tasky` (with commands) and `pusher` (the `notify` and `agent` slots) in a plugin dir."""
    cfg(plugin_data_dir=str(tmp_path / "plugin_data"), assistant_name="Vega")
    root = tmp_path / "plugins"
    make(root, "tasky", TASKY_TOML, TASKY_CODE)
    make(root, "pusher", PUSHER_TOML, PUSHER_CODE)
    monkeypatch.setattr(config, "plugin_dirs", lambda: [root])
    return root


def settings(monkeypatch, tables: dict, variables: dict | None = None) -> None:
    monkeypatch.setattr(config, "plugin_settings", lambda: (None, tables, variables or {}))


def run(*words: str) -> int:
    return cli.main(["plugin", "run", *words])


def refused(capsys) -> str:
    """What `plugin run` said itself: on stderr, the command's own output owning stdout."""
    seen = capsys.readouterr()
    assert seen.out == ""
    return seen.err


def test_command_runs_with_its_args_and_exit_code(folders, monkeypatch, capsys):
    settings(monkeypatch, {"tasky": {"enabled": True, "code": 3}})
    assert run("tasky", "echo", "one", "--two", "-x") == 3
    assert capsys.readouterr().out == "tasky got ['one', '--two', '-x']\n"


def test_command_without_a_slot_loads_no_other_plugin(folders, monkeypatch, capsys):
    # Another plugin's load checks may contact a network host: only `ctx.slot()` loads it.
    settings(monkeypatch, {"tasky": {"enabled": True}, "pusher": {"enabled": True}})
    assert run("tasky", "echo") == 0
    assert capsys.readouterr().out == "tasky got []\n"
    assert "nova_plugins.pusher" not in sys.modules


def test_command_runs_as_a_user_runs_it(folders, tmp_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA_", "SPEAKRAIL_"))}
    env.update(
        HOME=str(tmp_path),
        NOVA_HOME=str(tmp_path / "nova-home"),
        SPEAKRAIL_PLUGIN_DIRS=str(folders),
        PYTHONPATH=str(SRC),
        NOVA_PLUGIN_TASKY_ENABLED="true",
        NOVA_PLUGIN_TASKY_CODE="4",
    )
    done = subprocess.run(
        [sys.executable, "-m", "speakrail", "plugin", "run", "tasky", "echo", "a"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert (done.returncode, done.stdout) == (4, "tasky got ['a']\n"), done.stderr


def test_unknown_plugin_refused_with_fixed_line_exit_2(folders, monkeypatch, capsys):
    settings(monkeypatch, {"ghost": {"enabled": True}})
    assert run("ghost", "echo") == 2
    assert refused(capsys) == "no such plugin: ghost\n"


def test_disabled_plugin_refused_with_fixed_line_exit_2(folders, monkeypatch, capsys):
    settings(monkeypatch, {"tasky": {"enabled": False, "token": MARK}})
    assert run("tasky", "echo") == 2
    assert refused(capsys) == "plugin tasky is not enabled\n"
    settings(monkeypatch, {})
    assert run("tasky", "echo") == 2
    assert refused(capsys) == "plugin tasky is not enabled\n"
    assert "nova_plugins.tasky" not in sys.modules


@pytest.mark.parametrize("broken", ["manifest", "variable"])
def test_a_disabled_plugin_is_refused_as_disabled_even_when_broken(
    folders, monkeypatch, capsys, broken
):
    variables = {}
    if broken == "manifest":
        (folders / "tasky" / "plugin.toml").write_text("name = 3\n")
    else:
        variables = {"NOVA_PLUGIN_TASKY_CODE": MARK}
    settings(monkeypatch, {"tasky": {"enabled": False}}, variables)
    assert run("tasky", "echo") == 2
    assert refused(capsys) == "plugin tasky is not enabled\n"


def test_unknown_command_refused_with_fixed_line_exit_2(folders, monkeypatch, capsys):
    settings(monkeypatch, {"tasky": {"enabled": True, "token": MARK}})
    assert run("tasky", "nope", MARK) == 2
    assert refused(capsys) == "plugin tasky has no command nope\n"


@pytest.mark.parametrize(
    "table, variables",
    [
        ({"enabled": True, "code": MARK}, {}),
        ({"enabled": True, "nope": MARK}, {}),
        ({"enabled": True}, {"NOVA_PLUGIN_TASKY_CODE": MARK}),
        ({"enabled": MARK}, {}),
    ],
)
def test_a_plugin_that_cannot_load_is_refused_without_the_value(
    folders, monkeypatch, capsys, caplog, table, variables
):
    settings(monkeypatch, {"tasky": table}, variables)
    assert run("tasky", "echo") == 2
    out = refused(capsys)
    assert out.startswith("plugin tasky could not load: ") and out.count("\n") == 1
    assert MARK not in out and MARK not in caplog.text


def test_an_import_failure_is_refused_by_its_type(folders, monkeypatch, capsys):
    (folders / "tasky" / "plugin.py").write_text(f"raise RuntimeError({MARK!r})\n")
    settings(monkeypatch, {"tasky": {"enabled": True}})
    assert run("tasky", "echo") == 2
    assert refused(capsys) == "plugin tasky could not load: import failed: RuntimeError\n"


def test_command_runs_although_a_check_would_fail(folders, monkeypatch, capsys):
    settings(monkeypatch, {"tasky": {"enabled": True}})
    registry = plugins.load_configured(CORE_TOOL_NAMES)
    assert {s.name: (s.state, s.reason) for s in registry.statuses}["tasky"] == (
        "skipped",
        "not set up yet",
    )
    assert run("tasky", "echo") == 0
    assert capsys.readouterr().out == "tasky got []\n"


def test_command_context_has_no_spawn_say_later_or_tasks(folders, monkeypatch, tmp_path):
    settings(monkeypatch, {"tasky": {"enabled": True, "code": 2}})
    monkeypatch.setattr(config, "secret", lambda name: f"value of {name}")
    assert run("tasky", "echo") == 2
    (ctx,) = sys.modules["nova_plugins.tasky"].SEEN
    for member in COMMAND_CONTEXT_MEMBERS:
        assert hasattr(ctx, member), member
    for absent in ("spawn", "say_later", "tasks", "session_id", "http", "state", "transcript"):
        assert not hasattr(ctx, absent), absent
    assert (ctx.name, dict(ctx.config)) == ("tasky", {"code": 2, "token": ""})
    assert ctx.assistant_name == "Vega"
    assert ctx.data_dir == tmp_path / "plugin_data" / "tasky" and ctx.data_dir.is_dir()
    assert isinstance(ctx.home, Home)
    assert ctx.log.name == "nova_plugins.tasky"
    assert (ctx.secret("TASKY_KEY"), ctx.secret("OTHER_KEY")) == ("value of TASKY_KEY", "")


def test_command_slot_reaches_another_plugins_notify_and_never_the_agent(
    folders, monkeypatch, capsys
):
    settings(monkeypatch, {"tasky": {"enabled": True}, "pusher": {"enabled": True}})
    assert set(plugins.load_configured(CORE_TOOL_NAMES).built_slots) == {"notify", "agent"}
    assert run("tasky", "peek") == 0
    assert capsys.readouterr().out == "Pusher None None\n"


def test_plugin_list_names_the_commands_of_a_plugin_its_check_skipped(folders, monkeypatch, capsys):
    make(folders, "broken", PUSHER_TOML.replace('"pusher"', '"broken"'), "raise RuntimeError\n")
    tables = {"tasky": {"enabled": True}, "broken": {"enabled": True}}
    settings(monkeypatch, tables)
    assert cli.main(["plugin", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    end = next(i for i, line in enumerate(lines) if " tools declared, " in line)
    rows = {line.split()[0]: line.split()[1] for line in lines[1:end]}
    assert rows == {"tasky": "skipped", "broken": "skipped", "pusher": "off"}
    # `plugin run tasky <command>` runs although the check refuses it (it needs its setup).
    assert lines[end + 1 :] == ["tasky commands: echo, boom, odd, late, peek"]


def test_command_slot_runs_the_commands_plugin_code_once(folders, monkeypatch, capsys):
    settings(monkeypatch, {"tasky": {"enabled": True}, "pusher": {"enabled": True}})
    assert run("tasky", "peek") == 0
    assert capsys.readouterr().out == "Pusher None None\n"
    assert (folders / "tasky" / "imports.log").read_text() == "x"


def test_command_imports_its_own_files_after_asking_for_a_slot(folders, monkeypatch, capsys):
    (folders / "tasky" / "helper.py").write_text("WORD = 'kept'\n")
    settings(monkeypatch, {"tasky": {"enabled": True}, "pusher": {"enabled": True}})
    assert run("tasky", "late") == 0
    assert capsys.readouterr().out == "Pusher kept\n"
    assert (folders / "tasky" / "imports.log").read_text() == "x"


def test_command_slot_is_none_when_no_plugin_fills_it(folders, monkeypatch, capsys):
    settings(monkeypatch, {"tasky": {"enabled": True}})
    assert run("tasky", "peek") == 0
    assert capsys.readouterr().out == "NoneType None None\n"


@pytest.mark.parametrize("returned", ["none", "true", "text", "big", "neg"])
def test_command_that_returns_no_exit_code_exits_1_with_a_fixed_line(
    folders, monkeypatch, capsys, returned
):
    settings(monkeypatch, {"tasky": {"enabled": True}})
    assert run("tasky", "odd", returned) == 1
    seen = capsys.readouterr()
    assert (seen.out, seen.err) == ("", "tasky odd: did not return an exit code\n")


def test_a_context_that_cannot_be_built_exits_1_with_type_only(folders, monkeypatch, capsys):
    from speakrail.plugins import commands

    def unbuildable(loaded):
        raise OSError(MARK)

    monkeypatch.setattr(commands, "command_context", unbuildable)
    settings(monkeypatch, {"tasky": {"enabled": True}})
    assert run("tasky", "echo") == 1
    assert refused(capsys) == "command echo failed (OSError)\n"


def test_command_exception_exits_1_with_type_only(folders, monkeypatch, capsys):
    settings(monkeypatch, {"tasky": {"enabled": True, "token": MARK}})
    assert run("tasky", "boom") == 1
    seen = capsys.readouterr()
    assert (seen.out, seen.err) == ("", "command boom failed (ValueError)\n")
    assert MARK not in seen.out + seen.err

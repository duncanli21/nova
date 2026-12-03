"""`plugin list` and the template plugin under its copy-and-rename path."""

import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from speakrail import cli, config, plugins
from speakrail.plugin_api.testing import FakeContext

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "plugins" / "_template"
SRC = ROOT / "nova_core" / "src"


@pytest.fixture(autouse=True)
def clean_modules():
    yield
    for name in [n for n in sys.modules if n.split(".")[0] == plugins.NAMESPACE]:
        del sys.modules[name]


CELL = re.compile(r"\S(?:\S| (?! ))*")


def copy_template(root: Path, name: str, *, rename_in_manifest: bool = True) -> Path:
    target = root / name
    shutil.copytree(TEMPLATE, target, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    if rename_in_manifest:
        manifest = target / "plugin.toml"
        manifest.write_text(manifest.read_text().replace('"_template"', f'"{name}"', 1))
    return target


def load(root: Path, tables: dict):
    return plugins.load(
        [root],
        tables,
        reserved_tools=set(),
        context=lambda loaded: FakeContext(name=loaded.manifest.name, config=loaded.config),
    )


def test_template_copied_under_a_real_name_loads(tmp_path):
    copy_template(tmp_path, "hello")
    registry = load(tmp_path, {"hello": {"enabled": True}})
    (status,) = registry.statuses
    assert (status.state, status.reason) == ("on", "")
    assert registry.tool_names() == ["say_hello"]


def test_a_copy_that_keeps_the_template_manifest_name_is_skipped_with_the_reason(tmp_path):
    copy_template(tmp_path, "hello", rename_in_manifest=False)
    registry = load(tmp_path, {"hello": {"enabled": True}})
    (status,) = registry.statuses
    assert status.state == "skipped"
    assert "must equal the folder name" in status.reason


def test_the_template_never_writes_the_assistants_name():
    # The spoken name becomes a config value, so no description or result may hard-code it.
    for path in TEMPLATE.rglob("*"):
        if path.is_file() and path.suffix in {".py", ".toml", ".md"} and "tests" not in path.parts:
            assert not re.search(r"\bNova\b", path.read_text(encoding="utf-8")), path


def cli_env(home: Path, plugin_dir: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA_", "SPEAKRAIL_"))}
    return {
        **env,
        "HOME": str(home),
        "NOVA_HOME": str(home / "nova-home"),
        "SPEAKRAIL_PLUGIN_DIRS": str(plugin_dir),
        "PYTHONPATH": str(SRC),
        **extra,
    }


def test_plugin_list_prints_state_reason_and_contacts(tmp_path, monkeypatch, capsys):
    folders = tmp_path / "plugins"
    folders.mkdir()
    copy_template(folders, "hello")
    copy_template(folders, "idle")
    broken = copy_template(folders, "broken")
    (broken / "plugin.toml").write_text(
        (broken / "plugin.toml")
        .read_text()
        .replace("contacts = []", 'contacts = ["api.example.org"]')
        .replace("hosted_model = false", "hosted_model = true")
    )
    (broken / "plugin.py").write_text("raise RuntimeError('boom')\n")
    monkeypatch.setattr(config, "plugin_dirs", lambda: [folders])
    monkeypatch.setattr(
        config,
        "plugin_settings",
        lambda: (None, {"hello": {"enabled": True}, "broken": {"enabled": True}}, {}),
    )
    assert cli.main(["plugin", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    rows = {line.split()[0]: line for line in lines[:-1]}
    assert lines[0].split()[:6] == ["NAME", "STATE", "CONTACTS", "HOSTED", "MODEL", "SECRETS"]
    assert rows["hello"].split()[:5] == ["hello", "on", "local", "-", "-"]
    assert rows["idle"].split()[:5] == ["idle", "off", "local", "-", "-"]
    assert rows["broken"].split()[:2] == ["broken", "skipped"]
    assert "api.example.org" in rows["broken"] and "hosted model" in rows["broken"]
    assert rows["broken"].endswith("import failed: RuntimeError") and "boom" not in rows["broken"]
    # Every column is padded to a common width: the cells start at the same place on each row.
    starts = {name: [m.start() for m in CELL.finditer(row)] for name, row in rows.items()}
    assert starts["hello"][:5] == starts["broken"][:5] == starts["idle"][:5]
    assert lines[-1].startswith("1 tool declared, ")
    assert lines[-1].endswith(" characters of prompt")


def test_plugin_list_names_commands(tmp_path, monkeypatch, capsys):
    folders = tmp_path / "plugins"
    folders.mkdir()
    for name in ("hello", "quiet", "idle"):
        copy_template(folders, name)
    quiet = folders / "quiet" / "plugin.py"
    quiet.write_text(quiet.read_text().replace('"say_hello"', '"say_hi"'))
    for name in ("hello", "idle"):
        code = folders / name / "plugin.py"
        code.write_text(
            code.read_text()
            + '\n\n@plugin.command("needs_restart")\ndef needs_restart(ctx, args):\n    return 0\n'
            + '\n\n@plugin.command("idle", help="wait")\ndef idle(ctx, args):\n    return 0\n'
        )
    monkeypatch.setattr(config, "plugin_dirs", lambda: [folders])
    monkeypatch.setattr(
        config,
        "plugin_settings",
        lambda: (None, {"hello": {"enabled": True}, "quiet": {"enabled": True}}, {}),
    )
    assert cli.main(["plugin", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    # After the whole table and its tools-declared line; a plugin with none, or off, has no line.
    assert lines[-2].startswith("2 tools declared, ")
    assert lines[-1] == "hello commands: needs_restart, idle"


AGENT_CODE = """
from speakrail.plugin_api import Plugin
from speakrail.plugin_api.testing import FakeAgent

plugin = Plugin()


@plugin.provides("agent")
def agent(ctx):
    return FakeAgent(purposes={purposes})
"""


@pytest.mark.parametrize(
    "purposes,said",
    [
        (("answer", "code"), "coder may start code jobs through the agent"),
        (("answer",), "coder: code jobs unavailable (no provider serves code)"),
        (None, "coder: code jobs unavailable (no provider serves code)"),
    ],
    ids=["served", "not-served", "no-agent"],
)
def test_plugin_list_says_code_jobs(tmp_path, monkeypatch, capsys, purposes, said):
    folders = tmp_path / "plugins"
    folders.mkdir()
    for name in ("coder", "offcoder"):
        manifest = copy_template(folders, name) / "plugin.toml"
        manifest.write_text(
            manifest.read_text().replace("secrets = []", 'secrets = []\nagent_purposes = ["code"]')
        )
    tables = {"coder": {"enabled": True}}
    if purposes is not None:
        agent = copy_template(folders, "agentp")
        (agent / "plugin.py").write_text(AGENT_CODE.format(purposes=purposes))
        tables["agentp"] = {"enabled": True}
    monkeypatch.setattr(config, "plugin_dirs", lambda: [folders])
    monkeypatch.setattr(config, "plugin_settings", lambda: (None, tables, {}))
    assert cli.main(["plugin", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2].startswith("1 tool declared, ")
    # One line, after the table and its tools-declared line; an off plugin that declares code
    # jobs has none.
    assert lines[-1] == said


def test_plugin_list_names_a_bad_hermes_session_setting_never_its_value(
    monkeypatch, capsys, caplog
):
    marker = "zq-not-a-mode-41"
    caplog.set_level(logging.DEBUG)
    # an executable that is never started: loading only checks that it is there
    entry = {"enabled": True, "command": sys.executable, "session_helper": marker}
    monkeypatch.setattr(config, "plugin_dirs", lambda: [ROOT / "plugins"])
    monkeypatch.setattr(config, "plugin_settings", lambda: (None, {"hermes": entry}, {}))
    assert cli.main(["plugin", "list"]) == 0
    listed = capsys.readouterr().out
    (row,) = [line for line in listed.splitlines() if line.startswith("hermes ")]
    assert row.split()[1] == "skipped" and "`session_helper`" in row
    assert marker not in listed and marker not in caplog.text


def test_plugin_list_shows_the_secrets_a_plugin_can_read_and_the_real_source(
    tmp_path, monkeypatch, capsys
):
    folders = tmp_path / "plugins"
    folders.mkdir()
    keyed = copy_template(folders, "keyed")
    manifest = keyed / "plugin.toml"
    manifest.write_text(manifest.read_text().replace("secrets = []", 'secrets = ["API_KEY"]'))
    source = tmp_path / "nova.toml"
    monkeypatch.setattr(config, "plugin_dirs", lambda: [folders])
    monkeypatch.setattr(
        config,
        "plugin_settings",
        lambda: (source, {"keyed": {"enabled": True, "nope": 1}, "ghost": {"enabled": True}}, {}),
    )

    assert cli.main(["plugin", "list"]) == 0

    lines = capsys.readouterr().out.splitlines()
    rows = {line.split()[0]: line for line in lines[1:-1]}
    assert rows["keyed"].split()[:4] == ["keyed", "skipped", "local", "-"]
    assert "API_KEY" in rows["keyed"]
    assert f"{source}: unknown setting" in rows["keyed"]
    assert rows["ghost"].split()[:3] == ["ghost", "skipped", "-"]


def test_describe_counts_only_the_tools_of_plugins_that_are_on(tmp_path):
    copy_template(tmp_path, "hello")
    copy_template(tmp_path, "idle")
    registry = load(tmp_path, {"hello": {"enabled": True}})
    rows = {row["name"]: row for row in plugins.describe(registry)}
    assert rows["hello"]["tools"] == ["say_hello"]
    assert rows["hello"]["declaration_chars"] > 0
    assert rows["hello"]["contacts"] == [] and rows["hello"]["hosted_model"] is False
    assert rows["idle"]["tools"] == [] and rows["idle"]["declaration_chars"] == 0


def test_describe_counts_a_trusted_tool_as_the_owners_session_declares_it(tmp_path):
    copy_template(tmp_path / "open", "hello")
    keyed = copy_template(tmp_path / "keyed", "hello")
    code = keyed / "plugin.py"
    code.write_text(
        code.read_text().replace(
            '@plugin.tool("say_hello", SAY_HELLO)',
            '@plugin.tool("say_hello", SAY_HELLO, trusted=True)',
        )
    )
    assert "trusted=True" in code.read_text()
    counts = []
    for root in (tmp_path / "open", tmp_path / "keyed"):
        (row,) = plugins.describe(load(root, {"hello": {"enabled": True}}))
        counts.append(row["declaration_chars"])
    assert counts[0] > 0
    assert counts[1] == counts[0]


def test_plugin_list_creates_nothing_in_the_home(tmp_path):
    home = tmp_path / "nova-home"
    home.mkdir()
    folders = tmp_path / "plugins"
    folders.mkdir()
    copy_template(folders, "hello")
    env = cli_env(tmp_path, folders, NOVA_PLUGIN_HELLO_ENABLED="true")
    done = subprocess.run(
        [sys.executable, "-m", "speakrail", "plugin", "list"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[1].split()[:3] == ["hello", "on", "local"]
    assert list(home.iterdir()) == []


def test_plugin_list_with_no_plugins_still_exits_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "plugin_dirs", lambda: [tmp_path])
    monkeypatch.setattr(config, "plugin_settings", lambda: (None, {}, {}))
    assert cli.main(["plugin", "list"]) == 0
    assert capsys.readouterr().out.strip() == "no plugins found"


def test_plugin_list_says_each_skip_once(tmp_path):
    # In a real process the loader's warning would also reach stderr; pytest's own log capture
    # hides that in-process, so run the command as a user does.
    folders = tmp_path / "plugins"
    folders.mkdir()
    broken = copy_template(folders, "broken")
    (broken / "plugin.py").write_text("raise RuntimeError('boom')\n")
    done = subprocess.run(
        [sys.executable, "-m", "speakrail", "plugin", "list"],
        env=cli_env(tmp_path, folders, NOVA_PLUGIN_BROKEN_ENABLED="true"),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    assert (done.stdout + done.stderr).count("import failed: RuntimeError") == 1


def test_plugin_list_silences_the_loader_warning_only_while_it_runs(tmp_path, monkeypatch, capfd):
    folders = tmp_path / "plugins"
    folders.mkdir()
    broken = copy_template(folders, "broken")
    (broken / "plugin.py").write_text("raise RuntimeError('boom')\n")
    monkeypatch.setattr(config, "plugin_dirs", lambda: [folders])
    monkeypatch.setattr(
        config, "plugin_settings", lambda: (None, {"broken": {"enabled": True}}, {})
    )
    logger = logging.getLogger(plugins.__name__)
    handler = logging.StreamHandler(sys.stderr)  # what a bare process does with a warning
    logger.addHandler(handler)
    try:
        assert logger.isEnabledFor(logging.WARNING)  # primes the level cache
        assert cli.main(["plugin", "list"]) == 0
        seen = capfd.readouterr()
        assert (seen.out + seen.err).count("import failed: RuntimeError") == 1
        logger.warning("later")
        assert "later" in capfd.readouterr().err
    finally:
        logger.removeHandler(handler)

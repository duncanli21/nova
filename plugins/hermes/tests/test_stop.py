"""Stopping the Hermes turn of a cancelled tracked hand-off (stop.py): what runs stop_helper.py,
Hermes' own Python and Hermes' install folder (`stop_on_cancel`, `helper_python`, `hermes_root`,
else what the `command` file names: a python shebang, or the `exec` line of a `/bin/sh` wrapper,
and the folder its bootstrap puts first on the path; in a wrapper the bootstrap is inside an sh
`'...'` string, so its quotes are sh-escaped). Every `hermes` here is a fake file named by the
`command` setting, read and never run; its paths are made up."""

import logging
import stat
import sys
import tomllib
from pathlib import Path

import pytest
from speakrail.plugin_api.testing import FakeContext, load_plugin

FOLDER = Path(__file__).resolve().parent.parent
MARKER = "zq-private-41"
PYTHON = f"/opt/{MARKER}/venv/bin/python3"
ROOT = f"/opt/{MARKER}/hermes-agent"
INSERT = f"sys.path.insert(0, '{ROOT}')"
# A single quote inside an sh `'...'` string: end it, a double-quoted quote, start it again.
SH_QUOTE = "'\"'\"'"


def sh_escaped(python_text):
    """`python_text` as it is written inside a wrapper's `-c '...'`"""
    return python_text.replace("'", SH_QUOTE)


ESCAPED_INSERT = sh_escaped(INSERT)
# The shape of Hermes' own `hermes` command: a shell wrapper whose exec line runs Hermes' Python
# on a bootstrap, inside an sh `-c '...'`, that puts the install folder first on the path.
BOOTSTRAP = [
    "import os, runpy, sys",
    "os.environ.pop('PYTHONHOME', None)",
    "os.environ.pop('PYTHONPATH', None)",
    INSERT,
    "sys._hermes_pin_default_home = True",
    "import hermes_bootstrap",
    "runpy.run_module('hermes_cli.main', run_name='__main__', alter_sys=True)",
]
WRAPPER = f"#!/bin/sh\nexec {PYTHON} -I -c '" + sh_escaped("\n".join(BOOTSTRAP)) + '\n\' "$@"\n'
OFF = "a cancelled hand-off's Hermes turn is not stopped; set "
NO_PYTHON = f"the `command` file names no Python: {OFF}`helper_python` to stop it"
NO_ROOT = f"the `command` file names no Hermes install folder: {OFF}`hermes_root` to stop it"
NO_BOTH = (
    "the `command` file names no Python and no Hermes install folder: "
    f"{OFF}`helper_python` and `hermes_root` to stop it"
)


def agent(tmp_path, command, **settings):
    """the hand-off agent the plugin builds with `command` and these settings"""
    entry = {"command": str(command), "agent": True, **settings}
    data = tmp_path / "data"
    plugin = load_plugin(FOLDER, config=entry, data_dir=data)
    ctx = FakeContext.for_plugin(FOLDER, config=entry, data_dir=data)
    return plugin.providers["agent"](ctx)


def program(tmp_path, text, name=f"hermes-{MARKER}"):
    """an executable `hermes` holding `text` (str or bytes)"""
    path = tmp_path / "bin" / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(text.encode() if isinstance(text, str) else text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def script(first_line, *lines):
    """a python script's text: `first_line`, then `lines`, then a body"""
    return "\n".join([first_line, *lines, "raise SystemExit(1)", ""])


def test_with_stop_on_cancel_off_no_hand_off_line_is_logged(tmp_path, caplog):
    """the code jobs' stop is on regardless; the hand-off's line (and its advice) is not for it"""
    caplog.set_level(logging.WARNING)
    agent(tmp_path, program(tmp_path, script("#!/bin/sh")), stop_on_cancel=False)
    assert off_lines(caplog) == []


def off_lines(caplog):
    """each different line that says the stop is off (loading the plugin builds its agent too)"""
    return list(dict.fromkeys(r.getMessage() for r in caplog.records if OFF in r.getMessage()))


@pytest.fixture(autouse=True)
def all_logged(caplog):
    caplog.set_level(logging.DEBUG)


def values_unsaid(caplog, tmp_path):
    return MARKER not in caplog.text and str(tmp_path) not in caplog.text


# ------------------------------------------------------------------ a /bin/sh wrapper
def test_a_sh_wrapper_gives_the_python_its_exec_line_runs_and_the_folder_its_bootstrap_inserts(
    tmp_path, caplog
):
    one_line = f"#!/bin/sh\nexec {PYTHON} -I -c '{ESCAPED_INSERT}' \"$@\"\n"
    built = agent(tmp_path, program(tmp_path, one_line))
    assert built.stop_helper == (PYTHON, ROOT)
    assert off_lines(caplog) == []


def test_a_real_sh_wrapper_with_escaped_quotes_gives_its_install_folder(tmp_path, caplog):
    """several lines of bootstrap in the sh string, each Python quote written as '"'"'"""
    pop = f"\nos.environ.pop({SH_QUOTE}PYTHONHOME{SH_QUOTE}, None)\n"
    assert 0 < WRAPPER.index(pop) < WRAPPER.index(f"\n{ESCAPED_INSERT}\n")
    assert WRAPPER.endswith('\n\' "$@"\n')
    built = agent(tmp_path, program(tmp_path, WRAPPER))
    assert built.stop_helper == (PYTHON, ROOT)
    assert off_lines(caplog) == []


@pytest.mark.parametrize(
    "first,second",
    [(sh_escaped, lambda text: text), (lambda text: text, sh_escaped)],
    ids=["escaped-then-plain", "plain-then-escaped"],
)
def test_it_is_the_first_line_that_starts_with_exec_and_the_first_insert(tmp_path, first, second):
    text = "\n".join(
        [
            "#!/bin/sh",
            'if [ -z "$X" ]; then',
            # indented, so not the exec line; but its insert is the file's first
            f"  exec /opt/other/bin/python3 -c '{first(INSERT.replace(ROOT, '/opt/other'))}'",
            "fi",
            f"exec {PYTHON} -I -c '{second(INSERT)}; {second(INSERT.replace(ROOT, '/opt/3'))}'",
            "exec /opt/third/bin/python3",
            "",
        ]
    )
    built = agent(tmp_path, program(tmp_path, text))
    assert built.stop_helper == (PYTHON, "/opt/other")


@pytest.mark.parametrize(
    "first_insert",
    [f"{SH_QUOTE}/opt/it{SH_QUOTE}s{SH_QUOTE}", "'/opt/it\\'s'", '"/opt/it\'s"'],
    ids=["escaped", "plain-backslash", "plain-double-quoted"],
)
def test_a_first_insert_of_a_folder_with_a_quote_turns_the_stop_off_even_with_a_later_one(
    tmp_path, first_insert, caplog
):
    """a quote in the folder is not supported: no unescaping, and no falling back to a later
    insert, which would be some other folder"""
    exec_line = f"exec {PYTHON} -I -c 'sys.path.insert(0, {first_insert})\n{ESCAPED_INSERT}'"
    text = f"#!/bin/sh\n{exec_line}\n"
    assert agent(tmp_path, program(tmp_path, text)).stop_helper is None
    assert off_lines(caplog) == [NO_ROOT]
    assert values_unsaid(caplog, tmp_path)


@pytest.mark.parametrize(
    "exec_line",
    [
        "exec /usr/bin/env python3 -c '{insert}'",  # whichever python the PATH gives
        "exec python3 -I -c '{insert}'",  # not a path
        "exec /opt/hermes/bin/node '{insert}'",
        "exec \n# {insert}",
        "# {insert}",  # no exec line at all
    ],
    ids=["env", "relative", "not-python", "empty", "none"],
)
def test_a_wrapper_whose_exec_line_names_no_python_turns_the_stop_off_and_says_so_without_values(
    tmp_path, exec_line, caplog
):
    text = f"#!/bin/sh\n{exec_line.format(insert=ESCAPED_INSERT)}\n"
    assert agent(tmp_path, program(tmp_path, text)).stop_helper is None
    assert off_lines(caplog) == [NO_PYTHON]
    assert values_unsaid(caplog, tmp_path)


def test_only_a_sh_shebang_has_its_exec_line_read(tmp_path, caplog):
    text = WRAPPER.replace("#!/bin/sh", "#!/bin/bash")
    assert agent(tmp_path, program(tmp_path, text)).stop_helper is None
    assert off_lines(caplog) == [NO_PYTHON]


def test_only_the_first_few_kilobytes_are_read(tmp_path, caplog):
    agent(tmp_path, program(tmp_path, WRAPPER, name="loads-the-plugin"))
    cap = sys.modules["nova_plugins.hermes.stop"].HEAD_MAX_BYTES
    late = WRAPPER.replace("#!/bin/sh\n", "#!/bin/sh\n" + "#" * cap + "\n")
    assert agent(tmp_path, program(tmp_path, late)).stop_helper is None
    assert off_lines(caplog) == [NO_BOTH]


# ------------------------------------------------------------------ a python script
@pytest.mark.parametrize("args", ["", " -I", " -s -E"])
def test_a_python_shebang_gives_its_python_and_the_folder_the_script_inserts(tmp_path, args):
    command = program(tmp_path, script(f"#!{PYTHON}{args}", "import sys", INSERT))
    assert agent(tmp_path, command).stop_helper == (PYTHON, ROOT)


@pytest.mark.parametrize("name", ["python", "python3", "python3.12"])
def test_any_python_name_counts(tmp_path, name):
    python = f"/opt/{MARKER}/venv/bin/{name}"
    command = program(tmp_path, script(f"#!{python}", INSERT))
    assert agent(tmp_path, command).stop_helper == (python, ROOT)


@pytest.mark.parametrize(
    "first_line",
    [
        b"#!/usr/bin/env python3",  # whichever python the PATH gives, maybe not Hermes'
        b"#!python3",  # not a path
        b"#! ",
        b"\x7fELF\x02\x01",  # a compiled program
        b"import sys",
        b"",
    ],
    ids=["env", "relative", "empty shebang", "binary", "no shebang", "empty"],
)
def test_a_first_line_that_names_no_python_turns_the_stop_off_and_says_so_without_values(
    tmp_path, first_line, caplog
):
    command = program(tmp_path, first_line + f"\n{INSERT}\n".encode())
    assert agent(tmp_path, command).stop_helper is None
    assert off_lines(caplog) == [NO_PYTHON]
    assert values_unsaid(caplog, tmp_path)


@pytest.mark.parametrize(
    "lines",
    [
        [],
        ["sys.path.insert(0, 'relative/folder')"],
        [f'sys.path.insert(0, "{ROOT}")'],  # not single-quoted
        [f"sys.path.insert(1, '{ROOT}')"],  # not first on the path
        [f"sys.path.append('{ROOT}')"],
    ],
    ids=["none", "relative", "double-quoted", "not-first", "append"],
)
def test_a_file_that_inserts_no_absolute_folder_first_turns_the_stop_off_and_says_so(
    tmp_path, lines, caplog
):
    command = program(tmp_path, script(f"#!{PYTHON}", *lines))
    assert agent(tmp_path, command).stop_helper is None
    assert off_lines(caplog) == [NO_ROOT]
    assert values_unsaid(caplog, tmp_path)


def test_a_file_that_names_neither_says_both_in_one_line(tmp_path, caplog):
    assert agent(tmp_path, program(tmp_path, "#!/bin/sh\nexit 1\n")).stop_helper is None
    assert off_lines(caplog) == [NO_BOTH]


# ------------------------------------------------------------------ the settings
@pytest.mark.parametrize(
    "settings,names",
    [({}, "`helper_python` and `hermes_root`"), ({"helper_python": PYTHON}, "`hermes_root`")],
    ids=["neither-set", "python-set"],
)
def test_a_command_file_that_cannot_be_read_turns_the_stop_off_naming_the_error_type_only(
    tmp_path, settings, names, caplog
):
    command = program(tmp_path, WRAPPER)
    command.chmod(stat.S_IXUSR)  # found on the path, not readable
    try:
        built = agent(tmp_path, command, **settings)
    finally:
        command.chmod(stat.S_IRWXU)
    assert built.stop_helper is None
    assert off_lines(caplog) == [
        f"the `command` file could not be read (PermissionError): {OFF}{names} to stop it"
    ]
    assert values_unsaid(caplog, tmp_path)


def test_with_both_settings_the_command_file_is_not_read(tmp_path, caplog):
    command = program(tmp_path, b"#!/bin/sh\n")
    command.chmod(stat.S_IXUSR)
    try:
        built = agent(tmp_path, command, helper_python="/opt/a/python3", hermes_root="/opt/b")
    finally:
        command.chmod(stat.S_IRWXU)
    assert built.stop_helper == ("/opt/a/python3", "/opt/b")
    assert off_lines(caplog) == []


def test_helper_python_wins_over_the_command_file(tmp_path, caplog):
    built = agent(tmp_path, program(tmp_path, WRAPPER), helper_python="/opt/own/bin/python3")
    assert built.stop_helper == ("/opt/own/bin/python3", ROOT)
    assert off_lines(caplog) == []


def test_hermes_root_wins_over_the_command_file(tmp_path, caplog):
    built = agent(tmp_path, program(tmp_path, WRAPPER), hermes_root="/opt/own/hermes")
    assert built.stop_helper == (PYTHON, "/opt/own/hermes")
    assert off_lines(caplog) == []


def test_each_setting_fills_what_the_command_file_does_not_name(tmp_path, caplog):
    python_only = program(tmp_path, script(f"#!{PYTHON}"), name="python-only")
    sh_only = program(tmp_path, f"#!/bin/sh\n# '{ESCAPED_INSERT}'\n", name="root-only")
    assert agent(tmp_path, python_only, hermes_root="/opt/r").stop_helper == (PYTHON, "/opt/r")
    assert agent(tmp_path, sh_only, helper_python="/opt/p3").stop_helper == ("/opt/p3", ROOT)
    assert off_lines(caplog) == []


def test_both_settings_may_start_with_the_home_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    command = program(tmp_path, b"#!/bin/sh\n")
    built = agent(tmp_path, command, helper_python="~/hermes/bin/python", hermes_root="~/hermes")
    user = tmp_path / "user"
    assert built.stop_helper == (str(user / "hermes" / "bin" / "python"), str(user / "hermes"))


@pytest.mark.parametrize(
    "settings,said",
    [
        ({"helper_python": f"python3-{MARKER}"}, "`helper_python` is not an absolute path"),
        ({"helper_python": f"venv/{MARKER}/python3"}, "`helper_python` is not an absolute path"),
        ({"hermes_root": f"hermes-{MARKER}"}, "`hermes_root` is not an absolute path"),
        ({"hermes_root": f"~no-such-user-{MARKER}/h"}, "`hermes_root` is not an absolute path"),
        (
            {"helper_python": f"python3-{MARKER}", "hermes_root": f"h-{MARKER}"},
            "`helper_python` and `hermes_root` are not absolute paths",
        ),
    ],
    ids=["bare-name", "relative-python", "relative-root", "unknown-user", "both"],
)
def test_a_setting_that_is_not_an_absolute_path_turns_the_stop_off_naming_it_only(
    tmp_path, settings, said, caplog
):
    """even where the `command` file would name a good one: the setting was meant"""
    built = agent(tmp_path, program(tmp_path, WRAPPER), **settings)
    assert built.stop_helper is None
    names = " and ".join(f"`{key}`" for key in settings)
    assert off_lines(caplog) == [f"{said}: {OFF}{names} to stop it"]
    assert values_unsaid(caplog, tmp_path)


@pytest.mark.parametrize("settings", [{}, {"helper_python": "/opt/p3", "hermes_root": "/opt/r"}])
def test_stop_on_cancel_false_turns_it_off_whatever_else_is_set(tmp_path, settings, caplog):
    command = program(tmp_path, WRAPPER)
    built = agent(tmp_path, command, stop_on_cancel=False, **settings)
    assert built.stop_helper is None
    assert off_lines(caplog) == []


def test_the_defaults_are_on_and_empty():
    config = tomllib.loads((FOLDER / "plugin.toml").read_text(encoding="utf-8"))["config"]
    assert (config["stop_on_cancel"], config["helper_python"], config["hermes_root"]) == (
        True,
        "",
        "",
    )

"""Shared by the self_improve tests: the plugin loaded afresh for every test the way core loads it,
its modules handed to a test module through the globals named in MODULES, and (fixture `app`)
the server's context its one service keeps: core's paths under the test's folder (the checkout at
<tmp>/repo, sessions at <tmp>/sessions, personas at <tmp>/personas), worktrees at <tmp>/wt, the
data folder at <tmp>/data and a FakeAppTasks as its `tasks`. Nothing reaches a network host, and
no agent runs: a code job goes to the FakeAppTasks."""

import atexit
import dataclasses
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

# Run alone, the plugin's tests load neither root conftest, which point HOME at a temp folder and
# clear the homes core reads; without that, core's config (imported by leaks.find and child_env)
# would read the real home's .nova (secrets.env, settings.json). Done before the first import of
# speakrail; in a run that loaded a root conftest HOME is already a temp folder and stays.
_REAL_HOME = pwd.getpwuid(os.getuid()).pw_dir
REAL_NOVA = os.path.join(_REAL_HOME, ".nova")
for _name in ("NOVA_HOME", "NOVA_CONFIG", "SPEAKRAIL_HOME", "SPEAKRAIL_CONFIG"):
    os.environ.pop(_name, None)
if os.path.realpath(os.environ.get("HOME", _REAL_HOME)) == os.path.realpath(_REAL_HOME):
    os.environ["HOME"] = tempfile.mkdtemp(prefix="nova-pytest-")
    atexit.register(shutil.rmtree, os.environ["HOME"], True)

# Every open (and folder listing) of a path under the real .nova, for the guard below.
_real_nova_opens: list[str] = []


def _audit(event, args):
    if event not in ("open", "os.listdir", "os.scandir") or not args:
        return
    try:
        path = os.path.abspath(os.fsdecode(args[0]))
    except TypeError:  # a file descriptor
        return
    if path == REAL_NOVA or path.startswith(REAL_NOVA + os.sep):
        _real_nova_opens.append(path)


sys.addaudithook(_audit)

from speakrail.plugin_api.testing import (  # noqa: E402  after HOME is a temp folder
    FakeAppTasks,
    FakeCommandContext,
    FakeContext,
    fake_core,
    load_plugin,
)

# Under `git rebase -x` or a hook, git exports its repository (GIT_DIR, GIT_INDEX_FILE, ...): these
# tests' own `git init` and commits would reach that repository instead of the test's (as the
# root conftests do; a run of plugins/ alone loads neither).
for _name in [k for k in os.environ if k.startswith("GIT_")]:
    del os.environ[_name]

FOLDER = Path(__file__).resolve().parent.parent
PACKAGE = "nova_plugins.self_improve"
NAME = "Juno"  # not the default name: a text that names the default would prove nothing
# a test module's global -> the plugin's module it is set to (None: the package, plugin.py)
MODULES = {
    "J": "jobs",
    "W": "worker",
    "G": "gate",
    "GE": "gate_env",
    "P": "persona",
    "L": "live",
    "A": "announce",
    "C": "commands",
    "SV": "service",
    "SP": "specs",
    "SN": "snapshot",
    "MS": None,
}


def _forget_modules():
    for name in [n for n in sys.modules if n == PACKAGE or n.startswith(PACKAGE + ".")]:
        del sys.modules[name]


def parse_persona(text: str) -> str:
    """core's reading of a persona file (persona.parse): '#' lines dropped, lines joined"""
    return " ".join(
        ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
    )


def core_under(root: Path):
    return dataclasses.replace(fake_core(root), parse_persona=parse_persona)


@pytest.fixture
def real_nova_opens():
    """what has opened a path under the real home's .nova (the guard's record)"""
    return _real_nova_opens


@pytest.fixture(autouse=True)
def _a_home_of_its_own(tmp_path, monkeypatch):
    """each test's own home and Nova home (a child process gets them too); a test fails when
    anything opened a path under the real home's .nova"""
    home = tmp_path / "_home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("NOVA_HOME", str(home / ".nova"))
    yield
    assert _real_nova_opens == [], "opened under the real home's .nova: " + ", ".join(
        sorted(set(_real_nova_opens))
    )


@pytest.fixture(autouse=True)
def self_improve_plugin(request, monkeypatch):
    """the loaded plugin (its Plugin object); a test module's globals named in MODULES are set to
    the plugin's modules for the test"""
    _forget_modules()
    plugin = load_plugin(FOLDER)
    for name, part in MODULES.items():
        if hasattr(request.module, name):
            module = sys.modules[PACKAGE if part is None else f"{PACKAGE}.{part}"]
            monkeypatch.setattr(request.module, name, module)
    yield plugin
    _forget_modules()


@pytest.fixture
def core(tmp_path):
    return core_under(tmp_path)


@pytest.fixture
def command_context(tmp_path, core):
    """what `plugin run self_improve <command>` gives a command, with the slots given"""

    def make(**slots):
        return FakeCommandContext(
            name="self_improve",
            config=FakeContext.for_plugin(FOLDER).config,
            data_dir=tmp_path / "data",
            core=core,
            assistant_name=NAME,
            slots=slots,
        )

    return make


@pytest.fixture
def app(tmp_path, core, self_improve_plugin):
    """the server_start context, kept by the service (made from it), as the server would; the
    checkout is set up (a repo on `live`, sessions saved, restart and status commands set)"""
    core.repo_root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "live"], cwd=core.repo_root, check=True)
    ctx = FakeContext.for_plugin(
        FOLDER,
        config={
            "worktrees_dir": str(tmp_path / "wt"),
            "restart_command": ["true"],
            "status_command": ["true"],
        },
        data_dir=tmp_path / "data",
        core=core,
        tasks=FakeAppTasks(),
        assistant_name=NAME,
    )
    sys.modules[f"{PACKAGE}.service"].get(ctx).ctx = ctx
    return ctx


@pytest.fixture
def update_script(monkeypatch):
    """call it to stand in for snapshot.make: the copy holds only a supervisor script that does
    nothing, so an install starts without a committed checkout"""
    snapshot = sys.modules[f"{PACKAGE}.snapshot"]

    def make(repo_root, dest):
        (dest / snapshot.SCRIPT).parent.mkdir(parents=True, exist_ok=True)
        (dest / snapshot.SCRIPT).write_text("exit 0\n")
        return dest

    return lambda: monkeypatch.setattr(snapshot, "make", make)
